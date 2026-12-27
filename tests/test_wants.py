from pathlib import Path

import pytest
from conftest import login

from app import db, wants

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_list_formats():
    items, bad = wants.parse_list("""Deck
4 Lightning Bolt
1x Sol Ring (C21) 263
Counterspell
2 Lightning Bolt
// comment
Sideboard:
1 Niv-Mizzet, Parun (GRN) 192 *F*
""")
    by_name = {i["card_name"]: i for i in items}
    assert by_name["Lightning Bolt"]["quantity"] == 6
    assert by_name["Sol Ring"]["set_code"] == "c21"
    assert by_name["Counterspell"]["quantity"] == 1
    assert "Niv-Mizzet, Parun" in by_name
    assert bad == []


def test_parse_manabox_csv():
    items, bad = wants.parse_list((FIXTURES / "manabox.csv").read_text())
    by_name = {i["card_name"]: i["quantity"] for i in items}
    assert by_name["Lightning Bolt"] == 5  # foil and non-foil rows are one card
    assert by_name["Delver of Secrets // Insectile Aberration"] == 3
    assert bad == []


def test_parse_merges_front_face_with_full_name_and_reads_back():
    items, _ = wants.parse_list("1 Delver of Secrets\n2 Delver of Secrets // Insectile Aberration\n1 Sol Ring (C21) 263")
    assert [i["quantity"] for i in items] == [3, 1] or [i["quantity"] for i in items] == [1, 3]
    assert wants.parse_list(wants.as_text(items))[0] == items


def test_name_key_ignores_accents_case_and_quotes():
    assert wants.name_key("Éomer, Marshal of Rohan") == wants.name_key("eomer, marshal of rohan")
    assert wants.name_key("Urza’s Saga") == wants.name_key("Urza's Saga")
    assert wants.name_key("Fire / Ice") == wants.name_key("Fire // Ice") == wants.name_key("Fire/Ice")


@pytest.fixture()
def group(client):
    """Max owns the fixture collection, bea owns a few cards, alex is logged in with one Lightning Bolt."""
    client.post("/setup", data={"username": "max", "password": "secret123"})
    for name in ("alex", "bea"):
        client.post("/admin/users", data={"username": name, "password": "password1"})
    client.post("/upload", data={"mode": "replace"},
                files={"file": ("c.csv", (FIXTURES / "manabox.csv").read_bytes(), "text/csv")})
    for name, rows in (
        ("bea", "Sol Ring,ltc,2\nLightning Bolt,2xm,1\nDelver of Secrets,isd,1"),
        ("alex", "Lightning Bolt,m10,1\nCounterspell,mh2,2"),
    ):
        client.post("/logout")
        login(client, name, "password1")
        client.post("/upload", data={"mode": "replace"},
                    files={"file": ("c.csv", "Name,Set code,Quantity\n" + rows, "text/csv")})
    return client


def _check(text):
    with db.session() as conn:
        return wants.check(conn, 2, wants.parse_list(text)[0])  # 2 is alex


def _marks():
    with db.session() as conn:
        return [(m["owner_id"], m["name"], m["finish"], m["quantity"])
                for m in conn.execute("SELECT * FROM marks ORDER BY id")]


def test_check_sorts_cards(group):
    r = _check("4 Lightning Bolt\n2 Counterspell\n1 sol ring\n2 Delver of Secrets\n1 Niv-Mizzet, Parun\n1 Blakc Lotus")
    found = {c["card_name"]: c for c in r["found"]}
    assert set(found) == {"Lightning Bolt", "sol ring", "Delver of Secrets"}
    bolt = found["Lightning Bolt"]
    assert (bolt["mine"], bolt["need"], bolt["available"]) == (1, 3, 6)
    # Max's row has the full double-faced name, bea's only the front.
    assert {o["owner"] for o in found["Delver of Secrets"]["offers"]} == {"max", "bea"}
    assert [c["card_name"] for c in r["have"]] == ["Counterspell"]
    assert {c["card_name"]: c["unknown"] for c in r["missing"]} == {"Niv-Mizzet, Parun": False, "Blakc Lotus": True}
    assert {f["name"]: f["cards"] for f in r["friends"]} == {"max": 3, "bea": 3}


