from pathlib import Path

from conftest import login

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()


def _item_id(client, name):
    from app import db
    with db.session() as conn:
        return conn.execute("SELECT id FROM collection_items WHERE name = ? AND finish = 'nonfoil'", (name,)).fetchone()["id"]


def test_mark_from_search_and_exchange(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/admin/users", data={"username": "alex", "password": "password1"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    bolt = _item_id(client, "Lightning Bolt")

    # Max sees no Want button on his own cards.
    assert "+ Want" not in client.get("/", params={"q": "owner:me"}).text

    client.post("/logout")
    login(client, "alex", "password1")
    r = client.get("/", params={"q": "Lightning Bolt"})
    assert "+ Want" in r.text

    # Mark it via htmx, then raise the quantity past what Max owns (capped).
    r = client.post(f"/marks/{bolt}", data={"quantity": "1"}, headers={"HX-Request": "true"})
    assert 'class="mark on"' in r.text
    r = client.post(f"/marks/{bolt}", data={"quantity": "99"}, headers={"HX-Request": "true"})
    assert 'value="4"' in r.text  # Max owns 4 non-foil
    assert 'class="mark on"' in client.get("/", params={"q": "Lightning Bolt"}).text

    page = client.get("/exchange").text
    assert "From max" in page and "Lightning Bolt" in page

    # Max gets a badge and sees what Alex wants.
    client.post("/logout")
    login(client, "max", "secret123")
    assert '<span class="badge">1</span>' in client.get("/").text
    page = client.get("/exchange").text
    assert "alex wants from you" in page and "Lightning Bolt" in page
    assert '<span class="badge">' not in client.get("/").text  # seen now

    # Re-uploading keeps the mark (keyed on the printing, not the row id).
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    assert "Lightning Bolt" in client.get("/exchange").text

    # Clearing after the trade removes it for both.
    client.post("/exchange/clear/2", data={"side": "from_me"})
    assert "Nobody has marked" in client.get("/exchange").text


def test_cannot_mark_own_card(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    bolt = _item_id(client, "Lightning Bolt")
    r = client.post(f"/marks/{bolt}", data={"quantity": "1"}, headers={"HX-Request": "true"})
    assert r.text == ""
