import csv

import pytest

pytest.importorskip("cv2")

from card_grading import backup, capture, prices  # noqa: E402

JACKSON = {"card_id": "box01-0001", "batch": "box01", "position": "1", "card_code": "1981-FLEER-650-JACKSON",
           "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON"}

def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    columns = list(dict.fromkeys(column for row in rows for column in row))
    capture.write_catalogue(library / "cards.csv", columns, rows)
    return library


def catalogue(library):
    with open(library / "cards.csv", newline="") as f:
        return list(csv.DictReader(f))


def test_the_prices_come_from_the_price_guide(tmp_path):
    carlton = JACKSON | {"card_id": "box01-0002", "card_code": "1981-FLEER-6-CARLTON", "card_number": "6",
                         "player": "STEVE CARLTON"}
    topps = JACKSON | {"card_id": "box01-0003", "card_code": "1981-TOPPS-400-JACKSON", "brand": "TOPPS",
                       "card_number": "400"}
    both = JACKSON | {"card_id": "box01-0004", "card_code": "1981-FLEER-79-JACKSON", "card_number": "79"}
    by_hand = JACKSON | {"card_id": "box01-0005", "card_code": "1981-FLEER-1-ROSE", "card_number": "1",
                         "player": "PETE ROSE", "price_psa10": "999.00", "price_product": prices.BY_HAND}
    library = make_library(tmp_path, [JACKSON, carlton, topps, both, by_hand])
    assert prices.load_guide(library) == []   # a library without a guide gets an empty one
    (library / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa9,price_psa10,source,as_of\n"
        "1981,Fleer,650,REGGIE JACKSON,2,19,$148,a top 20,2026-11-12\n"
        "1981,Fleer,79,REGGIE JACKSON (BATTING),,,350,,\n"
        "1981,Fleer,79,REGGIE JACKSON (PORTRAIT),,,175,,\n"
        "1981,Fleer,1,PETE ROSE,,,150,,\n")
    said = []
    assert prices.price_library(library, say=said.append) == (4, 2)
    jackson, common, uncovered, variations, own = catalogue(library)
    assert (jackson["price_ungraded"], jackson["price_psa9"], jackson["price_psa10"]) == ("2.00", "19.00", "148.00")
    assert jackson["price_product"] == "price guide: REGGIE JACKSON #650 (a top 20, 2026-11-12)"
    assert common["price_note"] == prices.NOTE_COMMON and common["price_psa10"] == ""
    assert uncovered["price_note"] == prices.NOTE_NO_GUIDE
    assert variations["price_psa10"] == "175.00" and "2 variations" in variations["price_note"]
    assert own["price_psa10"] == "999.00"   # what was typed in is kept
    assert said[-1] == "The price guide (price_guide.csv) does not cover: 1981 Topps"
    assert prices.grading_gain(jackson, fee=25) == pytest.approx(121.0)
    assert prices.grading_gain(common, fee=25) is None
    assert prices.price_library(library, redo=True)[0] == 5
    assert catalogue(library)[4]["price_psa10"] == "150.00"


def test_backup_copies_what_is_new(tmp_path):
    library = make_library(tmp_path, [JACKSON])
    (library / "images" / "box01").mkdir(parents=True)
    (library / "images" / "box01" / "box01-0001_front.jpg").write_bytes(b"front")
    (library / "training_data").mkdir()
    (library / "training_data" / "PSA9_box01-0001.jpg").write_bytes(b"copy")
    destination = tmp_path / "disk"
    destination.mkdir()
    assert backup.back_up(library, destination) == (2, 2)
    copy = destination / "library"
    assert (copy / "images/box01/box01-0001_front.jpg").read_bytes() == b"front"
    assert not (copy / "training_data").exists()
    assert len(list((copy / "catalogues").glob("cards-*.csv"))) == 1
    assert backup.back_up(library, destination)[0] == 0   # nothing has changed

    with pytest.raises(backup.BackupError):
        backup.back_up(library, library)
    with pytest.raises(backup.BackupError):
        backup.back_up(library, tmp_path / "nowhere")
