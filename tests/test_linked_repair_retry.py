"""Incomplete confirmed linked groups hold for repair, and fresh protected holds allow guided retry."""

from __future__ import annotations

import shutil
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import (
    app,
    app_cards,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    guided,
    measurement_review,
    prices,
    rescan_center,
    scan_backing,
)
from prior_seal import prior_seal
from test_clipped_centering import _plain_passes
from test_guided_freshness import _tamper_jpeg_pixels
from test_review_queue_freshness import _add_guided_rescan, _make_card_row, _open_app


@pytest.fixture(scope="module")
def plain_templates(tmp_path_factory):
    """Build synthetic uncut and clipped pass fixtures once per module for fast isolated copies."""
    templates = {}
    for clipped in (False, True):
        root = tmp_path_factory.mktemp(f"plain_{clipped}")
        rows = _plain_passes(root, clipped=clipped)
        templates[clipped] = (root, rows)
    return templates


def _copy_passes(templates, dest: Path, *, clipped: bool) -> list[dict]:
    src_root, src_rows = templates[clipped]
    shutil.copytree(src_root / "images", dest / "images")
    return [row.copy() for row in src_rows]


def _link_guided_capture(api: app.CardApp, session: dict, scan_row: dict) -> dict:
    """Attach a prepared guided capture and confirm its link through rescan_center.resolve."""
    cid = session["current"]["card_id"]
    _, live = app.read_catalogue(api.library)
    original = next(r for r in live if r["card_id"] == cid)
    scan = scan_row.copy()
    scan.update(
        duplicate="",
        same_as="",
        rescan_target=cid,
        rescan_stamp=original["scanned_at"],
        rescan_code=original["card_code"],
        rescan_step=session["step"],
        rescan_sites="|".join(session["current"]["locations"]),
    )
    duplicates.hold(scan, "Compare the scans before combining.")
    cols, current = app.read_catalogue(api.library)
    current.append(scan)
    app.write_catalogue(api.library, list(dict.fromkeys([*cols, *scan])), current)
    return rescan_center.resolve(
        api,
        dict(
            card_id=scan["card_id"],
            target_id=cid,
            decision="link",
            stamp=scan["scanned_at"],
            target_stamp=original["scanned_at"],
            code=scan["card_code"],
        ),
    )


@pytest.mark.parametrize("clipped", [False, True], ids=["uncut", "clipped"])
@pytest.mark.parametrize("missing_idx", [0, 1], ids=["original", "rescan"])
@pytest.mark.parametrize("side", ["front_file", "back_file"])
@pytest.mark.parametrize("fault", ["empty", "deleted"])
@pytest.mark.parametrize("preview", [False, True], ids=["direct", "preview"])
def test_incomplete_linked_group_held_for_repair_never_drops_or_auto_applies(
    plain_templates, tmp_path, monkeypatch, clipped, missing_idx, side, fault, preview
):
    rows = _copy_passes(plain_templates, tmp_path, clipped=clipped)
    saved_rel = rows[missing_idx][side]
    saved_bytes = (tmp_path / saved_rel).read_bytes()
    if fault == "empty":
        rows[missing_idx][side] = ""
    else:
        (tmp_path / saved_rel).unlink()

    # Direct measured_row must never silently drop an incomplete pass or issue a single-pass seal.
    raw = app_cards.measured_row(tmp_path, rows[0], (rows[1],))
    assert raw == {scan_backing.COLUMN: "missing"}
    assert scan_backing.MEASURE_MEDIA not in raw

    app.write_catalogue(tmp_path, [], rows)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _, before = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, before, {"box-0001"}, "Linked", preview=preview)
        assert (run["pending"], run["protected"], run["saved"]) == (0, 1, 0)

        hist = measurement_review.history(tmp_path, run["id"])
        (change,) = hist["changes"]
        assert change["state"] == "protected"
        assert change["new"] is None
        assert not change.get("remeasure")
        assert change["reason"] == measurement_review.REPAIR_LINK

        # Catalogue stays untouched, with no partial/single-pass seal written.
        after = app.read_catalogue(tmp_path)[1]
        assert after == before
        assert not any(r.get(scan_backing.MEASURE_MEDIA) for r in after)
        assert not any(r.get("scan_grade") for r in after)

        with pytest.raises(app.ApiError) as exc:
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=["box-0001"]))
        assert exc.value.status == 409
        assert app.read_catalogue(tmp_path)[1] == before

        # Restoring the missing face clears the repair hold and produces valid linked seals.
        columns, repaired = app.read_catalogue(tmp_path)
        if fault == "empty":
            repaired[missing_idx][side] = saved_rel
            app.write_catalogue(tmp_path, columns, repaired)
        else:
            (tmp_path / saved_rel).write_bytes(saved_bytes)
        _, current = app.read_catalogue(tmp_path)
        _, restored = measurement_review.measure(api, current, {"box-0001"}, "Restored", preview=True)
        assert (restored["pending"], restored["protected"]) == (1, 0)
        measurement_review.decide(api, dict(action="apply", run_id=restored["id"], card_ids=["box-0001"]))
        final = app.read_catalogue(tmp_path)[1]
        expected_tb = "66/34" if clipped else "68/32"
        assert all(
            r["centering_top_bottom"] == expected_tb
            and r["scan_grade"] == "8"
            and "|" in r.get(scan_backing.MEASURE_MEDIA, "")
            for r in final
        )
        assert evidence_checks.joint_measurement(tmp_path, final)
        assert not evidence_checks.holds(tmp_path, final, grading=True)


