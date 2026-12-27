import re
from pathlib import Path

import pytest
from conftest import login

from app import db, exchange

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()
MAX, ALEX, BEA = 1, 2, 3


@pytest.fixture()
def group(client):
    """Max owns the fixture collection, alex and bea own a few cards. Max is logged in."""
    client.post("/setup", data={"username": "max", "password": "password1"})
    for name in ("alex", "bea"):
        client.post("/admin/users", data={"username": name, "password": "password1"})
    client.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})
    for name, rows in (("alex", "Ponder,m10,1,near_mint,en\nPonder,m10,2,played,de\nLightning Bolt,m10,1,mint,en"),
                       ("bea", "Opt,xln,1,near_mint,en")):
        as_user(client, name)
        client.post("/upload", data={"mode": "replace"},
                    files={"file": ("c.csv", "Name,Set code,Quantity,Condition,Language\n" + rows, "text/csv")})
    as_user(client, "max")
    return client


def as_user(client, name):
    client.post("/logout")
    login(client, name, "password1")


def item_id(owner, name, finish="nonfoil"):
    with db.session() as conn:
        return conn.execute("SELECT id FROM collection_items WHERE user_id = ? AND name = ? AND finish = ?",
                            (owner, name, finish)).fetchone()["id"]


def want(client, owner, name, quantity=1):
    return client.post(f"/marks/{item_id(owner, name)}", data={"quantity": quantity}, headers={"HX-Request": "true"})


def keep(client, owner, name, quantity):
    return client.post(f"/keeps/{item_id(owner, name)}", data={"quantity": quantity}, headers={"HX-Request": "true"})


def query(sql, *params):
    with db.session() as conn:
        return [tuple(r) for r in conn.execute(sql, params)]


def cards(user, name):
    return query("SELECT condition, language, quantity FROM collection_items WHERE user_id = ? AND name = ? "
                 "AND finish = 'nonfoil' ORDER BY id", user, name)


def propose(client, other, **quantities):
    """Propose with the given copies per card name (spaces as _)."""
    marks = query("SELECT id, name FROM marks")
    chosen = {i: quantities[n.replace(" ", "_")] for i, n in marks if n.replace(" ", "_") in quantities}
    return client.post("/exchange/trades", data={"other_id": other, "mark_id": list(chosen),
                                                 "quantity": list(chosen.values())})


def act(client, action, trade=1):
    return client.post(f"/exchange/trades/{trade}/{action}")


def status(trade=1):
    return query("SELECT status FROM trades WHERE id = ?", trade)[0][0]


@pytest.fixture()
def proposed(group):
    """Max proposes 2 Ponder from alex for 1 Lightning Bolt, which alex wants 3 of. Max stays logged in."""
    want(group, ALEX, "Ponder", 2)
    as_user(group, "alex")
    want(group, MAX, "Lightning Bolt", 3)
    as_user(group, "max")
    assert "Waiting for alex" in propose(group, ALEX, Ponder=2, Lightning_Bolt=1).text
    return group


def test_trade_moves_cards_between_collections(proposed):
    assert "isn&#39;t possible" in act(proposed, "accept").text  # only alex can answer
    assert "isn&#39;t possible" in act(proposed, "done").text
    as_user(proposed, "alex")
    assert '<span class="badge">' in proposed.get("/").text
    assert "Your answer needed" in proposed.get("/exchange").text
    assert "Trade done" in act(proposed, "accept").text
    assert cards(ALEX, "Ponder") == [("near_mint", "en", 1), ("played", "de", 2)]  # nothing moved yet

    as_user(proposed, "max")
    assert '<span class="badge">2</span>' in proposed.get("/").text  # alex's want, and his answer
    act(proposed, "done")
    assert status() == "done"
    # The best copies went, and arrive with their condition and language.
    assert cards(ALEX, "Ponder") == [("played", "de", 1)]
    assert cards(MAX, "Ponder") == [("near_mint", "en", 1), ("played", "de", 1)]
    assert sum(c[2] for c in cards(MAX, "Lightning Bolt")) == 3
    assert ("near_mint", "en", 1) in cards(ALEX, "Lightning Bolt")
    # Traded wants are gone, the rest of alex's want stays.
    assert query("SELECT name, quantity FROM marks") == [("Lightning Bolt", 2)]
    assert "isn&#39;t possible" in act(proposed, "done").text  # pressing twice moves nothing
    assert sum(c[2] for c in cards(MAX, "Lightning Bolt")) == 3
    assert "Past trades" in proposed.get("/exchange").text


