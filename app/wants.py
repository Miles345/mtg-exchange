"""Wants: read an uploaded or pasted card list and find each card in your own and your friends' collections."""
import json
import re
import unicodedata

from . import config, exchange, manabox, search

LINE_RE = re.compile(
    r"""^\s*
    (?:(?P<qty>\d{1,4})\s*x?\s+)?      # "4 ", "4x "
    (?P<name>.+?)                       # card name
    (?:\s+\((?P<set>[A-Za-z0-9]{2,6})\)  # optional "(M10)"
       (?:\s+[\w★-]+)?)?                # optional collector number
    (?:\s+\*[A-Z]\*)?                   # optional "*F*" foil marker
    \s*$""",
    re.VERBOSE,
)
SKIP_PREFIXES = ("//", "#")
SECTION_WORDS = {"deck", "sideboard", "commander", "companion", "maybeboard", "mainboard"}
MAX_CARDS = 1000


class ListError(ValueError):
    pass


def name_key(name: str | None) -> str:
    """Spelling-tolerant form of a card name: case, accents, curly quotes and "/" vs "//" don't matter."""
    name = (name or "").replace("’", "'")
    if not name.isascii():
        name = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
        name = name.replace("Æ", "Ae").replace("æ", "ae")
    return re.sub(r"\s*/+\s*", " // ", " ".join(name.split())).lower()


def front_key(key: str) -> str:
    return key.split(" // ")[0]


# --- reading lists ---------------------------------------------------------


def decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _is_csv(text: str) -> bool:
    lines = text.strip().splitlines()
    if not lines:
        return False
    cells = [c.strip().strip('"').lower() for c in re.split(r"[,;\t]", lines[0])]
    return len(cells) > 1 and any(c in manabox.ALIASES["name"] for c in cells)


def _merge(entries) -> list[dict]:
    """Sum the quantities of (name, quantity, set_code) entries that are the same card."""
    merged: dict[str, dict] = {}
    for name, quantity, set_code in entries:
        if quantity <= 0:
            continue
        key = name_key(name)
        if key in merged:
            merged[key]["quantity"] += quantity
        else:
            merged[key] = {"card_name": name, "quantity": quantity, "set_code": set_code}
    # "Delver of Secrets" and "Delver of Secrets // Insectile Aberration" are one card.
    for key in [k for k in merged if " // " in k]:
        front = merged.pop(front_key(key), None)
        if front:
            merged[key]["quantity"] += front["quantity"]
    return list(merged.values())


def parse_list(text: str) -> tuple[list[dict], list[str]]:
    """Read a deck-style text list or a ManaBox CSV. Returns (items, unreadable_lines)."""
    if _is_csv(text):
        try:
            parsed = manabox.parse(text.encode())
        except manabox.CsvError as exc:
            raise ListError(str(exc)) from exc
        return _merge((i["name"], i["quantity"], i["set_code"]) for i in parsed.items), parsed.skipped
    entries, bad = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(SKIP_PREFIXES) or line.lower().rstrip(":") in SECTION_WORDS:
            continue
        m = LINE_RE.match(line)
        if not m:
            bad.append(line)
            continue
        entries.append((m.group("name").strip(), int(m.group("qty") or 1), (m.group("set") or "").lower() or None))
    return _merge(entries), bad


def merge_lists(*lists: list[dict]) -> list[dict]:
    return _merge((i["card_name"], i["quantity"], i["set_code"]) for items in lists for i in items)


def as_text(items: list[dict]) -> str:
    """The list in a form parse_list reads back."""
    return "\n".join(
        f"{min(i['quantity'], 9999)} {i['card_name']}" + (f" ({i['set_code'].upper()})" if i["set_code"] else "") for i in items
    )


# --- matching --------------------------------------------------------------


def _back_face_left_out(conn, wanted: str, owned: str, row) -> bool:
    """Is this the same card with only one side naming the back face? "Smelt" is not "Smelt // Herd // Saw"."""
    if (" // " in wanted) == (" // " in owned):
        return False
    if " // " in wanted:
        return row["card_id"] is None  # Scryfall's data would have given it the full name
    return not conn.execute("SELECT 1 FROM cards WHERE name = ? COLLATE NOCASE", (wanted,)).fetchone()