def test_each_printing_shows_its_own_picture(group):
    with db.session() as conn:
        for card_id, set_code in (("p1", "aaa"), ("p2", "bbb")):
            conn.execute("INSERT INTO cards(id, name, front_name, image_small, image_normal) VALUES (?, 'Ponder', 'Ponder', ?, ?)",
                         (card_id, f"https://img/{card_id}-small.jpg", f"https://img/{card_id}.jpg"))
            conn.execute("INSERT INTO collection_items(user_id, scryfall_id, name, set_code) VALUES (1, ?, 'Ponder', ?)",
                         (card_id, set_code))
    page = group.post("/wants", data={"cards": "1 Ponder"}).text
    assert 'src="https://img/p1-small.jpg"' in page and 'src="https://img/p2-small.jpg"' in page


def test_front_face_that_is_also_its_own_card(group):
    with db.session() as conn:
        for card_id, name in (("s1", "Smelt"), ("s2", "Smelt // Herd // Saw")):
            conn.execute("INSERT INTO cards(id, name, front_name) VALUES (?, ?, 'Smelt')", (card_id, name))
            conn.execute("INSERT INTO collection_items(user_id, scryfall_id, name) VALUES (1, ?, ?)", (card_id, name))
    for name in ("Smelt", "Smelt // Herd // Saw"):
        assert [o["display_name"] for o in _check(name)["found"][0]["offers"]] == [name]


def test_requested_set_comes_first(group):
    assert _check("1 Sol Ring (LTC)")["found"][0]["offers"][0]["owner"] == "bea"
    assert _check("1 Sol Ring (C21)")["found"][0]["offers"][0]["owner"] == "max"


def test_upload_and_add_all(group):
    r = group.post("/wants", files={"file": ("list.txt", b"3 Lightning Bolt\n1 Sol Ring\n1 Black Lotus", "text/plain")},
                   data={"cards": ""})
    assert "Add all from max" in r.text and "Add all from bea" in r.text and "Black Lotus" in r.text

    text = "3 Lightning Bolt\n1 Sol Ring"  # alex has 1 bolt, so 2 are needed
    r = group.post("/wants/add", data={"owner_id": "3", "cards": text})
    assert "Added 2 cards to your wants from bea" in r.text
    r = group.post("/wants/add", data={"owner_id": "1", "cards": text})
    assert "Added 1 card to your wants from max" in r.text  # only the bolt bea couldn't cover
    r = group.post("/wants/add", data={"owner_id": "1", "cards": text})
    assert "Nothing left to add" in r.text
    assert sum(m[3] for m in _marks()) == 3
    assert "Lightning Bolt" in group.get("/exchange").text


def test_add_single_card_keeps_needed_quantity(group):
    offer = next(o for o in _check("4 Lightning Bolt")["found"][0]["offers"] if o["owner"] == "max" and o["finish"] == "nonfoil")
    r = group.post(f"/marks/{offer['id']}", data={"quantity": "3", "want_qty": "3"}, headers={"HX-Request": "true"})
    assert 'value="3"' in r.text
    r = group.post(f"/marks/{offer['id']}", data={"quantity": "0", "want_qty": "3"}, headers={"HX-Request": "true"})
    assert "+ Want 3" in r.text


def test_mark_covers_copies_in_different_conditions(group):
    group.post("/logout")
    login(group, "bea", "password1")
    csv = "Name,Set code,Quantity,Condition\nSol Ring,ltc,2,near_mint\nSol Ring,ltc,1,played"
    group.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", csv, "text/csv")})
    group.post("/logout")
    login(group, "alex", "password1")
    group.post("/wants/add", data={"owner_id": "3", "cards": "3 Sol Ring"})
    assert _marks() == [(3, "Sol Ring", "nonfoil", 3)]


def test_bad_input_is_explained(group):
    assert "No cards found" in group.post("/wants", data={"cards": ""}).text
    many = "\n".join(f"1 Card {'x' * (i % 50)} {i}a" for i in range(wants.MAX_CARDS + 1))
    assert "The limit is 1,000" in group.post("/wants", data={"cards": many}).text
