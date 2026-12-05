import pytest

from app import db, manabox, search
from pathlib import Path

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()


@pytest.fixture()
def conn(fresh_db):
    with db.session() as c:
        c.execute("INSERT INTO users(id, username, password_hash) VALUES (1, 'max', 'x'), (2, 'alex', 'x')")
        manabox.replace_collection(c, 1, manabox.parse(CSV))
        c.execute(
            "INSERT INTO collection_items(user_id, scryfall_id, name, set_code, quantity, finish) "
            "VALUES (2, 'aaaaaaaa-0000-0000-0000-000000000005', 'Niv-Mizzet, Parun', 'grn', 1, 'foil')"
        )
        yield c


def names(conn, q, **kw):
    rows, _, _ = search.run(conn, q, me="max", **kw)
    return sorted({r["display_name"] for r in rows})


@pytest.mark.parametrize("q,expected", [
    ("bolt", ["Lightning Bolt"]),
    ('!"lightning bolt"', ["Lightning Bolt"]),
    ("!delver of secrets".replace(" ", ""), []),
    ('!"Delver of Secrets"', ["Delver of Secrets // Insectile Aberration"]),
    ("t:instant", ["Counterspell", "Lightning Bolt"]),
    ("t:instant -c:r", ["Counterspell"]),
    ("c:u", ["Counterspell", "Delver of Secrets // Insectile Aberration", "Niv-Mizzet, Parun"]),
    ("c=u", ["Counterspell", "Delver of Secrets // Insectile Aberration"]),
    ("c:izzet", ["Niv-Mizzet, Parun"]),
    ("c:m", ["Niv-Mizzet, Parun"]),
    ("c:c", ["Sol Ring"]),
    ("-c:c", ["Counterspell", "Delver of Secrets // Insectile Aberration", "Lightning Bolt", "Mystery Card", "Niv-Mizzet, Parun"]),
    ("c=2", ["Niv-Mizzet, Parun"]),
    ("id<=u", ["Counterspell", "Delver of Secrets // Insectile Aberration", "Sol Ring"]),
    ("id:esper", ["Counterspell", "Delver of Secrets // Insectile Aberration", "Sol Ring"]),
    ("mv>=2", ["Counterspell", "Niv-Mizzet, Parun"]),
    ("pow>=5", ["Niv-Mizzet, Parun"]),
    ("m:UU", ["Counterspell", "Niv-Mizzet, Parun"]),
    ("m:{R}{R}", ["Niv-Mizzet, Parun"]),
    ("r>=rare", ["Mystery Card", "Niv-Mizzet, Parun"]),
    ("s:isd", ["Delver of Secrets // Insectile Aberration"]),
    ("is:foil", ["Lightning Bolt", "Niv-Mizzet, Parun"]),
    ("is:foil owner:me", ["Lightning Bolt"]),
    ("-owner:me", ["Niv-Mizzet, Parun"]),
    ("owner:alex", ["Niv-Mizzet, Parun"]),
    ("price>10", ["Lightning Bolt"]),
    ("usd<1", ["Delver of Secrets // Insectile Aberration"]),
    ("f:vintage", ["Sol Ring"]),
    ("f:modern t:instant", ["Counterspell", "Lightning Bolt"]),
    ("lang:german", ["Counterspell"]),
    ("cond:lp", ["Lightning Bolt"]),
    ("kw:flying", ["Delver of Secrets // Insectile Aberration", "Niv-Mizzet, Parun"]),
    ('o:"draw a card"', ["Niv-Mizzet, Parun"]),
    ('o:"~ deals 3"', ["Lightning Bolt"]),
    ("(c:r or c:u) t:instant", ["Counterspell", "Lightning Bolt"]),
    ("-(t:instant or t:creature)", ["Mystery Card", "Sol Ring"]),
    ("is:dfc", ["Delver of Secrets // Insectile Aberration"]),
    ("is:unknown", ["Mystery Card"]),
    ("qty>=3", ["Delver of Secrets // Insectile Aberration", "Lightning Bolt"]),
    ("year<2010", ["Lightning Bolt"]),
])
def test_queries(conn, q, expected):
    assert names(conn, q) == sorted(expected)


@pytest.mark.parametrize("q", ["foo:bar", "c:xyz", "r:legendary", "(t:instant", "mv>abc", "is:shiny"])
def test_bad_queries(conn, q):
    with pytest.raises(search.SearchError):
        search.run(conn, q)


def test_sql_injection_is_inert(conn):
    assert names(conn, "\"'; DROP TABLE users; --\"") == []
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2


def test_price_sort(conn):
    rows, total, cards = search.run(conn, "owner:me", me="max", sort="price")
    assert rows[0]["display_name"] == "Lightning Bolt" and rows[0]["finish"] == "foil"
    assert total == 6 and cards == 12