@pytest.mark.parametrize("preview", [False, True], ids=["direct", "preview"])
@pytest.mark.parametrize("fault", ["empty", "deleted"])
def test_incomplete_linked_group_preserves_honest_grade_history_and_recovers_on_separate(
    plain_templates, tmp_path, monkeypatch, preview, fault
):
    rows = _copy_passes(plain_templates, tmp_path, clipped=False)
    orig, rescan = rows
    orig["own_grade"] = "7"
    app.write_catalogue(tmp_path, [], [orig])
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        api.measure_card("box-0001")
        cols, measured_orig = app.read_catalogue(tmp_path)
        assert measured_orig[0]["scan_grade"] == "8"

        if fault == "empty":
            rescan["front_file"] = ""
        else:
            (tmp_path / rescan["front_file"]).unlink()
        app.write_catalogue(tmp_path, list(dict.fromkeys([*cols, *rescan])), [measured_orig[0], rescan])
        _, before = app.read_catalogue(tmp_path)

        # Repeated previews/measures stay held with REPAIR_LINK instead of auto-applying or looping on REMEASURE_CUT.
        for label in ("First check", "Second check"):
            _, run = measurement_review.measure(api, before, {"box-0001"}, label, preview=preview)
            assert (run["pending"], run["protected"], run["saved"]) == (0, 1, 0)
            (change,) = measurement_review.history(tmp_path, run["id"])["changes"]
            assert change["state"] == "protected"
            assert change["old"] == 8 and change["new"] is None
            assert change["reason"] == measurement_review.REPAIR_LINK
            assert not change.get("remeasure")
            assert app.read_catalogue(tmp_path)[1] == before

        # Original retains honest saved grade in catalogue, while grading stays held until repaired or separated.
        assert before[0]["scan_grade"] == "8" and before[0]["own_grade"] == "7"
        assert evidence_checks.holds(tmp_path, before, grading=True)

        # Separating the incomplete pass clears the group hold and allows normal single-card measurement.
        cols, live = app.read_catalogue(tmp_path)
        live[1]["duplicate"] = duplicates.COPY
        app.write_catalogue(tmp_path, cols, live)
        _, separated = app.read_catalogue(tmp_path)
        assert not evidence_checks.holds(tmp_path, separated, {"box-0001"}, grading=True)


