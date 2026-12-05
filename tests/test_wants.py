from app import wants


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
