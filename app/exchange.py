"""Marks: cards a player wants from another player's collection, set from search results or a checked card list.
Keeps: copies a player doesn't want to trade away. Friends still see them but can't mark them."""
import json
from dataclasses import dataclass

from . import config, search
from .search import KEY_SQL


def _ascii_lower(text: str) -> str:
    """Like SQLite's lower(), which leaves letters such as É alone, so keys match KEY_SQL."""
    return "".join(ch.lower() if ch.isascii() else ch for ch in text)


def card_key(item) -> str:
    if item["scryfall_id"]:
        return item["scryfall_id"]
    return f"{_ascii_lower(item['name'])}|{item['set_code'] or ''}|{item['collector_number'] or ''}"


@dataclass
class Stock:
    """One owner's copies of one printing and finish, whatever rows (condition, language) they sit in."""
    owned: int = 0
    kept: int = 0  # not for trade

    @property
    def free(self) -> int:
        return self.owned - self.kept


def stock_key(row) -> tuple:
    return row["user_id"], card_key(row), row["finish"]


def stock(conn, keys) -> dict[tuple, Stock]:
    """Stock for each (owner id, card key, finish)."""
    result = {k: Stock() for k in keys}
    if not result:
        return result
    params = (json.dumps(sorted({k[0] for k in result})), json.dumps(sorted({k[1] for k in result})))
    for *key, owned in conn.execute(
            f"""SELECT ci.user_id, {KEY_SQL}, ci.finish, SUM(ci.quantity) FROM collection_items ci
                WHERE ci.user_id IN (SELECT value FROM json_each(?))
                  AND {KEY_SQL} IN (SELECT value FROM json_each(?)) GROUP BY 1, 2, 3""", params):
        if tuple(key) in result:
            result[tuple(key)].owned = owned
    for *key, kept in conn.execute(
            """SELECT user_id, card_key, finish, quantity FROM keeps
               WHERE user_id IN (SELECT value FROM json_each(?))
                 AND card_key IN (SELECT value FROM json_each(?))""", params):
        if tuple(key) in result:
            s = result[tuple(key)]
            s.kept = min(kept, s.owned)
    return result


def stock_for(conn, rows) -> dict[tuple, Stock]:
    """Stock for collection rows, by stock_key(row)."""
    return stock(conn, {stock_key(r) for r in rows})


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
            if (k := stock_key(r)) in marks}


def set_mark(conn, wanter_id: int, item_id: int, quantity: int):
    """Mark (or unmark with quantity 0) a collection entry. Returns (item, quantity, stock) or None."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ?", (item_id,)).fetchone()
    if not item or item["user_id"] == wanter_id:
        return None
    key = card_key(item)
    # A mark covers every copy of this printing and finish, whatever row (condition, language) it sits in.
    available = stock_for(conn, [item])[stock_key(item)]
    quantity = max(0, min(quantity, available.free))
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
    return item, quantity, available


def set_keep(conn, user_id: int, item_id: int, quantity: int) -> bool:
    """Set how many copies of one of your own cards aren't for trade. False if the card isn't there."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ? AND user_id = ?", (item_id, user_id)).fetchone()
    if not item:
        return False
    key = stock_key(item)
    quantity = min(quantity, stock(conn, [key])[key].owned)
    if quantity <= 0:
        conn.execute("DELETE FROM keeps WHERE user_id = ? AND card_key = ? AND finish = ?", key)
    else:
        conn.execute("INSERT INTO keeps(user_id, card_key, finish, quantity) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(user_id, card_key, finish) DO UPDATE SET quantity = excluded.quantity",
                     (*key, quantity))
    return True


def same_printing(conn, item_id: int):
    """All of the owner's entries that share this one's printing and finish, and their stock."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ?", (item_id,)).fetchone()
    key = stock_key(item)
    entries = conn.execute(
        f"""SELECT ci.id, COALESCE(c.name, ci.name) AS display_name FROM collection_items ci
            LEFT JOIN cards c ON c.id = ci.scryfall_id
            WHERE ci.user_id = ? AND {KEY_SQL} = ? AND ci.finish = ?""", key).fetchall()
    return entries, stock(conn, [key])[key]


def _mark_rows(conn, where: str, params):
    price = search.price_expr(config.PRICE_CURRENCY).replace("ci.finish", "m.finish")
    rows = conn.execute(
        f"""SELECT m.*, w.username AS wanter, o.username AS owner,
                   COALESCE(c.name, m.name) AS display_name, c.image_small, c.image_normal, c.scryfall_uri,
                   {price} AS price
            FROM marks m
            JOIN users w ON w.id = m.wanter_id JOIN users o ON o.id = m.owner_id
            LEFT JOIN cards c ON c.id = m.scryfall_id
            WHERE {where}
            ORDER BY display_name COLLATE NOCASE""",
        params,
    ).fetchall()
    stocks = stock(conn, {(m["owner_id"], m["card_key"], m["finish"]) for m in rows})
    return [{**dict(m), "stock": stocks[m["owner_id"], m["card_key"], m["finish"]]} for m in rows]


def _group(rows, by: str):
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r[by], {"user": r[by], "user_id": r[f"{by}_id"], "items": [], "cards": 0,
                                      "value": 0.0, "new": 0})
        g["items"].append(r)
        g["cards"] += r["quantity"]
        g["value"] += (r["price"] or 0) * min(r["quantity"], r["stock"].free)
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