def test_received_cards_join_an_existing_entry(group):
    want(group, ALEX, "Lightning Bolt")
    propose(group, ALEX, Lightning_Bolt=1)
    query("UPDATE collection_items SET scryfall_id = (SELECT scryfall_id FROM collection_items WHERE user_id = 1 "
          "AND name = 'Lightning Bolt' LIMIT 1), condition = 'near_mint' WHERE user_id = 2 AND name = 'Lightning Bolt'")
    query("UPDATE trade_items SET card_key = 'aaaaaaaa-0000-0000-0000-000000000001'")
    as_user(group, "alex")
    act(group, "accept")
    act(group, "done")
    assert cards(MAX, "Lightning Bolt") == [("near_mint", "en", 5)]
    assert cards(ALEX, "Lightning Bolt") == []


def test_owner_picks_copies(proposed):
    page = proposed.get("/exchange/trades/1").text
    assert "Which copies" not in page  # max hands over bolts of a single kind
    as_user(proposed, "alex")
    page = proposed.get("/exchange/trades/1").text
    tokens = re.findall(r'name="kind" value="([^"]+)"', page)
    assert len(tokens) == 2 and "Which copies" in page
    url = f"/exchange/trades/1/copies/{query('SELECT id FROM trade_items WHERE from_id = 2')[0][0]}"
    assert "Choose exactly 2" in proposed.post(url, data={"kind": tokens, "quantity": ["1", "2"]}).text
    assert "Copies saved" in proposed.post(url, data={"kind": tokens, "quantity": ["0", "2"]}).text
    act(proposed, "accept")
    as_user(proposed, "max")
    assert "any more" in proposed.post(url, data={"kind": tokens, "quantity": ["2", "0"]}).text  # not the owner
    act(proposed, "done")
    assert cards(MAX, "Ponder") == [("played", "de", 2)]
    assert cards(ALEX, "Ponder") == [("near_mint", "en", 1)]


def test_decline_and_cancel_move_nothing(proposed):
    as_user(proposed, "alex")
    act(proposed, "decline")
    assert status() == "declined"
    as_user(proposed, "max")
    propose(proposed, ALEX, Ponder=1)
    assert "already have an open trade" in propose(proposed, ALEX, Ponder=1).text
    act(proposed, "cancel", 2)
    assert status(2) == "cancelled"
    assert len(query("SELECT * FROM marks")) == 2
    assert sum(c[2] for c in cards(ALEX, "Ponder")) == 3


def test_outsiders_cannot_see_or_touch_a_trade(proposed):
    as_user(proposed, "bea")
    assert "doesn&#39;t exist" in proposed.get("/exchange/trades/1").text
    for action in ("accept", "decline", "cancel", "done"):
        act(proposed, action)
    assert status() == "proposed"


def test_done_fails_when_cards_are_gone(proposed):
    as_user(proposed, "alex")
    act(proposed, "accept")
    proposed.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", "Name\nForest", "text/csv")})
    assert "collection any more" in act(proposed, "done").text
    assert status() == "accepted"
    assert sum(c[2] for c in cards(MAX, "Lightning Bolt")) == 4


