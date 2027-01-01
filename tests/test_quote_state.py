"""A guide ladder belongs to one identity and can never become an owner quote by implication."""

import pytest
from PIL import Image

from card_grading import activity, app, capture, identify, prices, sets

FIRST = dict(year="1982", brand="TEST", card_number="20", player="ALEX SMITH")
SECOND = FIRST | dict(card_number="30", player="LEE PARKER")
CODE = identify.card_code(*(FIRST[k] for k in identify.CODE_FIELDS))


def sample(**extra):
    return FIRST | dict(card_id="a", batch="box", status="ok", card_code=CODE, read_by="device", own_grade="9",
                        category="Favorites", value="11.20", note="signed", triage="pass") | extra


def saved(library):
    return app.read_catalogue(library)[1][0]


LISTINGS = ["Alex Smith #20|4|160", "Alex Smith [Blue] #20|22|280", "Lee Parker #30|1.75|15"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    sets.add_set(tmp_path, "1982", "Test", LISTINGS, "fixture")
    app.write_catalogue(tmp_path, [], [sample()])
    assert prices.price_library(tmp_path) == (1, 1)
    service = app.CardApp(tmp_path)
    yield service
    service.close()


@pytest.fixture
def duplex(tmp_path, monkeypatch, csv_mirror):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    # Start with a valid quote before importing the checklist. A new read
    # that already contradicts a loaded checklist must be refused outright.
    guide = tmp_path / "source"
    sets.add_set(guide, "1982", "Test", LISTINGS, "fixture")
    (tmp_path / prices.GUIDE_FILE).write_bytes((guide / prices.GUIDE_FILE).read_bytes())
    Image.new("RGB", (160, 220), "navy").save(tmp_path / "front.png")
    Image.new("RGB", (160, 220), "tan").save(tmp_path / "back.png")
    app.write_catalogue(tmp_path, [], [sample(front_file="front.png", back_file="back.png")])
    assert prices.price_library(tmp_path) == (1, 1)
    assert saved(tmp_path)["price_ungraded"] == "4.00"
    service = app.CardApp(tmp_path)
    yield service
    service.close()


@pytest.mark.parametrize("other", ["RICK SMITH", "ALEN SMITH", "ALEX SMITH JR.", "SMITH LEE"])
def test_incompatible_read_does_not_transfer_the_existing_quote(duplex, other):
    sets.add_set(duplex.library, "1982", "Test", LISTINGS, "fixture")
    before = saved(duplex.library)
    evidence = dict(front=other, back=other, number="20", warning="", sure=True, twin=False)
    with pytest.raises(app.ApiError) as err:
        duplex.device_read_card("a", FIRST | dict(player=other, evidence=evidence))
    assert err.value.status == 409
    row = saved(duplex.library)
    assert row["player"] == FIRST["player"] and row["card_code"] == CODE
    # The unchanged stored identity still matches its own quote.
    assert row == before and "ALEX SMITH" in row["price_product"] and row["price_ungraded"] == "4.00"


@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize("field", ["price_ungraded", "price_psa8", "price_psa9"])
def test_hand_edit_keeps_only_entered_amounts_even_during_a_correction(client, together, field):
    before = saved(client.library)
    assert before["price_dearest"] == "22.00" and before["price_psa9"] == "160.00"
    if together:
        client.update_card("a", SECOND | {field: "1.01"})
    else:
        client.update_card("a", {field: "1.01"})
        client.update_card("a", SECOND)
    assert prices.price_library(client.library) == (0, 0)
    row = saved(client.library)
    assert row["price_product"] == prices.BY_HAND and row["priced_at"] and not row["price_note"]
    assert not row["price_dearest"]
    assert {key: row[key] for key in prices.PRICE_FIELDS if row[key]} == {field: "1.01"}
    assert all(row[key] == before[key] for key in ("note", "value", "triage", "own_grade", "category"))
    assert not prices.set_aside_reasons(row, keep_value=100)
    assert prices.price_library(client.library, redo=True) == (1, 1)
    exact = saved(client.library)
    assert (exact["price_ungraded"], exact["price_psa9"]) == ("1.75", "15.00")


def test_manual_amounts_survive_subsequent_edits_and_undo_restores_guide(client):
    initial = saved(client.library)
    client.update_card("a", {"note": "box 12", "value": "0"})
    assert all(saved(client.library)[key] == initial[key] for key in prices.PRICE_COLUMNS)
    edit = client.update_card("a", {"price_psa1": "3.21"})
    activity.undo(client, {"id": edit["activity_id"]})
    restored = saved(client.library)
    assert all(restored[key] == initial[key] for key in prices.PRICE_COLUMNS)
    client.update_card("a", {"price_psa1": "3.21"})
    client.update_card("a", {"price_ungraded": "2.00"})
    client.update_card("a", SECOND)
    after = saved(client.library)
    assert after["price_ungraded"] == "2.00" and after["price_psa1"] == "3.21" and not after["price_psa9"]
    assert after["value"] == "0.00" and after["note"] == "box 12"
    client.update_card("a", {"price_psa1": "", "price_ungraded": ""})
    assert not any(saved(client.library).get(k) for k in prices.PRICE_COLUMNS)


def test_incomplete_owner_edit_stays_unpriced_after_refresh(client):
    client.update_card("a", {"player": ""})
    assert not saved(client.library)["card_code"]
    assert prices.price_library(client.library) == (1, 0)
    assert not any(saved(client.library).get(k) for k in prices.PRICE_FIELDS)


@pytest.mark.parametrize("paired", [False, True])
def test_same_code_device_correction_cannot_reuse_a_different_first_name(duplex, paired):
    client = duplex
    update = FIRST | dict(player="RICK SMITH")
    if paired:
        update["evidence"] = dict(front="Rick Smith", back="Rick Smith", number="20", warning="", sure=True, twin=False)
    client.device_read_card("a", update)
    sets.add_set(client.library, "1982", "Test", LISTINGS, "fixture")
    row = saved(client.library)
    assert row["card_code"] == CODE and row["player"] == "RICK SMITH"
    assert not row["price_product"] and not row["price_dearest"] and not row["price_psa9"]
    assert prices.price_library(client.library) == (1, 0)


def test_checklist_correction_drops_an_old_guide_quote_when_codes_match():
    row = sample(player="Alex Smith", price_product="price guide", price_psa9="88", price_dearest="12")
    assert sets.check_rows([row], sets.Checklist([FIRST])) == 1
    assert row["card_code"] == CODE and row["player"] == FIRST["player"]
    assert not any(row[k] for k in prices.PRICE_COLUMNS)


def test_background_reread_cannot_persist_an_old_quote_before_pricing(tmp_path, monkeypatch):
    row = sample(price_product="price guide", price_psa9="160.00", price_dearest="22")
    app.write_catalogue(tmp_path, [], [row])
    answer = FIRST | dict(player="RICK SMITH", card_code=CODE, read_by="reader", identify_note="")
    monkeypatch.setattr(identify, "_identify_row", lambda *args, **kwargs: (answer, {}, ""))
    identify.identify_library(tmp_path, redo=True, workers=1)
    result = saved(tmp_path)
    assert result["player"] == "RICK SMITH" and result["card_code"] == CODE
    assert not any(result.get(k) for k in prices.PRICE_COLUMNS)


@pytest.mark.parametrize("amount", ["", "0", "0.004", "-0", "nan", "no data"])
def test_unusable_amounts_are_not_quoted_or_counted(tmp_path, amount):
    app.write_catalogue(tmp_path, [], [sample()])
    (tmp_path / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa9,source,as_of\n"
        f"1982,TEST,20,ALEX SMITH,{amount},{amount},fixture,\n")
    said = []
    assert prices.price_library(tmp_path, say=said.append) == (1, 0)
    result = saved(tmp_path)
    assert not said and not result["price_product"] and result["price_note"] == prices.NOTE_NO_PRICES
    assert not any(result.get(k) for k in prices.PRICE_FIELDS)


def test_graded_amount_without_raw_cannot_claim_a_gain_in_the_app_or_cli(client, capsys):
    view = client.update_card("a", {"price_psa9": "165", "price_psa10": "550"})
    assert view["judged_price"] == "165.00" and view["long_price"] == "550.00"
    assert not any(view[key] for key in ("worth_grading", "long_shot", "grading_gain", "long_gain", "closer_look"))
    assert not any(rung["net"] for rung in view["ladder"])
    assert "worth grading" not in view["set_aside"]
    prices.main(["--library", str(client.library)])
    assert "Worth grading" not in capsys.readouterr().out
    filled = client.update_card("a", {"price_ungraded": "5"})
    assert filled["worth_grading"] and filled["grading_gain"] == "135.00"


@pytest.mark.parametrize(("player", "raw", "grade"), [
    ("ALEX SMITH", "4.00", "160.00"),
    ("ALEX SMITH (BLUE)", "22.00", "280.00"),
    ("ALEX SMITH [GREEN]", "", ""),
    ("RICK SMITH", "", ""),
    ("ALEN SMITH", "", ""),
    ("ALEX SMITH JR.", "", ""),
    ("SMITH LEE", "", ""),
])
@pytest.mark.parametrize("front", [False, True])
def test_checklist_refresh_preserves_device_names_and_printings(duplex, player, raw, grade, front):
    client = duplex
    update = FIRST | dict(player=player)
    if front:
        update["evidence"] = dict(front=player, back="", number="20", warning="", sure=True, twin=False)
    client.device_read_card("a", update)
    sets.add_set(client.library, "1982", "Test", LISTINGS, "fixture")
    for _ in range(2):
        client._check_and_price(app.Job("Test", False))
        row = saved(client.library)
        assert (row["player"], row["price_ungraded"], row["price_psa9"]) == (player, raw, grade)