@pytest.mark.parametrize("fault", ["empty", "deleted"])
def test_three_pass_linked_group_does_not_drop_incomplete_third_pass(plain_templates, tmp_path, monkeypatch, fault):
    rows = _copy_passes(plain_templates, tmp_path, clipped=False)
    third = rows[1].copy()
    third.update(card_id="box-0003", scanned_at="2026-01-03")
    for side in ("front", "back"):
        src = tmp_path / rows[1][f"{side}_file"]
        dst = tmp_path / f"images/box/3_{side}.jpg"
        dst.write_bytes(src.read_bytes())
        third[f"{side}_file"] = f"images/box/3_{side}.jpg"
    if fault == "empty":
        third["front_file"] = ""
    else:
        (tmp_path / third["front_file"]).unlink()

    assert app_cards.measured_row(tmp_path, rows[0], (rows[1], third)) == {scan_backing.COLUMN: "missing"}
    app.write_catalogue(tmp_path, [], [*rows, third])
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _, before = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, before, {"box-0001"}, "Three passes", preview=False)
        assert (run["pending"], run["protected"], run["saved"]) == (0, 1, 0)
        (change,) = measurement_review.history(tmp_path, run["id"])["changes"]
        assert change["reason"] == measurement_review.REPAIR_LINK
        assert app.read_catalogue(tmp_path)[1] == before


def test_review_defense_in_depth_rejects_single_pass_seal_on_linked_group(plain_templates, tmp_path, monkeypatch):
    rows = _copy_passes(plain_templates, tmp_path, clipped=False)
    app.write_catalogue(tmp_path, [], rows)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _, before = app.read_catalogue(tmp_path)
        single = app_cards.measured_row(tmp_path, before[0])
        assert single.get(scan_backing.MEASURE_MEDIA) and "|" not in single[scan_backing.MEASURE_MEDIA]
        monkeypatch.setattr(app, "measured_row", lambda *a: dict(single))
        _, run = measurement_review.measure(api, before, {"box-0001"}, "Broken single seal", preview=False)
        assert (run["pending"], run["protected"], run["saved"]) == (0, 1, 0)
        (change,) = measurement_review.history(tmp_path, run["id"])["changes"]
        assert change["state"] == "protected" and change["new"] is None
        assert change["reason"] == measurement_review.REPAIR_LINK
        assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("clipped", [False, True], ids=["uncut", "clipped"])
def test_guided_fresh_protected_repair_original_missing_back_allows_retry(
    plain_templates, tmp_path, monkeypatch, clipped
):
    """Probe 2b regression: missing back on original stays protected REPAIR_LINK and allows guided retry."""
    rows = _copy_passes(plain_templates, tmp_path, clipped=clipped)
    orig = rows[0].copy()
    orig["back_file"] = ""
    app.write_catalogue(tmp_path, [], [orig])
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        api.measure_card("box-0001")
        _, before_link = app.read_catalogue(tmp_path)
        saved_grade = before_link[0]["scan_grade"]
        if not clipped:
            assert saved_grade == "8" and before_link[0]["corners_seen"] == "4"
        else:
            assert before_link[0]["corners_seen"] == "2"

        session = guided.update(api, {"action": "start", "card_ids": ["box-0001"]})["session"]
        assert session["current"]["phase"] == "ready"
        requested_locations = list(session["current"]["locations"])

        linked = _link_guided_capture(api, session, rows[1])
        run_id = linked["run_id"]
        raw_change = measurement_review._load(tmp_path, run_id)["changes"][0]
        assert raw_change["state"] == "protected"
        assert raw_change["reason"] == measurement_review.REPAIR_LINK
        assert raw_change["new"] is None
        assert set(raw_change["locations"]) == set(requested_locations)

        _, after_link = app.read_catalogue(tmp_path)
        assert after_link[0]["scan_grade"] == saved_grade
        assert measurement_review._cut_preview_outdated(tmp_path, raw_change, after_link) is False

        view = guided.view(tmp_path, after_link)
        cur = view["current"]
        assert cur["phase"] == "result"
        assert cur["state"] == "protected"
        assert cur["ok"] is False
        assert cur["new"] is None
        assert cur["message"] == measurement_review.REPAIR_LINK
        assert "Measure again" not in cur["message"]
        assert set(cur["missing"]) == set(requested_locations)

        with pytest.raises(app.ApiError, match="missing evidence") as accept_err:
            guided.update(api, {"action": "accept", "version": view["version"]})
        assert accept_err.value.status == 409
        with pytest.raises(app.ApiError) as apply_err:
            measurement_review.decide(api, dict(action="apply", run_id=run_id, card_ids=["box-0001"]))
        assert apply_err.value.status == 409

        retried = guided.update(api, {"action": "retry", "version": view["version"]})["session"]
        assert retried["retries"] == 1
        assert retried["step"] != session["step"]
        assert retried["current"]["phase"] == "ready"
        token = guided.capture_options(tmp_path, app.read_catalogue(tmp_path)[1], "box-0001", retried["step"])
        assert token["rescan_step"] == retried["step"]