def _find_owned(conn, items: list[dict]) -> dict[str, list]:
    """Map each wanted name's key to every collection row with that card: any owner, any printing."""
    wanted = {name_key(i["card_name"]) for i in items}
    fronts = {front_key(k) for k in wanted}
    conn.create_function("front_key", 1, lambda n: front_key(name_key(n)), deterministic=True)
    price = search.price_expr(config.PRICE_CURRENCY)
    rows = conn.execute(
        f"""SELECT ci.*, c.id AS card_id, u.username AS owner, COALESCE(c.name, ci.name) AS display_name,
                   c.image_small, c.image_normal, c.scryfall_uri, COALESCE(c.set_name, ci.set_name) AS set_display, {price} AS price
            FROM collection_items ci JOIN users u ON u.id = ci.user_id LEFT JOIN cards c ON c.id = ci.scryfall_id
            WHERE front_key(COALESCE(c.name, ci.name)) IN (SELECT value FROM json_each(?))
            ORDER BY ci.quantity DESC, ci.id""",
        (json.dumps(sorted(fronts)),),
    ).fetchall()
    by_full, by_front = {}, {}
    for row in rows:
        key = name_key(row["display_name"])
        by_full.setdefault(key, []).append(row)
        by_front.setdefault(front_key(key), []).append((key, row))
    found = {}
    for key in wanted:
        found[key] = by_full.get(key, []) + [
            row for other, row in by_front.get(front_key(key), []) if _back_face_left_out(conn, key, other, row)
        ]
    return found


def _offers(rows, marked: dict[int, int], stock: dict, set_code: str | None) -> list[dict]:
    """Friends' copies, one entry per owner, printing and finish (which is what a mark points at)."""
    offers: dict[tuple, dict] = {}
    for row in rows:
        key = (row["user_id"], exchange.card_key(row), row["finish"])
        if key in offers:
            offers[key]["quantity"] += row["quantity"]
        else:
            offers[key] = {**dict(row), "marked": marked.get(row["id"], 0), "stock": stock[key]}
    return sorted(offers.values(), key=lambda o: (
        o["stock"].free == 0,
        bool(set_code) and o["set_code"] != set_code, o["price"] is None, o["price"] or 0, o["owner"].lower()))


def _card_info(conn, name: str):
    """A picture for a card nobody owns, or None if Scryfall's data has no card with that name."""
    return conn.execute(
        "SELECT image_small, scryfall_uri FROM cards WHERE name = ? COLLATE NOCASE OR front_name = ? COLLATE NOCASE "
        "ORDER BY image_small IS NULL, released_at DESC LIMIT 1", (name, name),
    ).fetchone()


def check(conn, user_id: int, items: list[dict]) -> dict:
    """Sort a list into cards you own, cards friends have, and cards nobody has."""
    owned = _find_owned(conn, items)
    marked = exchange.marked_for(conn, user_id, [r for rows in owned.values() for r in rows])
    stock = exchange.stock_for(conn, [r for rows in owned.values() for r in rows if r["user_id"] != user_id])
    has_card_data = conn.execute("SELECT 1 FROM cards LIMIT 1").fetchone()
    result = {"found": [], "have": [], "missing": [], "friends": []}
    friends: dict[int, dict] = {}
    for item in sorted(items, key=lambda i: name_key(i["card_name"])):
        rows = owned[name_key(item["card_name"])]
        mine = sum(r["quantity"] for r in rows if r["user_id"] == user_id)
        offers = _offers([r for r in rows if r["user_id"] != user_id], marked, stock, item["set_code"])
        card = {**item, "mine": mine, "need": max(0, item["quantity"] - mine), "offers": offers,
                "available": sum(o["stock"].free for o in offers),
                "image": next((r["image_small"] for r in rows if r["image_small"]), None),
                "uri": next((r["scryfall_uri"] for r in rows if r["scryfall_uri"]), None), "unknown": False}
        if not card["need"]:
            result["have"].append(card)
        elif offers:
            result["found"].append(card)
            for owner_id, owner in {(o["user_id"], o["owner"]) for o in offers if o["stock"].free}:
                friends.setdefault(owner_id, {"id": owner_id, "name": owner, "cards": 0})["cards"] += 1
        else:
            if not rows:
                info = _card_info(conn, item["card_name"])
                card["unknown"] = bool(has_card_data and not info)
                if info:
                    card.update(image=info["image_small"], uri=info["scryfall_uri"])
            result["missing"].append(card)
    result["friends"] = sorted(friends.values(), key=lambda f: (-f["cards"], f["name"].lower()))
    return result


def add_all_from(conn, user_id: int, owner_id: int, items: list[dict]) -> int:
    """Mark what is still needed from one friend, without exceeding the list. Returns copies added."""
    added = 0
    for card in check(conn, user_id, items)["found"]:
        remaining = card["need"] - sum(o["marked"] for o in card["offers"])
        for offer in card["offers"]:
            take = min(remaining, offer["stock"].free - offer["marked"])
            if offer["user_id"] != owner_id or take <= 0:
                continue
            exchange.set_mark(conn, user_id, offer["id"], offer["marked"] + take)
            remaining -= take
            added += take
    return added
