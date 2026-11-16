import csv

import pytest

pytest.importorskip("cv2")

from card_grading import backup, capture, prices  # noqa: E402

JACKSON = {"card_id": "box01-0001", "batch": "box01", "position": "1", "card_code": "1981-FLEER-650-JACKSON",
           "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON"}
PRODUCT = {"status": "success", "product-name": "Reggie Jackson #650", "console-name": "Baseball Cards 1981 Fleer",
           "loose-price": 199, "graded-price": 1861, "manual-only-price": 11000}


def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    columns = list(dict.fromkeys(column for row in rows for column in row))
    capture.write_catalogue(library / "cards.csv", columns, rows)
    return library


def catalogue(library):
    with open(library / "cards.csv", newline="") as f:
        return list(csv.DictReader(f))


def test_the_search_and_the_match():
    assert prices.query_for(JACKSON) == "1981 Fleer Reggie Jackson #650"
    assert prices.is_match(JACKSON, PRODUCT)
    # the search answers with its best match, also when that is another card
    assert not prices.is_match(JACKSON, PRODUCT | {"product-name": "Reggie Jackson #79"})
    assert not prices.is_match(JACKSON, PRODUCT | {"console-name": "Baseball Cards 1981 Donruss"})
    assert not prices.is_match(JACKSON, PRODUCT | {"console-name": "Baseball Cards 1982 Fleer"})
    assert not prices.is_match(JACKSON, PRODUCT | {"product-name": "Checklist #650"})


def test_prices_are_looked_up_once_per_distinct_card(tmp_path):
    rows = [JACKSON, JACKSON | {"card_id": "box01-0002", "position": "2"},
            {"card_id": "box01-0003", "batch": "box01", "position": "3", "card_code": ""},
            JACKSON | {"card_id": "box01-0004", "position": "4", "card_code": "1981-FLEER-1-NOBODY", "card_number": "1",
                       "player": "NOBODY"}]
    library = make_library(tmp_path, rows)
    asked = []

    def fetch(query, token):
        asked.append((query, token))
        return PRODUCT if "Jackson" in query else None

    assert prices.price_library(library, token="secret", fetch=fetch, pause=0) == (2, 1)
    assert asked == [("1981 Fleer Reggie Jackson #650", "secret"), ("1981 Fleer Nobody #1", "secret")]
    first, second, unread, unknown = catalogue(library)
    assert (first["price_ungraded"], first["price_psa9"], first["price_psa10"]) == ("1.99", "18.61", "110.00")
    assert second["price_psa10"] == "110.00" and "Reggie Jackson #650" in second["price_product"]
    assert unread["priced_at"] == "" and unknown["price_note"] == prices.NOTE_NO_MATCH
    assert prices.grading_gain(first, fee=25) == pytest.approx(83.01)
    assert prices.grading_gain(unknown, fee=25) is None

    # recent prices are not looked up again, unless asked
    assert prices.price_library(library, token="secret", fetch=fetch, pause=0) == (0, 0)
    assert prices.price_library(library, token="secret", fetch=fetch, pause=0, redo=True) == (2, 1)


def test_what_was_looked_up_is_kept_when_the_service_fails(tmp_path):
    library = make_library(tmp_path, [JACKSON, JACKSON | {"card_id": "box01-0002", "card_code": "1981-FLEER-6-CARLTON",
                                                           "card_number": "6", "player": "STEVE CARLTON"}])

    def fetch(query, token):
        if "Carlton" in query:
            raise prices.PriceError("too many calls")
        return PRODUCT

    with pytest.raises(prices.PriceError, match="after 1 of 2"):
        prices.price_library(library, token="secret", fetch=fetch, pause=0)
    assert [row["price_psa10"] for row in catalogue(library)] == ["110.00", ""]


def test_a_token_is_needed(tmp_path, monkeypatch):
    monkeypatch.delenv(prices.TOKEN_VARIABLE, raising=False)
    with pytest.raises(prices.PriceError, match=prices.TOKEN_VARIABLE):
        prices.price_library(make_library(tmp_path, [JACKSON]))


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