@pytest.mark.parametrize("side", ["front_file", "back_file"])
@pytest.mark.parametrize("fault", ["empty", "deleted"])
@pytest.mark.parametrize("clipped", [False, True], ids=["uncut", "clipped"])
def test_guided_fresh_protected_repair_rescan_missing_face_allows_retry(
    plain_templates, tmp_path, monkeypatch, side, fault, clipped
):
    rows = _copy_passes(plain_templates, tmp_path, clipped=clipped)
    orig = rows[0].copy()
    app.write_catalogue(tmp_path, [], [orig])
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        api.measure_card("box-0001")
        if not clipped:
            # Queue an explicit manual capture request so the complete uncut original is on the pull list.
            _, live = app.read_catalogue(tmp_path)
            catalogue.commit_review(
                tmp_path,
                lambda db: measurement_review.save_record(
                    db,
                    "box-0001",
                    dict(
                        stamp=live[0]["scanned_at"],
                        revision=live[0].get("measurement_revision") or "",
                        locations=["front top-left corner"],
                        reason="Check front top-left corner.",
                        priority=0,
                        manual=True,
                    ),
                ),
            )
        session = guided.update(api, {"action": "start", "card_ids": ["box-0001"]})["session"]
        expected_locations = list(session["current"]["locations"])

        bad_rescan = rows[1].copy()
        if fault == "empty":
            bad_rescan[side] = ""
        else:
            (tmp_path / bad_rescan[side]).unlink()

        linked = _link_guided_capture(api, session, bad_rescan)
        assert linked["linked"]
        view = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        cur = view["current"]
        assert cur["phase"] == "result"
        assert cur["state"] == "protected"
        assert cur["ok"] is False
        assert cur["new"] is None
        assert cur["message"] == measurement_review.REPAIR_LINK
        assert set(cur["missing"]) == set(expected_locations)

        retried = guided.update(api, {"action": "retry", "version": view["version"]})["session"]
        assert retried["retries"] == 1
        assert retried["current"]["phase"] == "ready"


