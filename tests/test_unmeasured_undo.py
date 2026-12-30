"""Focused regression & control tests for unmeasured-card undo and legacy before/after optional defaults."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    app_pipeline,
    capture,
    catalogue,
    evidence_checks,
    grader,
    guided,
    measurement_review,
    prices,
    rescan_center,
    scan_backing,
)
from test_review_queue_freshness import (
    _add_guided_rescan,
    _make_card_row,
    _open_app,
    _preview,
    _unrated_warning,
)


def _cheap(**extra) -> dict:
    return dict(
        price_product=prices.BY_HAND,
        price_ungraded="0.50",
        price_psa9="",
        price_psa10="",
    ) | extra


def _tamper_jpeg(path: Path) -> None:
    with Image.open(path) as img:
        edited = img.convert("RGB")
        comment = img.info.get("comment", b"")
    edited.putpixel((edited.width // 2, edited.height // 2), (255, 0, 255))
    edited.save(path, format="JPEG", quality=95, dpi=(600, 600), **({"comment": comment} if comment else {}))


@pytest.mark.parametrize("kind", ["edit", "pull"])
def test_unmeasured_ordinary_edit_and_pull_stay_undoable_and_pause_auto_remeasure(tmp_path, monkeypatch, kind):
    """Prior edit or pull on an unmeasured card stays undoable after apply+undo while auto-remeasure stays paused."""
    row = _make_card_row(tmp_path, "um1", front_clip="", back_clip="")
    app.write_catalogue(tmp_path, [], [row])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        if kind == "edit":
            event_id = api.update_card("um1", {"own_grade": "8"})["activity_id"]
        else:
            rescan_center.pull(api, {"card_id": "um1", "stamp": row["scanned_at"], "pulled": True})
            event_id = activity.history(tmp_path)["items"][0]["id"]

        run = _preview(api, scope="card", card_id="um1")
        assert run["pending"] == 1
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["um1"]))
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["um1"]))

        saved = app.read_catalogue(tmp_path)[1][0]
        assert saved.get("measurement_revision", "") == ""
        assert not any(saved.get(col) for col in app_cards.MEASURE_COLUMNS)
        assert not api.waiting([saved])[app.STEP_MEASURE]
        assert api._measure_waiting(app.Job("Measure", False)) == 0
        assert not measurement_review.review_ids(
            tmp_path, [saved], measurement_review.queue_records(tmp_path), {}, waiting=True,
        )

        hist = next(i for i in activity.history(tmp_path)["items"] if i["id"] == event_id)
        assert hist["can_undo"] is True
        activity.undo(api, {"id": event_id})

        restored = app.read_catalogue(tmp_path)[1][0]
        if kind == "edit":
            assert restored["own_grade"] == ""
        else:
            assert not measurement_review.queue_records(tmp_path).get("um1", {}).get("pulled")

    # Pausing automatic remeasurement survives restart and still allows explicit scope='all' / 'card'.
    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        rows = app.read_catalogue(tmp_path)[1]
        assert not reopened.waiting(rows)[app.STEP_MEASURE]
        assert reopened._measure_waiting(app.Job("Measure", False)) == 0
        assert not measurement_review.review_ids(
            tmp_path, rows, measurement_review.queue_records(tmp_path), {}, waiting=True,
        )
        assert _preview(reopened, scope="all")["pending"] == 1


@pytest.mark.parametrize("orig_measured", [True, False])
def test_link_rescan_with_unmeasured_scan_stays_undoable_after_apply_and_undo(tmp_path, monkeypatch, orig_measured):
    """Link rescans involving an unmeasured scan stays undoable after apply+undo and un-pauses unlinked cards."""
    orig = _make_card_row(
        tmp_path, "lk1", front_clip="top", back_clip="", upside_down=False,
        scanned_at="2026-02-01T10:00:01", **_cheap(),
    )
    if orig_measured:
        app_cards.measure_centering(tmp_path, [orig])
        orig.update(condition_grade="6", scan_grade="6")
        # Bind the synthetic grade to its own measured pair for the positive undo case.
        orig[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, orig)
    scan = _make_card_row(
        tmp_path, "lk2", front_clip="bottom", back_clip="", upside_down=False, shade=2,
        scanned_at="2026-02-02T12:00:00", second_look="review", rescan_target="lk1",
        rescan_stamp=orig["scanned_at"], rescan_code=orig["card_code"], **_cheap(),
    )
    if not orig_measured:
        scan["rescan_step"] = "manual-step"
    app.write_catalogue(tmp_path, [], [orig, scan])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        linked = rescan_center.resolve(
            api,
            dict(
                card_id="lk2", stamp=scan["scanned_at"], decision="link",
                target_id="lk1", target_stamp=orig["scanned_at"], code=scan["card_code"],
            ),
        )
        run_id, link_event_id = linked["run_id"], linked["activity_id"]
        assert measurement_review.history(tmp_path, run_id)["pending"] == 1

        measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["lk1"]))
        measurement_review.decide(api, dict(run_id=run_id, action="undo", card_ids=["lk1"]))

        by_id = {r["card_id"]: r for r in app.read_catalogue(tmp_path)[1]}
        assert by_id["lk2"].get("measurement_revision", "") == ""
        assert not any(by_id["lk2"].get(col) for col in app_cards.MEASURE_COLUMNS)
        if not orig_measured:
            assert by_id["lk1"].get("measurement_revision", "") == ""
            assert not api.waiting(list(by_id.values()))[app.STEP_MEASURE]

        hist = next(i for i in activity.history(tmp_path)["items"] if i["id"] == link_event_id)
        assert hist["can_undo"] is True
        activity.undo(api, {"id": link_event_id})

        after_rows = app.read_catalogue(tmp_path)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert after["lk2"]["duplicate"] != "rescan"
        assert after["lk2"].get("measurement_revision", "") == ""
        waiting_ids = {r["card_id"] for r in api.waiting(after_rows)[app.STEP_MEASURE]}
        assert "lk2" in waiting_ids
        if not orig_measured:
            assert "lk1" in waiting_ids


def test_undone_first_measurement_blocks_auto_apply_in_measure_and_background_race(tmp_path, monkeypatch):
    """Undoing a first measurement stops both measure(preview=False) auto-apply and a racing _measure_waiting."""
    r1 = _make_card_row(tmp_path, "m1", front_clip="", back_clip="")
    r2 = _make_card_row(tmp_path, "m2", front_clip="", back_clip="", shade=2)
    r3 = _make_card_row(tmp_path, "mr1", front_clip="", back_clip="", shade=4)
    app.write_catalogue(tmp_path, [], [r1, r2, r3])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = _preview(api, scope="card", card_id="m1")
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["m1"]))
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["m1"]))

        # Undone card stays pending for explicit review; fresh untouched card auto-applies.
        recheck = api.measure_card("m1")["measurement_run"]
        assert recheck["pending"] == 1 and recheck["saved"] == 0
        fresh = api.measure_card("m2")["measurement_run"]
        assert fresh["saved"] == 1 and fresh["pending"] == 0

        # Background _measure_waiting racing with apply+undo on mr1 must not write over the undo.
        real_measure = app_pipeline.measure_centering

        def racing_measure(library, todo, rows, *, stop, on_progress):
            real_measure(library, todo, rows, stop=stop, on_progress=on_progress)
            raced = _preview(api, scope="card", card_id="mr1")
            measurement_review.decide(api, dict(run_id=raced["id"], action="apply", card_ids=["mr1"]))
            measurement_review.decide(api, dict(run_id=raced["id"], action="undo", card_ids=["mr1"]))

        monkeypatch.setattr(app_pipeline, "measure_centering", racing_measure)
        assert api._measure_waiting(app.Job("Measure", False)) == 0
        by_id = {r["card_id"]: r for r in app.read_catalogue(tmp_path)[1]}
        assert not by_id["mr1"].get("corners_seen")
        assert by_id["mr1"].get("measurement_revision", "") == ""
        assert not api.waiting(list(by_id.values()))[app.STEP_MEASURE]


def test_changing_scan_or_newer_saved_run_clears_first_undo_pause(tmp_path, monkeypatch):
    """Modifying scan evidence or superseding with a newer saved run clears an older undone first-measure pause."""
    c_scan = _make_card_row(tmp_path, "chg1", front_clip="", back_clip="")
    c_cut = _make_card_row(tmp_path, "cut1", front_clip="", back_clip="", shade=1)
    c_sup = _make_card_row(tmp_path, "sup1", front_clip="", back_clip="", shade=3)
    app.write_catalogue(tmp_path, [], [c_scan, c_cut, c_sup])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        for cid in ("chg1", "cut1", "sup1"):
            run = _preview(api, scope="card", card_id=cid)
            measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=[cid]))
            measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=[cid]))
        assert not api.waiting(app.read_catalogue(tmp_path)[1])[app.STEP_MEASURE]

        # Changing the image bytes invalidates chg1's undone run, resuming automatic measurement.
        _tamper_jpeg(tmp_path / c_scan["front_file"])
        waiting_ids = {r["card_id"] for r in api.waiting(app.read_catalogue(tmp_path)[1])[app.STEP_MEASURE]}
        assert waiting_ids == {"chg1"}

        # Marking cut1 as cut-off also changes its measurement signature and clears the old undo pause.
        cols, rows = app.read_catalogue(tmp_path)
        for r in rows:
            if r["card_id"] == "cut1":
                r["note"] = capture.NOTE_CUT_OFF
        app.write_catalogue(tmp_path, cols, rows)
        waiting_ids = {r["card_id"] for r in api.waiting(rows)[app.STEP_MEASURE]}
        assert waiting_ids == {"chg1", "cut1"}

        # A newer saved run on sup1 supersedes the earlier undone run even if measurements are later cleared.
        run2 = _preview(api, scope="card", card_id="sup1")
        measurement_review.decide(api, dict(run_id=run2["id"], action="apply", card_ids=["sup1"]))
        cols, rows = app.read_catalogue(tmp_path)
        for r in rows:
            if r["card_id"] == "sup1":
                r.update(dict.fromkeys((*app_cards.MEASURE_COLUMNS, "measurement_revision"), ""))
        app.write_catalogue(tmp_path, cols, rows)

        waiting_ids = {r["card_id"] for r in api.waiting(rows)[app.STEP_MEASURE]}
        assert "sup1" in waiting_ids
        assert "sup1" in measurement_review.review_ids(
            tmp_path, rows, measurement_review.queue_records(tmp_path), {}, waiting=True,
        )


def test_negative_controls_intervening_edits_and_applied_measurements_still_block_undo(tmp_path, monkeypatch):
    """Negative controls: applied measurements, real intervening edits, and external row edits still raise 409."""
    row = _make_card_row(tmp_path, "nc1", front_clip="", back_clip="")
    orig = _make_card_row(
        tmp_path, "lk1", front_clip="top", back_clip="", upside_down=False,
        scanned_at="2026-02-01T10:00:01", **_cheap(),
    )
    app_cards.measure_centering(tmp_path, [orig])
    orig.update(condition_grade="6", scan_grade="6")
    # Bind the synthetic grade to its own measured pair for the positive undo case.
    orig[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, orig)
    scan = _make_card_row(
        tmp_path, "lk2", front_clip="bottom", back_clip="", upside_down=False, shade=2,
        scanned_at="2026-02-02T12:00:00", second_look="review", rescan_target="lk1",
        rescan_stamp=orig["scanned_at"], rescan_code=orig["card_code"], **_cheap(),
    )
    app.write_catalogue(tmp_path, [], [row, orig, scan])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        # 1. Applied measurement (NOT undone) still blocks undoing prior edit.
        e1 = api.update_card("nc1", {"own_grade": "8"})["activity_id"]
        run = _preview(api, scope="card", card_id="nc1")
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["nc1"]))
        with pytest.raises(app.ApiError) as applied_err:
            activity.undo(api, {"id": e1})
        assert applied_err.value.status == 409

        # 2. After undoing the measurement, a real intervening edit still blocks undoing e1.
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["nc1"]))
        e2 = api.update_card("nc1", {"note": "bent corner"})["activity_id"]
        hist_e1 = next(i for i in activity.history(tmp_path)["items"] if i["id"] == e1)
        assert hist_e1["can_undo"] is False
        with pytest.raises(app.ApiError) as newer_err:
            activity.undo(api, {"id": e1})
        assert newer_err.value.status == 409

        # Undoing e2 first restores ability to check external tamper vs legitimate undo.
        activity.undo(api, {"id": e2})
        cols, rows = app.read_catalogue(tmp_path)
        for r in rows:
            if r["card_id"] == "nc1":
                r["measurement_revision"] = "external-stamp"
        app.write_catalogue(tmp_path, cols, rows)
        with pytest.raises(app.ApiError) as ext_err:
            activity.undo(api, {"id": e1})
        assert ext_err.value.status == 409

        # 3. Link rescans: applied (not undone) blocks link undo; intervening edit on rescan blocks link undo.
        linked = rescan_center.resolve(
            api,
            dict(
                card_id="lk2", stamp=scan["scanned_at"], decision="link",
                target_id="lk1", target_stamp=orig["scanned_at"], code=scan["card_code"],
            ),
        )
        measurement_review.decide(api, dict(run_id=linked["run_id"], action="apply", card_ids=["lk1"]))
        with pytest.raises(app.ApiError) as link_applied_err:
            activity.undo(api, {"id": linked["activity_id"]})
        assert link_applied_err.value.status == 409

        measurement_review.decide(api, dict(run_id=linked["run_id"], action="undo", card_ids=["lk1"]))
        api.update_card("lk2", {"note": "real edit on rescan"})
        with pytest.raises(app.ApiError) as link_edited_err:
            activity.undo(api, {"id": linked["activity_id"]})
        assert link_edited_err.value.status == 409


def test_stale_warning_not_accidentally_restored_on_unmeasured_apply_and_undo(tmp_path, monkeypatch):
    """Apply+undo on an unmeasured card never resurrects an already-stale warning, while keeping prior turn undoable."""
    row = _make_card_row(tmp_path, "sw1", front_clip="", back_clip="", upside_down=True)
    app.write_catalogue(tmp_path, [], [row])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _unrated_warning(api, monkeypatch, "sw1")
        assert "sw1" in measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])

        # Rotate with unmeasurable stub so sw1 remains unmeasured and the old warning becomes stale.
        with monkeypatch.context() as patch:
            patch.setattr(app, "measured_row", lambda *a: {})
            turn = api.rotate_card("sw1", "front", 180)

        rows_after_turn = app.read_catalogue(tmp_path)[1]
        assert not rows_after_turn[0].get("corners_seen")
        assert "sw1" not in measurement_review.requests(tmp_path, rows_after_turn)

        run = _preview(api, scope="card", card_id="sw1")
        assert run["pending"] == 1
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["sw1"]))
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["sw1"]))

        rows_after_undo = app.read_catalogue(tmp_path)[1]
        assert "sw1" not in measurement_review.requests(tmp_path, rows_after_undo)
        assert not measurement_review.active(rows_after_undo[0], measurement_review.queue_records(tmp_path)["sw1"])
        assert not api.waiting(rows_after_undo)[app.STEP_MEASURE]

        # Undoing the prior rotation succeeds cleanly and legitimately restores the pre-rotation warning.
        activity.undo(api, {"id": turn["activity_id"]})
        restored_rows = app.read_catalogue(tmp_path)[1]
        assert "sw1" in measurement_review.requests(tmp_path, restored_rows)
        assert not api.waiting(restored_rows)[app.STEP_MEASURE]


def test_legacy_before_and_after_snapshots_omitting_optional_defaults(tmp_path, monkeypatch):
    """Legacy before/after snapshots omitting _OPTIONAL_DEFAULTS clear seals and keep prior edits undoable."""
    orig = _make_card_row(
        tmp_path, "lg1", front_clip="top", back_clip="", upside_down=False,
        scanned_at="2026-02-01T10:00:01", **_cheap(),
    )
    app_cards.measure_centering(tmp_path, [orig])
    for key in measurement_review._OPTIONAL_DEFAULTS:
        orig[key] = ""
    partial = _make_card_row(
        tmp_path, "lg3", front_clip="top", back_clip="", upside_down=False, shade=4,
        scanned_at="2026-02-01T10:00:03", **_cheap(),
    )
    app_cards.measure_centering(tmp_path, [partial])
    for key in measurement_review._OPTIONAL_DEFAULTS:
        partial[key] = ""
    partial["centering_cropped"] = "top"
    app.write_catalogue(tmp_path, [], [orig, partial])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        # 1. Guided rescan with legacy before omitting empty _OPTIONAL_DEFAULTS + prior ordinary edit.
        session = guided.update(api, dict(action="start", card_ids=["lg1"]))["session"]
        res = _add_guided_rescan(api, session, scan_id="lg2", front_clip="bottom")
        run_id = res["current"]["run_id"]
        prior_edit = api.update_card("lg1", {"own_grade": "8"})["activity_id"]

        stored = measurement_review._load(tmp_path, run_id)
        for snap in stored["changes"][0]["before"].values():
            for key in measurement_review._OPTIONAL_DEFAULTS:
                if not snap.get(key):
                    snap.pop(key, None)
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))

        measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["lg1"]))
        measurement_review.decide(api, dict(run_id=run_id, action="undo", card_ids=["lg1"]))

        rows = app.read_catalogue(tmp_path)[1]
        by_id = {r["card_id"]: r for r in rows}
        for cid in ("lg1", "lg2"):
            leaked = {k: by_id[cid].get(k, "") for k in measurement_review._OPTIONAL_DEFAULTS if by_id[cid].get(k)}
            assert not leaked, f"Undo leaked after-columns into {cid}: {leaked}"
        assert by_id["lg2"].get("measurement_revision", "") == ""

        # Guided session stays valid (not corrupted by leaked seals); prior edit and link both undo cleanly.
        shown = guided.view(tmp_path, rows)
        assert shown["current"]["phase"] == "result" and shown["current"]["state"] == "undone"
        activity.undo(api, {"id": prior_edit})
        assert next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "lg1")["own_grade"] == ""
        link_event = next(i for i in activity.history(tmp_path)["items"] if i["kind"] == "link")
        assert link_event["can_undo"] is True
        activity.undo(api, {"id": link_event["id"]})
        assert next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "lg2")["duplicate"] != "rescan"

        # 2. Legacy before preserving a non-empty optional field while clearing omitted ones,
        #    and legacy after omitting optional defaults clears them on apply and still allows undo.
        r3 = _preview(api, scope="card", card_id="lg3")
        stored3 = measurement_review._load(tmp_path, r3["id"])
        change3 = stored3["changes"][0]
        change3["before"]["lg3"] = {
            k: v for k, v in change3["before"]["lg3"].items()
            if k not in measurement_review._OPTIONAL_DEFAULTS or v
        }
        for key in measurement_review._OPTIONAL_DEFAULTS:
            change3["after"].pop(key, None)
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored3, db))

        measurement_review.decide(api, dict(run_id=r3["id"], action="apply", card_ids=["lg3"]))
        applied3 = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "lg3")
        assert applied3.get("centering_cropped", "") == ""

        measurement_review.decide(api, dict(run_id=r3["id"], action="undo", card_ids=["lg3"]))
        undone3 = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "lg3")
        assert undone3["centering_cropped"] == "top"
        assert undone3.get(scan_backing.MEASURE_MEDIA, "") == ""
        assert not evidence_checks.holds(tmp_path, [undone3])


def test_legacy_on_disk_undone_revision_row_stays_paused_and_undoable(tmp_path, monkeypatch):
    """A pre-upgrade card already stamped undone-<run> on disk stays paused in waiting/review_ids and undoable."""
    row = _make_card_row(tmp_path, "leg1", front_clip="", back_clip="")
    app.write_catalogue(tmp_path, [], [row])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        r1 = _preview(api, scope="card", card_id="leg1")
        measurement_review.decide(api, dict(run_id=r1["id"], action="apply", card_ids=["leg1"]))
        measurement_review.decide(api, dict(run_id=r1["id"], action="undo", card_ids=["leg1"]))

        # Simulate a library written by the previous version with measurement_revision='undone-<run>'.
        cols, rows = app.read_catalogue(tmp_path)
        rows[0]["measurement_revision"] = "undone-" + r1["id"]
        app.write_catalogue(tmp_path, cols, rows)

        assert not api.waiting(rows)[app.STEP_MEASURE]
        assert not measurement_review.review_ids(
            tmp_path, rows, measurement_review.queue_records(tmp_path), {}, waiting=True,
        )

        # An edit made on that legacy row stays undoable after a subsequent apply + undo.
        edit_id = api.update_card("leg1", {"own_grade": "7"})["activity_id"]
        r2 = _preview(api, scope="card", card_id="leg1")
        measurement_review.decide(api, dict(run_id=r2["id"], action="apply", card_ids=["leg1"]))
        measurement_review.decide(api, dict(run_id=r2["id"], action="undo", card_ids=["leg1"]))

        restored = app.read_catalogue(tmp_path)[1][0]
        assert restored["measurement_revision"] == "undone-" + r1["id"]
        activity.undo(api, {"id": edit_id})
        assert app.read_catalogue(tmp_path)[1][0]["own_grade"] == ""


def test_guided_undo_recognizes_only_the_original_legacy_stamp(tmp_path, monkeypatch):
    """An open guided review can confirm an old undo, but never a different run's stamp."""
    orig = _make_card_row(tmp_path, "lg1", front_clip="top", back_clip="", **_cheap())
    app_cards.measure_centering(tmp_path, [orig])
    app.write_catalogue(tmp_path, [], [orig])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["lg1"]))["session"]
        result = _add_guided_rescan(api, session, scan_id="lg2", front_clip="bottom")
        run_id = result["current"]["run_id"]
        opts = dict(run_id=run_id, card_ids=["lg1"])
        measurement_review.decide(api, opts | {"action": "apply"})
        measurement_review.decide(api, opts | {"action": "undo"})
        cols, rows = app.read_catalogue(tmp_path)
        peer = next(row for row in rows if row["card_id"] == "lg2")
        assert not any(peer.get(col) for col in measurement_review.FIELDS)
        for revision, expected in (("", "result"), ("undone-" + run_id, "result"),
                                   ("undone-other", "changed"), (run_id, "changed")):
            peer["measurement_revision"] = revision
            app.write_catalogue(tmp_path, cols, rows)
            current = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])["current"]
            assert current["phase"] == expected
            if expected == "result":
                assert current["state"] == "undone" and not current["ok"]



