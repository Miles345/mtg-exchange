"""Settings, read once from environment variables."""
import os
import secrets
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "mtg.sqlite3"

# Currency used for displaying and sorting prices: "eur" (Cardmarket) or "usd" (TCGplayer).
PRICE_CURRENCY = os.environ.get("PRICE_CURRENCY", "eur").lower()
if PRICE_CURRENCY not in ("eur", "usd"):
    PRICE_CURRENCY = "eur"
CURRENCY_SYMBOL = "€" if PRICE_CURRENCY == "eur" else "$"

# Scryfall bulk data sync.
SCRYFALL_SYNC_ENABLED = os.environ.get("SCRYFALL_SYNC_ENABLED", "1") not in ("0", "false", "no")
SCRYFALL_SYNC_HOURS = float(os.environ.get("SCRYFALL_SYNC_HOURS", "24"))
USER_AGENT = "mtg-exchange/0.1 (self-hosted collection sharing)"

# Mark the session cookie Secure when the site is served over HTTPS (e.g. behind a reverse proxy).
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") in ("1", "true", "yes")


def _secret_key() -> str:
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    path = DATA_DIR / "secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    return key


SECRET_KEY = _secret_key()
