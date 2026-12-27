# MTG Exchange

A small self-hosted web app where a group of friends upload their Magic: The Gathering
collections (ManaBox CSV exports) and search each other's cards with Scryfall-style queries.

- **Own login per person.** The first visitor creates the admin account; the admin adds everyone else.
- **Upload to add or overwrite.** A ManaBox CSV either adds to your collection (quantities of the same card are
  summed) or replaces it.
- **Scryfall-style search** across everyone's collections: `t:dragon c:r mv<=4 price<2 is:foil owner:alex`.
  See `/help` in the app for every keyword.
- **Card images and prices from Scryfall.** The server downloads Scryfall's `default_cards` bulk file
  once a day (one download, no API hammering) and keeps it in SQLite. Printings missing from that file,
  such as non-English cards, are fetched in batches of 75 through `/cards/collection`.
- **Want lists.** Upload or paste a list of cards you want. The site checks your own and your friends' collections,
  shows what you already have, who has the rest and what is missing, and adds cards to your wants from a friend.
- **Exchange.** For each friend, what you want from them stands next to what they want from you, with the price
  difference. A card that more friends want than there are copies gets a warning.
- **Trades.** One friend proposes a trade and the other accepts or declines. Once the cards are swapped, either presses
  **Trade done** and the cards move between both collections. The owner can pick which copies (condition, language) go.
- **Not for trade.** Keep some or all copies of a card. Friends still find them but can't request them.
  `is:kept owner:me` lists yours.

Stack: Python 3.12, FastAPI, Jinja2 templates with htmx, SQLite. One Docker container.

## Run it on a home server

```sh
git clone https://github.com/Miles345/mtg-exchange.git
cd mtg-exchange
cp .env.example .env        # optional: currency, sync interval, HTTPS cookie flag
docker compose up -d --build
```

Open `http://<server-ip>:8000`, create the admin account, then add your friends under **Admin**.

The first Scryfall download starts right after the first launch and takes a few minutes
(about 500 MB download, about 150 MB on disk afterwards). Until it finishes, cards show without images and prices.

All data lives in `./data` (the SQLite database and the cookie-signing key). Back up that folder.

### Updating

```sh
git pull
docker compose up -d --build
```

### Reaching it from outside your home network

Put it behind a reverse proxy with HTTPS (Caddy, Traefik, Nginx Proxy Manager) or a Cloudflare Tunnel / Tailscale,
and set `COOKIE_SECURE=1` in `.env`. Don't expose port 8000 directly to the internet without HTTPS.

Before it's reachable from outside, create the admin account: whoever opens the site first becomes admin.
The container runs as an unprivileged user (uid 1000) and hands `./data` to that user on start.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `PRICE_CURRENCY` | `eur` | `eur` (Cardmarket) or `usd` (TCGplayer) for showing and sorting prices |
| `SCRYFALL_SYNC_HOURS` | `24` | How often to re-download card data and prices |
| `COOKIE_SECURE` | `0` | Set to `1` when served over HTTPS |
| `SECRET_KEY` | generated | Signs login cookies; generated into `data/secret_key` if unset |
| `FORWARDED_ALLOW_IPS` | private networks | Proxies trusted to pass the visitor's IP in `X-Forwarded-For` (used by the login throttle) |

## Exporting from ManaBox

In ManaBox, open your collection, choose **Export → CSV**, and upload the file on the **Upload** page.
After a trade, change your collection in ManaBox too. Otherwise the next upload with **Overwrite it** brings back
the cards you traded away.

The parser reads ManaBox's columns (`Name`, `Set code`, `Collector number`, `Foil`, `Quantity`, `Scryfall ID`,
`Condition`, `Language`, …) and ignores the rest.

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
SCRYFALL_SYNC_ENABLED=0 uvicorn app.main:app --reload
pytest
```

Code map:

- `app/main.py` routes and pages
- `app/search.py` Scryfall-style query parser that compiles to SQL
- `app/manabox.py` ManaBox CSV import
- `app/scryfall.py` bulk data sync and missing-card lookup
- `app/wants.py` want-list parsing and matching
- `app/exchange.py` cards marked as wanted from a friend or not for trade, and what is left to trade
- `app/trades.py` proposing, answering and finishing trades
- `app/templates/` Jinja2 + htmx templates

Card data and images are provided by [Scryfall](https://scryfall.com). This project isn't affiliated with
Scryfall or Wizards of the Coast.

## License

MIT, see [LICENSE](LICENSE).
