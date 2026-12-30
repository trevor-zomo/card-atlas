"""A stale measurement must not replace a newer warning, inspection or ownership decision."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    guided,
    measurement_review,
    prices,
    scan_backing,
)
from test_guided_freshness import _seed_multi_peer_card
from test_review_queue_freshness import (
    _add_guided_rescan,
    _make_card_row,
    _open_app,
    _preview,
    _unrated_warning,
)


def _seed(root, *, clipped=False):
    row = _make_card_row(root, "c1", front_clip="top" if clipped else "", back_clip="",
                         upside_down=False, scanned_at="2026-02-01T10:00:01",
                         price_product=prices.BY_HAND, price_ungraded="0.50" if clipped else "5.00",
                         price_psa7="" if clipped else "100.00", price_psa9="" if clipped else "180.00",
                         price_psa10="" if clipped else "350.00")
    if clipped:
        app_cards.measure_centering(root, [row])
    else:
        row.update(corners_seen="4", back_corners_seen="4", centering_worst="54")
    app.write_catalogue(root, [], [row])
    return row


@pytest.mark.parametrize("intervening", ["unrated", "miscut", "review"])
def test_pending_grade_cannot_override_an_intervening_check(tmp_path, monkeypatch, intervening):
    _seed(tmp_path)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = _preview(api, scope="card", card_id="c1")
        assert run["pending"] and run["changes"][0]["new"] == 7
        if intervening == "unrated":
            warning = _unrated_warning(api, monkeypatch, "c1")
            assert not warning["grading_hold"]
        else:
            api.update_card("c1", {"miscut": "marked"} if intervening == "miscut" else {"status": "needs_review"})
        before = app.read_catalogue(tmp_path)
        requests = measurement_review.queue_records(tmp_path)
        with pytest.raises(app.ApiError) as conflict:
            measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["c1"]))
        assert conflict.value.status == 409
        assert app.read_catalogue(tmp_path) == before and measurement_review.queue_records(tmp_path) == requests
        assert measurement_review.history(tmp_path, run["id"])["pending"] == 1


def test_warning_raised_during_measurement_precedes_automatic_result(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "c1", front_clip="", back_clip="")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        original = app.measured_row
        warnings = []

        def measure(*args, **kwargs):
            result = original(*args, **kwargs)
            if not warnings:
                warnings.append(_unrated_warning(api, monkeypatch, "c1"))
            return result

        monkeypatch.setattr(app, "measured_row", measure)
        with pytest.raises(app.ApiError, match="newer"):
            measurement_review.measure(api, app.read_catalogue(tmp_path)[1], {"c1"}, "One card", preview=False)
        assert measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])["c1"] == warnings[0]
        assert not app.read_catalogue(tmp_path)[1][0].get("scan_grade")


@pytest.mark.parametrize("applied", [False, True])
def test_new_review_on_a_supporting_scan_stops_guided_acceptance(tmp_path, monkeypatch, applied):
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=False)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        result = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        options = dict(run_id=result["current"]["run_id"], action="apply", card_ids=["c1"])
        assert result["current"]["ok"]
        if applied:
            measurement_review.decide(api, options)
        api.update_card("p1", {"status": "needs_review"})
        fresh = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert fresh["current"]["phase"] == "changed" and fresh["version"] != result["version"]
        with pytest.raises(app.ApiError):
            guided.update(api, dict(version=result["version"], action="accept"))
        if not applied:
            with pytest.raises(app.ApiError):
                measurement_review.decide(api, options)


def test_undo_with_a_returned_request_does_not_invent_a_new_revision(tmp_path, monkeypatch):
    row = _seed(tmp_path, clipped=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        request = dict(stamp=row["scanned_at"], priority=0, manual=True, reason="Check top corners.",
                       locations=["front top-left corner", "front top-right corner"])
        catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "c1", request))
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        current = _add_guided_rescan(api, session, scan_id="s2", front_clip="bottom")["current"]
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=current["run_id"], action=action, card_ids=["c1"]))
        restored = api.state()["rescan_session"]
        assert restored["current"]["state"] == "undone"
        assert measurement_review.queue_records(tmp_path)["c1"] == request
        retry = guided.update(api, dict(action="retry", version=restored["version"]))["session"]
        assert retry["current"]["phase"] == "ready"


def test_protected_result_with_obsolete_receipts_cannot_display_a_grade(tmp_path, monkeypatch):
    _seed_multi_peer_card(tmp_path, with_loose_peer=False, with_protected_peer=False, orig_note=capture.NOTE_CUT_OFF)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        current = _add_guided_rescan(api, session, scan_id="s3", front_clip="top")["current"]
        assert current["state"] == "protected"
        stored = measurement_review._load(tmp_path, current["run_id"])
        stored["changes"][0]["after"][scan_backing.MEASURE_MEDIA] = ""
        stored["changes"][0]["new"] = 10
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))
        shown = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])["current"]
        assert shown["phase"] == "changed" and "new" not in shown


def test_setting_aside_a_copy_is_a_separate_undoable_pull(tmp_path, monkeypatch):
    _seed(tmp_path, clipped=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        edit = api.update_card("c1", {"own_grade": "8"})["activity_id"]
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        guided.update(api, dict(action="aside", version=session["version"]))
        assert measurement_review.queue_records(tmp_path)["c1"]["pulled"]
        events = activity.history(tmp_path)["items"]
        pull = next(e for e in events if e["title"] == "Pulled card")
        assert pull["can_undo"] and not next(e for e in events if e["id"] == edit)["can_undo"]
        activity.undo(api, {"id": pull["id"]})
        assert not measurement_review.queue_records(tmp_path).get("c1", {}).get("pulled")
        assert app.read_catalogue(tmp_path)[1][0]["own_grade"] == "8"
        activity.undo(api, {"id": edit})
        assert not app.read_catalogue(tmp_path)[1][0]["own_grade"]
