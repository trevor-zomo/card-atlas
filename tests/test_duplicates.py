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


def test_import_reviews_lossless_crops_and_fingerprints_each_final_front_before_locking(tmp_path, monkeypatch):
    library = tmp_path / "library"
    source, blank = tmp_path / "card.png", tmp_path / "blank.png"
    picture_card(3).save(source)
    Image.new("RGB", (750, 1050), BORDER).save(blank)
    scans = [capture.CardScan(p, blank) for p in (source, source, blank)]
    fingerprint = duplicates.fingerprint
    observed = []

    def review(loaded, swaps, mispaired):
        assert not any(swaps) and mispaired is None
        for pair in loaded:
            for page in pair:
                with Image.open(page.path) as image:
                    assert image.format == "TIFF"
        observed.append("review")
        return {}

    def record(image):
        observed.append(image.format)
        return fingerprint(image)

    lock = capture.catalogue_lock

    def before_lock(root):
        assert observed == ["review", "JPEG", "JPEG", "JPEG"]
        return lock(root)

    monkeypatch.setattr(capture, "catalogue_lock", before_lock)
    monkeypatch.setattr(duplicates, "fingerprint", record)
    rows = capture.import_cards(scans, library, "box", dpi=300, preserve_sides=True,
                                turned_sides=("front",), on_check=review)
    assert observed == ["review", "JPEG", "JPEG", "JPEG"]
    assert rows[1]["same_as"] == rows[0]["card_id"]
    assert rows[2]["fingerprint"] == ""
    for row in rows:
        with Image.open(library / row["front_file"]) as image:
            assert fingerprint(image) == row["fingerprint"]


@pytest.mark.parametrize("cancel", [True, False])
def test_failure_before_publishing_leaves_only_the_input(tmp_path, monkeypatch, cancel):
    source, library = tmp_path / "scan.png", tmp_path / "library"
    picture_card(1).save(source)
    original = source.read_bytes()
    stop = threading.Event()
    save = Image.Image.save

    def interrupt(image, path, *args, **kwargs):
        if path.suffix == ".jpg":
            if not cancel:
                raise OSError("No room for JPEG")
            stop.set()
        return save(image, path, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", interrupt)
    with pytest.raises(capture.CaptureError if cancel else OSError, match="Import was stopped|No room for JPEG"):
        capture.import_cards([capture.CardScan(source, None)], library, "box", dpi=300, stop_event=stop)
    assert source.read_bytes() == original
    assert not (library / "images").exists() and not (library / "cards.csv").exists()


def test_the_codes_of_cards_go_before_their_fingerprints():
    rows = [{"card_id": "a", "card_code": "1981-FLEER-6-CARLTON"},
            {"card_id": "b", "card_code": "1981-FLEER-6-CARLTON", "same_as": ""},
            {"card_id": "c", "card_code": "1981-FLEER-650-JACKSON", "same_as": "a", "duplicate": "rescan"},
            {"card_id": "d", "card_code": "", "same_as": "a", "duplicate": "copy"},
            {"card_id": "e", "card_code": "1981-FLEER-6-CARLTON", "same_as": "b", "duplicate": "rescan"}]
    duplicates.mark_same_codes(rows)
    # (what was decided of a card stays when it names a card of the same code: "e" is a second scan of the copy "b")
    assert [row.get("same_as", "") for row in rows] == ["", "a", "", "a", "b"]
    # a card that turned out to be another card is no duplicate; one that could not be read stays what it was
    assert [row.get("duplicate", "") for row in rows] == ["", "", "", "copy", "rescan"]


def test_an_unread_rescan_is_held_again_when_its_original_has_a_different_identity():
    rows = [{"card_id": "a", "scanned_at": "first", "card_code": "1981-FLEER-6-CARLTON"},
            {"card_id": "b", "card_code": "", "duplicate": "rescan", "same_as": "a"}]
    assert duplicates.mark_same_codes(rows) == {"a", "b"}
    assert duplicates.pending(rows[1]) and not rows[1]["same_as"]
    assert (rows[1]["rescan_target"], rows[1]["rescan_stamp"]) == ("a", "first")
    assert not duplicates.mark_same_codes(rows)


@pytest.mark.parametrize("changed", ["x", "5", '["box01-0001"]'])
def test_a_note_of_what_moved_that_somebody_changed_in_the_file_is_dropped(changed):
    rows = [{"card_id": "box01-0001", "own_grade": "9"}, {"card_id": "box01-0002", duplicates.MOVED_COLUMN: changed}]
    duplicates.take_back(rows)
    assert rows == [{"card_id": "box01-0001", "own_grade": "9"}, {"card_id": "box01-0002", duplicates.MOVED_COLUMN: ""}]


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


def test_a_rescan_is_decided_in_the_app(tmp_path, serve_library):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "one", [picture_card(1), picture_card(1, shift=4)])
    with serve_library(library) as (_, base):
        url = f"{base}/api/card/box01-0002"

        def post(body):
            with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode())) as response:
                return json.load(response)
        assert post({"duplicate": "rescan", "own_grade": "8"})["duplicate"] == "rescan"
        with pytest.raises(urllib.error.HTTPError):
            post({"duplicate": "twin"})
    rows = list(catalogue(library).values())
    assert rows[1]["duplicate"] == "rescan"
    assert [row["card_id"] for row in app.same_card(rows)["box01-0001"]] == ["box01-0001", "box01-0002"]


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


