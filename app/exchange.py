"""Marks: cards a player wants from another player's collection, set from search results or a checked card list.
Keeps: copies a player doesn't want to trade away. Stock puts both together: what is left to trade."""
import json
from dataclasses import dataclass, field

from . import config, search
from .search import KEY_SQL


def _ascii_lower(text: str) -> str:
    """Like SQLite's lower(), which leaves letters such as É alone, so keys match KEY_SQL."""
    return "".join(ch.lower() if ch.isascii() else ch for ch in text)


def card_key(item) -> str:
    if item["scryfall_id"]:
        return item["scryfall_id"]
    return f"{_ascii_lower(item['name'])}|{item['set_code'] or ''}|{item['collector_number'] or ''}"


# --- stock: how many copies of a printing someone can trade ------------------


@dataclass
class Stock:
    """One owner's copies of one printing and finish, whatever rows (condition, language) they sit in."""
    owned: int = 0
    kept: int = 0  # not for trade
    promised: int = 0  # in accepted trades that aren't done yet
    wanters: list = field(default_factory=list)  # (user id, username, quantity) of every mark

    @property
    def free(self) -> int:
        return max(0, self.owned - self.kept)

    @property
    def tradable(self) -> int:
        return max(0, self.free - self.promised)

    @property
    def limits(self) -> str:
        """Why fewer copies can be traded than wanted."""
        if not self.owned:
            return "gone"
        parts = [f"{self.owned} owned"]
        if self.kept:
            parts.append(f"{self.kept} not for trade")
        if self.promised:
            parts.append(f"{self.promised} in an accepted trade")
        return ", ".join(parts)

    def rivals(self, user_id: int, quantity: int = 1) -> list[str]:
        """Other players who want this card, if there aren't enough copies for them and `quantity` more."""
        others = [(name, qty) for uid, name, qty in self.wanters if uid != user_id]
        if not self.free or sum(qty for _, qty in others) + quantity <= self.free:
            return []
        return [name for name, _ in others]


def stock_key(row) -> tuple:
    return row["user_id"], card_key(row), row["finish"]


def stock(conn, keys) -> dict[tuple, Stock]:
    """Stock for each (owner id, card key, finish)."""
    result = {k: Stock() for k in keys}
    if not result:
        return result
    owners = json.dumps(sorted({k[0] for k in result}))
    cards = json.dumps(sorted({k[1] for k in result}))

    def rows(select, owner, key, rest=""):
        return conn.execute(f"{select} {owner} IN (SELECT value FROM json_each(?)) "
                            f"AND {key} IN (SELECT value FROM json_each(?)) {rest}", (owners, cards))

    for r in rows(f"SELECT ci.user_id, {KEY_SQL} AS card_key, ci.finish, SUM(ci.quantity) FROM collection_items ci WHERE",
                  "ci.user_id", KEY_SQL, "GROUP BY 1, 2, 3"):
        if tuple(r)[:3] in result:
            result[tuple(r)[:3]].owned = r[3]
    for r in rows("SELECT user_id, card_key, finish, quantity FROM keeps WHERE", "user_id", "card_key"):
        if tuple(r)[:3] in result:
            s = result[tuple(r)[:3]]
            s.kept = min(r[3], s.owned)
    for r in rows("SELECT i.from_id, i.card_key, i.finish, i.quantity FROM trade_items i "
                  "JOIN trades t ON t.id = i.trade_id WHERE t.status = 'accepted' AND", "i.from_id", "i.card_key"):
        if tuple(r)[:3] in result:
            result[tuple(r)[:3]].promised += r[3]
    for r in rows("SELECT m.owner_id, m.card_key, m.finish, m.wanter_id, w.username, m.quantity FROM marks m "
                  "JOIN users w ON w.id = m.wanter_id WHERE", "m.owner_id", "m.card_key", "ORDER BY m.id"):
        if tuple(r)[:3] in result:
            result[tuple(r)[:3]].wanters.append(tuple(r)[3:])
    return result


def stock_for(conn, rows) -> dict[tuple, Stock]:
    """Stock for collection rows, by stock_key(row)."""
    return stock(conn, {stock_key(r) for r in rows})


# --- marks and keeps -------------------------------------------------------


def marked_for(conn, wanter_id: int, rows) -> dict[int, int]:
    """Map collection_item id -> quantity this user has marked, for the given search rows."""
    if not rows:
        return {}
    marks = {
        (m["owner_id"], m["card_key"], m["finish"]): m["quantity"]
        for m in conn.execute("SELECT owner_id, card_key, finish, quantity FROM marks WHERE wanter_id = ?",
                              (wanter_id,))
    }
    return {r["id"]: marks[k] for r in rows if (k := stock_key(r)) in marks}