@pytest.mark.parametrize("hold_kind,expected_advice", [
    ("missing", measurement_review.REPAIR_LINK),
    ("scale", scan_backing.SCALE_ADVICE),
    ("alignment", scan_backing.ALIGNMENT_ADVICE),
    ("print", scan_backing.PRINT_ADVICE),
])
def test_guided_fresh_protected_holds_preserve_advice_and_allow_retry(
    tmp_path, monkeypatch, hold_kind, expected_advice
):
    cheap = dict(price_product=prices.BY_HAND, price_ungraded="0.50", price_psa9="", price_psa10="")
    orig = _make_card_row(
        tmp_path, "c1", front_clip="top", back_clip="", upside_down=False, shade=0,
        scanned_at="2026-02-01T10:00:01", **cheap,
    )
    app_cards.measure_centering(tmp_path, [orig])
    app.write_catalogue(tmp_path, [], [orig])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        requested = list(session["current"]["locations"])
        assert requested == ["front top-left corner", "front top-right corner"]

        if hold_kind == "print":
            # commit_links rejects print at link time; simulate a stored fresh protected print run on the linked pair.
            with monkeypatch.context() as patch:
                patch.setattr(app, "measured_row", lambda *a: {scan_backing.COLUMN: "scale"})
                res = _add_guided_rescan(api, session, scan_id="s2", front_clip="bottom")
            run_id = res["current"]["run_id"]
            stored = measurement_review._load(tmp_path, run_id)
            stored["changes"][0]["after"][scan_backing.COLUMN] = "print"
            stored["changes"][0]["reason"] = scan_backing.PRINT_ADVICE
            catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))
            res = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        else:
            with monkeypatch.context() as patch:
                patch.setattr(app, "measured_row", lambda *a: {scan_backing.COLUMN: hold_kind})
                res = _add_guided_rescan(api, session, scan_id="s2", front_clip="bottom")

        cur = res["current"]
        assert cur["phase"] == "result"
        assert cur["state"] == "protected"
        assert cur["ok"] is False
        assert cur["new"] is None
        assert cur["front"] == "" and cur["back"] == ""
        assert cur["level"] == "unrated"
        assert cur["message"] == expected_advice
        assert set(cur["missing"]) == set(requested)
        assert "backed" not in cur

        with pytest.raises(app.ApiError, match="missing evidence") as err:
            guided.update(api, dict(action="accept", version=res["version"]))
        assert err.value.status == 409

        retried = guided.update(api, dict(action="retry", version=res["version"]))["session"]
        assert retried["retries"] == 1
        assert retried["current"]["phase"] == "ready"

        # A subsequent complete opposite-edge pass succeeds cleanly after retry.
        complete = _add_guided_rescan(api, retried, scan_id="s3", front_clip="bottom")
        assert complete["current"]["phase"] == "result"
        assert complete["current"]["state"] == "pending"
        assert complete["current"]["ok"] is True
        accepted = guided.update(api, dict(action="accept", version=complete["version"]))["session"]
        assert accepted["accepted"] == 1
        final_rows = app.read_catalogue(tmp_path)[1]
        assert evidence_checks.joint_measurement(tmp_path, final_rows)