def test_cards_are_compared_again_when_fingerprints_have_changed(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "scans", [picture_card(1), picture_card(2), picture_card(1, shift=3)])
    rows = list(catalogue(library).values())
    assert [row["same_as"] for row in rows] == ["", "", "box01-0001"]

    # the first card gets another front: the third no longer looks like it, but the second does
    picture_card(2, shift=2).save(library / rows[0]["front_file"])
    rows[0]["fingerprint"] = ""
    assert duplicates.mark_look_alikes(library, rows, again=True) == 1
    assert [row["same_as"] for row in rows] == ["", "box01-0001", ""]

    # what you have decided about is left alone
    rows[1]["duplicate"] = "copy"
    picture_card(3).save(library / rows[0]["front_file"])
    rows[0]["fingerprint"] = ""
    assert duplicates.mark_look_alikes(library, rows, again=True) == 0
    assert rows[1]["same_as"] == "box01-0001"


def second_look(codes, start=1, load="2026-11-18T10:00:00", marked=False):
    return [{"card_id": f"box01-{start + place:04d}", "batch": "box01", "scanned_at": load,
             "position": str(start + place), "card_code": code, "second_look": "yes" if marked else ""}
            for place, code in enumerate(codes)]


def test_a_second_look_is_joined_to_the_card_that_it_is_a_scan_of():
    first = second_look(["A", "B", "C", "C", "C", "D", "E", "F"])
    # the whole load went through again in order: a copy is the one that lay there, also when copies lie side by side
    again = second_look(["A", "B", "C", "C", "C", "D", "E", "F"], start=9, load="2026-11-18T11:00:00", marked=True)
    joined = duplicates.join_second_looks(again, first + again)
    assert [joined[row["card_id"]] for row in again] == [(f"box01-{place:04d}", True) for place in range(1, 9)]
    # ... or the other way round, as a stack that is turned over goes through
    turned = second_look(["F", "E", "D", "C", "C", "C", "B", "A"], start=9, load="2026-11-18T11:00:00", marked=True)
    joined = duplicates.join_second_looks(turned, first + turned)
    assert [joined[row["card_id"]][0][-1] for row in turned] == list("87654321")
    assert all(sure for _, sure in joined.values())

    # a few cards in any order: a card of which there is one is that card; of several copies it is the one whose
    # borders are nearest, and that is only sure when the next copy is clearly further
    few = second_look(["E", "C", "Z"], start=9, load="2026-11-18T11:00:00", marked=True)
    far = {"box01-0003": 0.31, "box01-0004": 0.04, "box01-0005": 0.22}
    joined = duplicates.join_second_looks(few, first + few, lambda row, earlier: far[earlier["card_id"]])
    assert joined == {"box01-0009": ("box01-0007", True), "box01-0010": ("box01-0004", True)}   # "Z" is a new card
    far["box01-0005"] = 0.07
    assert duplicates.join_second_looks(few, first + few, lambda row, earlier: far[earlier["card_id"]])[
        "box01-0010"] == ("box01-0004", False)
    # a card that has a second scan can be looked at once more (it went in the same way round the second time) ...
    first[6] |= {"same_as": "box01-0001", "duplicate": "rescan", "card_code": "A"}
    late = second_look(["A", "A"], 9, marked=True)
    # ... but two cards of one second look are not both scans of the one card that the library holds
    assert duplicates.join_second_looks(late, [first[0], first[6], *late]) == {"box01-0009": ("box01-0001", True)}
