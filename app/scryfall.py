"""Card data from Scryfall.

The daily sync downloads the "default_cards" bulk file (one request, no rate limit concerns)
and stores the fields we search on, plus image URLs and prices. Printings that bulk file
doesn't contain (e.g. non-English cards in someone's collection) are fetched through the
/cards/collection endpoint in batches of 75, well under Scryfall's 10 requests per second.
"""
import gzip
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import ijson

from . import config, db

log = logging.getLogger("scryfall")

API = "https://api.scryfall.com"
HEADERS = {"User-Agent": config.USER_AGENT, "Accept": "application/json"}
COLOR_ORDER = "WUBRG"
_lock = threading.Lock()

COLUMNS = [
    "id", "oracle_id", "name", "front_name", "lang", "set_code", "set_name", "collector_number",
    "rarity", "mana_cost", "cmc", "type_line", "oracle_text", "colors", "color_identity", "power",
    "toughness", "loyalty", "keywords", "legalities", "released_at", "image_small", "image_normal",
    "image_back", "scryfall_uri", "usd", "usd_foil", "usd_etched", "eur", "eur_foil", "eur_etched",
    "from_bulk",
]
INSERT_SQL = (
    f"INSERT OR REPLACE INTO cards ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(':' + c for c in COLUMNS)})"
)


def _colors(values) -> str:
    values = set(values or [])
    return "".join(c for c in COLOR_ORDER if c in values)


