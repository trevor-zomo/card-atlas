"""An older first-measurement undo must outlive a label correction, even after reopening."""

import json
import sqlite3
from contextlib import closing

import pytest

from card_grading import activity, app, catalogue, measurement_review, sets
from test_review_queue_freshness import _make_card_row, _open_app, _preview
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_unmeasured_undo import _tamper_jpeg


def _changes(root, rid, *, strip=False):
    with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db:
        raw, = db.execute("SELECT changes FROM measurement_runs WHERE id=?", (rid,)).fetchone()
        values = json.loads(raw)
        if strip:
            assert values[0].pop("_undone_sources")
            db.execute("UPDATE measurement_runs SET changes=? WHERE id=?", (json.dumps(values), rid))
            db.commit()
        return values


def _legacy(root, monkeypatch, *, edit_first=False):
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    row = _make_card_row(root, "old1", player="TOM SEAVR", year="1981", brand="FLEER",
                         card_number="200", card_code="1981-FLEER-200-SEAVR")
    app.write_catalogue(root, [], [row])
    with closing(_open_app(root, monkeypatch)) as api:
        event = api.update_card("old1", {"player": "TOM SEAVER"})["activity_id"] if edit_first else ""
        rid = _preview(api, scope="card", card_id="old1")["id"]
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=rid, action=action, card_ids=["old1"]))
    return rid, _changes(root, rid, strip=True), event


@pytest.mark.parametrize("via", ["activity", "checklist", "undo_edit"])
def test_earlier_undo_survives_an_identity_correction(tmp_path, monkeypatch, via):
    rid, original, event = _legacy(tmp_path, monkeypatch, edit_first=via == "undo_edit")
    before = app.read_catalogue(tmp_path)[1][0]["card_code"]
    assert not measurement_review.queue_records(tmp_path)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        if via == "activity":
            api.update_card("old1", {"player": "TOM SEAVER"})
        elif via == "checklist":
            assert api._check_sets() == 1
        else:
            activity.undo(api, {"id": event})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        assert rows[0]["card_code"] != before
        assert not api.waiting(rows)[app.STEP_MEASURE]
        _, run = measurement_review.measure(api, rows, {"old1"}, "Recheck", preview=False)
        assert (run["saved"], run["pending"]) == (0, 1)
        assert not app.read_catalogue(tmp_path)[1][0].get("scan_grade")
    after = _changes(tmp_path, rid)
    assert after[0].pop("_undone_sources")
    assert after == original


def test_no_rebinding_a_different_image_to_a_past_decision(tmp_path, monkeypatch):
    rid, original, _ = _legacy(tmp_path, monkeypatch)
    row = app.read_catalogue(tmp_path)[1][0]
    _tamper_jpeg(tmp_path / row["front_file"])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        api.update_card("old1", {"player": "TOM SEAVER"})
        assert api.waiting(app.read_catalogue(tmp_path)[1])[app.STEP_MEASURE]
    assert _changes(tmp_path, rid) == original


def test_aborted_label_change_does_not_mutate_the_legacy_run(tmp_path, monkeypatch):
    rid, original, _ = _legacy(tmp_path, monkeypatch)
    before = app.read_catalogue(tmp_path)[1]
    commit = catalogue.commit_review
    seen = []

    def abort(root, review, cat=None, *, publishing=False, before_commit=None):
        def inside(db):
            review(db)
            raw, = db.execute("SELECT changes FROM measurement_runs WHERE id=?", (rid,)).fetchone()
            seen.append(json.loads(raw)[0]["_undone_sources"])
            raise OSError("test interrupted approval")

        return commit(root, inside, cat, publishing=publishing, before_commit=before_commit)

    monkeypatch.setattr(catalogue, "commit_review", abort)
    with pytest.raises(OSError, match="interrupted approval"):
        sets.check_library(tmp_path)
    assert len(seen) == 1 and seen[0]
    assert app.read_catalogue(tmp_path)[1] == before
    assert _changes(tmp_path, rid) == original