def test_not_for_trade(group):
    r = keep(group, MAX, "Lightning Bolt", 3)
    assert 'value="3"' in r.text
    keep(group, MAX, "Sol Ring", 1)
    assert "Sol Ring" in group.get("/", params={"q": "is:kept owner:me"}).text
    assert "Counterspell" not in group.get("/", params={"q": "is:kept owner:me"}).text
    group.post("/upload", data={"mode": "replace"}, files={"file": ("c.csv", CSV, "text/csv")})  # survives uploads

    as_user(group, "alex")
    page = group.get("/", params={"q": "Sol Ring"}).text
    assert "Sol Ring" in page and "Not for trade" in page and "+ Want" not in page
    want(group, MAX, "Lightning Bolt", 4)
    want(group, MAX, "Sol Ring")
    assert query("SELECT name, quantity FROM marks") == [("Lightning Bolt", 1)]
    assert keep(group, MAX, "Counterspell", 1).text == ""  # someone else's card
    r = group.post("/wants", data={"cards": "4 Lightning Bolt\n1 Sol Ring"})
    assert "friends only have 2 for trade" in r.text  # 1 of 4 plus max's foil; alex owns one himself
    group.post("/wants/add", data={"owner_id": MAX, "cards": "1 Sol Ring"})
    assert len(query("SELECT * FROM marks")) == 1


def test_cannot_propose_cards_kept_after_the_want(group):
    want(group, ALEX, "Ponder", 3)
    as_user(group, "alex")
    keep(group, ALEX, "Ponder", 2)
    as_user(group, "max")
    assert "3 owned, 2 not for trade" in group.get("/exchange").text
    assert "can&#39;t trade 3× Ponder" in propose(group, ALEX, Ponder=3).text
    assert "Waiting for alex" in propose(group, ALEX, Ponder=1).text


def test_two_friends_want_the_same_copy(group):
    as_user(group, "alex")
    assert "wants this too" not in want(group, MAX, "Sol Ring").text
    want(group, MAX, "Counterspell")  # max has two, enough for both
    as_user(group, "bea")
    assert "alex wants this too" in group.get("/", params={"q": "Sol Ring"}).text
    assert "alex wants this too" in want(group, MAX, "Sol Ring").text
    assert "wants this too" not in want(group, MAX, "Counterspell").text
    assert "Also wanted by alex, only 1 to trade" in group.get("/exchange").text
    propose(group, MAX, Sol_Ring=0)
    marks = dict((w, i) for i, w in query("SELECT id, wanter_id FROM marks WHERE name = 'Sol Ring'"))
    group.post("/exchange/trades", data={"other_id": MAX, "mark_id": marks[BEA], "quantity": 1})
    as_user(group, "alex")
    group.post("/exchange/trades", data={"other_id": MAX, "mark_id": marks[ALEX], "quantity": 1})
    as_user(group, "max")
    assert "Also wanted by" in group.get("/exchange").text
    act(group, "accept", 1)
    assert "1 in an accepted trade" in act(group, "accept", 2).text  # the single copy is promised to bea
    assert status(2) == "proposed"


def test_fair_trade_view_shows_the_difference(proposed):
    act(proposed, "cancel")
    with db.session() as conn:
        g = exchange.overview(conn, MAX)[0]
    assert g["give"]["value"] == 5.4 and g["give"]["cards"] == 3  # 3 bolts at 1.80
    assert g["get"]["value"] == 0 and g["get"]["unpriced"] == 1
    page = proposed.get("/exchange").text
    assert "alex gets €5.40 more" in page and "1 card has no price" in page
    propose(proposed, ALEX, Ponder=1, Lightning_Bolt=1)
    assert "alex gets €1.80 more" in proposed.get("/exchange/trades/2").text


def test_empty_or_foreign_proposals_are_refused(group):
    assert "at least one card" in group.post("/exchange/trades", data={"other_id": ALEX}).text
    as_user(group, "alex")
    want(group, MAX, "Sol Ring")
    mark = query("SELECT id FROM marks")[0][0]
    as_user(group, "bea")
    assert "wanted any more" in group.post("/exchange/trades", data={"other_id": MAX, "mark_id": mark, "quantity": 1}).text
    assert query("SELECT * FROM trades") == []


def test_keys_match_names_with_accents(group):
    group.post("/upload", data={"mode": "add"}, files={"file": ("c.csv", "Name\nÉomer", "text/csv")})
    as_user(group, "alex")
    assert 'value="1"' in want(group, MAX, "Éomer").text