@pytest.mark.parametrize("tamper", [
    "legacy_cut_border_v1_measured_protected",
    "missing_seal_measured_protected",
    "mixed_hold_and_corners",
    "hold_with_new_grade",
    "hold_with_non_unrated_level",
    "backing_unverified_without_seal",
    "backing_none_without_seal",
    "backing_partial_without_seal",
    "pending_state_with_missing_hold",
])
def test_obsolete_measured_protected_tampered_and_unsealed_backing_stay_blocked(tmp_path, monkeypatch, tamper):
    cheap = dict(price_product=prices.BY_HAND, price_ungraded="0.50", price_psa9="", price_psa10="")
    orig = _make_card_row(
        tmp_path, "c1", front_clip="top", back_clip="", upside_down=False, shade=0,
        scanned_at="2026-02-01T10:00:01", note=capture.NOTE_CUT_OFF, **cheap,
    )
    app_cards.measure_centering(tmp_path, [orig])
    app.write_catalogue(tmp_path, [], [orig])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        # Create a real protected same-direction pass (valid linked seal) or pending pass.
        if tamper == "pending_state_with_missing_hold":
            res = _add_guided_rescan(api, session, scan_id="s2", front_clip="bottom")
            assert res["current"]["state"] == "pending"
        else:
            res = _add_guided_rescan(api, session, scan_id="s2", front_clip="top")
            assert res["current"]["state"] == "protected"
        run_id = res["current"]["run_id"]
        stored = measurement_review._load(tmp_path, run_id)
        change = stored["changes"][0]
        after = change["after"]
        group = measurement_review._groups(app.read_catalogue(tmp_path)[1])["c1"]

        if tamper == "legacy_cut_border_v1_measured_protected":
            seals = []
            for member in group:
                src = grader.measurement_source(tmp_path, member)
                if capture.intake_cut(member):
                    seals.append(prior_seal(src, member, after, "cut-border-v1"))
                else:
                    seals.append(grader.measurement_seal(src, member, after))
            after[scan_backing.MEASURE_MEDIA] = "|".join(sorted(seals))
        elif tamper == "missing_seal_measured_protected":
            after[scan_backing.MEASURE_MEDIA] = ""
        elif tamper == "mixed_hold_and_corners":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="missing", corners_seen="4")
            change.update(new=None, front="", back="", level="unrated", reason=measurement_review.REPAIR_LINK)
        elif tamper == "hold_with_new_grade":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="missing")
            change.update(new=9, front="", back="", level="unrated", reason=measurement_review.REPAIR_LINK)
        elif tamper == "hold_with_non_unrated_level":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="missing")
            change.update(new=None, front="", back="", level="high", reason=measurement_review.REPAIR_LINK)
        elif tamper == "backing_unverified_without_seal":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="unverified")
            change.update(new=None, front="", back="", level="unrated", reason="Unverified backing.")
        elif tamper == "backing_none_without_seal":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="none")
            change.update(new=None, front="", back="", level="unrated", reason="No backing.")
        elif tamper == "backing_partial_without_seal":
            after.update(
                dict.fromkeys(app_cards.MEASURE_COLUMNS, ""),
                backing_sites="|".join(sorted(scan_backing.SITES - {"front top-left"})),
            )
            change.update(new=None, front="", back="", level="unrated", reason="Partial backing.")
        elif tamper == "pending_state_with_missing_hold":
            after.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""), backing_sites="missing")
            change.update(new=None, front="", back="", level="unrated", reason=measurement_review.REPAIR_LINK)

        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))
        assert measurement_review._cut_preview_outdated(tmp_path, change, group) is True

        shown = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert shown["current"]["phase"] == "changed"
        assert "Measure again" in shown["current"]["message"]
        assert "new" not in shown["current"]
        with pytest.raises(app.ApiError, match="Open the current card"):
            guided.update(api, dict(action="retry", version=shown["version"]))
        with pytest.raises(app.ApiError) as apply_err:
            measurement_review.decide(api, dict(action="apply", run_id=run_id, card_ids=["c1"]))
        assert apply_err.value.status == 409


@pytest.mark.parametrize("mutation", [
    "scan_disk_tamper",
    "peer_disk_tamper",
    "unlink_peer",
    "rotate_peer",
    "newly_eligible_peer",
    "deleted_orig_back",
    "missing_archived_original",
])
def test_fresh_protected_hold_still_invalidates_on_peer_or_file_mutation(tmp_path, monkeypatch, mutation):
    cheap = dict(price_product=prices.BY_HAND, price_ungraded="0.50", price_psa9="", price_psa10="")
    orig = _make_card_row(
        tmp_path, "c1", front_clip="top", back_clip="", upside_down=False, shade=0,
        scanned_at="2026-02-01T10:00:01", **cheap,
    )
    if mutation == "missing_archived_original":
        # Give orig intact archived originals so deleting one triggers evidence_checks.problem == "missing".
        originals = tmp_path / capture.ORIGINALS_DIR / "Box1"
        originals.mkdir(parents=True, exist_ok=True)
        for idx, side in enumerate(("front", "back"), 1):
            src = tmp_path / orig[f"{side}_file"]
            archived = originals / f"Box1-0001_source_{idx}.jpg"
            archived.write_bytes(src.read_bytes())
            orig[f"{side}_original"] = str(archived.relative_to(tmp_path))
            orig[f"{side}_crop_sha256"] = orig[f"{side}_input_sha256"]
        orig.update(folder_originals="yes", capture_source="photo", scan_pairing="named")
    app_cards.measure_centering(tmp_path, [orig])
    peer = _make_card_row(
        tmp_path, "p1", front_clip="top", back_clip="", upside_down=False, shade=2,
        scanned_at="2026-02-01T10:00:02", duplicate="rescan", same_as="c1", **cheap,
    )
    app_cards.measure_centering(tmp_path, [peer])
    prot = _make_card_row(
        tmp_path, "p_prot", front_clip="bottom", back_clip="", upside_down=False, shade=4,
        scanned_at="2026-02-01T10:00:03", duplicate="rescan", same_as="c1", protection="manual", **cheap,
    )
    app.write_catalogue(tmp_path, [], [orig, peer, prot])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        with monkeypatch.context() as patch:
            patch.setattr(app, "measured_row", lambda *a: {scan_backing.COLUMN: "scale"})
            res = _add_guided_rescan(api, session, scan_id="s2", front_clip="bottom")
        assert res["current"]["phase"] == "result" and res["current"]["state"] == "protected"

        if mutation == "scan_disk_tamper":
            _tamper_jpeg_pixels(tmp_path / "images/s2_front.jpg")
        elif mutation == "peer_disk_tamper":
            _tamper_jpeg_pixels(tmp_path / "images/p1_front.jpg")
        elif mutation == "unlink_peer":
            api.update_card("p1", {"duplicate": "copy"})
        elif mutation == "rotate_peer":
            api.rotate_card("p1", "front", 180)
        elif mutation == "newly_eligible_peer":
            api.update_card("p_prot", {"protection": ""})
        elif mutation == "deleted_orig_back":
            (tmp_path / orig["back_file"]).unlink()
        elif mutation == "missing_archived_original":
            (tmp_path / orig["back_original"]).unlink()

        shown = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert shown["current"]["phase"] == "changed"
        if mutation in ("deleted_orig_back", "missing_archived_original"):
            assert "original files" in shown["current"]["message"]
        with pytest.raises(app.ApiError, match="Open the current card"):
            guided.update(api, dict(action="retry", version=shown["version"]))


