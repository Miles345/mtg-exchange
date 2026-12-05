import json
import os
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mtgx-test-")
os.environ["SCRYFALL_SYNC_ENABLED"] = "0"
os.environ["PRICE_CURRENCY"] = "eur"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config, db, scryfall  # noqa: E402
from app.main import app  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def fresh_db():
    config.DB_PATH.unlink(missing_ok=True)
    db.init()
    with db.session() as conn:
        scryfall.load_cards(conn, json.loads((FIXTURES / "cards.json").read_text()))
    yield


@pytest.fixture()
def client(fresh_db):
    with TestClient(app) as c:
        yield c


def login(client, username, password):
    return client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
