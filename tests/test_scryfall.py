import gzip
import json

from app import scryfall

CARDS = [{"object": "card", "id": "a"}, {"object": "card", "id": "b"}]


def _read(path):
    with scryfall.open_bulk_file(path) as fh:
        return [c["id"] for c in scryfall.iter_bulk_cards(fh)]


def test_reads_json_array(tmp_path):
    path = tmp_path / "cards.json"
    path.write_text(json.dumps(CARDS))
    assert _read(path) == ["a", "b"]


def test_reads_gzipped_json_lines(tmp_path):
    path = tmp_path / "cards.jsonl.gz"
    with gzip.open(path, "wt") as fh:
        fh.write("\n".join(json.dumps(c) for c in CARDS) + "\n")
    assert _read(path) == ["a", "b"]