def test_undo_listing_refreshes_when_a_later_save_moves_between_cards(tmp_path, monkeypatch):
    """Keep one connection open so the change can live in the WAL between listings."""
    old = _make_card_row(tmp_path, "before", front_clip="", back_clip="")
    other = _make_card_row(tmp_path, "after", front_clip="", back_clip="", shade=3)
    rows = [old, other]
    app.write_catalogue(tmp_path, [], rows)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = _preview(api, scope="card", card_id="before")
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=run["id"], action=action, card_ids=["before"]))
        rows = app.read_catalogue(tmp_path)[1]
        newer = measurement_review._new_run("Later", 1, [dict(card_id="after", state="saved")])
        with closing(catalogue._connect(tmp_path / catalogue.CATALOGUE_DB_FILE)) as conn:
            measurement_review._store(newer, conn)
            read = measurement_review.pending_checks
            for saved_id, paused in (("after", {"before"}), ("before", set()), ("after", {"before"})):
                newer["changes"][0]["card_id"] = saved_id
                measurement_review._store(newer, conn)
                assert read(tmp_path, rows, {"before"}) == paused
                assert read(tmp_path, rows, {"before"}) == paused
                assert read(tmp_path, rows, {"before"}, cached=False) == paused
            calls = []
            direct = measurement_review._saved_cards

            def counted(library, batch):
                calls.append(batch)
                return direct(library, batch)

            monkeypatch.setattr(measurement_review, "_saved_cards", counted)
            assert read(tmp_path, rows, {"after"}) == set()
            assert read(tmp_path, rows, {"before"}) == {"before"}
            assert not calls
            assert read(tmp_path, rows, {"before"}, cached=False) == {"before"}
            assert calls == [(newer["id"],)]
