"""Want lists: parse a pasted card list and match it against a friend's collection."""
import re

LINE_RE = re.compile(
    r"""^\s*
    (?:(?P<qty>\d+)\s*x?\s+)?          # "4 ", "4x "
    (?P<name>.+?)                       # card name
    (?:\s+\((?P<set>[A-Za-z0-9]{2,6})\)  # optional "(M10)"
       (?:\s+[\w★-]+)?)?                # optional collector number
    (?:\s+\*[A-Z]\*)?                   # optional "*F*" foil marker
    \s*$""",
    re.VERBOSE,
)
SKIP_PREFIXES = ("//", "#")
SECTION_WORDS = {"deck", "sideboard", "commander", "companion", "maybeboard", "mainboard"}


def parse_list(text: str) -> tuple[list[dict], list[str]]:
    """Return (items, unreadable_lines). Duplicate names are merged."""
    merged: dict[str, dict] = {}
    bad = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(SKIP_PREFIXES) or line.lower().rstrip(":") in SECTION_WORDS:
            continue
        m = LINE_RE.match(line)
        if not m or not m.group("name").strip():
            bad.append(line)
            continue
        name = m.group("name").strip()
        qty = int(m.group("qty") or 1)
        key = name.lower()
        if key in merged:
            merged[key]["quantity"] += qty
        else:
            merged[key] = {
                "card_name": name,
                "quantity": qty,
                "set_code": (m.group("set") or "").lower() or None,
            }
    return list(merged.values()), bad


def owned_by(conn, user_id: int, names: list[str]) -> dict[str, list]:
    """For each wanted name, the matching collection rows of one user (any printing)."""
    result = {n.lower(): [] for n in names}
    if not names:
        return result
    lowered = [n.lower() for n in names]
    placeholders = ", ".join("?" for _ in lowered)
    rows = conn.execute(
        f"""SELECT ci.*, COALESCE(c.name, ci.name) AS display_name, c.front_name,
                   c.image_small, c.image_normal, c.scryfall_uri,
                   COALESCE(c.set_name, ci.set_name) AS set_display,
                   CASE ci.finish WHEN 'foil' THEN COALESCE(c.eur_foil, c.eur) ELSE c.eur END AS eur,
                   CASE ci.finish WHEN 'foil' THEN COALESCE(c.usd_foil, c.usd) ELSE c.usd END AS usd
            FROM collection_items ci LEFT JOIN cards c ON c.id = ci.scryfall_id
            WHERE ci.user_id = ?
              AND (lower(COALESCE(c.name, ci.name)) IN ({placeholders})
                   OR lower(c.front_name) IN ({placeholders})
                   OR lower(ci.name) IN ({placeholders}))
            ORDER BY ci.quantity DESC""",
        [user_id, *lowered, *lowered, *lowered],
    ).fetchall()
    for row in rows:
        for key in {(row["display_name"] or "").lower(), (row["front_name"] or "").lower(), row["name"].lower()}:
            if key in result:
                result[key].append(row)
                break
    return result


def match_items(conn, owner_id: int, items: list[dict]) -> list[dict]:
    """Attach ownership info to each wanted item."""
    owned = owned_by(conn, owner_id, [i["card_name"] for i in items])
    out = []
    for item in items:
        rows = owned.get(item["card_name"].lower(), [])
        have = sum(r["quantity"] for r in rows)
        out.append({**item, "rows": rows, "have": have,
                    "image": next((r["image_small"] for r in rows if r["image_small"]), None)})
    return out


def card_image(conn, name: str):
    row = conn.execute(
        "SELECT image_small FROM cards WHERE (name = ? COLLATE NOCASE OR front_name = ? COLLATE NOCASE) "
        "AND image_small IS NOT NULL ORDER BY released_at DESC LIMIT 1",
        (name, name),
    ).fetchone()
    return row["image_small"] if row else None
