"""SQLite access. One short-lived connection per request or job."""
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    collection_updated_at TEXT
);

-- Card data from Scryfall (bulk "default_cards", plus single printings fetched on demand).
CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY,
    oracle_id TEXT,
    name TEXT NOT NULL,
    front_name TEXT NOT NULL,
    lang TEXT,
    set_code TEXT,
    set_name TEXT,
    collector_number TEXT,
    rarity TEXT,
    mana_cost TEXT,
    cmc REAL,
    type_line TEXT,
    oracle_text TEXT,
    colors TEXT,
    color_identity TEXT,
    power TEXT,
    toughness TEXT,
    loyalty TEXT,
    keywords TEXT,
    legalities TEXT,
    released_at TEXT,
    image_small TEXT,
    image_normal TEXT,
    image_back TEXT,
    scryfall_uri TEXT,
    usd REAL, usd_foil REAL, usd_etched REAL,
    eur REAL, eur_foil REAL, eur_etched REAL,
    from_bulk INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS cards_name ON cards(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS cards_front_name ON cards(front_name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS cards_set_cn ON cards(set_code, collector_number);

CREATE TABLE IF NOT EXISTS collection_items (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scryfall_id TEXT,
    name TEXT NOT NULL,
    set_code TEXT,
    set_name TEXT,
    collector_number TEXT,
    finish TEXT NOT NULL DEFAULT 'nonfoil',
    rarity TEXT,
    quantity INTEGER NOT NULL DEFAULT 1,
    condition TEXT,
    language TEXT,
    purchase_price REAL,
    purchase_currency TEXT,
    misprint INTEGER NOT NULL DEFAULT 0,
    altered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ci_user ON collection_items(user_id);
CREATE INDEX IF NOT EXISTS ci_scryfall ON collection_items(scryfall_id);
CREATE INDEX IF NOT EXISTS ci_name ON collection_items(name COLLATE NOCASE);

-- Cards someone marked as wanted from another player's collection.
-- Keyed on the printing (card_key) rather than the collection row, because an upload
-- replaces every collection row of the owner.
CREATE TABLE IF NOT EXISTS marks (
    id INTEGER PRIMARY KEY,
    wanter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    card_key TEXT NOT NULL,
    scryfall_id TEXT,
    name TEXT NOT NULL,
    set_code TEXT,
    collector_number TEXT,
    finish TEXT NOT NULL DEFAULT 'nonfoil',
    quantity INTEGER NOT NULL DEFAULT 1,
    seen_by_owner INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (wanter_id, owner_id, card_key, finish)
);
CREATE INDEX IF NOT EXISTS marks_owner ON marks(owner_id);

-- Copies a player doesn't want to trade away. Keyed on the printing like marks, so it survives uploads.
CREATE TABLE IF NOT EXISTS keeps (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    card_key TEXT NOT NULL,
    finish TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    PRIMARY KEY (user_id, card_key, finish)
);

-- status: proposed -> accepted -> done, or declined / cancelled.
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    proposer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    partner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'proposed',
    notify_id INTEGER REFERENCES users(id) ON DELETE SET NULL,  -- who hasn't seen the latest change yet
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS trades_proposer ON trades(proposer_id);
CREATE INDEX IF NOT EXISTS trades_partner ON trades(partner_id);

CREATE TABLE IF NOT EXISTS trade_items (
    id INTEGER PRIMARY KEY,
    trade_id INTEGER NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    from_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    to_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    card_key TEXT NOT NULL,
    scryfall_id TEXT,
    name TEXT NOT NULL,
    set_code TEXT,
    collector_number TEXT,
    finish TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL  -- per copy, on the day of the proposal
);
CREATE INDEX IF NOT EXISTS trade_items_trade ON trade_items(trade_id);

-- Which copies the owner hands over, when they changed the suggestion.
CREATE TABLE IF NOT EXISTS trade_copies (
    item_id INTEGER NOT NULL REFERENCES trade_items(id) ON DELETE CASCADE,
    condition TEXT,
    language TEXT,
    misprint INTEGER NOT NULL,
    altered INTEGER NOT NULL,
    quantity INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS trade_copies_item ON trade_copies(item_id);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init() -> None:
    with session() as conn:
        conn.executescript(SCHEMA)


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, None if value is None else str(value)),
    )
