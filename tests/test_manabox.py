from pathlib import Path

import pytest

from app import manabox

CSV = (Path(__file__).parent / "fixtures" / "manabox.csv").read_bytes()


def test_parse_manabox_export():
    parsed = manabox.parse(CSV)
    assert len(parsed.items) == 6
    assert parsed.total_cards == 12
    bolt_foil = parsed.items[1]
    assert bolt_foil["finish"] == "foil"
    assert bolt_foil["condition"] == "light_played"
    assert parsed.items[2]["language"] == "de"
    assert parsed.items[3]["name"] == "Delver of Secrets // Insectile Aberration"
    assert parsed.items[5]["scryfall_id"] is None


def test_semicolon_and_bom():
    data = "﻿Name;Quantity;Foil\nSol Ring;2;foil\n".encode("utf-8")
    parsed = manabox.parse(data)
    assert parsed.items[0]["quantity"] == 2 and parsed.items[0]["finish"] == "foil"


def test_rejects_non_collection():
    with pytest.raises(manabox.CsvError):
        manabox.parse(b"foo,bar\n1,2\n")


def test_upload_can_add_or_replace(client):
    from app import db

    def upload(text, **data):
        return client.post("/upload", data=data, files={"file": ("c.csv", text.encode(), "text/csv")}).text

    def rows():
        with db.session() as conn:
            return sorted(tuple(r) for r in conn.execute(
                "SELECT name, finish, condition, language, quantity FROM collection_items WHERE user_id = 1"))

    head = "Name,Set code,Collector number,Foil,Quantity,Condition,Language,Scryfall ID\n"
    client.post("/setup", data={"username": "max", "password": "secret123"})
    assert "Overwrite it" not in client.get("/upload").text  # nothing to overwrite yet
    upload(head + "Sol Ring,c21,263,normal,2,near_mint,en,id-1\nIsland,,,normal,3,near_mint,en,\n", mode="add")
    assert "Overwrite it" in client.get("/upload").text

    page = upload(head + "Sol Ring,c21,263,normal,1,near_mint,en,id-1\n"   # same copy: summed
                  "Sol Ring,c21,263,foil,1,near_mint,en,id-1\n"            # other finish, condition, language
                  "Sol Ring,c21,263,normal,1,played,en,id-1\n"
                  "Sol Ring,c21,263,normal,1,near_mint,de,id-1\n"
                  "island,,,normal,4,near_mint,en,\n", mode="add")        # no Scryfall ID: matched by name
    assert "Added 8 cards. Your collection now has 13." in page
    added = [("Island", "nonfoil", "near_mint", "en", 7), ("Sol Ring", "foil", "near_mint", "en", 1),
             ("Sol Ring", "nonfoil", "near_mint", "de", 1), ("Sol Ring", "nonfoil", "near_mint", "en", 3),
             ("Sol Ring", "nonfoil", "played", "en", 1)]
    assert rows() == added

    # A missing choice or an unreadable file changes nothing.
    assert "Choose whether" in upload(head + "Opt,xln,65,normal,1,near_mint,en,id-2\n")
    upload("foo,bar\n1,2\n", mode="replace")
    assert rows() == added

    upload(head + "Opt,xln,65,normal,1,near_mint,en,id-2\n", mode="replace")
    assert rows() == [("Opt", "nonfoil", "near_mint", "en", 1)]
