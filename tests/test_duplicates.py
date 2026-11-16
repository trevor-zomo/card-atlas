import csv
import json
import threading
import urllib.request

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, capture, duplicates  # noqa: E402

BORDER = (245, 245, 238)


def picture_card(seed, shift=0):
    """A card with a picture of its own: blocks of colour that depend on ``seed``.

    ``shift`` moves the picture a little, as a second scan of the same card does.
    """
    blocks = np.random.default_rng(seed).integers(0, 256, (7, 5, 3), dtype=np.uint8)
    picture = Image.fromarray(blocks).resize((670, 970), Image.Resampling.BICUBIC)
    card = Image.new("RGB", (750, 1050), BORDER)
    card.paste(picture, (40 + shift, 40 + shift))
    return card


def add_cards(tmp_path, library, name, cards):
    scans = tmp_path / name
    scans.mkdir()
    for number, card in enumerate(cards, start=1):
        card.save(scans / f"card{number}.jpg", dpi=(300, 300))
    return capture.import_folder(scans, library, "box01", single_sided=True)


def catalogue(library):
    with open(library / "cards.csv", newline="") as f:
        return {row["card_id"]: row for row in csv.DictReader(f)}


def test_a_fingerprint_does_not_depend_on_how_the_card_lies():
    card = picture_card(1)
    print_ = duplicates.fingerprint(card)
    assert len(print_) == 64
    for rotation in (90, 180, 270):
        assert duplicates.distance(print_, duplicates.fingerprint(card.rotate(rotation, expand=True))) <= 8
    assert duplicates.distance(print_, duplicates.fingerprint(picture_card(1, shift=6))) <= duplicates.MAX_DISTANCE
    assert duplicates.distance(print_, duplicates.fingerprint(picture_card(2))) > duplicates.MAX_DISTANCE
    assert duplicates.fingerprint(Image.new("RGB", (750, 1050), BORDER)) == ""


def test_a_card_that_is_scanned_again_is_noted(tmp_path):
    library = tmp_path / "library"
    first = add_cards(tmp_path, library, "one", [picture_card(1), picture_card(2)])
    assert [row.get("same_as", "") for row in first] == ["", ""]
    second = add_cards(tmp_path, library, "two", [picture_card(3), picture_card(1, shift=5).rotate(180)])
    assert [row.get("same_as", "") for row in second] == ["", "box01-0001"]
    third = add_cards(tmp_path, library, "three", [picture_card(1, shift=-4)])
    assert third[0]["same_as"] == "box01-0001"   # the earliest of them, not the rescan
    rows = catalogue(library)
    assert all(len(row["fingerprint"]) == 64 for row in rows.values())
    assert rows["box01-0004"]["same_as"] == "box01-0001" and rows["box01-0002"]["same_as"] == ""


def test_a_library_from_before_gets_its_fingerprints_with_the_next_scan(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "one", [picture_card(1), picture_card(1, shift=3)])
    rows = list(catalogue(library).values())
    for row in rows:   # as a catalogue was before it had these columns
        for column in duplicates.DUPLICATE_COLUMNS:
            del row[column]
    capture.write_catalogue(library / "cards.csv", list(rows[0]), rows)
    add_cards(tmp_path, library, "two", [picture_card(2)])
    assert [row["same_as"] for row in catalogue(library).values()] == ["", "box01-0001", ""]


def test_the_codes_of_cards_go_before_their_fingerprints():
    rows = [{"card_id": "a", "card_code": "1981-FLEER-6-CARLTON"},
            {"card_id": "b", "card_code": "1981-FLEER-6-CARLTON", "same_as": ""},
            {"card_id": "c", "card_code": "1981-FLEER-650-JACKSON", "same_as": "a", "duplicate": "rescan"},
            {"card_id": "d", "card_code": "", "same_as": "a", "duplicate": "copy"},
            {"card_id": "e", "card_code": "1981-FLEER-6-CARLTON", "same_as": "b", "duplicate": "rescan"}]
    duplicates.mark_same_codes(rows)
    assert [row.get("same_as", "") for row in rows] == ["", "a", "", "a", "a"]
    # a card that turned out to be another card is no duplicate; one that could not be read stays what it was
    assert [row.get("duplicate", "") for row in rows] == ["", "", "", "copy", "rescan"]


def test_the_scan_is_kept_before_an_image_is_turned(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "one", [picture_card(1)])
    file = "images/box01/box01-0001_front.jpg"
    scanned = (library / file).read_bytes()
    card_app = app.CardApp(library)
    card_app.rotate_card("box01-0001", "front", 90)
    card_app.rotate_card("box01-0001", "front", 90)
    assert (library / file).read_bytes() != scanned
    assert (library / "originals/box01/box01-0001_front.jpg").read_bytes() == scanned


def test_a_rescan_is_decided_in_the_app_and_left_out_of_training(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "one", [picture_card(1), picture_card(1, shift=4)])
    server = app.make_server(library, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/card/box01-0002"

        def post(body):
            with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode())) as response:
                return json.load(response)
        assert post({"duplicate": "rescan", "own_grade": "8"})["duplicate"] == "rescan"
        with pytest.raises(urllib.error.HTTPError):
            post({"duplicate": "twin"})
    finally:
        server.shutdown()
        server.server_close()
    rows = list(catalogue(library).values())
    rows[0]["own_grade"] = "9"
    assert app.export_training_data(library, rows)[9] == 1
    assert [path.name for path in (library / "training_data").rglob("*.jpg")] == ["PSA9_box01-0001.jpg"]


def test_look_alikes_are_decided_together(tmp_path):
    library = tmp_path / "library"
    cards = [picture_card(1), picture_card(2), picture_card(1, shift=4), picture_card(2, shift=3)]
    add_cards(tmp_path, library, "one", cards)
    card_app = app.CardApp(library)
    answer = card_app.decide_duplicates({"card_ids": ["box01-0001", "box01-0003", "box01-0004"], "duplicate": "rescan"})
    assert answer == {"changed": 2}   # the first card is no look-alike
    assert [row["duplicate"] for row in catalogue(library).values()] == ["", "", "rescan", "rescan"]
    assert all("fingerprint" not in card for card in card_app.state()["cards"])
    with pytest.raises(app.ApiError):
        card_app.decide_duplicates({"card_ids": [], "duplicate": "rescan"})
