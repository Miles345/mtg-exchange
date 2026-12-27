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

    # Alex isn't an admin.
    client.post("/logout")
    assert login(client, "alex", "wrong").status_code == 200
    assert login(client, "alex", "password1").status_code == 303
    assert client.get("/admin", follow_redirects=False).status_code == 303
    client.post("/logout")
    login(client, "max", "secret123")

    # Password change.
    client.post("/account/password", data={"current": "secret123", "new": "newsecret1"})
    client.post("/logout")
    assert login(client, "max", "secret123").status_code == 200
    assert login(client, "max", "newsecret1").status_code == 303


def test_all_pages_render(client):
    client.post("/setup", data={"username": "max", "password": "secret123"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    for path in ["/", "/?q=bolt", "/?scope=friends", "/?q=c:u&view=list&sort=price", "/help", "/upload",
                 "/account", "/admin", "/wants", "/exchange", "/u/max"]:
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
