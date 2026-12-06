from pathlib import Path

from conftest import login

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()


def test_full_flow(client):
    # First visit goes to setup, which creates the admin.
    r = client.get("/", follow_redirects=False)
    assert r.headers["location"] == "/setup"
    r = client.post("/setup", data={"username": "max", "password": "secret123"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/login"

    # Admin adds a friend; short passwords and duplicates are refused.
    client.post("/admin/users", data={"username": "alex", "password": "short"})
    client.post("/admin/users", data={"username": "alex", "password": "password1"})
    client.post("/admin/users", data={"username": "ALEX", "password": "password1"})
    assert "alex" in client.get("/admin").text

    # Upload replaces the collection.
    r = client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    assert "Collection replaced: 6 entries, 12 cards" in r.text
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    r = client.get("/", params={"q": "owner:max"})
    assert "6 entries, 12 cards" in r.text

    # Search page renders results and errors; htmx gets the partial.
    # Search defaults to friends only, so your own cards need scope=all (or an owner: filter).
    assert "0 entries" in client.get("/", params={"q": "t:instant"}).text
    r = client.get("/", params={"q": "t:instant", "view": "list", "scope": "all"})
    assert "Lightning Bolt" in r.text and "Counterspell" in r.text and "Delver" not in r.text
    r = client.get("/", params={"q": "nope:1"}, headers={"HX-Request": "true", "HX-Target": "results"})
    assert "Unknown search keyword" in r.text and "<html" not in r.text

    # Alex logs in and sends max a want list.
    client.post("/logout")
    assert login(client, "alex", "wrong").status_code == 200
    assert login(client, "alex", "password1").status_code == 303
    assert client.get("/admin", follow_redirects=False).status_code == 303  # not an admin
    r = client.post("/wants/preview", data={"to_user": "1", "cards": "4 Lightning Bolt\n1 Black Lotus"})
    assert "has 1 of 2 cards" in r.text
    r = client.post("/wants", data={"to_user": "1", "title": "Burn", "cards": "4 Lightning Bolt\n1 Black Lotus\n2 Delver of Secrets"})
    assert r.status_code == 200 and "Burn" in r.text
    assert "owns <strong>6</strong> of the <strong>7</strong>" in r.text

    # Max sees it in the inbox and replies with an offer.
    client.post("/logout")
    login(client, "max", "secret123")
    assert '<span class="badge">1</span>' in client.get("/wants").text
    page = client.get("/wants/1").text
    assert 'name="offer_' in page
    import re
    item_ids = re.findall(r'name="offer_(\d+)"', page)
    form = {f"offer_{i}": "2" for i in item_ids}
    r = client.post("/wants/1/reply", data={**form, "status": "accepted", "reply": "Deal!"})
    assert "Accepted" in r.text and "Deal!" in r.text

    # Password change.
    client.post("/account/password", data={"current": "secret123", "new": "newsecret1"})
    client.post("/logout")
    assert login(client, "max", "secret123").status_code == 200
    assert login(client, "max", "newsecret1").status_code == 303


def test_other_users_cannot_see_want_list(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/admin/users", data={"username": "a", "password": "password1"})
    client.post("/admin/users", data={"username": "b2", "password": "password1"})
    client.post("/admin/users", data={"username": "c3", "password": "password1"})
    client.post("/logout")
    login(client, "b2", "password1")
    client.post("/wants", data={"to_user": "1", "cards": "1 Sol Ring"})
    client.post("/logout")
    login(client, "c3", "password1")
    r = client.get("/wants/1")
    assert "doesn&#39;t exist" in r.text or "doesn't exist" in r.text


def test_all_pages_render(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    for path in ["/", "/?q=bolt", "/?scope=friends", "/?q=c:u&view=list&sort=price", "/help", "/upload",
                 "/account", "/admin", "/wants", "/wants/new", "/u/max"]:
        r = client.get(path)
        assert r.status_code == 200, path


def test_login_throttle_ignores_spoofed_forwarded_for(client):
    from app import auth

    auth._failures.clear()
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/logout")
    for i in range(auth.MAX_FAILURES):
        client.post("/login", data={"username": "max", "password": "wrong"},
                    headers={"X-Forwarded-For": f"203.0.113.{i}"})
    # A fresh fake address must not reset the counter: even the right password is refused now.
    r = client.post("/login", data={"username": "max", "password": "secret123"},
                    headers={"X-Forwarded-For": "198.51.100.7"}, follow_redirects=False)
    assert r.status_code == 200 and "Too many failed attempts" in r.text
    auth._failures.clear()
