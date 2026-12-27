"""Marks: cards a player wants from another player's collection, set from search results or a checked card list."""
from . import config, search

# The same printing keeps this key across collection uploads.
KEY_SQL = ("COALESCE(ci.scryfall_id, lower(ci.name) || '|' || COALESCE(ci.set_code, '') || '|' "
           "|| COALESCE(ci.collector_number, ''))")


def card_key(item) -> str:
    if item["scryfall_id"]:
        return item["scryfall_id"]
    return f"{item['name'].lower()}|{item['set_code'] or ''}|{item['collector_number'] or ''}"


def marked_for(conn, wanter_id: int, rows) -> dict[int, int]:
    """Map collection_item id -> quantity this user has marked, for the given search rows."""
    if not rows:
        return {}
    marks = {
        (m["owner_id"], m["card_key"], m["finish"]): m["quantity"]
        for m in conn.execute("SELECT owner_id, card_key, finish, quantity FROM marks WHERE wanter_id = ?",
                              (wanter_id,))
    }
    return {r["id"]: marks[k] for r in rows
            if (k := (r["user_id"], card_key(r), r["finish"])) in marks}


def set_mark(conn, wanter_id: int, item_id: int, quantity: int):
    """Mark (or unmark with quantity 0) a collection entry. Returns (item, quantity) or None."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ?", (item_id,)).fetchone()
    if not item or item["user_id"] == wanter_id:
        return None
    key = card_key(item)
    # A mark covers every copy of this printing and finish, whatever row (condition, language) it sits in.
    owned = conn.execute(
        f"SELECT SUM(ci.quantity) FROM collection_items ci WHERE ci.user_id = ? AND ci.finish = ? AND {KEY_SQL} = ?",
        (item["user_id"], item["finish"], key)).fetchone()[0]
    item = {**dict(item), "quantity": owned}
    quantity = max(0, min(quantity, owned))
    if quantity == 0:
        conn.execute("DELETE FROM marks WHERE wanter_id = ? AND owner_id = ? AND card_key = ? AND finish = ?",
                     (wanter_id, item["user_id"], key, item["finish"]))
    else:
        conn.execute(
            """INSERT INTO marks(wanter_id, owner_id, card_key, scryfall_id, name, set_code, collector_number,
                                 finish, quantity)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(wanter_id, owner_id, card_key, finish)
               DO UPDATE SET quantity = excluded.quantity, seen_by_owner = 0""",
            (wanter_id, item["user_id"], key, item["scryfall_id"], item["name"], item["set_code"],
             item["collector_number"], item["finish"], quantity),
        )
    return item, quantity


def _mark_rows(conn, where: str, params):
    price = search.price_expr(config.PRICE_CURRENCY).replace("ci.finish", "m.finish")
    return conn.execute(
        f"""SELECT m.*, w.username AS wanter, o.username AS owner,
                   COALESCE(c.name, m.name) AS display_name, c.image_small, c.image_normal, c.scryfall_uri,
                   {price} AS price,
                   (SELECT COALESCE(SUM(ci.quantity), 0) FROM collection_items ci
                    WHERE ci.user_id = m.owner_id AND ci.finish = m.finish AND {KEY_SQL} = m.card_key) AS have
            FROM marks m
            JOIN users w ON w.id = m.wanter_id JOIN users o ON o.id = m.owner_id
            LEFT JOIN cards c ON c.id = m.scryfall_id
            WHERE {where}
            ORDER BY display_name COLLATE NOCASE""",
        params,
    ).fetchall()


def _group(rows, by: str):
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r[by], {"user": r[by], "user_id": r[f"{by}_id"], "items": [], "cards": 0,
                                      "value": 0.0, "new": 0})
        g["items"].append(r)
        g["cards"] += r["quantity"]
        g["value"] += (r["price"] or 0) * min(r["quantity"], r["have"])
        g["new"] += 0 if r["seen_by_owner"] else 1
    return sorted(groups.values(), key=lambda g: g["user"].lower())


def overview(conn, user_id: int):
    """Who wants what from me (grouped by friend), and what I want (grouped by owner)."""
    from_me = _group(_mark_rows(conn, "m.owner_id = ?", (user_id,)), "wanter")
    i_want = _group(_mark_rows(conn, "m.wanter_id = ?", (user_id,)), "owner")
    return from_me, i_want


def unseen_count(conn, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM marks WHERE owner_id = ? AND seen_by_owner = 0",
                        (user_id,)).fetchone()[0]
