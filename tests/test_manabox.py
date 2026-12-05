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
