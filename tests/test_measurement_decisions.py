"""A decision follows the exact scan and the time of the decision, even across a reopen."""

from contextlib import closing

import pytest
from PIL import Image, ImageDraw

from card_grading import activity, app, app_cards, measurement_review, sets
from test_review_queue_freshness import _make_card_row, _open_app, _preview
from test_unmeasured_undo import _tamper_jpeg


def decide(api, run, *actions):
    for action in actions:
        measurement_review.decide(api, dict(run_id=run["id"], action=action, card_ids=["one"]))


def paused(api, rows, expected):
    held = {"one"} if expected else set()
    waiting = set() if expected else {"one"}
    assert {r["card_id"] for r in api.waiting(rows)[app.STEP_MEASURE]} == waiting
    records = measurement_review.queue_records(api.library)
    assert measurement_review.review_ids(api.library, rows, records, {}, waiting=True) == waiting
    for cached in (True, False):
        assert measurement_review.pending_checks(api.library, rows, {"one"}, cached=cached) == held


@pytest.mark.parametrize("manual", [True, False])
def test_identification_alone_cannot_restart_first_measurement(tmp_path, monkeypatch, manual):
    sets.add_set(tmp_path, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    row = _make_card_row(tmp_path, "one", year="1981", brand="FLEER", card_number="200",
                         player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        first = _preview(api, scope="card", card_id="one")
        decide(api, first, "apply", "undo")
        paused(api, app.read_catalogue(tmp_path)[1], True)
        if manual:
            api.update_card("one", {"player": "TOM SEAVER"})
        else:
            assert api._check_sets() == 1
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        assert rows[0]["card_code"] == "1981-FLEER-200-SEAVER"
        paused(api, rows, True)
        assert not api._measure_waiting(app.Job("Measure", False))
        assert app.read_catalogue(tmp_path)[1] == rows
        _tamper_jpeg(tmp_path / row["front_file"])
        paused(api, rows, False)


def test_explicit_recheck_of_unrated_undo_offers_preview_and_preserves_prior_edit(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "one", front_clip="top", back_clip="")
    photo = Image.new("RGB", (1548, 2148), (198, 207, 215))
    ImageDraw.Draw(photo).rounded_rectangle((24, 24, 1523, 2123), radius=10, fill=(40, 80, 120))
    photo.save(tmp_path / row["front_file"], format="JPEG", quality=95, dpi=(600, 600))
    row.update(back_file="", back_input_sha256="", sides="front")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        edit = api.update_card("one", {"own_grade": "8"})["activity_id"]
        run = _preview(api, scope="card", card_id="one")
        first = run["changes"][0]
        assert first["state"] == "pending" and first["old"] is first["new"] is None and first["front"] == "4"
        decide(api, run, "apply", "undo")
        before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = api.measure_card("one")["measurement_run"]
        assert run["pending"] == 1 and not run["saved"]
        assert app.read_catalogue(tmp_path)[1] == before
        activity.undo(api, {"id": edit})
        assert not app.read_catalogue(tmp_path)[1][0].get("own_grade")


@pytest.mark.parametrize("early", [True, False])
def test_apply_time_decides_which_run_supersedes_an_undo(tmp_path, monkeypatch, early):
    row = _make_card_row(tmp_path, "one", front_clip="", back_clip="")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        first = _preview(api, scope="card", card_id="one")
        second = _preview(api, scope="card", card_id="one")
        saved, undone = (first, second) if early else (second, first)
        decide(api, undone, "apply", "undo")
        paused(api, app.read_catalogue(tmp_path)[1], True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        decide(api, saved, "apply")
        columns, rows = app.read_catalogue(tmp_path)
        assert rows[0]["measurement_revision"] == saved["id"]
        rows[0].update(dict.fromkeys((*app_cards.MEASURE_COLUMNS, "measurement_revision"), ""))
        app.write_catalogue(tmp_path, columns, rows)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        paused(api, app.read_catalogue(tmp_path)[1], False)


def test_late_decision_on_second_card_cannot_move_an_earlier_decision_for_the_first(tmp_path, monkeypatch):
    first = _make_card_row(tmp_path, "one", front_clip="", back_clip="")
    other = _make_card_row(tmp_path, "two", front_clip="", back_clip="", shade=3)
    app.write_catalogue(tmp_path, [], [first, other])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        previous = _preview(api, scope="card", card_id="one")
        batch = _preview(api, scope="all")
        decide(api, batch, "apply")
        # A later restoration can leave the old source files but remove the readings.
        columns, rows = app.read_catalogue(tmp_path)
        rows[0].update(dict.fromkeys((*app_cards.MEASURE_COLUMNS, "measurement_revision"), ""))
        app.write_catalogue(tmp_path, columns, rows)
        decide(api, previous, "apply", "undo")
        measurement_review.decide(api, dict(run_id=batch["id"], action="apply", card_ids=["two"]))
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        assert rows[1]["measurement_revision"] == batch["id"]
        paused(api, rows, True)
