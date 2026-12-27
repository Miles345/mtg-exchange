from pathlib import Path

import pytest
from conftest import login

from app import db

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()
HX = {"HX-Request": "true"}


@pytest.fixture()
def max_(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/admin/users", data={"username": "alex", "password": "password1"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    return client


def row(name="Counterspell"):
    with db.session() as conn:
        return conn.execute("SELECT id, quantity FROM collection_items WHERE name = ?", (name,)).fetchone()


def test_change_quantity(max_):
    assert "You have" in max_.get("/", params={"scope": "mine"}).text
    assert "You have" in max_.get("/", params={"scope": "mine", "view": "list"}).text
    r = max_.post(f"/collection/{row()['id']}", data={"quantity": 5}, headers=HX)
    assert 'value="5"' in r.text and 'hx-swap-oob="true">5<' in r.text
    assert row()["quantity"] == 5
    for bad in (0, -1, 10000):
        assert 'value="5"' in max_.post(f"/collection/{row()['id']}", data={"quantity": bad}, headers=HX).text
    assert row()["quantity"] == 5


def test_remove_card(max_):
    item = row()["id"]
    assert max_.post(f"/collection/{item}/remove", headers=HX).text == ""
    assert row() is None and row("Sol Ring") is not None
    for url in (f"/collection/{item}", f"/collection/{item}/remove"):  # stale page
        assert max_.post(url, data={"quantity": 1}, headers=HX).headers["HX-Refresh"] == "true"


def test_only_your_own_cards(max_):
    max_.post("/logout")
    login(max_, "alex", "password1")
    assert "You have" not in max_.get("/", params={"q": "Counterspell"}).text
    max_.post(f"/collection/{row()['id']}", data={"quantity": 9}, headers=HX)
    max_.post(f"/collection/{row()['id']}/remove", headers=HX)
    assert row()["quantity"] == 2