def test_protected_peer_and_positive_single_and_complete_linked_controls(plain_templates, tmp_path, monkeypatch):
    # 1. Single complete card & single front-only card both measure normally.
    rows = _copy_passes(plain_templates, tmp_path, clipped=False)
    complete_single = rows[0].copy()
    front_only_single = rows[0].copy() | {"back_file": ""}
    m_complete = app_cards.measured_row(tmp_path, complete_single)
    assert prices.scan_grade(m_complete) == 8 and m_complete.get(scan_backing.MEASURE_MEDIA)
    m_front = app_cards.measured_row(tmp_path, front_only_single)
    assert m_front["corners_seen"] == "4" and not m_front.get("back_corners_seen")
    assert prices.scan_grade(m_front) == 8

    # 2. Protected peer missing a back stays excluded and does not block measuring a loose single card.
    prot_peer = rows[1].copy() | {"protection": "manual", "back_file": ""}
    m_with_prot = app_cards.measured_row(tmp_path, complete_single, (prot_peer,))
    assert prices.scan_grade(m_with_prot) == 8 and m_with_prot.get(scan_backing.MEASURE_MEDIA)

    # 3. Complete uncut and clipped linked groups measure, apply, and undo cleanly with honest grade history.
    for clipped in (False, True):
        lib = tmp_path / f"complete_{clipped}"
        group = _copy_passes(plain_templates, lib, clipped=clipped)
        group[0]["own_grade"] = "9"
        app.write_catalogue(lib, [], group)
        app.save_settings(lib, {"auto": False, "notify": False})
        with closing(_open_app(lib, monkeypatch)) as api:
            _, before = app.read_catalogue(lib)
            _, run = measurement_review.measure(api, before, {"box-0001"}, "Complete", preview=True)
            assert (run["pending"], run["protected"]) == (1, 0)
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=["box-0001"]))
            applied = app.read_catalogue(lib)[1]
            assert evidence_checks.joint_measurement(lib, applied)
            assert not evidence_checks.holds(lib, applied, grading=True)
            assert all(r["scan_grade"] == "8" and "|" in r[scan_backing.MEASURE_MEDIA] for r in applied)
            assert applied[0]["own_grade"] == "9"

            measurement_review.decide(api, dict(action="undo", run_id=run["id"], card_ids=["box-0001"]))
            undone = app.read_catalogue(lib)[1]
            assert all(not r.get("scan_grade") for r in undone)
            assert undone[0]["own_grade"] == "9"