def _price(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def card_row(card: dict, from_bulk: bool = True) -> dict:
    faces = card.get("card_faces") or []
    images = card.get("image_uris") or (faces[0].get("image_uris") if faces else None) or {}
    back_images = faces[1].get("image_uris") if len(faces) > 1 and faces[1].get("image_uris") else {}
    if "colors" in card:
        colors = card.get("colors")
    else:
        colors = [c for f in faces for c in (f.get("colors") or [])]

    def face_join(key):
        if card.get(key) not in (None, ""):
            return card.get(key)
        parts = [f.get(key) for f in faces if f.get(key)]
        return "\n//\n".join(parts) if parts else None

    def face_first(key):
        if card.get(key) is not None:
            return card.get(key)
        for f in faces:
            if f.get(key) is not None:
                return f.get(key)
        return None

    prices = card.get("prices") or {}
    name = card.get("name") or ""
    return {
        "id": card["id"],
        "oracle_id": card.get("oracle_id") or (faces[0].get("oracle_id") if faces else None),
        "name": name,
        "front_name": name.split(" // ")[0],
        "lang": card.get("lang"),
        "set_code": (card.get("set") or "").lower(),
        "set_name": card.get("set_name"),
        "collector_number": card.get("collector_number"),
        "rarity": card.get("rarity"),
        "mana_cost": face_join("mana_cost"),
        "cmc": card.get("cmc"),
        "type_line": face_join("type_line"),
        "oracle_text": face_join("oracle_text"),
        "colors": _colors(colors),
        "color_identity": _colors(card.get("color_identity")),
        "power": face_first("power"),
        "toughness": face_first("toughness"),
        "loyalty": face_first("loyalty"),
        "keywords": json.dumps(card.get("keywords") or []),
        "legalities": json.dumps(card.get("legalities") or {}),
        "released_at": card.get("released_at"),
        "image_small": images.get("small"),
        "image_normal": images.get("normal"),
        "image_back": back_images.get("normal") if back_images else None,
        "scryfall_uri": card.get("scryfall_uri"),
        "usd": _price(prices.get("usd")),
        "usd_foil": _price(prices.get("usd_foil")),
        "usd_etched": _price(prices.get("usd_etched")),
        "eur": _price(prices.get("eur")),
        "eur_foil": _price(prices.get("eur_foil")),
        "eur_etched": _price(prices.get("eur_etched")),
        "from_bulk": 1 if from_bulk else 0,
    }


def _status(**values) -> None:
    with db.session() as conn:
        for k, v in values.items():
            db.set_meta(conn, k, v)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_cards(conn, cards, from_bulk=True, batch_size=2000) -> int:
    count = 0
    batch = []
    for card in cards:
        if card.get("object") not in (None, "card"):
            continue
        batch.append(card_row(card, from_bulk))
        if len(batch) >= batch_size:
            conn.executemany(INSERT_SQL, batch)
            count += len(batch)
            batch.clear()
    if batch:
        conn.executemany(INSERT_SQL, batch)
        count += len(batch)
    return count


def fill_missing_prices(conn) -> None:
    """Printings without prices (often non-English) borrow the English printing's price."""
    for col in ("usd", "usd_foil", "usd_etched", "eur", "eur_foil", "eur_etched"):
        conn.execute(
            f"""UPDATE cards SET {col} = (
                    SELECT en.{col} FROM cards en
                    WHERE en.set_code = cards.set_code AND en.collector_number = cards.collector_number
                      AND en.lang = 'en' AND en.{col} IS NOT NULL LIMIT 1)
                WHERE {col} IS NULL AND lang IS NOT NULL AND lang != 'en'"""
        )


def open_bulk_file(path):
    """Open a downloaded bulk file as binary, unpacking it if it's gzipped."""
    with open(path, "rb") as fh:
        magic = fh.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else open(path, "rb")


def iter_bulk_cards(fh):
    """Yield card dicts from either a JSON array or a JSON Lines bulk file."""
    first = fh.read(1)
    while first in (b" ", b"\n", b"\r", b"\t", b"\xef", b"\xbb", b"\xbf"):
        first = fh.read(1)
    if first == b"[":
        fh.seek(0)
        yield from ijson.items(fh, "item", use_float=True)
        return
    line = first + fh.readline()
    while line:
        line = line.strip().rstrip(b",")
        if line and line not in (b"[", b"]"):
            yield json.loads(line)
        line = fh.readline()


def sync_bulk() -> None:
    """Download Scryfall's default_cards bulk file and load it. Safe to call from a thread."""
    if not _lock.acquire(blocking=False):
        return
    tmp = config.DATA_DIR / "default_cards.json.tmp"
    try:
        _status(sync_state="running", sync_message="Downloading card data from Scryfall")
        with httpx.Client(headers=HEADERS, timeout=httpx.Timeout(60, read=300), follow_redirects=True) as client:
            listing = client.get(f"{API}/bulk-data/default-cards")
            listing.raise_for_status()
            info = listing.json()
            # Scryfall now publishes gzipped JSON Lines; older listings had a plain JSON array.
            uri = info.get("jsonl_download_uri") or info.get("download_uri")
            if not uri:
                raise RuntimeError(f"No download link in Scryfall bulk listing: {sorted(info)}")
            with client.stream("GET", uri) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_bytes(1 << 20):
                        fh.write(chunk)
        _status(sync_message="Loading cards into the database")
        with db.session() as conn, open_bulk_file(tmp) as fh:
            count = load_cards(conn, iter_bulk_cards(fh))
            fill_missing_prices(conn)
        _status(sync_state="idle", sync_message=f"Loaded {count:,} cards", last_sync_at=_now())
        log.info("Scryfall sync done: %s cards", count)
    except Exception as exc:  # keep the app running; show the error on the admin page
        log.exception("Scryfall sync failed")
        _status(sync_state="error", sync_message=f"Sync failed: {exc}")
    finally:
        tmp.unlink(missing_ok=True)
        _lock.release()
    fetch_missing()


def fetch_missing() -> int:
    """Fetch printings referenced by collections that the bulk file didn't include."""
    with db.session() as conn:
        ids = [
            r[0]
            for r in conn.execute(
                """SELECT DISTINCT ci.scryfall_id FROM collection_items ci
                   LEFT JOIN cards c ON c.id = ci.scryfall_id
                   WHERE ci.scryfall_id IS NOT NULL AND c.id IS NULL"""
            )
        ]
    if not ids:
        return 0
    fetched = 0
    with httpx.Client(headers=HEADERS, timeout=60) as client:
        for start in range(0, len(ids), 75):
            chunk = ids[start:start + 75]
            try:
                for attempt in range(4):  # retry the same batch when rate limited
                    resp = client.post(
                        f"{API}/cards/collection", json={"identifiers": [{"id": i} for i in chunk]}
                    )
                    if resp.status_code != 429:
                        break
                    time.sleep(5 * (attempt + 1))
                resp.raise_for_status()
                cards = resp.json().get("data", [])
            except Exception:
                log.exception("Fetching missing cards failed")
                break
            with db.session() as conn:
                fetched += load_cards(conn, cards, from_bulk=False)
            time.sleep(0.15)  # stay well under Scryfall's rate limit
    if fetched:
        with db.session() as conn:
            fill_missing_prices(conn)
    return fetched


def sync_due() -> bool:
    with db.session() as conn:
        last = db.get_meta(conn, "last_sync_at")
        count = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    if not last or count == 0:
        return True
    last_dt = datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - last_dt > timedelta(hours=config.SCRYFALL_SYNC_HOURS)


def start_scheduler() -> None:
    def loop():
        while True:
            try:
                if sync_due():
                    sync_bulk()
            except Exception:
                log.exception("Scheduler error")
            time.sleep(3600)

    threading.Thread(target=loop, name="scryfall-sync", daemon=True).start()


def run_in_background(fn) -> None:
    threading.Thread(target=fn, daemon=True).start()
