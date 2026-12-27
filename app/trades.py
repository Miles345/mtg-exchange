"""Trades: one player proposes, the other accepts or declines, and "done" moves the cards between collections."""
from . import exchange, manabox
from .search import KEY_SQL

CONDITION_ORDER = ["mint", "near_mint", "excellent", "good", "light_played", "played", "poor"]


class TradeError(ValueError):
    pass


# --- reading ---------------------------------------------------------------


def _load(conn, trade_id: int, user_id: int):
    """A trade seen from one of its two players, or None."""
    row = conn.execute(
        """SELECT t.*, p.username AS proposer, q.username AS partner FROM trades t
           JOIN users p ON p.id = t.proposer_id JOIN users q ON q.id = t.partner_id
           WHERE t.id = ? AND ? IN (t.proposer_id, t.partner_id)""", (trade_id, user_id)).fetchone()
    if not row:
        return None
    mine = row["proposer_id"] == user_id
    return {**dict(row), "i_proposed": mine, "other": row["partner" if mine else "proposer"],
            "other_id": row["partner_id" if mine else "proposer_id"]}


def _items(conn, trade_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT i.*, COALESCE(c.name, i.name) AS display_name, c.image_small, c.scryfall_uri
           FROM trade_items i LEFT JOIN cards c ON c.id = i.scryfall_id
           WHERE i.trade_id = ? ORDER BY display_name COLLATE NOCASE, i.id""", (trade_id,))]


def _with_sides(conn, trade: dict, user_id: int) -> dict:
    items = _items(conn, trade["id"])
    trade["get"] = exchange.side([i for i in items if i["to_id"] == user_id], "quantity")
    trade["give"] = exchange.side([i for i in items if i["from_id"] == user_id], "quantity")
    return trade


def get(conn, trade_id: int, user_id: int):
    """Everything the trade page shows."""
    trade = _load(conn, trade_id, user_id)
    if not trade:
        return None
    _with_sides(conn, trade, user_id)
    if trade["status"] in ("proposed", "accepted"):
        items = trade["get"]["rows"] + trade["give"]["rows"]
        stocks = exchange.stock(conn, {(i["from_id"], i["card_key"], i["finish"]) for i in items})
        for i in items:
            i["copies"] = _allocate(conn, i)
            i["short"] = sum(c["take"] for c in i["copies"]) < i["quantity"]
            i["rivals"] = stocks[i["from_id"], i["card_key"], i["finish"]].rivals(i["to_id"], i["quantity"])
    return trade


def for_user(conn, user_id: int) -> tuple[list[dict], list[dict]]:
    """(open trades, the last ten closed ones), newest change first."""
    def load(where, limit):
        rows = conn.execute(f"SELECT id FROM trades WHERE ? IN (proposer_id, partner_id) AND {where} "
                            "ORDER BY updated_at DESC, id DESC LIMIT ?", (user_id, limit)).fetchall()
        return [_with_sides(conn, _load(conn, r["id"], user_id), user_id) for r in rows]
    return (load("status IN ('proposed', 'accepted')", -1), load("status NOT IN ('proposed', 'accepted')", 10))


def waiting_count(conn, user_id: int) -> int:
    """Trades this player has to answer, or that changed since they last looked."""
    return conn.execute(
        "SELECT COUNT(*) FROM trades WHERE (status = 'proposed' AND partner_id = ?) OR notify_id = ?",
        (user_id, user_id)).fetchone()[0]


def mark_seen(conn, user_id: int, trade_id: int | None = None) -> None:
    conn.execute("UPDATE trades SET notify_id = NULL WHERE notify_id = ? AND (? IS NULL OR id = ?)",
                 (user_id, trade_id, trade_id))


# --- copies ----------------------------------------------------------------


def _copy_key(row) -> tuple:
    return row["condition"], row["language"], row["misprint"], row["altered"]


def _allocate(conn, item) -> list[dict]:
    """The owner's kinds of copies (condition, language, ...), best first, with how many of each to `take`.

    Uses the owner's own choice while it still fits their collection, otherwise the best copies.
    """
    kinds: dict[tuple, dict] = {}
    for row in conn.execute(
            f"SELECT * FROM collection_items ci WHERE ci.user_id = ? AND ci.finish = ? AND {KEY_SQL} = ? ORDER BY ci.id",
            (item["from_id"], item["finish"], item["card_key"])):
        kind = kinds.setdefault(_copy_key(row), {
            "condition": row["condition"], "language": row["language"], "misprint": row["misprint"],
            "altered": row["altered"], "have": 0, "take": 0, "rows": []})
        kind["have"] += row["quantity"]
        kind["rows"].append(row)

    def rank(kind):
        known = kind["condition"] in CONDITION_ORDER
        return (CONDITION_ORDER.index(kind["condition"]) if known else len(CONDITION_ORDER),
                kind["altered"], kind["misprint"], kind["rows"][0]["id"])

    copies = sorted(kinds.values(), key=rank)
    for kind in copies:
        kind["token"] = _copy_token(kind)
    picked = {_copy_key(r): r["quantity"]
              for r in conn.execute("SELECT * FROM trade_copies WHERE item_id = ?", (item["id"],))}
    if sum(picked.values()) == item["quantity"] and all(
            k in kinds and kinds[k]["have"] >= qty for k, qty in picked.items()):
        for key, qty in picked.items():
            kinds[key]["take"] = qty
    else:
        left = item["quantity"]
        for kind in copies:
            kind["take"] = min(left, kind["have"])
            left -= kind["take"]
    return copies


def _copy_token(kind) -> str:
    """Names a kind of copy in a form, so a choice can't land on another one if the collection changed meanwhile."""
    return "|".join(str(v if v is not None else "") for v in _copy_key(kind))


def pick_copies(conn, trade_id: int, item_id: int, user_id: int, picks: dict[str, int]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    trade = _load(conn, trade_id, user_id)
    item = next((i for i in _items(conn, trade_id) if i["id"] == item_id and i["from_id"] == user_id), None)
    if not trade or not item or trade["status"] not in ("proposed", "accepted"):
        raise TradeError("Those copies can't be changed any more.")
    kinds = {k["token"]: k for k in _allocate(conn, item)}
    if sum(picks.values()) != item["quantity"]:
        raise TradeError(f"Choose exactly {item['quantity']} of {item['display_name']}.")
    if any(token not in kinds or kinds[token]["have"] < qty for token, qty in picks.items()):
        raise TradeError(f"You don't have that many of those copies of {item['display_name']}.")
    conn.execute("DELETE FROM trade_copies WHERE item_id = ?", (item_id,))
    conn.executemany("INSERT INTO trade_copies(item_id, condition, language, misprint, altered, quantity) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     [(item_id, *_copy_key(kinds[token]), qty) for token, qty in picks.items()])
    conn.execute("UPDATE trades SET notify_id = ? WHERE id = ?", (trade["other_id"], trade_id))


# --- changing --------------------------------------------------------------


def propose(conn, user_id: int, other_id: int, wanted: dict[int, int]) -> int:
    """Propose a trade out of marks between two players: {mark id: copies}. Returns the trade id."""
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute("SELECT 1 FROM trades WHERE status IN ('proposed', 'accepted') AND "
                    "(proposer_id, partner_id) IN (VALUES (?, ?), (?, ?))",
                    (user_id, other_id, other_id, user_id)).fetchone():
        raise TradeError("You already have an open trade with this friend. Finish or cancel it first.")
    marks = exchange.mark_rows(conn, "(m.owner_id, m.wanter_id) IN (VALUES (?, ?), (?, ?))",
                               (user_id, other_id, other_id, user_id))
    chosen = [m for m in marks if wanted.get(m["id"])]
    if len(chosen) != len(wanted):
        raise TradeError("Some of those cards aren't wanted any more. Check the list and try again.")
    if not chosen:
        raise TradeError("Choose at least one card for the trade.")
    for m in chosen:
        if wanted[m["id"]] > m["can"]:
            raise TradeError(f"{m['owner']} can't trade {wanted[m['id']]}× {m['display_name']} ({m['stock'].limits}).")
    trade_id = conn.execute("INSERT INTO trades(proposer_id, partner_id) VALUES (?, ?)", (user_id, other_id)).lastrowid
    conn.executemany(
        """INSERT INTO trade_items(trade_id, from_id, to_id, card_key, scryfall_id, name, set_code,
                                   collector_number, finish, quantity, price)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [(trade_id, m["owner_id"], m["wanter_id"], m["card_key"], m["scryfall_id"], m["name"], m["set_code"],
          m["collector_number"], m["finish"], wanted[m["id"]], m["price"]) for m in chosen])
    return trade_id


def act(conn, trade_id: int, user_id: int, action: str) -> None:
    """Accept, decline, cancel or finish a trade."""
    conn.execute("BEGIN IMMEDIATE")  # both players may press a button at the same moment
    trade = _load(conn, trade_id, user_id)
    if not trade:
        raise TradeError("That trade doesn't exist.")
    status, answering = trade["status"], not trade["i_proposed"]
    allowed = {"accept": status == "proposed" and answering,
               "decline": status == "proposed" and answering,
               "cancel": status == "accepted" or (status == "proposed" and not answering),
               "done": status == "accepted"}
    if not allowed[action]:
        raise TradeError(f"That isn't possible any more: this trade is {status}.")
    if action == "accept":
        _check_free(conn, trade_id)
    elif action == "done":
        _move_cards(conn, trade_id)
    new = {"accept": "accepted", "decline": "declined", "cancel": "cancelled", "done": "done"}[action]
    conn.execute("UPDATE trades SET status = ?, notify_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                 (new, trade["other_id"], trade_id))


def _check_free(conn, trade_id: int) -> None:
    items = _items(conn, trade_id)
    stocks = exchange.stock(conn, {(i["from_id"], i["card_key"], i["finish"]) for i in items})
    for i in items:
        s = stocks[i["from_id"], i["card_key"], i["finish"]]
        if i["quantity"] > s.tradable:
            raise TradeError(f"This trade needs {i['quantity']}× {i['display_name']}, but that isn't available "
                             f"any more ({s.limits}). Decline it and propose a new one.")


def _move_cards(conn, trade_id: int) -> None:
    items = _items(conn, trade_id)
    received: dict[int, list[dict]] = {}
    removals = []
    for item in items:  # decide everything before moving anything: both sides may hold the same printing
        copies = _allocate(conn, item)
        if sum(c["take"] for c in copies) < item["quantity"]:
            raise TradeError(f"{item['quantity']}× {item['display_name']} isn't in the owner's collection any more. "
                             "Cancel the trade and propose a new one.")
        for kind in copies:
            left = kind["take"]
            for row in kind["rows"]:
                n = min(left, row["quantity"])
                if not n:
                    break
                left -= n
                removals.append((n, row["id"]))
                received.setdefault(item["to_id"], []).append(
                    {**dict(row), "quantity": n, "purchase_price": None, "purchase_currency": None})
    conn.executemany("UPDATE collection_items SET quantity = quantity - ? WHERE id = ?", removals)
    conn.executemany("DELETE FROM collection_items WHERE id = ? AND quantity <= 0", [(r[1],) for r in removals])
    for user_id, cards in received.items():
        manabox.merge_items(conn, user_id, cards)
    for i in items:
        key = (i["to_id"], i["from_id"], i["card_key"], i["finish"])
        where = "WHERE wanter_id = ? AND owner_id = ? AND card_key = ? AND finish = ?"
        conn.execute(f"DELETE FROM marks {where} AND quantity <= ?", (*key, i["quantity"]))
        conn.execute(f"UPDATE marks SET quantity = quantity - ? {where}", (i["quantity"], *key))
