from pathlib import Path

import pytest
from conftest import login

from app import db

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()
HX = {"HX-Request": "true"}


@pytest.fixture()
def group(client):
    """Max owns the fixture collection and is logged in, alex owns nothing."""
    client.post("/setup", data={"username": "max", "password": "password1"})
    client.post("/admin/users", data={"username": "alex", "password": "password1"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    return client


def as_user(client, name):
    client.post("/logout")
    login(client, name, "password1")


def item_ids(name, finish="nonfoil"):
    with db.session() as conn:
        return [r[0] for r in conn.execute("SELECT id FROM collection_items WHERE name = ? AND finish = ? ORDER BY id",
                                           (name, finish))]


def keep(client, name, quantity, **params):
    return client.post(f"/keeps/{item_ids(name)[0]}", data={"quantity": quantity}, params=params, headers=HX)


def want(client, name, quantity=1):
    return client.post(f"/marks/{item_ids(name)[0]}", data={"quantity": quantity}, headers=HX)


def rows(table):
    with db.session() as conn:
        return [tuple(r) for r in conn.execute(f"SELECT card_key, quantity FROM {table} ORDER BY 1")]


def test_kept_copies_cannot_be_requested(group):
    assert "Keep" in keep(group, "Lightning Bolt", 3).text
    assert "Not for trade" in keep(group, "Sol Ring", 9999).text  # the lock asks for all copies
    assert [q for _, q in rows("keeps")] == [3, 1]

    as_user(group, "alex")
    page = group.get("/", params={"q": "Sol Ring"}).text
    assert "Sol Ring" in page and "Not for trade" in page and "+ Want" not in page
    assert "1 for trade" in group.get("/", params={"q": "Lightning Bolt"}).text
    want(group, "Sol Ring")
    want(group, "Lightning Bolt", 4)
    assert [q for _, q in rows("marks")] == [1]


def test_only_the_owner_can_change_it(group):
    as_user(group, "alex")
    assert keep(group, "Sol Ring", 1).headers["HX-Refresh"] == "true"
    assert rows("keeps") == []


def test_survives_uploads_but_not_removal(group):
    keep(group, "Lightning Bolt", 2)
    keep(group, "Sol Ring", 1)
    group.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    page = group.get("/", params={"q": "is:kept owner:me"}).text
    assert "2 entries" in page and "Sol Ring" in page
    group.post(f"/collection/{item_ids('Sol Ring')[0]}/remove", headers=HX)
    assert [q for _, q in rows("keeps")] == [2]
    keep(group, "Lightning Bolt", 0)
    assert rows("keeps") == []


def test_entries_of_one_printing_share_the_number(group):
    csv = "Name,Set code,Quantity,Condition\nÉomer,ltr,2,near_mint\nÉomer,ltr,1,played"
    group.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", csv, "text/csv")})
    a, b = item_ids("Éomer")
    r = keep(group, "Éomer", 2).text
    assert f'id="keep-{a}"' in r and f'id="keep-{b}"' in r and "of 3" in r
    r = keep(group, "Éomer", 1, own=1).text  # its own control isn't replaced while someone clicks it
    assert f'id="keep-{a}"' not in r and f'id="keep-{b}"' in r
    assert "of 5" in group.post(f"/collection/{a}", data={"quantity": 4}, headers=HX).text


def test_want_list_leaves_kept_copies_out(group):
    keep(group, "Lightning Bolt", 3)
    keep(group, "Sol Ring", 1)
    as_user(group, "alex")
    page = group.post("/wants", data={"cards": "4 Lightning Bolt\n1 Sol Ring"}).text
    assert "friends only have 2 for trade" in page  # one normal copy and the foil
    assert "not for trade right now" in page and "has 1 of them" in page
    group.post("/wants/add", data={"owner_id": 1, "cards": "4 Lightning Bolt\n1 Sol Ring"})
    assert [q for _, q in rows("marks")] == [1, 1]


def test_exchange_shows_copies_kept_after_the_request(group):
    as_user(group, "alex")
    want(group, "Lightning Bolt", 3)
    as_user(group, "max")
    keep(group, "Lightning Bolt", 2)
    page = group.get("/exchange").text
    assert "2 not for trade" in page and "€3.60" in page  # two copies at 1.80 are left
    as_user(group, "alex")
    assert "2 not for trade" in group.get("/exchange").text