def set_mark(conn, wanter_id: int, item_id: int, quantity: int):
    """Mark (or unmark with quantity 0) a collection entry. Returns (item, quantity, stock) or None."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ?", (item_id,)).fetchone()
    if not item or item["user_id"] == wanter_id:
        return None
    # A mark covers every copy of this printing and finish, whatever row (condition, language) it sits in.
    key = stock_key(item)
    quantity = max(0, min(quantity, stock(conn, [key])[key].free))
    if quantity == 0:
        conn.execute("DELETE FROM marks WHERE wanter_id = ? AND owner_id = ? AND card_key = ? AND finish = ?",
                     (wanter_id, *key))
    else:
        conn.execute(
            """INSERT INTO marks(wanter_id, owner_id, card_key, scryfall_id, name, set_code, collector_number,
                                 finish, quantity)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(wanter_id, owner_id, card_key, finish)
               DO UPDATE SET quantity = excluded.quantity, seen_by_owner = 0""",
            (wanter_id, item["user_id"], key[1], item["scryfall_id"], item["name"], item["set_code"],
             item["collector_number"], item["finish"], quantity),
        )
    return item, quantity, stock(conn, [key])[key]


def set_keep(conn, user_id: int, item_id: int, quantity: int):
    """Set how many copies of one of your own cards aren't for trade. Returns (item, stock) or None."""
    item = conn.execute("SELECT * FROM collection_items WHERE id = ? AND user_id = ?", (item_id, user_id)).fetchone()
    if not item:
        return None
    key = stock_key(item)
    quantity = max(0, min(quantity, stock(conn, [key])[key].owned))
    if quantity == 0:
        conn.execute("DELETE FROM keeps WHERE user_id = ? AND card_key = ? AND finish = ?", key)
    else:
        conn.execute("INSERT INTO keeps(user_id, card_key, finish, quantity) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(user_id, card_key, finish) DO UPDATE SET quantity = excluded.quantity",
                     (*key, quantity))
    return item, stock(conn, [key])[key]


# --- exchange page ---------------------------------------------------------


def mark_rows(conn, where: str, params) -> list[dict]:
    """Marks with card data, stock, and `can`: how many of the wanted copies could be traded right now."""
    price = search.price_expr(config.PRICE_CURRENCY).replace("ci.finish", "m.finish")
    marks = conn.execute(
        f"""SELECT m.*, w.username AS wanter, o.username AS owner,
                   COALESCE(c.name, m.name) AS display_name, c.image_small, c.scryfall_uri, {price} AS price
            FROM marks m
            JOIN users w ON w.id = m.wanter_id JOIN users o ON o.id = m.owner_id
            LEFT JOIN cards c ON c.id = m.scryfall_id
            WHERE {where}
            ORDER BY display_name COLLATE NOCASE""",
        params,
    ).fetchall()
    stocks = stock(conn, {(m["owner_id"], m["card_key"], m["finish"]) for m in marks})
    result = []
    for m in marks:
        s = stocks[m["owner_id"], m["card_key"], m["finish"]]
        result.append({**dict(m), "stock": s, "can": min(m["quantity"], s.tradable),
                       "rivals": s.rivals(m["wanter_id"], m["quantity"])})
    return result


def side(items: list[dict], count: str) -> dict:
    """One half of a trade: its cards and their value, where `count` names the quantity to add up."""
    return {"cards": sum(i[count] for i in items),
            "value": round(sum((i["price"] or 0) * i[count] for i in items), 2),
            "unpriced": sum(1 for i in items if i["price"] is None and i[count]), "rows": items}


def overview(conn, user_id: int) -> list[dict]:
    """For every friend with marks: what you would get from them and what they would get from you."""
    friends: dict[int, dict] = {}
    for m in mark_rows(conn, "m.owner_id = ? OR m.wanter_id = ?", (user_id, user_id)):
        mine = m["owner_id"] == user_id
        other = m["wanter_id"] if mine else m["owner_id"]
        f = friends.setdefault(other, {"user": m["wanter"] if mine else m["owner"], "user_id": other,
                                       "get": [], "give": [], "new": 0})
        f["give" if mine else "get"].append(m)
        f["new"] += mine and not m["seen_by_owner"]
    for f in friends.values():
        f["get"], f["give"] = side(f["get"], "can"), side(f["give"], "can")
    return sorted(friends.values(), key=lambda f: f["user"].lower())


def unseen_count(conn, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM marks WHERE owner_id = ? AND seen_by_owner = 0",
                        (user_id,)).fetchone()[0]
