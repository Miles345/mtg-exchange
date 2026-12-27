"""Parse a ManaBox collection CSV export.

ManaBox exports columns like:
Name, Set code, Set name, Collector number, Foil, Rarity, Quantity, ManaBox ID,
Scryfall ID, Purchase price, Misprint, Altered, Condition, Language, Purchase price currency
Headers are matched case-insensitively, and unknown columns are ignored.
"""
import csv
import io
from dataclasses import dataclass, field

ALIASES = {
    "name": ["name", "card name"],
    "set_code": ["set code", "set", "edition code"],
    "set_name": ["set name", "edition"],
    "collector_number": ["collector number", "card number", "number"],
    "foil": ["foil", "finish", "printing"],
    "rarity": ["rarity"],
    "quantity": ["quantity", "qty", "count"],
    "scryfall_id": ["scryfall id", "scryfall_id", "scryfallid"],
    "purchase_price": ["purchase price"],
    "purchase_currency": ["purchase price currency"],
    "misprint": ["misprint"],
    "altered": ["altered"],
    "condition": ["condition"],
    "language": ["language", "lang"],
}


class CsvError(ValueError):
    pass


@dataclass
class ParsedCollection:
    items: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def total_cards(self) -> int:
        return sum(i["quantity"] for i in self.items)


def _truthy(value: str) -> bool:
    return value.strip().lower() in ("true", "yes", "1", "y")


def _finish(value: str) -> str:
    v = value.strip().lower()
    if v in ("foil", "true", "yes", "1"):
        return "foil"
    if v in ("etched", "etching", "foil etched"):
        return "etched"
    return "nonfoil"


def _float(value: str):
    v = value.strip().replace(",", ".")
    try:
        return float(v) if v else None
    except ValueError:
        return None


def parse(data: bytes) -> ParsedCollection:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    if not text.strip():
        raise CsvError("The file is empty.")

    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = [h.strip().lower() for h in next(reader)]
    except StopIteration:
        raise CsvError("The file is empty.")

    columns = {}
    for key, names in ALIASES.items():
        for n in names:
            if n in header:
                columns[key] = header.index(n)
                break
    if "name" not in columns:
        raise CsvError("Couldn't find a 'Name' column. Is this a ManaBox collection export?")

    result = ParsedCollection()
    for line_no, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue

        def get(key, default=""):
            idx = columns.get(key)
            return row[idx].strip() if idx is not None and idx < len(row) else default

        name = get("name")
        if not name:
            result.skipped.append(f"Line {line_no}: no card name")
            continue
        qty_raw = get("quantity", "1") or "1"
        try:
            quantity = int(float(qty_raw))
        except ValueError:
            result.skipped.append(f"Line {line_no}: bad quantity '{qty_raw}' for {name}")
            continue
        if quantity <= 0:
            continue
        result.items.append(
            {
                "name": name,
                "set_code": get("set_code").lower() or None,
                "set_name": get("set_name") or None,
                "collector_number": get("collector_number") or None,
                "finish": _finish(get("foil")),
                "rarity": get("rarity").lower() or None,
                "quantity": quantity,
                "scryfall_id": get("scryfall_id").lower() or None,
                "purchase_price": _float(get("purchase_price")),
                "purchase_currency": get("purchase_currency") or None,
                "misprint": 1 if _truthy(get("misprint")) else 0,
                "altered": 1 if _truthy(get("altered")) else 0,
                "condition": get("condition").lower() or None,
                "language": get("language").lower() or None,
            }
        )
    if not result.items:
        raise CsvError("No cards found in the file.")
    return result


def replace_collection(conn, user_id: int, parsed: ParsedCollection) -> None:
    """Replace a user's whole collection with the parsed rows, in one transaction."""
    conn.execute("DELETE FROM collection_items WHERE user_id = ?", (user_id,))
    _insert(conn, user_id, parsed.items)
    _touch(conn, user_id)


def _same_card(item) -> tuple:
    """Entries with equal keys are copies of the same thing, so adding sums their quantities."""
    card = item["scryfall_id"] or (item["name"].lower(), item["set_code"], item["collector_number"])
    return (card, item["finish"], item["condition"], item["language"], item["misprint"], item["altered"])


def add_to_collection(conn, user_id: int, parsed: ParsedCollection) -> None:
    """Add the parsed rows to a user's collection, raising the quantity of cards already in it."""
    conn.execute("BEGIN IMMEDIATE")  # two uploads at once must not read the same starting state
    merge_items(conn, user_id, parsed.items)
    _touch(conn, user_id)


def merge_items(conn, user_id: int, items: list[dict]) -> None:
    """Add items to a collection. The caller holds the write lock."""
    existing = {}
    for row in conn.execute("SELECT * FROM collection_items WHERE user_id = ? ORDER BY id", (user_id,)):
        existing.setdefault(_same_card(row), row["id"])
    new = []
    for item in items:
        row_id = existing.get(_same_card(item))
        if row_id:
            conn.execute("UPDATE collection_items SET quantity = quantity + ? WHERE id = ?",
                         (item["quantity"], row_id))
        else:
            new.append(item)
    _insert(conn, user_id, new)


def _insert(conn, user_id: int, items: list[dict]) -> None:
    conn.executemany(
        """INSERT INTO collection_items
           (user_id, scryfall_id, name, set_code, set_name, collector_number, finish, rarity,
            quantity, condition, language, purchase_price, purchase_currency, misprint, altered)
           VALUES (:user_id, :scryfall_id, :name, :set_code, :set_name, :collector_number, :finish,
            :rarity, :quantity, :condition, :language, :purchase_price, :purchase_currency,
            :misprint, :altered)""",
        [{**item, "user_id": user_id} for item in items],
    )


def _touch(conn, user_id: int) -> None:
    conn.execute(
        "UPDATE users SET collection_updated_at = CURRENT_TIMESTAMP WHERE id = ?", (user_id,)
    )
