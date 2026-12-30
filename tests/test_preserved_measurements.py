"""Protected supplemental passes never silently apply or erase untouched measurement decisions."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    identify,
    identity_review,
    measurement_review,
    protection,
    scan_backing,
    scans,
    sets,
)
from test_independent_decisions import row as make_indep_row
from test_review_queue_freshness import _make_card_row, _strip_new_queue_fields
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id, _open_app, _wait_preview
from test_unmeasured_undo import _tamper_jpeg


def _strip_undone_sources(root: Path, rid: str) -> None:
    with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db:
        raw, = db.execute("SELECT changes FROM measurement_runs WHERE id=?", (rid,)).fetchone()
        values = json.loads(raw)
        assert values[0].pop("_undone_sources")
        db.execute("UPDATE measurement_runs SET changes=? WHERE id=?", (json.dumps(values), rid))
        db.commit()


def _run_changes(root: Path, rid: str) -> list[dict]:
    with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db:
        raw, = db.execute("SELECT changes FROM measurement_runs WHERE id=?", (rid,)).fetchone()
        return json.loads(raw)


@pytest.mark.parametrize("via", ["update_card", "checklist"])
def test_legacy_first_undo_survives_relabel_detaching_protected_peer_and_undo(tmp_path, via):
    sets.add_set(tmp_path, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    owner = _make_card_row(tmp_path, "old1", player="TOM SEAVR", year="1981", brand="FLEER",
                           card_number="200", card_code="1981-FLEER-200-SEAVR")
    peer = _make_card_row(tmp_path, "old2", player="TOM SEAVR", year="1981", brand="FLEER",
                          card_number="200", card_code="1981-FLEER-200-SEAVR", shade=10,
                          read_by=identify.BY_HAND,
                          duplicate=duplicates.RESCAN, same_as="old1", protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        rid = _wait_preview(api, scope="card", card_id="old1")["id"]
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=rid, action=action, card_ids=["old1"]))
    _strip_undone_sources(tmp_path, rid)

    # Direct remeasure_groups against mutated in-memory rows must also preserve the legacy undo.
    staged = [row.copy() for row in app.read_catalogue(tmp_path)[1]]
    staged[0].update(player="TOM SEAVER", card_code="1981-FLEER-200-SEAVER")
    staged[1].update(duplicate="", same_as="", second_look=duplicates.SECOND_LOOK_REVIEW)
    app_cards.remeasure_groups(tmp_path, staged, {"old1", "old2"})
    assert not staged[0].get("scan_grade") and not staged[0].get("centering_worst")

    with closing(_open_app(tmp_path)) as api:
        if via == "update_card":
            event_id = api.update_card("old1", {"player": "TOM SEAVER"})["activity_id"]
        else:
            assert api._check_sets() == 1
            event_id = ""

    with closing(_open_app(tmp_path)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        after = _by_id(tmp_path)["old1"]
        assert after["card_code"] == "1981-FLEER-200-SEAVER"
        assert not after.get("scan_grade") and not after.get("centering_worst")
        assert "old1" in measurement_review.pending_checks(tmp_path, rows, {"old1"}, cached=False)
        assert not api.waiting(rows)[app.STEP_MEASURE]
        recheck = api.measure_card("old1")["measurement_run"]
        assert (recheck["saved"], recheck["pending"]) == (0, 1)
        if event_id:
            activity.undo(api, {"id": event_id})
            restored_rows = app.read_catalogue(tmp_path)[1]
            restored = {r["card_id"]: r for r in restored_rows}
            assert restored["old1"]["card_code"] == "1981-FLEER-200-SEAVR"
            assert restored["old2"]["duplicate"] == duplicates.RESCAN and restored["old2"]["same_as"] == "old1"
            assert not restored["old1"].get("scan_grade") and not restored["old1"].get("centering_worst")
            assert "old1" in measurement_review.pending_checks(tmp_path, restored_rows, {"old1"}, cached=False)
            assert not api.waiting(restored_rows)[app.STEP_MEASURE]


@pytest.mark.parametrize("legacy", [False, True])
def test_first_undo_survives_mini_relabel_detaching_protected_peer_and_undo(tmp_path, legacy):
    owner = _make_card_row(tmp_path, "old1", player="TOM SEAVER", year="1975", brand="TOPPS",
                           card_number="200", card_code="1975-TOPPS-200-SEAVER")
    peer = _make_card_row(tmp_path, "old2", player="TOM SEAVER", year="1975", brand="TOPPS",
                          card_number="200", card_code="1975-TOPPS-200-SEAVER", shade=10,
                          duplicate=duplicates.RESCAN, same_as="old1", protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        rid = _wait_preview(api, scope="card", card_id="old1")["id"]
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=rid, action=action, card_ids=["old1"]))
    if legacy:
        _strip_undone_sources(tmp_path, rid)

    with closing(_open_app(tmp_path)) as api:
        event_id = api.update_card("old1", {"brand": "TOPPS MINI"})["activity_id"]
        rows = app.read_catalogue(tmp_path)[1]
        after = {r["card_id"]: r for r in rows}
        assert after["old1"]["brand"] == "TOPPS MINI"
        assert not after["old1"].get("scan_grade") and not after["old1"].get("centering_worst")
        assert "old1" in measurement_review.pending_checks(tmp_path, rows, {"old1"}, cached=False)
        assert not api.waiting(rows)[app.STEP_MEASURE]

        activity.undo(api, {"id": event_id})
        restored_rows = app.read_catalogue(tmp_path)[1]
        restored = {r["card_id"]: r for r in restored_rows}
        assert restored["old1"]["brand"] == "TOPPS"
        assert restored["old2"]["duplicate"] == duplicates.RESCAN and restored["old2"]["same_as"] == "old1"
        assert not restored["old1"].get("scan_grade") and not restored["old1"].get("centering_worst")
        assert "old1" in measurement_review.pending_checks(tmp_path, restored_rows, {"old1"}, cached=False)
        assert not api.waiting(restored_rows)[app.STEP_MEASURE]


@pytest.mark.parametrize("legacy", [False, True])
def test_pending_independent_review_survives_confirm_mini_relabel_detaching_protected_peer_and_undo(tmp_path, legacy):
    owner = make_indep_row(tmp_path, "Box1-0001", blank=True, front_clip="bottom",
                           note=capture.NOTE_CUT_OFF, read_by="hand")
    owner.update(corners_seen="4", back_corners_seen="4", scan_grade="9", condition_grade="9",
                 centering_worst="52", centering_left_right="52/48", centering_top_bottom="51/49")
    app.write_catalogue(tmp_path, [], [owner])
    with closing(_open_app(tmp_path)) as api:
        assert _wait_preview(api, scope="card", card_id="Box1-0001")["protected"] == 1
    if legacy:
        _strip_new_queue_fields(tmp_path, "Box1-0001")
    columns, rows = app.read_catalogue(tmp_path)
    assert measurement_review.independent_review(tmp_path, rows[0])

    peer = make_indep_row(tmp_path, "Box1-0002", shade=10, same_as="Box1-0001",
                          duplicate=duplicates.RESCAN, protection=protection.MANUAL, read_by="hand")
    app.write_catalogue(tmp_path, columns, [*rows, peer])

    before_owner = _by_id(tmp_path)["Box1-0001"]
    with closing(_open_app(tmp_path)) as api:
        detail = identity_review.detail(api, "Box1-0001")
        confirmed = identity_review.decide(api, dict(
            card_id="Box1-0001", action="confirm", version=detail["version"],
            fields=dict(year="1975", brand="TOPPS MINI", card_number="1", player="PLAYER A"),
        ))
        after_owner = _by_id(tmp_path)["Box1-0001"]
        assert after_owner["brand"] == "TOPPS MINI"
        assert all(after_owner.get(k, "") == before_owner.get(k, "") for k in app_cards.MEASURE_COLUMNS)
        assert measurement_review.independent_review(tmp_path, after_owner)
        card = next(c for c in api.state()["cards"] if c["card_id"] == "Box1-0001")
        assert not card["scan_grade"] and card["measurement_hold"]

        activity.undo(api, {"id": confirmed["activity_id"]})
        restored = _by_id(tmp_path)
        assert restored["Box1-0001"]["brand"] == ""
        assert restored["Box1-0002"]["duplicate"] == duplicates.RESCAN
        assert all(restored["Box1-0001"].get(k, "") == before_owner.get(k, "") for k in app_cards.MEASURE_COLUMNS)
        assert measurement_review.independent_review(tmp_path, restored["Box1-0001"])
        card_after = next(c for c in api.state()["cards"] if c["card_id"] == "Box1-0001")
        assert not card_after["scan_grade"] and card_after["measurement_hold"]


@pytest.mark.parametrize("action", ["separate", "decide_duplicates", "delete", "rename", "rotate", "swap", "direct"])
def test_pending_first_measurement_not_silently_applied_when_protected_peer_changes(tmp_path, action):
    owner = make_indep_row(tmp_path, "Box1-0001", read_by="hand")
    peer = make_indep_row(tmp_path, "Box1-0002", shade=10, same_as="Box1-0001",
                          duplicate=duplicates.RESCAN, protection=protection.MANUAL, read_by="hand")
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        run = _wait_preview(api, scope="card", card_id="Box1-0001")
        assert run["pending"] == 1 and run["saved"] == 0
        if action == "separate":
            api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        elif action == "decide_duplicates":
            api.decide_duplicates({"card_ids": ["Box1-0002"], "duplicate": duplicates.COPY})
        elif action == "delete":
            api.delete_card("Box1-0002")
        elif action == "rename":
            api.update_card("Box1-0001", {"player": "RENAMED PLAYER"})
        elif action == "rotate":
            api.rotate_card("Box1-0002", "front", 90)
        elif action == "swap":
            api.swap_card("Box1-0002")
        else:
            staged = [row.copy() for row in app.read_catalogue(tmp_path)[1]]
            staged[1].update(duplicate=duplicates.COPY)
            app_cards.remeasure_groups(tmp_path, staged, {"Box1-0001", "Box1-0002"})
            assert not staged[0].get("scan_grade") and not staged[0].get("centering_worst")
            return
    after = _by_id(tmp_path)["Box1-0001"]
    assert not after.get("scan_grade") and not after.get("centering_worst")


@pytest.mark.parametrize("legacy", [False, True])
def test_two_loose_passes_undone_first_measurement_survives_third_protected_peer_and_relabel(tmp_path, legacy):
    sets.add_set(tmp_path, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    common = dict(year="1981", brand="FLEER", card_number="200", player="TOM SEAVR",
                  card_code="1981-FLEER-200-SEAVR")
    owner = _make_card_row(tmp_path, "Box1-0001", **common)
    peer1 = _make_card_row(tmp_path, "Box1-0002", shade=0, same_as="Box1-0001",
                           duplicate=duplicates.RESCAN, **common)
    peer2 = _make_card_row(tmp_path, "Box1-0003", shade=16, same_as="Box1-0001",
                           duplicate=duplicates.RESCAN, protection=protection.MANUAL,
                           read_by=identify.BY_HAND, **common)
    app.write_catalogue(tmp_path, [], [owner, peer1, peer2])

    with closing(_open_app(tmp_path)) as api:
        run = api.measure_card("Box1-0001")["measurement_run"]
        assert run["saved"] == 1
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["Box1-0001"]))
    if legacy:
        _strip_undone_sources(tmp_path, run["id"])

    # Direct remeasure_groups with detached protected 3rd pass must preserve BOTH loose passes.
    staged = [row.copy() for row in app.read_catalogue(tmp_path)[1]]
    staged[2]["duplicate"] = duplicates.COPY
    app_cards.remeasure_groups(tmp_path, staged, {"Box1-0001", "Box1-0002", "Box1-0003"})
    assert all(not staged[i].get("scan_grade") and not staged[i].get("centering_worst") for i in (0, 1))

    with closing(_open_app(tmp_path)) as api:
        event_id = api.update_card("Box1-0003", {"duplicate": duplicates.COPY})["activity_id"]
        rows = app.read_catalogue(tmp_path)[1]
        after = {r["card_id"]: r for r in rows}
        for cid in ("Box1-0001", "Box1-0002"):
            assert not after[cid].get("centering_worst") and not after[cid].get("scan_grade")
        assert "Box1-0001" in measurement_review.pending_checks(tmp_path, rows, {"Box1-0001"}, cached=False)

        # Undo separating the 3rd protected pass, then relabel BOTH loose passes via checklist.
        activity.undo(api, {"id": event_id})
        assert api._check_sets() == 2
        relabelled_rows = app.read_catalogue(tmp_path)[1]
        relabelled = {r["card_id"]: r for r in relabelled_rows}
        assert relabelled["Box1-0001"]["card_code"] == "1981-FLEER-200-SEAVER"
        assert relabelled["Box1-0002"]["card_code"] == "1981-FLEER-200-SEAVER"
        assert relabelled["Box1-0003"]["second_look"] == duplicates.SECOND_LOOK_REVIEW
        for cid in ("Box1-0001", "Box1-0002"):
            assert not relabelled[cid].get("centering_worst") and not relabelled[cid].get("scan_grade")
        assert "Box1-0001" in measurement_review.pending_checks(tmp_path, relabelled_rows, {"Box1-0001"}, cached=False)
        assert not api.waiting(relabelled_rows)[app.STEP_MEASURE]


@pytest.mark.parametrize("third_protected", [True, False])
def test_two_loose_passes_independent_pending_review_survives_third_peer_change_and_relabel(tmp_path, third_protected):
    sets.add_set(tmp_path, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    common = dict(year="1981", brand="FLEER", card_number="200", player="TOM SEAVR",
                  card_code="1981-FLEER-200-SEAVR")
    owner = _make_card_row(tmp_path, "Box1-0001", **common)
    peer1 = _make_card_row(tmp_path, "Box1-0002", shade=0, same_as="Box1-0001",
                           duplicate=duplicates.RESCAN, **common)
    app.write_catalogue(tmp_path, [], [owner, peer1])

    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card("Box1-0001")["measurement_run"]["saved"] == 1
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="Box1-0001")["protected"] == 1

    columns, rows = app.read_catalogue(tmp_path)
    before = {r["card_id"]: dict(r) for r in rows}
    assert measurement_review.independent_review(tmp_path, rows[0])

    peer2 = _make_card_row(
        tmp_path, "Box1-0003", shade=16, same_as="Box1-0001", duplicate=duplicates.RESCAN,
        read_by=identify.BY_HAND, **({"protection": protection.MANUAL} if third_protected else {}), **common,
    )
    app.write_catalogue(tmp_path, columns, [*rows, peer2])

    with closing(_open_app(tmp_path)) as api:
        if not third_protected:
            # Rotating the unused loose 3rd pass must measure ONLY peer2 and preserve [owner, peer1].
            api.rotate_card("Box1-0003", "front", 90)
            mid = _by_id(tmp_path)
            for cid in ("Box1-0001", "Box1-0002"):
                assert all(mid[cid].get(k, "") == before[cid].get(k, "") for k in app_cards.MEASURE_COLUMNS)
            assert mid["Box1-0003"].get("corners_seen")
        assert api._check_sets() == 2

    with closing(_open_app(tmp_path)) as api:
        after_rows = app.read_catalogue(tmp_path)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert after["Box1-0001"]["card_code"] == "1981-FLEER-200-SEAVER"
        assert after["Box1-0002"]["card_code"] == "1981-FLEER-200-SEAVER"
        for cid in ("Box1-0001", "Box1-0002"):
            assert all(after[cid].get(k, "") == before[cid].get(k, "") for k in app_cards.MEASURE_COLUMNS)
        assert measurement_review.independent_review(tmp_path, after["Box1-0001"])
        assert evidence_checks.holds(tmp_path, after_rows, grading=True)["Box1-0001"] == scan_backing.RECHECK
        card = next(c for c in api.state()["cards"] if c["card_id"] == "Box1-0001")
        assert not card["scan_grade"] and card["measurement_hold"]


def test_tampered_source_never_rebinds_undo_or_reaffirms_altered_evidence(tmp_path):
    sets.add_set(tmp_path, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    owner = _make_card_row(tmp_path, "old1", player="TOM SEAVR", year="1981", brand="FLEER",
                           card_number="200", card_code="1981-FLEER-200-SEAVR")
    peer = _make_card_row(tmp_path, "old2", player="TOM SEAVR", year="1981", brand="FLEER",
                          card_number="200", card_code="1981-FLEER-200-SEAVR", shade=10,
                          duplicate=duplicates.RESCAN, same_as="old1", protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        rid = _wait_preview(api, scope="card", card_id="old1")["id"]
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=rid, action=action, card_ids=["old1"]))
    _strip_undone_sources(tmp_path, rid)
    before_run = _run_changes(tmp_path, rid)

    _tamper_jpeg(tmp_path / owner["front_file"])
    with closing(_open_app(tmp_path)) as api:
        api.update_card("old1", {"player": "TOM SEAVER"})
        rows = app.read_catalogue(tmp_path)[1]
        assert not rows[0].get("scan_grade")
        assert "old1" not in measurement_review.pending_checks(tmp_path, rows, {"old1"}, cached=False)
        assert [r["card_id"] for r in api.waiting(rows)[app.STEP_MEASURE]] == ["old1"]
    assert _run_changes(tmp_path, rid) == before_run

    # A tampered independent review is never migrated or silently reaffirmed on relabel.
    owner2 = _make_card_row(tmp_path, "m1", player="TOM SEAVR", year="1981", brand="FLEER",
                            card_number="200", card_code="1981-FLEER-200-SEAVR", shade=4)
    peer2 = _make_card_row(tmp_path, "m2", player="TOM SEAVR", year="1981", brand="FLEER",
                           card_number="200", card_code="1981-FLEER-200-SEAVR", shade=12,
                           duplicate=duplicates.RESCAN, same_as="m1", protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [owner2, peer2])
    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card("m1")["measurement_run"]["saved"] == 1
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="m1")["protected"] == 1
        before_seal = _by_id(tmp_path)["m1"][scan_backing.MEASURE_MEDIA]
        _tamper_jpeg(tmp_path / owner2["front_file"])
        assert not measurement_review.independent_review(tmp_path, _by_id(tmp_path)["m1"])
        api.update_card("m1", {"brand": "FLEER MINI"})
        after_rows = app.read_catalogue(tmp_path)[1]
        after_m1 = _by_id(tmp_path)["m1"]
        assert after_m1[scan_backing.MEASURE_MEDIA] == before_seal
        assert evidence_checks.holds(tmp_path, after_rows, grading=True)["m1"] == scan_backing.RECHECK
        card = next(c for c in api.state()["cards"] if c["card_id"] == "m1")
        assert not card["scan_grade"]


def test_changed_record_superseded_authority_and_alignment_still_remeasure(tmp_path):
    # 1. Toggling cut-off note changes row_binding and must remeasure even when a protected peer detaches.
    owner = make_indep_row(tmp_path, "Box1-0001", read_by="hand")
    peer = make_indep_row(tmp_path, "Box1-0002", shade=10, same_as="Box1-0001",
                          duplicate=duplicates.RESCAN, protection=protection.MANUAL, read_by="hand")
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        run = api.measure_card("Box1-0001")["measurement_run"]
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=["Box1-0001"]))
        api.update_card("Box1-0001", {"note": capture.NOTE_CUT_OFF, "player": "PLAYER B"})
    after = _by_id(tmp_path)["Box1-0001"]
    assert after.get("corners_seen") and after.get("centering_worst")

    # 2. A superseded undo cannot block remeasurement, and rotating a contributing loose peer
    #    rechecks physical alignment instead of preserving the 2-pass group.
    c1 = make_indep_row(tmp_path, "Box2-0001", front_clip="top", back_clip="top", read_by="hand")
    c2 = make_indep_row(tmp_path, "Box2-0002", front_clip="top", back_clip="top", shade=0,
                        same_as="Box2-0001", duplicate=duplicates.RESCAN, read_by="hand")
    app.write_catalogue(tmp_path, [], [c1, c2])
    with closing(_open_app(tmp_path)) as api:
        r1 = _wait_preview(api, scope="card", card_id="Box2-0001")
        r2 = _wait_preview(api, scope="card", card_id="Box2-0001")
        measurement_review.decide(api, dict(run_id=r1["id"], action="apply", card_ids=["Box2-0001"]))
        measurement_review.decide(api, dict(run_id=r1["id"], action="undo", card_ids=["Box2-0001"]))
        measurement_review.decide(api, dict(run_id=r2["id"], action="apply", card_ids=["Box2-0001"]))
        cols, rows = app.read_catalogue(tmp_path)
        for r in rows:
            r.update(dict.fromkeys((*app_cards.MEASURE_COLUMNS, "measurement_revision"), ""))
        app.write_catalogue(tmp_path, cols, rows)
        # r1 was superseded by r2, so preserved_decisions must NOT keep the stale undo.
        assert not measurement_review.preserved_decisions(tmp_path, rows, rows=rows)

        # Apply clean 2-pass measurement with a 2-pass pending review, then alter the contributing
        # loose peer's front feed edge (contradictory physical alignment): preserved_decisions must
        # reject the altered evidence and remeasure_groups must record an alignment hold.
        assert api.measure_card("Box2-0001")["measurement_run"]["saved"] == 1
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="Box2-0001")["protected"] == 1
        assert measurement_review.independent_review(tmp_path, _by_id(tmp_path)["Box2-0001"])
        # Turn the contributing loose peer in-app: invalidates the 2-pass review and refreshes the pair.
        api.rotate_card("Box2-0002", "front", 90)
        assert not measurement_review.independent_review(tmp_path, _by_id(tmp_path)["Box2-0001"])
        # Introduce a perpendicular feed-edge conflict on the contributing loose peer:
        # preserved_decisions must not keep the stale review and remeasure_groups must clear the grade.
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="Box2-0001")["protected"] == 1
        assert measurement_review.independent_review(tmp_path, _by_id(tmp_path)["Box2-0001"])
        c2_front = tmp_path / _by_id(tmp_path)["Box2-0002"]["front_file"]
        with Image.open(c2_front) as img:
            bad = img.convert("RGB")
        scans.mark_edge(bad, "top")  # Landscape front marked along its long edge conflicts with portrait back.
        bad.save(c2_front, format="JPEG", quality=95, dpi=(600, 600), comment=bad.info["comment"])
        cols, rows = app.read_catalogue(tmp_path)
        assert not measurement_review.preserved_decisions(tmp_path, rows, rows=rows)
        # Without fresh joint turn authority, the altered pair is measured separately: peer gets alignment hold
        # and original drops the joint seal.
        separate = [r.copy() for r in rows]
        app_cards.remeasure_groups(tmp_path, separate, {"Box2-0001", "Box2-0002"})
        sep_by_id = {r["card_id"]: r for r in separate}
        assert not sep_by_id["Box2-0002"].get("scan_grade")
        assert sep_by_id["Box2-0002"].get(scan_backing.COLUMN) == "alignment"
        stamp = scan_backing.MEASURE_MEDIA
        assert rows[1][stamp] and sep_by_id["Box2-0002"][stamp] == rows[1][stamp]
        assert "|" not in (sep_by_id["Box2-0001"].get(scan_backing.MEASURE_MEDIA) or "")
        # With joint turn authority, both passes are rechecked together and both receive the alignment hold.
        app_cards.remeasure_groups(
            tmp_path, rows, {"Box2-0001", "Box2-0002"},
            turned_groups=frozenset({frozenset({"Box2-0001", "Box2-0002"})}),
        )
        by_id = {r["card_id"]: r for r in rows}
        assert not by_id["Box2-0001"].get("scan_grade")
        assert by_id["Box2-0001"].get(scan_backing.COLUMN) == "alignment"
        assert by_id["Box2-0002"].get(scan_backing.COLUMN) == "alignment"

    # 3. A seal referencing an outside detached pass is never treated as an independent 2-pass review.
    a1 = make_indep_row(tmp_path, "Box3-0001", read_by="hand")
    a2 = make_indep_row(tmp_path, "Box3-0002", shade=0, same_as="Box3-0001",
                        duplicate=duplicates.RESCAN, read_by="hand")
    a3 = make_indep_row(tmp_path, "Box3-0003", shade=4, read_by="hand")
    app.write_catalogue(tmp_path, [], [a1, a2, a3])
    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card("Box3-0001")["measurement_run"]["saved"] == 1
        cols, rows = app.read_catalogue(tmp_path)
        src1 = grader.measurement_source(tmp_path, rows[0])
        src3 = grader.measurement_source(tmp_path, rows[2])
        foreign = "|".join(sorted((
            grader.measurement_seal(src1, rows[0], rows[0], linked=True),
            grader.measurement_seal(src3, rows[2], rows[0], linked=True),
        )))
        rows[0][scan_backing.MEASURE_MEDIA] = rows[1][scan_backing.MEASURE_MEDIA] = foreign
        app.write_catalogue(tmp_path, cols, rows)
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="Box3-0001")["protected"] == 1
        assert not measurement_review.independent_review(tmp_path, _by_id(tmp_path)["Box3-0001"])


@pytest.mark.parametrize("bad", ["alias", "repeat", "separator", "missing", "type"])
def test_two_receipt_versions_for_one_scan_cannot_replace_a_detached_participant(tmp_path, bad):
    first = make_indep_row(tmp_path, "Box4-0001", shade=0)
    peer = make_indep_row(tmp_path, "Box4-0002", shade=2, duplicate=duplicates.RESCAN, same_as=first["card_id"])
    group = [first, peer]
    tokens = [grader._measurement_tokens(grader.measurement_source(tmp_path, scan), scan, first, linked=True)
              for scan in group]
    a, b = tokens[0][0], tokens[1][0]
    assert a and b and a != b
    valid = "|".join(sorted((a, b)))
    first[scan_backing.MEASURE_MEDIA] = valid
    assert protection.receipts_within_group(tmp_path, first, group, check_individual=True)
    assert not protection.missing_contributor(tmp_path, first, group)
    first[scan_backing.MEASURE_MEDIA] = {
        "alias": "|".join(sorted((a, tokens[0][2]))),
        "repeat": a + "|" + a,
        "separator": valid + "|",
        "missing": "|",
        "type": 17,
    }[bad]
    assert not protection.receipts_within_group(tmp_path, first, group, check_individual=True)
    assert protection.missing_contributor(tmp_path, first, group)
