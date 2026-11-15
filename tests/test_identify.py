import csv
import urllib.error

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import capture, identify  # noqa: E402

FRONT = {"player": "STEVE NICOSIA", "team": "Pirates", "position": "CATCHER"}
BACK = {"player": "STEVE NICOSIA", "team": "PIRATES\u2014CATCHER", "card_number": "371", "year": "\u00a9 1981",
        "brand": "FLEER CORP., PHILA. PA"}


def test_readings_are_tidied_into_a_code():
    row = identify.identity(FRONT, BACK)
    assert row == {"card_code": "1981-FLEER-371-NICOSIA", "year": "1981", "brand": "FLEER", "card_number": "371",
                   "player": "STEVE NICOSIA", "team": "Pirates", "player_position": "Catcher",
                   "identify_note": ""}

    # the back has the team in plain type; the script on the front is easily misread
    assert identify.identity(FRONT | {"team": "Meto"}, BACK | {"team": "METS-PITCHER"})["team"] == "Mets"
    assert identify.identity(FRONT | {"position": "FIRST BASE DH"}, BACK)["player_position"] == (
        "First Base DH")
    assert identify.card_code("1989", "UPPER DECK", "1", "KEN GRIFFEY JR.") == "1989-UPPERDECK-1-GRIFFEY"
    assert identify.card_code("1989", "UPPER DECK", "", "KEN GRIFFEY JR.") == ""


def test_names_of_the_two_sides_are_compared():
    # a different first name is noted; the surname, which the code holds, is the same
    row = identify.identity(FRONT | {"player": "WILLY MONTANEZ"}, BACK | {"player": "WILLIE MONTANEZ"})
    assert row["card_code"] == "1981-FLEER-371-MONTANEZ" and "WILLIE MONTANEZ" in row["identify_note"]

    # the fuller name is kept
    assert identify.identity(FRONT | {"player": "MUMPHREY"}, BACK | {"player": "JERRY MUMPHREY"})["player"] == (
        "JERRY MUMPHREY")

    # a different surname means that one side was misread: no code
    row = identify.identity(FRONT | {"player": "ROSS GRIMSLEY"}, BACK | {"player": "ROSS GRIMSLY"})
    assert row["card_code"] == "" and "differs" in row["identify_note"]


def test_what_cannot_be_read_leaves_the_card_without_a_code():
    row = identify.identity(FRONT, BACK | {"card_number": ".250", "year": ""})
    assert row["card_code"] == "" and row["card_number"] == ""
    assert row["identify_note"] == "no year could be read; no card number could be read"


def make_library(tmp_path, cards=2):
    library = tmp_path / "library"
    folder = tmp_path / "scans"
    folder.mkdir()
    for number in range(1, cards + 1):
        for suffix in ("", "_b"):
            image = Image.new("RGB", (750, 1050), (200, 40, 40))
            image.save(folder / f"box_{number:04d}{suffix}.jpg", dpi=(300, 300))
    capture.import_folder(folder, library, "box01")
    return library, folder


def read_catalogue(library):
    with open(library / capture.CATALOGUE_FILE, newline="") as f:
        return list(csv.DictReader(f))


def fake_model(monkeypatch, upright_rotation=270):
    """Stands in for the model server: knows which way up a back is by its size, and reads every card the same."""
    questions = []

    def ask(images, prompt, schema, url, model):
        questions.append(prompt)
        if prompt == identify.UPRIGHT_PROMPT:
            # the backs are stored in portrait; turned by 90 or 270 degrees they are landscape, and
            # the pretend text is the right way up in the one that the test names
            first, second = images
            wanted_landscape = upright_rotation in (90, 270)
            if (second.width > second.height) == wanted_landscape and (first.width > first.height) != wanted_landscape:
                return {"upright": "second"}
            return {"upright": "first"}
        if prompt == identify.BACK_PROMPT:
            assert images[0].width > images[0].height   # the back is read turned to landscape
            return BACK
        return FRONT

    monkeypatch.setattr(identify, "_ask", ask)
    return questions


def test_library_is_identified_and_stays_usable_for_scanning(tmp_path, monkeypatch):
    library, folder = make_library(tmp_path)
    questions = fake_model(monkeypatch)
    identify.main(["--library", str(library)])

    rows = read_catalogue(library)
    assert [row["card_code"] for row in rows] == ["1981-FLEER-371-NICOSIA"] * 2
    # the scan columns are kept, among them the card's position in its batch
    assert (rows[1]["card_id"], rows[1]["status"], rows[1]["position"]) == ("box01-0002", "ok", "2")
    assert rows[1]["player_position"] == "Catcher"
    # per card: three comparisons to find the way up of the back, and one question per side
    assert questions.count(identify.UPRIGHT_PROMPT) == 6
    assert questions.count(identify.FRONT_PROMPT) == questions.count(identify.BACK_PROMPT) == 2

    # cards that were identified are not read again, unless asked for
    questions.clear()
    identify.main(["--library", str(library)])
    assert questions == []
    identify.main(["--library", str(library), "--redo", "--back_rotation", "270", "--workers", "1"])
    assert questions.count(identify.UPRIGHT_PROMPT) == 0 and len(questions) == 4

    # cards that are scanned later line up with the wider catalogue, and only they are read
    capture.import_folder(folder, library, "box01")
    rows = read_catalogue(library)
    assert [row["card_id"] for row in rows][2:] == ["box01-0003", "box01-0004"]
    assert rows[2]["card_code"] == "" and rows[2]["front_file"].endswith("box01-0003_front.jpg")
    questions.clear()
    identify.main(["--library", str(library), "--back_rotation", "270"])
    assert len(questions) == 4
    assert all(row["card_code"] for row in read_catalogue(library))


def test_problems_are_reported_plainly(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="scan or import cards first"):
        identify.main(["--library", str(tmp_path)])

    library, _ = make_library(tmp_path, cards=1)
    before = (library / capture.CATALOGUE_FILE).read_text()

    def unreachable(*args):
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(identify, "_ask", unreachable)
    with pytest.raises(SystemExit, match="could not be reached"):
        identify.main(["--library", str(library)])
    assert (library / capture.CATALOGUE_FILE).read_text() == before

    # an answer that is not what was asked for marks the card instead of stopping the run
    monkeypatch.setattr(identify, "_ask", lambda *args: {"unexpected": "answer"})
    identify.main(["--library", str(library)])
    (row,) = read_catalogue(library)
    assert row["card_code"] == "" and row["identify_note"]
