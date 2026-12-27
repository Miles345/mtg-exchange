"""Scryfall-style search over everyone's collections.

Turns a query such as `t:dragon c:r mv<=4 eur<2 is:foil owner:alex` into a SQL WHERE clause.
Supports AND (implicit), `or`, parentheses, negation with `-`, quoted values, and `!"exact name"`.
"""
import re
from dataclasses import dataclass

from . import config


class SearchError(ValueError):
    pass


# Column expressions. `c` = cards (Scryfall data), `ci` = collection_items, `u` = users.
NAME = "COALESCE(c.name, ci.name)"
FRONT = "COALESCE(c.front_name, ci.name)"
COLORS = "c.colors"
IDENTITY = "c.color_identity"


# Identifies a printing. The same printing keeps this key across collection uploads.
KEY_SQL = ("COALESCE(ci.scryfall_id, lower(ci.name) || '|' || COALESCE(ci.set_code, '') || '|' "
           "|| COALESCE(ci.collector_number, ''))")


def price_expr(currency: str) -> str:
    return (
        f"(CASE ci.finish WHEN 'foil' THEN COALESCE(c.{currency}_foil, c.{currency}) "
        f"WHEN 'etched' THEN COALESCE(c.{currency}_etched, c.{currency}_foil, c.{currency}) "
        f"ELSE c.{currency} END)"
    )


RARITY_RANK = {"common": 0, "uncommon": 1, "rare": 2, "special": 3, "mythic": 4, "bonus": 5}
RARITY_ALIASES = {"c": "common", "u": "uncommon", "r": "rare", "m": "mythic", "s": "special", "b": "bonus"}
RARITY_SQL = (
    "(CASE COALESCE(c.rarity, ci.rarity) WHEN 'common' THEN 0 WHEN 'uncommon' THEN 1 "
    "WHEN 'rare' THEN 2 WHEN 'special' THEN 3 WHEN 'mythic' THEN 4 WHEN 'bonus' THEN 5 END)"
)

COLOR_NAMES = {
    "white": "W", "blue": "U", "black": "B", "red": "R", "green": "G",
    "azorius": "WU", "dimir": "UB", "rakdos": "BR", "gruul": "RG", "selesnya": "GW",
    "orzhov": "WB", "izzet": "UR", "golgari": "BG", "boros": "RW", "simic": "GU",
    "esper": "WUB", "grixis": "UBR", "jund": "BRG", "naya": "RGW", "bant": "GWU",
    "abzan": "WBG", "jeskai": "URW", "sultai": "BGU", "mardu": "RWB", "temur": "GUR",
    "wubrg": "WUBRG", "fivecolor": "WUBRG",
}

CONDITIONS = {
    "m": "mint", "mint": "mint",
    "nm": "near_mint", "near_mint": "near_mint", "nearmint": "near_mint",
    "ex": "excellent", "excellent": "excellent",
    "gd": "good", "good": "good",
    "lp": "light_played", "light_played": "light_played", "lightly_played": "light_played",
    "pl": "played", "played": "played",
    "po": "poor", "poor": "poor",
}

LANGUAGES = {
    "english": "en", "german": "de", "french": "fr", "italian": "it", "spanish": "es",
    "portuguese": "pt", "japanese": "ja", "korean": "ko", "russian": "ru",
    "chinese": "zhs", "traditional": "zht", "phyrexian": "ph",
}

NUMERIC_FIELDS = {
    "mv": "c.cmc", "cmc": "c.cmc", "manavalue": "c.cmc",
    "pow": "c.power", "power": "c.power",
    "tou": "c.toughness", "toughness": "c.toughness",
    "loy": "c.loyalty", "loyalty": "c.loyalty",
    "qty": "ci.quantity", "count": "ci.quantity", "quantity": "ci.quantity",
    "year": "CAST(substr(c.released_at, 1, 4) AS INTEGER)",
}
SQL_OPS = {":": "=", "=": "=", "!=": "!=", ">": ">", "<": "<", ">=": ">=", "<=": "<="}

TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<lparen>\()|
        (?P<rparen>\))|
        (?P<exact>-?!"[^"]*"|-?![^\s()]+)|
        (?P<field>-?[a-zA-Z]+(?:!=|>=|<=|:|=|>|<)(?:"[^"]*"|[^\s()]+))|
        (?P<word>-?"[^"]*"|-?[^\s()]+)
    )""",
    re.VERBOSE,
)
FIELD_RE = re.compile(r'(-?)([a-zA-Z]+)(!=|>=|<=|:|=|>|<)(.*)', re.S)


@dataclass
class Clause:
    sql: str
    params: list


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _num(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise SearchError(f"'{value}' isn't a number")


def tokenize(query: str) -> list[tuple[str, str]]:
    tokens = []
    pos = 0
    query = query.strip()
    while pos < len(query):
        m = TOKEN_RE.match(query, pos)
        if not m or m.end() == pos:
            raise SearchError(f"Couldn't read the query near '{query[pos:pos + 15]}'")
        pos = m.end()
        kind = m.lastgroup
        tokens.append((kind, m.group(kind)))
        while pos < len(query) and query[pos].isspace():
            pos += 1
    return tokens


class Parser:
    def __init__(self, query: str, me: str | None = None, currency: str | None = None):
        self.tokens = tokenize(query)
        self.pos = 0
        self.me = me
        self.currency = currency or config.PRICE_CURRENCY

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def parse(self) -> Clause:
        if not self.tokens:
            return Clause("1", [])
        clause = self.parse_or()
        if self.peek():
            raise SearchError("Unexpected ')'")
        return clause

    def parse_or(self) -> Clause:
        parts = [self.parse_and()]
        while self.peek() and self.peek()[0] == "word" and self.peek()[1].lower() == "or":
            self.pos += 1
            parts.append(self.parse_and())
        if len(parts) == 1:
            return parts[0]
        return Clause("(" + " OR ".join(p.sql for p in parts) + ")", [x for p in parts for x in p.params])

    def parse_and(self) -> Clause:
        parts = []
        while True:
            tok = self.peek()
            if tok is None or tok[0] == "rparen":
                break
            if tok[0] == "word" and tok[1].lower() == "or":
                break
            if tok[0] == "word" and tok[1].lower() == "and":
                self.pos += 1
                continue
            parts.append(self.parse_term())
        if not parts:
            raise SearchError("Empty expression")
        if len(parts) == 1:
            return parts[0]
        return Clause("(" + " AND ".join(p.sql for p in parts) + ")", [x for p in parts for x in p.params])

    def parse_term(self) -> Clause:
        kind, text = self.tokens[self.pos]
        self.pos += 1
        if kind == "lparen":
            inner = self.parse_or()
            if not self.peek() or self.peek()[0] != "rparen":
                raise SearchError("Missing ')'")
            self.pos += 1
            return inner
        if kind == "rparen":
            raise SearchError("Unexpected ')'")
        if kind == "word" and text == "-" and self.peek() and self.peek()[0] == "lparen":
            return self.negate(self.parse_term())

        negate = text.startswith("-") and len(text) > 1
        if negate:
            text = text[1:]
        if kind == "exact":
            name = _unquote(text[1:])
            clause = Clause(f"(lower({NAME}) = lower(?) OR lower({FRONT}) = lower(?))", [name, name])
        elif kind == "field":
            m = FIELD_RE.match(text)
            clause = self.field(m.group(2).lower(), m.group(3), _unquote(m.group(4)))
        else:
            clause = Clause(f"{NAME} LIKE ? ESCAPE '\\'", [_like(_unquote(text))])
        return self.negate(clause) if negate else clause

    @staticmethod
    def negate(clause: Clause) -> Clause:
        return Clause(f"NOT COALESCE({clause.sql}, 0)", clause.params)

    # --- individual fields -------------------------------------------------

    def field(self, key: str, op: str, value: str) -> Clause:
        sql_op = SQL_OPS[op]
        if key in ("name", "n"):
            return Clause(f"{NAME} LIKE ? ESCAPE '\\'", [_like(value)])
        if key in ("t", "type"):
            return Clause("c.type_line LIKE ? ESCAPE '\\'", [_like(value)])
        if key in ("o", "oracle"):
            if "~" in value:
                return Clause(
                    "replace(COALESCE(c.oracle_text, ''), c.front_name, '~') LIKE ? ESCAPE '\\'", [_like(value)]
                )
            return Clause("c.oracle_text LIKE ? ESCAPE '\\'", [_like(value)])
        if key in ("kw", "keyword"):
            return Clause("c.keywords LIKE ? ESCAPE '\\'", [_like(f'"{value}"')])
        if key in ("c", "color", "colour"):
            return self.colors(COLORS, ">=" if op == ":" else op, value)
        if key in ("id", "identity", "ci", "commander"):
            return self.colors(IDENTITY, "<=" if op == ":" else op, value)
        if key in ("m", "mana"):
            return self.mana(value)
        if key in NUMERIC_FIELDS:
            return self.numeric(NUMERIC_FIELDS[key], sql_op, value)
        if key in ("r", "rarity"):
            rarity = RARITY_ALIASES.get(value.lower(), value.lower())
            if rarity not in RARITY_RANK:
                raise SearchError(f"Unknown rarity '{value}'")
            return Clause(f"{RARITY_SQL} {sql_op} ?", [RARITY_RANK[rarity]])
        if key in ("s", "set", "e", "edition"):
            return Clause(f"lower(COALESCE(c.set_code, ci.set_code)) {'!=' if op == '!=' else '='} lower(?)", [value])
        if key in ("cn", "number"):
            return Clause(f"COALESCE(c.collector_number, ci.collector_number) {'!=' if op == '!=' else '='} ?", [value])
        if key in ("usd", "eur", "price", "p"):
            currency = self.currency if key in ("price", "p") else key
            return Clause(f"{price_expr(currency)} {sql_op} ?", [_num(value)])
        if key in ("f", "format", "legal"):
            return self.legal(value, ("legal", "restricted"))
        if key == "banned":
            return self.legal(value, ("banned",))
        if key == "restricted":
            return self.legal(value, ("restricted",))
        if key == "is":
            return self.is_(value.lower())
        if key in ("not",):
            return self.negate(self.is_(value.lower()))
        if key in ("owner", "user", "o_", "from"):
            name = self.me if value.lower() == "me" and self.me else value
            return Clause(f"lower(u.username) {'!=' if op == '!=' else '='} lower(?)", [name])
        if key in ("cond", "condition"):
            cond = CONDITIONS.get(value.lower(), value.lower())
            return Clause("lower(ci.condition) = ?", [cond])
        if key in ("lang", "language"):
            lang = LANGUAGES.get(value.lower(), value.lower())
            return Clause("lower(COALESCE(ci.language, c.lang)) = ?", [lang])
        raise SearchError(f"Unknown search keyword '{key}:'")

    def numeric(self, column: str, sql_op: str, value: str) -> Clause:
        if column in ("c.power", "c.toughness", "c.loyalty"):
            return Clause(
                f"({column} GLOB '[0-9]*' AND CAST({column} AS REAL) {sql_op} ?)", [_num(value)]
            )
        return Clause(f"{column} {sql_op} ?", [_num(value)])

    def colors(self, column: str, op: str, value: str) -> Clause:
        v = value.lower()
        if v.isdigit():
            return Clause(f"length({column}) {SQL_OPS[op]} ?", [int(v)])
        if v in ("c", "colorless"):
            letters = ""
            if op in (">=", "<="):
                op = "="
        elif v in ("m", "multicolor"):
            return Clause(f"length({column}) >= 2", [])
        else:
            letters = COLOR_NAMES.get(v, v.upper())
            if any(ch not in "WUBRG" for ch in letters):
                raise SearchError(f"Unknown color '{value}'")
        wanted = set(letters)
        has = lambda ch: f"instr({column}, '{ch}') > 0"  # letters are validated above
        lacks = lambda ch: f"instr({column}, '{ch}') = 0"
        superset = [has(ch) for ch in wanted]  # contains at least these
        subset = [lacks(ch) for ch in "WUBRG" if ch not in wanted]  # contains nothing else
        n = len(wanted)
        if op in ("=", ):
            parts = superset + subset
        elif op == ">=":
            parts = superset
        elif op == "<=":
            parts = subset
        elif op == ">":
            parts = superset + [f"length({column}) > {n}"]
        elif op == "<":
            parts = subset + [f"length({column}) < {n}"]
        elif op == "!=":
            return Clause("NOT (" + " AND ".join(superset + subset or ["1"]) + ")", [])
        else:
            raise SearchError(f"Can't use '{op}' with colors")
        return Clause("(" + " AND ".join(parts or ["1"]) + ")", [])

    def mana(self, value: str) -> Clause:
        if "{" in value:
            symbols = re.findall(r"\{[^}]+\}", value.upper())
        else:
            symbols = []
            for m in re.finditer(r"\d+|[WUBRGCXSP]", value.upper()):
                symbols.append("{" + m.group(0) + "}")
            if not symbols:
                raise SearchError(f"Couldn't read mana cost '{value}'")
        counts = {}
        for s in symbols:
            counts[s] = counts.get(s, 0) + 1
        parts, params = [], []
        for sym, n in counts.items():
            parts.append(
                "(length(COALESCE(c.mana_cost, '')) - length(replace(COALESCE(c.mana_cost, ''), ?, ''))) / ? >= ?"
            )
            params += [sym, len(sym), n]
        return Clause("(" + " AND ".join(parts) + ")", params)

    def legal(self, value: str, statuses: tuple) -> Clause:
        fmt = value.lower()
        if not re.fullmatch(r"[a-z]+", fmt):
            raise SearchError(f"Unknown format '{value}'")
        placeholders = ", ".join("?" for _ in statuses)
        return Clause(f"json_extract(c.legalities, ?) IN ({placeholders})", [f"$.{fmt}", *statuses])

    def is_(self, value: str) -> Clause:
        simple = {
            "foil": "ci.finish = 'foil'",
            "nonfoil": "ci.finish = 'nonfoil'",
            "etched": "ci.finish = 'etched'",
            "misprint": "ci.misprint = 1",
            "altered": "ci.altered = 1",
            "dfc": "c.image_back IS NOT NULL",
            "split": "c.name LIKE '% // %'",
            "commander": "(c.type_line LIKE '%Legendary%Creature%' AND json_extract(c.legalities, '$.commander') = 'legal')",
            "unknown": "c.id IS NULL",
            "kept": "EXISTS (SELECT 1 FROM keeps k WHERE k.user_id = ci.user_id AND k.finish = ci.finish "
                    f"AND k.card_key = {KEY_SQL})",
        }
        if value in simple:
            return Clause(simple[value], [])
        raise SearchError(f"Unknown 'is:{value}'")


def build_where(query: str, me: str | None = None, currency: str | None = None) -> Clause:
    return Parser(query, me=me, currency=currency).parse()


SORTS = {
    "name": f"{NAME} COLLATE NOCASE ASC, ci.set_code",
    "price": "price IS NULL, price DESC, " + f"{NAME} COLLATE NOCASE",
    "price_asc": "price IS NULL, price ASC, " + f"{NAME} COLLATE NOCASE",
    "mv": f"c.cmc IS NULL, c.cmc ASC, {NAME} COLLATE NOCASE",
    "owner": f"u.username COLLATE NOCASE, {NAME} COLLATE NOCASE",
    "set": f"c.released_at DESC, ci.set_code, CAST(COALESCE(c.collector_number, ci.collector_number) AS INTEGER)",
}


def run(conn, query: str, me: str | None = None, sort: str = "name", page: int = 1,
        per_page: int = 60, extra: Clause | None = None):
    """Return (rows, total_matches) for a query. Raises SearchError for bad syntax."""
    where = build_where(query, me=me)
    params = list(where.params)
    sql_where = where.sql
    if extra:
        sql_where = f"({sql_where}) AND ({extra.sql})"
        params += extra.params
    base = f"""FROM collection_items ci
               JOIN users u ON u.id = ci.user_id
               LEFT JOIN cards c ON c.id = ci.scryfall_id
               WHERE {sql_where}"""
    total = conn.execute(f"SELECT COUNT(*), COALESCE(SUM(ci.quantity), 0) {base}", params).fetchone()
    order = SORTS.get(sort, SORTS["name"])
    rows = conn.execute(
        f"""SELECT ci.*, u.username AS owner, {NAME} AS display_name,
                   c.image_small, c.image_normal, c.image_back, c.scryfall_uri, c.type_line, c.mana_cost,
                   c.oracle_text, COALESCE(c.set_name, ci.set_name) AS set_display,
                   COALESCE(c.rarity, ci.rarity) AS rarity_display,
                   {price_expr(config.PRICE_CURRENCY)} AS price
            {base}
            ORDER BY {order}
            LIMIT ? OFFSET ?""",
        params + [per_page, (max(page, 1) - 1) * per_page],
    ).fetchall()
    return rows, total[0], total[1]
