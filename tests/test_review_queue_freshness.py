"""Review queue freshness across rotations, swaps, unlinks, protection resets, reopen and guided sessions."""

from __future__ import annotations

import hashlib
import threading
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from card_grading import (
    acquisition_positions,
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    condition,
    evidence_checks,
    guided,
    measurement_review,
    rescan_center,
    scan_backing,
    scans,
    storage,
)
from independent_faces import linked_reading

PAPER = (245, 245, 238)
BACKING = (198, 207, 215)
ALL_SITES = "|".join(f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS)


def _card_image(side: str, *, clip: str = "", upside_down: bool = False, shade: int = 0) -> Image.Image:
    """Build a crisp synthetic 600 dpi card image with unambiguous asymmetric front/back artwork."""
    width, height, margin = 1500, 2100, 24
    image = Image.new("RGB", (width + 2 * margin, height + 2 * margin), BACKING)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((margin, margin, margin + width - 1, margin + height - 1), radius=10, fill=PAPER)
    # Uniform printed frame with strong contrast for centering, plus asymmetric inner shapes for 0/180 registration.
    border = 110
    if side == "front":
        frame = (36 + shade, 72, 138)
        draw.rectangle((margin + border, margin + border,
                        margin + width - border - 1, margin + height - border - 1), fill=frame)
        draw.rectangle((margin + 220, margin + 220, margin + 1280, margin + 620), fill=(214, 168, 54))
        draw.rectangle((margin + 240, margin + 1350, margin + 620, margin + 1840), fill=(184, 58, 58))
        draw.ellipse((margin + 880, margin + 1400, margin + 1240, margin + 1780), fill=(64, 154, 102))
    else:
        frame = (98, 66 + shade, 48)
        draw.rectangle((margin + border, margin + border,
                        margin + width - border - 1, margin + height - border - 1), fill=frame)
        draw.rectangle((margin + 240, margin + 260, margin + 840, margin + 560), fill=(220, 214, 194))
        draw.rectangle((margin + 780, margin + 1480, margin + 1260, margin + 1840), fill=(48, 104, 128))
    if upside_down:
        image = image.rotate(180)
    if clip == "bottom":
        image = image.crop((0, 0, image.width, image.height - margin))
        scans.mark_edge(image, "bottom")
    elif clip == "top":
        image = image.crop((0, margin, image.width, image.height))
        scans.mark_edge(image, "top")
    return image


def _save_jpeg(path: Path, image: Image.Image) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    comment = image.info.get("comment", b"")
    image.save(path, format="JPEG", quality=95, dpi=(600, 600), **({"comment": comment} if comment else {}))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_card_row(
    library: Path,
    card_id: str,
    *,
    front_clip: str = "",
    back_clip: str = "",
    upside_down: bool = False,
    shade: int = 0,
    **extra,
) -> dict:
    front_rel = f"images/{card_id}_front.jpg"
    back_rel = f"images/{card_id}_back.jpg"
    front_sha = _save_jpeg(library / front_rel, _card_image("front", clip=front_clip,
                                                            upside_down=upside_down, shade=shade))
    back_sha = _save_jpeg(library / back_rel, _card_image("back", clip=back_clip,
                                                          upside_down=upside_down, shade=shade))
    row = dict(
        card_id=card_id,
        batch="Box1",
        scanned_at=f"2026-02-01T10:00:0{card_id[-1]}" if card_id[-1].isdigit() else "2026-02-01T10:00:00",
        status="ok",
        dpi="600",
        front_file=front_rel,
        back_file=back_rel,
        front_input_sha256=front_sha,
        back_input_sha256=back_sha,
        player="SAMPLE PLAYER",
        year="1981",
        brand="TOPPS",
        card_number="10",
        card_code="1981-TOPPS-10-PLAYER",
        note="",
        price_ungraded="5.00",
        price_psa9="40.00",
        price_psa10="120.00",
    )
    return row | extra


def _open_app(library: Path, monkeypatch) -> app.CardApp:
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "grader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "guide_version", lambda self: "")
    return app.CardApp(library, "", "")


def _preview(api: app.CardApp, **kwargs) -> dict:
    measurement_review.preview(api, kwargs)
    job = api.jobs["work"]
    for _ in range(400):
        if job.state != "running":
            break
        threading.Event().wait(0.01)
    assert job.state == "done", job.log
    return measurement_review.history(api.library, job.run_id)


def _strip_new_queue_fields(library: Path, cid: str) -> dict:
    """Simulate a persisted legacy rescan_queue row created before freshness bindings existed."""
    legacy_keys = ("stamp", "grading_hold", "hold_run", "reason", "locations",
                   "priority", "limit", "revision", "manual", "pulled", "pulled_revision",
                   "returned_for", "personal")
    raw = measurement_review.queue_records(library)[cid]
    legacy = {k: v for k, v in raw.items() if k in legacy_keys}
    catalogue.commit_review(library, lambda db: measurement_review.save_record(db, cid, legacy))
    return legacy


def _add_guided_rescan(
    api: app.CardApp,
    session: dict,
    *,
    scan_id: str,
    front_clip: str,
    back_clip: str = "",
    upside_down: bool = False,
) -> dict:
    cid = session["current"]["card_id"]
    meta = rescan_center.prepare(
        api.library,
        dict(second_look=True, rescan_target=cid, batch="Box1", rescan_step=session["step"]),
    )
    columns, rows = app.read_catalogue(api.library)
    original = next(r for r in rows if r["card_id"] == cid)
    scan = _make_card_row(
        api.library,
        scan_id,
        front_clip=front_clip,
        back_clip=back_clip,
        upside_down=upside_down,
        shade=2,
        scanned_at="2026-02-02T12:00:00",
        player=original["player"],
        year=original["year"],
        brand=original["brand"],
        card_number=original["card_number"],
        card_code=original["card_code"],
    ) | meta
    app.write_catalogue(api.library, columns, rows + [scan])
    rescan_center.join(api, app.Job("Combine", False))
    rows_by_id = {r["card_id"]: r for r in app.read_catalogue(api.library)[1]}
    rescan_center.resolve(
        api,
        dict(
            card_id=scan_id,
            stamp=rows_by_id[scan_id]["scanned_at"],
            decision="link",
            target_id=cid,
            target_stamp=rows_by_id[cid]["scanned_at"],
            code=rows_by_id[scan_id]["card_code"],
        ),
    )
    return guided.view(api.library, app.read_catalogue(api.library)[1])


@pytest.mark.parametrize("persisted_legacy", [False, True])
def test_upside_down_rotate_180_expires_stale_queue_and_blocks_same_direction_rescan(
    tmp_path, monkeypatch, persisted_legacy
):
    """A half turn changes which corners need another view even if the revision was empty."""
    # Start with an upside-down 600dpi duplex (front bottom clipped) and legacy saved scores.
    row = _make_card_row(
        tmp_path,
        "c1",
        front_clip="bottom",
        back_clip="",
        upside_down=True,
        centering_worst="52",
        condition_grade="9",
        scan_grade="9",
        corners_seen="4",
        back_corners_seen="4",
        feed_edge_ceilings="[]",
        measured_sites="",
        measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = _preview(api, scope="card", card_id="c1")
        assert run["protected"] == 1
        if persisted_legacy:
            _strip_new_queue_fields(tmp_path, "c1")

        # Negative control: BEFORE rotation, this protected preview is current and legitimate,
        # even though its queued sites differ from the earlier saved row (measured_sites='').
        before_rows = app.read_catalogue(tmp_path)[1]
        before_records = measurement_review.queue_records(tmp_path)
        assert measurement_review.active(before_rows[0], before_records["c1"])
        assert measurement_review.grading_hold(before_rows[0], before_records["c1"])
        assert evidence_checks.holds(tmp_path, before_rows, grading=True).get("c1") == "measurement_hold"
        before_item = next(i for i in api.state()["rescan_center"] if i["card_id"] == "c1")
        assert before_item["requested"] is True
        assert set(before_item["locations"]) == {"front bottom-left corner", "front bottom-right corner"}

        # Rotate both faces 180 degrees upright: remeasures without setting measurement_revision.
        front_turn = api.rotate_card("c1", "front", 180)
        back_turn = api.rotate_card("c1", "back", 180)

    # Reopen on a fresh CardApp instance.
    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        _, rows = app.read_catalogue(tmp_path)
        saved = rows[0]
        assert saved.get("measurement_revision", "") == ""
        assert set(measurement_review.missing_sites(saved)) == {"front top-left corner", "front top-right corner"}

        records = measurement_review.queue_records(tmp_path)
        assert not measurement_review.active(saved, records["c1"])
        assert not measurement_review.grading_hold(saved, records["c1"])
        assert evidence_checks.holds(tmp_path, rows, grading=True).get("c1") != "measurement_hold"
        assert "c1" not in measurement_review.requests(tmp_path, rows)

        center_item = next(i for i in reopened.state()["rescan_center"] if i["card_id"] == "c1")
        assert center_item["requested"] is False
        assert set(center_item["locations"]) == {"front top-left corner", "front top-right corner"}

        # Starting a guided session uses the current missing top sites, not stale bottom sites.
        session = guided.update(reopened, dict(action="start", card_ids=["c1"]))["session"]
        assert set(session["current"]["locations"]) == {"front top-left corner", "front top-right corner"}

        # A same-direction rescan (top clipped again — adds nothing) must be rejected.
        same_dir = _add_guided_rescan(reopened, session, scan_id="c2", front_clip="top", upside_down=False)
        assert same_dir["current"]["phase"] == "result"
        assert same_dir["current"]["state"] == "protected"
        assert same_dir["current"]["ok"] is False
        assert set(same_dir["current"]["missing"]) == {"front top-left corner", "front top-right corner"}
        with pytest.raises(app.ApiError, match="missing evidence") as refused:
            guided.update(reopened, dict(action="accept", version=same_dir["version"]))
        assert refused.value.status == 409

        # Retry with an opposite-edge rescan (bottom clipped — supplies top corners) succeeds cleanly.
        retry = guided.update(reopened, dict(action="retry", version=same_dir["version"]))["session"]
        assert retry["current"]["phase"] == "ready"
        opposite = _add_guided_rescan(reopened, retry, scan_id="c3", front_clip="bottom", upside_down=False)
        assert opposite["current"]["phase"] == "result"
        assert opposite["current"]["ok"] is True
        accepted = guided.update(reopened, dict(action="accept", version=opposite["version"]))["session"]
        assert accepted["accepted"] == 1
        final = app.read_catalogue(tmp_path)[1][0]
        assert (final["corners_seen"], final["back_corners_seen"]) == ("4", "4")

    # Separate control: undoing both 180 rotations restores the legitimate pre-rotation hold.
    undo_dir = tmp_path / "undo_control"
    undo_dir.mkdir()
    row_u = _make_card_row(
        undo_dir, "u1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(undo_dir, [], [row_u])
    with closing(_open_app(undo_dir, monkeypatch)) as api_u:
        assert _preview(api_u, scope="card", card_id="u1")["protected"] == 1
        if persisted_legacy:
            _strip_new_queue_fields(undo_dir, "u1")
        t1 = api_u.rotate_card("u1", "front", 180)
        t2 = api_u.rotate_card("u1", "back", 180)
        assert not measurement_review.active(app.read_catalogue(undo_dir)[1][0],
                                             measurement_review.queue_records(undo_dir)["u1"])
        activity.undo(api_u, {"id": t2["activity_id"]})
        activity.undo(api_u, {"id": t1["activity_id"]})
        restored_row = app.read_catalogue(undo_dir)[1][0]
        assert measurement_review.active(restored_row, measurement_review.queue_records(undo_dir)["u1"])
        assert measurement_review.grading_hold(restored_row, measurement_review.queue_records(undo_dir)["u1"])
        item_u = next(i for i in api_u.state()["rescan_center"] if i["card_id"] == "u1")
        assert item_u["requested"] is True
        assert set(item_u["locations"]) == {"front bottom-left corner", "front bottom-right corner"}
    assert front_turn["activity_id"] and back_turn["activity_id"]


def test_measure_waiting_leaves_empty_revision_and_rotate_invalidates_protected_preview(tmp_path, monkeypatch):
    """Verify the _measure_waiting -> legacy/protected preview -> rotate_card 180 path."""
    row = _make_card_row(tmp_path, "m1", front_clip="bottom", back_clip="", upside_down=True)
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert api._measure_waiting(app.Job("Measure", False)) == 1
        columns, rows = app.read_catalogue(tmp_path)
        assert rows[0].get("measurement_revision", "") == ""
        assert set(measurement_review.missing_sites(rows[0])) == {
            "front bottom-left corner", "front bottom-right corner",
        }
        # Simulate earlier legacy 4-corner score on that scan (revision='') then protected preview.
        rows[0].update(corners_seen="4", back_corners_seen="4", scan_grade="9",
                       condition_grade="9", measured_sites="", measurement_revision="",
                       measurement_media_sha256="")
        app.write_catalogue(tmp_path, columns, rows)
        run = _preview(api, scope="card", card_id="m1")
        assert run["protected"] == 1
        api.rotate_card("m1", "front", 180)
        api.rotate_card("m1", "back", 180)
        _, after = app.read_catalogue(tmp_path)
        assert not measurement_review.active(after[0], measurement_review.queue_records(tmp_path)["m1"])
        item = next(i for i in api.state()["rescan_center"] if i["card_id"] == "m1")
        assert item["requested"] is False
        assert set(item["locations"]) == {"front top-left corner", "front top-right corner"}


@pytest.mark.parametrize("stage", ["ready", "compare", "result_pending", "result_saved"])
def test_already_started_persisted_session_with_stale_bottom_sites_is_blocked(tmp_path, monkeypatch, stage):
    """A guided session persisted before the fix (with stale bottom sites after rotate_card 180)
    must become phase='changed' and block capture, link acceptance, and direct apply."""
    row = _make_card_row(
        tmp_path, "s1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run1 = _preview(api, scope="card", card_id="s1")
        assert run1["protected"] == 1
        _strip_new_queue_fields(tmp_path, "s1")
        api.rotate_card("s1", "front", 180)
        api.rotate_card("s1", "back", 180)

        columns, rows = app.read_catalogue(tmp_path)
        rotated = rows[0]
        assert set(measurement_review.missing_sites(rotated)) == {
            "front top-left corner", "front top-right corner",
        }

        # Persist an already-started legacy session created under the old bug (stale bottom sites).
        step = "legacy-step-token"
        stale_sites = ["front bottom-left corner", "front bottom-right corner"]
        legacy_session = {
            "requests": [{
                "card_id": "s1",
                "stamp": rotated["scanned_at"],
                "code": rotated["card_code"],
                "old": 9,
                "old_front": rotated["corners_seen"],
                "old_back": rotated["back_corners_seen"],
                "reason": "Latest check (not applied) — Fewer corners are visible than before.",
                "locations": stale_sites,
                "requested": True,
                "revision": rotated.get("measurement_revision") or "",
                "image": rotated.get("image_revision") or "",
            }],
            "outcomes": [],
            "retries": 0,
            "step": step,
        }
        catalogue.commit_review(tmp_path, lambda db: guided._store(db, legacy_session))

        if stage in ("compare", "result_pending", "result_saved"):
            # Add a same-direction rescan captured under the stale session step (adds nothing).
            scan = _make_card_row(
                tmp_path, "s2", front_clip="top", back_clip="", upside_down=False, shade=2,
                scanned_at="2026-02-02T12:00:00",
                second_look="review" if stage == "compare" else "",
                duplicate="" if stage == "compare" else "rescan",
                same_as="" if stage == "compare" else "s1",
                rescan_target="s1" if stage == "compare" else "",
                rescan_stamp=rotated["scanned_at"] if stage == "compare" else "",
                rescan_code=rotated["card_code"] if stage == "compare" else "",
                rescan_step=step,
                rescan_sites="|".join(stale_sites),
            )
            if stage in ("result_pending", "result_saved"):
                # Simulate an already-created pending or saved run persisted by the old buggy code.
                measured_pair = [rotated.copy(), scan.copy()]
                app_cards.measure_centering(tmp_path, [measured_pair[0]], measured_pair)
                after = {k: measured_pair[0].get(k) or "" for k in app_cards.MEASURE_COLUMNS}
                assert set(measurement_review.missing_sites(after)) == {
                    "front top-left corner", "front top-right corner",
                }
                legacy_run = {
                    "id": "legacy-guided-run",
                    "label": "Combined scans",
                    "total": 1,
                    "unchanged": 0,
                    "created": "2026-02-02T12:00:01+00:00",
                    "changes": [{
                        "card_id": "s1",
                        "batch": "Box1",
                        "player": rotated["player"],
                        "old": 9,
                        "new": 9,
                        "reason": "only 2 of 4 front corners measured",
                        "previous_reason": "only 2 of 4 front corners measured",
                        "previous_level": "moderate",
                        "old_front": "2",
                        "old_back": "4",
                        "front": "2",
                        "back": "4",
                        "level": "moderate",
                        "locations": ["front top-left corner", "front top-right corner"],
                        "state": "saved" if stage == "result_saved" else "pending",
                        "before": {
                            "s1": measurement_review._snapshot(rotated),
                            "s2": measurement_review._snapshot(scan),
                        },
                        "after": after,
                        "signature": measurement_review._signature(tmp_path, [rotated, scan]),
                        "hold_run": "",
                    }],
                }
                scan["rescan_run"] = legacy_run["id"]
                if stage == "result_saved":
                    for member in (rotated, scan):
                        member.update(after, measurement_revision=legacy_run["id"])
                catalogue.commit_review(tmp_path, lambda db: measurement_review._store(legacy_run, db))
            app.write_catalogue(tmp_path, columns, rows + [scan])

    # Reopen on fresh CardApp and verify stale session is stopped at every stage.
    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        _, live_rows = app.read_catalogue(tmp_path)
        shown = guided.view(tmp_path, live_rows)
        assert not shown["current"].get("ok")
        if stage != "result_saved":
            assert shown["current"]["phase"] == "changed"
        else:
            assert set(shown["current"]["missing"]) == {"front top-left corner", "front top-right corner"}
            with pytest.raises(app.ApiError, match="missing evidence") as err:
                guided.update(reopened, dict(action="accept", version=shown["version"]))
            assert err.value.status == 409

        if stage == "ready":
            with pytest.raises(app.ApiError) as err:
                guided.capture_options(tmp_path, live_rows, "s1", step)
            assert err.value.status == 412
        elif stage == "compare":
            # Even bypassing guided UI via direct Rescan Center link must NOT mark same-direction scan pending.
            by_id = {r["card_id"]: r for r in live_rows}
            linked = rescan_center.resolve(
                reopened,
                dict(card_id="s2", stamp=by_id["s2"]["scanned_at"], decision="link",
                     target_id="s1", target_stamp=by_id["s1"]["scanned_at"], code=by_id["s2"]["card_code"]),
            )
            hist = measurement_review.history(tmp_path, linked["run_id"])
            assert hist["protected"] == 1 and hist["pending"] == 0
            with pytest.raises(app.ApiError) as err:
                measurement_review.decide(reopened, dict(run_id=linked["run_id"], action="apply", card_ids=["s1"]))
            assert err.value.status == 409
        elif stage == "result_pending":
            with pytest.raises(app.ApiError, match="missing evidence") as err:
                guided.update(reopened, dict(action="accept", version=shown["version"]))
            assert err.value.status == 409
            # Skipping and closing the stale session still cannot allow direct apply in Measurement history.
            closed = guided.update(reopened, dict(action="skip", version=shown["version"]))["session"]
            assert guided.update(reopened, dict(action="close", version=closed["version"]))["session"] is None
            with pytest.raises(app.ApiError, match="requested area") as err:
                measurement_review.decide(
                    reopened, dict(run_id="legacy-guided-run", action="apply", card_ids=["s1"]),
                )
            assert err.value.status == 409
            assert measurement_review.decide(
                reopened, dict(run_id="legacy-guided-run", action="dismiss", card_ids=["s1"]),
            )["dismissed"] == 1


@pytest.mark.parametrize("mode", ["after_apply_new", "after_apply_legacy", "without_apply_legacy", "same_snapshot_new"])
def test_protection_manual_then_clear_never_resurrects_stale_holds_on_clean_cards(tmp_path, monkeypatch, mode):
    """Protection manual->clear resets measurement_revision to ''; stale holds must not resurrect."""
    row = _make_card_row(
        tmp_path, "p1", front_clip="", back_clip="", upside_down=False,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        if mode == "same_snapshot_new":
            # Measure cleanly first so snapshot already matches clean remeasure, then force a protected hold.
            app_cards.measure_centering(tmp_path, [row])
            app.write_catalogue(tmp_path, [], [row])
            with monkeypatch.context() as patch:
                patch.setattr(app, "measured_row", lambda *a: dict(corners_seen="", condition_grade=""))
                assert _preview(api, scope="card", card_id="p1")["protected"] == 1
        else:
            # First create a protected hold while measured_row fails (simulating earlier obscured/legacy check).
            partial = dict(
                corners_seen="2", back_corners_seen="4", condition_grade="9", centering_worst="52",
                feed_edge_ceilings="[]", measured_sites="front top-left corner|front top-right corner",
            )
            with monkeypatch.context() as patch:
                patch.setattr(app, "measured_row", lambda *a: partial)
                assert _preview(api, scope="card", card_id="p1")["protected"] == 1
            legacy_saved_record = _strip_new_queue_fields(tmp_path, "p1") if "legacy" in mode else None
            if mode in ("after_apply_new", "after_apply_legacy"):
                clean_run = _preview(api, scope="card", card_id="p1")
                assert clean_run["pending"] == 1
                measurement_review.decide(api, dict(run_id=clean_run["id"], action="apply", card_ids=["p1"]))
                if mode == "after_apply_legacy":
                    # Simulate old DB where apply left the revision='' hold record behind in rescan_queue.
                    catalogue.commit_review(
                        tmp_path, lambda db: measurement_review.save_record(db, "p1", legacy_saved_record),
                    )

        # Mark protected, then clear protection (resets measurement_revision='' and remeasures cleanly).
        mark = api.update_card("p1", {"protection": "manual"})
        clear = api.update_card("p1", {"protection": ""})

    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        _, rows = app.read_catalogue(tmp_path)
        clean = rows[0]
        assert clean["protection"] == "" and clean.get("measurement_revision", "") == ""
        assert (clean["corners_seen"], clean["back_corners_seen"]) == ("4", "4")
        records = measurement_review.queue_records(tmp_path)
        assert not measurement_review.active(clean, records.get("p1", {}))
        assert not measurement_review.grading_hold(clean, records.get("p1", {}))
        assert not evidence_checks.holds(tmp_path, rows, grading=True)
        assert "p1" not in measurement_review.requests(tmp_path, rows)
        state = reopened.state()
        assert not any(i["card_id"] == "p1" for i in state["rescan_center"])
        assert not any(i["card_id"] == "p1" and i["kind"] == "rescan" for i in state["home"]["inbox"]["items"])
        assert not (state["home"]["cleanup"]["counts"]["rescan"])

        if mode == "same_snapshot_new":
            # Negative control: undoing both protection changes restores the prior active hold.
            activity.undo(reopened, {"id": clear["activity_id"]})
            activity.undo(reopened, {"id": mark["activity_id"]})
            restored = app.read_catalogue(tmp_path)[1][0]
            assert measurement_review.active(restored, measurement_review.queue_records(tmp_path)["p1"])


def test_reopen_clears_stale_queue_without_losing_pull_state_or_resurrecting_holds(tmp_path, monkeypatch):
    """rescan_center.reopen resets measurement_revision='' and must not resurrect stale holds."""
    a = _make_card_row(tmp_path, "A", scanned_at="2026-02-01T10:00:01")
    b = _make_card_row(tmp_path, "B", scanned_at="2026-02-01T10:00:02", shade=3)
    rescan_center._link(b, a)
    a.update(measurement_revision="prior-link-run", corners_seen="4", back_corners_seen="4",
             centering_worst="52", condition_grade="9", scan_grade="9",
             feed_edge_ceilings="[]", measured_sites=ALL_SITES)
    b.update(measurement_revision="prior-link-run")
    app.write_catalogue(tmp_path, [], [a, b])

    # Seed both a stale revision='' hold AND physical pull/personal flags on A.
    catalogue.commit_review(
        tmp_path,
        lambda db: measurement_review.save_record(
            db, "A",
            dict(stamp=a["scanned_at"], reason="Stale earlier hold", priority=0, limit=9,
                 grading_hold=True, revision="", locations=["front bottom-left corner"],
                 pulled=True, personal=True),
        ),
    )

    def fake_resolve(_library, all_rows):
        return {
            r["card_id"]: acquisition_positions.Position(frozenset(("load-1",)), 1 if r["card_id"] == "A" else 2)
            for r in all_rows
        }

    monkeypatch.setattr(acquisition_positions, "resolve", fake_resolve)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        cards = {c["card_id"]: c for c in api.state()["cards"]}
        selection = dict(
            card_ids=["A", "B"],
            position_review=cards["A"]["position_review"],
            library_key=api.state()["home"]["source"]["key"],
            _versions={"A": cards["A"]["edit_version"], "B": cards["B"]["edit_version"]},
        )
        rescan_center.reopen(api, selection)

    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        _, rows = app.read_catalogue(tmp_path)
        by_id = {r["card_id"]: r for r in rows}
        assert by_id["A"].get("measurement_revision", "") == ""
        records = measurement_review.queue_records(tmp_path)
        assert not measurement_review.active(by_id["A"], records.get("A", {}))
        assert not measurement_review.grading_hold(by_id["A"], records.get("A", {}))
        assert not evidence_checks.holds(tmp_path, rows, grading=True)
        # Physical pull-list metadata survives reopen.
        assert records["A"]["pulled"] is True and records["A"]["personal"] is True
        assert not any(i["card_id"] == "A" for i in reopened.state()["rescan_center"])


@pytest.mark.parametrize("persisted_legacy", [False, True])
@pytest.mark.parametrize("initial_revision", ["", "rev-1"])
def test_swap_card_invalidates_stale_hold_and_undo_restores_it(
    tmp_path, monkeypatch, persisted_legacy, initial_revision
):
    """swap_card swaps faces and remeasures without changing measurement_revision."""
    row = _make_card_row(
        tmp_path, "sw1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision=initial_revision,
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert _preview(api, scope="card", card_id="sw1")["protected"] == 1
        if persisted_legacy:
            _strip_new_queue_fields(tmp_path, "sw1")
        assert measurement_review.active(app.read_catalogue(tmp_path)[1][0],
                                         measurement_review.queue_records(tmp_path)["sw1"])

        swapped = api.swap_card("sw1")
        _, rows = app.read_catalogue(tmp_path)
        assert rows[0].get("measurement_revision", "") == initial_revision
        assert not measurement_review.active(rows[0], measurement_review.queue_records(tmp_path)["sw1"])
        assert not measurement_review.grading_hold(rows[0], measurement_review.queue_records(tmp_path)["sw1"])
        assert evidence_checks.holds(tmp_path, rows, grading=True).get("sw1") != "measurement_hold"
        # After swap, the clean back became the front (4 front corners) and clipped face became the back.
        item = next(i for i in api.state()["rescan_center"] if i["card_id"] == "sw1")
        assert item["requested"] is False
        assert all(loc.startswith("back ") for loc in item["locations"])

        # Undoing swap_card cleanly restores the original active hold.
        activity.undo(api, {"id": swapped["activity_id"]})
        restored = app.read_catalogue(tmp_path)[1][0]
        assert measurement_review.active(restored, measurement_review.queue_records(tmp_path)["sw1"])


@pytest.mark.parametrize("persisted_legacy", [False, True])
def test_unlink_and_peer_rotation_invalidate_group_hold_even_with_identical_single_snapshot(
    tmp_path, monkeypatch, persisted_legacy
):
    """Unlinking a rescan (even if original remeasures to identical single-card columns)
    and rotating a linked rescan peer must both invalidate a group-based hold."""
    orig = _make_card_row(tmp_path, "u1", front_clip="", back_clip="", upside_down=False)
    app_cards.measure_centering(tmp_path, [orig])
    peer = _make_card_row(
        tmp_path, "u2", front_clip="bottom", back_clip="", upside_down=True, shade=2,
        scanned_at="2026-02-02T12:00:00", duplicate="rescan", same_as="u1",
    )
    app.write_catalogue(tmp_path, [], [orig, peer])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        # Force a protected preview on the linked group [u1, u2] while keeping u1's single-card snapshot intact.
        partial = dict(
            corners_seen="2", back_corners_seen="4", condition_grade="9", centering_worst="52",
            feed_edge_ceilings="[]", measured_sites="front top-left corner|front top-right corner",
        )
        with monkeypatch.context() as patch:
            patch.setattr(app, "measured_row", lambda *a: partial)
            run = _preview(api, scope="card", card_id="u1")
            assert run["protected"] == 1
        if persisted_legacy:
            _strip_new_queue_fields(tmp_path, "u1")

        # Negative control: while u2 stays linked, the hold is active.
        _, before_rows = app.read_catalogue(tmp_path)
        assert measurement_review.active(before_rows[0], measurement_review.queue_records(tmp_path)["u1"])
        assert evidence_checks.holds(tmp_path, before_rows, grading=True).get("u1") == "measurement_hold"

        # Unlink u2 as a separate copy: u1 remeasures alone to its exact prior single-card columns!
        unlink_result = api.update_card("u2", {"duplicate": "copy"})
        _, after_rows = app.read_catalogue(tmp_path)
        assert after_rows[0]["corners_seen"] == orig["corners_seen"]
        assert not measurement_review.active(after_rows[0], measurement_review.queue_records(tmp_path)["u1"])
        assert not measurement_review.grading_hold(after_rows[0], measurement_review.queue_records(tmp_path)["u1"])
        assert evidence_checks.holds(tmp_path, after_rows, grading=True).get("u1") != "measurement_hold"
        assert not any(i["card_id"] == "u1" for i in api.state()["rescan_center"])

        # Undoing unlink restores the linked group and its active hold.
        activity.undo(api, {"id": unlink_result["activity_id"]})
        _, relinked = app.read_catalogue(tmp_path)
        assert measurement_review.active(relinked[0], measurement_review.queue_records(tmp_path)["u1"])

        # Rotating the linked rescan peer (without touching u1's own image_revision) also invalidates the hold.
        api.rotate_card("u2", "front", 180)
        _, peer_turned = app.read_catalogue(tmp_path)
        assert peer_turned[0].get("image_revision", "") == ""
        assert not measurement_review.active(peer_turned[0], measurement_review.queue_records(tmp_path)["u1"])
        assert not measurement_review.grading_hold(peer_turned[0], measurement_review.queue_records(tmp_path)["u1"])


def test_negative_controls_legitimate_protected_preview_survives_harmless_edits_and_undo(tmp_path, monkeypatch):
    """Legitimate current protected previews (including on pre-rotated legacy cards), harmless
    owner/storage/identity edits, guided apply->undo, and storage pull versioning all stay safe."""
    # Card 1: upside-down 600dpi duplex with earlier saved measured_sites intentionally differing from preview.
    card = _make_card_row(
        tmp_path, "n1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites=ALL_SITES, measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [card])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run1 = _preview(api, scope="card", card_id="n1")
        assert run1["protected"] == 1
        # Harmless metadata/owner/price/triage/identity/pull edits must NOT drop a current protected preview.
        api.update_card("n1", {"own_grade": "8", "value": "25.00", "note": "harmless collector note"})
        api.update_card("n1", {"player": "NEW NAME", "card_number": "11"})
        api.set_triage({"card_ids": ["n1"], "triage": "evaluate"})
        state = api.state()
        card_v = next(c for c in state["cards"] if c["card_id"] == "n1")
        pull_info = next(p for p in state["home"]["storage"]["pulls"] if p["card_id"] == "n1")
        storage.mark(api, dict(
            card_id="n1", action="pull", kinds=pull_info["kinds"], version=pull_info["version"],
            library_key=state["home"]["source"]["key"], _versions={"n1": card_v["edit_version"]},
        ))

    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        _, rows = app.read_catalogue(tmp_path)
        assert measurement_review.missing_sites(rows[0]) == []  # Earlier saved score had all 8 sites.
        records = measurement_review.queue_records(tmp_path)
        assert measurement_review.active(rows[0], records["n1"])
        assert measurement_review.grading_hold(rows[0], records["n1"])
        item = next(i for i in reopened.state()["rescan_center"] if i["card_id"] == "n1")
        assert item["requested"] is True and item["pulled"] is True
        assert set(item["locations"]) == {"front bottom-left corner", "front bottom-right corner"}

        # Guided rescan on this legitimate protected preview: same-direction fails, opposite succeeds, undo restores.
        session = guided.update(reopened, dict(action="start", card_ids=["n1"]))["session"]
        assert set(session["current"]["locations"]) == {"front bottom-left corner", "front bottom-right corner"}
        opposite = _add_guided_rescan(reopened, session, scan_id="n2", front_clip="top", upside_down=True)
        assert opposite["current"]["ok"] is True
        run_id = opposite["current"]["run_id"]
        done = guided.update(reopened, dict(action="accept", version=opposite["version"]))["session"]
        assert done["accepted"] == 1
        after_accept = app.read_catalogue(tmp_path)[1][0]
        assert not measurement_review.active(after_accept, measurement_review.queue_records(tmp_path)["n1"])

        # Measurement history undo restores both the prior row AND the legitimate protected hold.
        measurement_review.decide(reopened, dict(run_id=run_id, action="undo", card_ids=["n1"]))
        after_undo = app.read_catalogue(tmp_path)[1][0]
        assert measurement_review.active(after_undo, measurement_review.queue_records(tmp_path)["n1"])
        assert measurement_review.grading_hold(after_undo, measurement_review.queue_records(tmp_path)["n1"])
        assert set(measurement_review.queue_records(tmp_path)["n1"]["locations"]) == {
            "front bottom-left corner", "front bottom-right corner",
        }
        assert measurement_review.queue_records(tmp_path)["n1"]["pulled"] is True


def test_negative_control_legacy_hold_created_after_prior_rotation_stays_active_until_next_change(
    tmp_path, monkeypatch
):
    """A pre-patch legacy hold created on a card that already had image_revision set stays active."""
    row = _make_card_row(
        tmp_path, "lr1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="", image_revision="pre-existing-turn",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert _preview(api, scope="card", card_id="lr1")["protected"] == 1
        _strip_new_queue_fields(tmp_path, "lr1")
        saved = app.read_catalogue(tmp_path)[1][0]
        assert measurement_review.active(saved, measurement_review.queue_records(tmp_path)["lr1"])
        # Rotating it again invalidates the legacy hold.
        api.rotate_card("lr1", "front", 180)
        assert not measurement_review.active(app.read_catalogue(tmp_path)[1][0],
                                             measurement_review.queue_records(tmp_path)["lr1"])


@pytest.mark.parametrize("unlink_mode", ["decide_duplicates", "delete_rescan"])
def test_other_unlink_paths_invalidate_group_holds(tmp_path, monkeypatch, unlink_mode):
    """Bulk decide_duplicates(copy) and deleting a linked rescan both invalidate group holds."""
    orig = _make_card_row(tmp_path, "d1", front_clip="", back_clip="", upside_down=False)
    app_cards.measure_centering(tmp_path, [orig])
    peer = _make_card_row(
        tmp_path, "d2", front_clip="bottom", back_clip="", upside_down=True, shade=2,
        scanned_at="2026-02-02T12:00:00", duplicate="rescan", same_as="d1",
    )
    app.write_catalogue(tmp_path, [], [orig, peer])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        partial = dict(
            corners_seen="2", back_corners_seen="4", condition_grade="9", centering_worst="52",
            feed_edge_ceilings="[]", measured_sites="front top-left corner|front top-right corner",
        )
        with monkeypatch.context() as patch:
            patch.setattr(app, "measured_row", lambda *a: partial)
            assert _preview(api, scope="card", card_id="d1")["protected"] == 1
        assert measurement_review.active(app.read_catalogue(tmp_path)[1][0],
                                         measurement_review.queue_records(tmp_path)["d1"])

        if unlink_mode == "decide_duplicates":
            api.decide_duplicates({"card_ids": ["d2"], "duplicate": "copy"})
        else:
            api.delete_card("d2")

        _, after = app.read_catalogue(tmp_path)
        assert not measurement_review.active(after[0], measurement_review.queue_records(tmp_path)["d1"])
        assert not measurement_review.grading_hold(after[0], measurement_review.queue_records(tmp_path)["d1"])
        assert evidence_checks.holds(tmp_path, after, grading=True).get("d1") != "measurement_hold"


@pytest.mark.parametrize("mutation", ["rotate", "swap", "protection_cycle"])
def test_mid_session_mutation_in_compare_or_protected_result_stops_guided_session(tmp_path, monkeypatch, mutation):
    """Mutating the original mid-session while a capture is pending or protected invalidates the step."""
    row = _make_card_row(
        tmp_path, "ms1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert _preview(api, scope="card", card_id="ms1")["protected"] == 1
        session = guided.update(api, dict(action="start", card_ids=["ms1"]))["session"]
        # Add a pending capture (phase='compare') without linking yet.
        meta = rescan_center.prepare(
            api.library, dict(second_look=True, rescan_target="ms1", batch="Box1", rescan_step=session["step"]),
        )
        columns, rows = app.read_catalogue(tmp_path)
        scan = _make_card_row(
            tmp_path, "ms2", front_clip="bottom", back_clip="", upside_down=True, shade=2,
            scanned_at="2026-02-02T12:00:00",
        ) | meta
        app.write_catalogue(tmp_path, columns, rows + [scan])
        rescan_center.join(api, app.Job("Combine", False))
        assert guided.view(tmp_path, app.read_catalogue(tmp_path)[1])["current"]["phase"] == "compare"

        if mutation == "rotate":
            api.rotate_card("ms1", "front", 180)
        elif mutation == "swap":
            api.swap_card("ms1")
        else:
            api.update_card("ms1", {"protection": "manual"})
            api.update_card("ms1", {"protection": ""})

        after = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert after["current"]["phase"] == "changed"
        assert not after["current"].get("ok")


def test_pre_hold_run_legacy_record_and_bare_legacy_hold_expire_on_mutation(tmp_path, monkeypatch):
    """Pre-hold_run protected records (matched in measurement_runs) and bare legacy records expire cleanly."""
    row = _make_card_row(
        tmp_path, "ph1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert _preview(api, scope="card", card_id="ph1")["protected"] == 1
        # Strip hold_run as well to simulate a pre-hold_run legacy rescan_queue entry.
        legacy = _strip_new_queue_fields(tmp_path, "ph1")
        legacy.pop("hold_run", None)
        legacy.pop("grading_hold", None)
        legacy["priority"] = 0
        catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "ph1", legacy))

        # Still active while untouched.
        assert measurement_review.active(app.read_catalogue(tmp_path)[1][0],
                                         measurement_review.queue_records(tmp_path)["ph1"])
        assert measurement_review.grading_hold(app.read_catalogue(tmp_path)[1][0],
                                               measurement_review.queue_records(tmp_path)["ph1"])
        # Expires immediately on rotate_card.
        api.rotate_card("ph1", "front", 180)
        assert not measurement_review.active(app.read_catalogue(tmp_path)[1][0],
                                             measurement_review.queue_records(tmp_path)["ph1"])
        assert not measurement_review.grading_hold(app.read_catalogue(tmp_path)[1][0],
                                                   measurement_review.queue_records(tmp_path)["ph1"])


def test_review_ids_skips_active_hold_but_surfaces_card_once_hold_becomes_stale(tmp_path, monkeypatch):
    """Stale queue holds must no longer hide cards from measurement_review.review_ids."""
    row = _make_card_row(
        tmp_path, "ri1", front_clip="bottom", back_clip="", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert _preview(api, scope="card", card_id="ri1")["protected"] == 1
        _, rows = app.read_catalogue(tmp_path)
        holds = evidence_checks.holds(tmp_path, rows, grading=True)
        # While the protected hold is current, review_ids intentionally skips ri1.
        assert "ri1" not in measurement_review.review_ids(
            tmp_path, rows, measurement_review.queue_records(tmp_path), holds,
        )
        # After rotate_card (and simulating a stale feed_edge_ceilings), the expired hold no longer hides ri1.
        api.rotate_card("ri1", "front", 180)
        columns, rotated = app.read_catalogue(tmp_path)
        rotated[0]["feed_edge_ceilings"] = ""
        app.write_catalogue(tmp_path, columns, rotated)
        holds_after = evidence_checks.holds(tmp_path, rotated, grading=True)
        assert "ri1" in measurement_review.review_ids(
            tmp_path, rotated, measurement_review.queue_records(tmp_path), holds_after,
        )


def test_legacy_request_without_a_run_cannot_return_after_protection_reset(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "legacy")
    app.write_catalogue(tmp_path, [], [row])
    physical = dict(stamp=row["scanned_at"], pulled=True, personal=True, returned_for=["submit"])
    hold = physical | dict(reason="old check", locations=["front bottom-left corner"], priority=0, limit="9")
    catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "legacy", hold))
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert measurement_review.active(row, measurement_review.queue_records(tmp_path)["legacy"])
        marked = api.update_card("legacy", {"protection": "manual"})
        assert measurement_review.queue_records(tmp_path)["legacy"] == physical
        cleared = api.update_card("legacy", {"protection": ""})
        assert measurement_review.queue_records(tmp_path)["legacy"] == physical
        assert not measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])
        activity.undo(api, {"id": cleared["activity_id"]})
        activity.undo(api, {"id": marked["activity_id"]})
        assert measurement_review.queue_records(tmp_path)["legacy"] == hold


def test_latest_request_only_reads_history_that_could_supersede_it(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "current")
    app.write_catalogue(tmp_path, [], [row])
    requested = {"card_id": "current", "state": "protected"}
    saved = {"card_id": "current", "state": "saved"}
    old, current, recent = [measurement_review._new_run("Recheck", 1, [change])
                            for change in (saved, requested, saved)]
    record = dict(stamp=row["scanned_at"], hold_run=current["id"], reason="review", priority=0, limit="7",
                  binding=measurement_review.row_binding(row))

    def store(db):
        for run in (old, current):
            measurement_review._store(run, db)
        measurement_review.save_record(db, "current", record)

    catalogue.commit_review(tmp_path, store)
    raw = catalogue.review_data
    inspected = []

    def trace(library, query, *args, **kwargs):
        result = raw(library, query, *args, **kwargs)
        if "changes FROM measurement_runs" in query:
            inspected.extend(r[1] for r in result)
        return result

    monkeypatch.setattr(catalogue, "review_data", trace)
    assert measurement_review.active(row, measurement_review.queue_records(tmp_path)["current"])
    assert inspected == [current["id"]]
    catalogue.commit_review(tmp_path, lambda db: measurement_review._store(recent, db))
    assert not measurement_review.active(row, measurement_review.queue_records(tmp_path)["current"])
    assert set(inspected) == {recent["id"], current["id"]}


def _force_warning(api, monkeypatch, cid):
    partial = dict(corners_seen="2", back_corners_seen="4", condition_grade="9",
                   centering_worst="52", feed_edge_ceilings="[]",
                   measured_sites="front top-left corner|front top-right corner")
    with monkeypatch.context() as patch:
        patch.setattr(app, "measured_row", lambda *a: partial)
        assert _preview(api, scope="card", card_id=cid)["protected"] == 1


def test_protected_linked_peer_never_leaves_phantom_measurement_hold(tmp_path, monkeypatch):
    orig = _make_card_row(tmp_path, "p1", front_clip="", back_clip="", upside_down=False)
    app_cards.measure_centering(tmp_path, [orig])
    peer = _make_card_row(
        tmp_path, "p2", front_clip="bottom", back_clip="", upside_down=True, shade=2,
        scanned_at="2026-02-02T12:00:00", duplicate="rescan", same_as="p1",
    )
    app.write_catalogue(tmp_path, [], [orig, peer])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "p1")
        marked = api.update_card("p2", {"protection": "manual"})
        _, rows = app.read_catalogue(tmp_path)
        assert evidence_checks.holds(tmp_path, rows, grading=True) == {}
        assert api.state()["stale_measurements"] == 0
        cleared = api.update_card("p2", {"protection": ""})
        assert not measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])
        activity.undo(api, {"id": cleared["activity_id"]})
        activity.undo(api, {"id": marked["activity_id"]})
        assert set(measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])) == {"p1"}


@pytest.mark.parametrize("strip_hold_run", [False, True])
def test_legacy_protected_hold_survives_harmless_identity_edit(tmp_path, monkeypatch, strip_hold_run):
    row = _make_card_row(tmp_path, "id1", front_clip="", back_clip="")
    app_cards.measure_centering(tmp_path, [row])
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "id1")
        legacy = _strip_new_queue_fields(tmp_path, "id1")
        if strip_hold_run:
            legacy.pop("hold_run", None)
            legacy.pop("grading_hold", None)
            legacy["priority"] = 0
            catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "id1", legacy))
        edited = api.update_card("id1", {"player": "NEW NAME", "card_number": "11"})
        _, after = app.read_catalogue(tmp_path)
        assert measurement_review.active(after[0], measurement_review.queue_records(tmp_path)["id1"])
        assert evidence_checks.holds(tmp_path, after, grading=True).get("id1") == "measurement_hold"
        activity.undo(api, {"id": edited["activity_id"]})
        assert measurement_review.queue_records(tmp_path)["id1"] == legacy


def test_brand_mini_correction_does_not_silently_drop_protected_hold(tmp_path, monkeypatch):
    row = _make_card_row(
        tmp_path, "mn1", front_clip="", back_clip="", mini=True,
        year="1975", brand="TOPPS", card_code="1975-TOPPS-10-PLAYER", card_size="",
    )
    app_cards.measure_centering(tmp_path, [row])
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "mn1")
        api.update_card("mn1", {"brand": "TOPPS MINI"})
        _, after = app.read_catalogue(tmp_path)
        assert evidence_checks.holds(tmp_path, after, grading=True).get("mn1") == "measurement_hold"


@pytest.mark.parametrize("edit", ["protection", "detach", "correct_original"])
@pytest.mark.parametrize("kind", ["manual", "legacy", "early"])
def test_peer_that_never_supplied_a_reading_cannot_erase_the_original_request(tmp_path, monkeypatch, edit, kind):
    root = _make_card_row(tmp_path, "src1", front_clip="bottom", back_clip="", upside_down=True,
                          centering_worst="52", condition_grade="9", scan_grade="9", corners_seen="4",
                          back_corners_seen="4", feed_edge_ceilings="[]", measured_sites="", measurement_revision="")
    app.write_catalogue(tmp_path, [], [root])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        if kind == "manual":
            request = dict(stamp=root["scanned_at"], manual=True, priority=0, pulled=True, personal=True,
                           reason="Check this corner.", locations=["front top-left corner"])
        else:
            run = _preview(api, scope="card", card_id="src1")
            assert run["protected"] == 1
            stored = measurement_review._load(tmp_path, run["id"])
            assert list(stored["changes"][0]["before"]) == ["src1"]
            request = _strip_new_queue_fields(tmp_path, "src1")
            if kind == "early":
                request.pop("hold_run")
                request.pop("grading_hold")
        catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "src1", request))
        columns, rows = app.read_catalogue(tmp_path)
        extra = _make_card_row(tmp_path, "src2", duplicate="rescan", same_as="src1", shade=3,
                               scanned_at="2026-02-02T10:00:02")
        app.write_catalogue(tmp_path, columns, [*rows, extra])
        rows = app.read_catalogue(tmp_path)[1]
        assert measurement_review.active(rows[0], measurement_review.queue_records(tmp_path)["src1"],
                                         library=tmp_path, group=rows)
        if edit == "protection":
            event = api.update_card("src2", {"protection": "manual"})["activity_id"]
        elif edit == "correct_original":
            event = api.update_card("src1", {"player": "CORRECTED PLAYER"})["activity_id"]
        else:
            event = api.update_card("src2", {"card_number": "123"})["activity_id"]

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        assert rows[1].get("protection") or rows[1].get("duplicate") != "rescan"
        after = measurement_review.queue_records(tmp_path)["src1"]
        assert after["reason"] == request["reason"] and after["locations"] == request["locations"]
        assert measurement_review.active(rows[0], after, library=tmp_path, group=rows)
        if kind == "legacy":
            assert evidence_checks.holds(tmp_path, rows, grading=True)["src1"] == "measurement_hold"
        if kind == "manual":
            assert dict(after) == request
        activity.undo(api, {"id": event})
        assert measurement_review.queue_records(tmp_path)["src1"] == request


def test_identity_detach_retires_an_unbound_legacy_request_but_keeps_pull_state(tmp_path, monkeypatch):
    root = _make_card_row(tmp_path, "dt1")
    peer = _make_card_row(tmp_path, "dt2", shade=2, duplicate="rescan", same_as="dt1")
    app_cards.measure_centering(tmp_path, [root, peer])
    app.write_catalogue(tmp_path, [], [root, peer])
    pulled = dict(stamp=root["scanned_at"], pulled=True, personal=True)
    record = pulled | dict(reason="older check", locations=["front bottom-left corner"], priority=0, limit="9")
    catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "dt1", record))
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert measurement_review.active(root, measurement_review.queue_records(tmp_path)["dt1"])
        edited = api.update_card("dt2", {"card_number": "99"})
        assert app.read_catalogue(tmp_path)[1][1].get("duplicate") != "rescan"
        assert measurement_review.queue_records(tmp_path)["dt1"] == pulled
        activity.undo(api, {"id": edited["activity_id"]})
        assert measurement_review.queue_records(tmp_path)["dt1"] == record


@pytest.mark.parametrize("mismatch", ["protected", "flagged", "unlinked", "different_target", "duplicate"])
def test_supplied_group_must_contain_eligible_distinct_linked_members(mismatch):
    root = dict(card_id="r")
    peer = dict(card_id="p", duplicate="rescan", same_as="r")
    by_issue = {
        "protected": {"protection": "manual"}, "flagged": {"note": capture.MISSING_PAGE},
        "unlinked": {"duplicate": "copy"}, "different_target": {"same_as": "other"}, "duplicate": {},
    }
    peer.update(by_issue[mismatch])
    group = [root, peer, peer] if mismatch == "duplicate" else [root, peer]
    assert measurement_review._resolve_group_scans(None, root, ["r", "p"], group) is None




def test_code_correction_cannot_revalidate_a_legacy_request_for_replaced_bytes(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "stale1")
    app_cards.measure_centering(tmp_path, [row])
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "stale1")
        legacy = _strip_new_queue_fields(tmp_path, "stale1")
        _save_jpeg(tmp_path / row["front_file"], _card_image("front", shade=9))
        api.update_card("stale1", {"card_number": "11"})
        current = measurement_review.queue_records(tmp_path)["stale1"]
        assert current == legacy
        assert not measurement_review.active(app.read_catalogue(tmp_path)[1][0], current)


def test_protected_peer_is_not_a_source_for_an_independent_hold(tmp_path, monkeypatch):
    original = _make_card_row(tmp_path, "source1")
    app_cards.measure_centering(tmp_path, [original])
    peer = _make_card_row(tmp_path, "source2", duplicate="rescan", same_as="source1", protection="manual", shade=3)
    app.write_catalogue(tmp_path, [], [original, peer])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "source1")
        existing = measurement_review.queue_records(tmp_path)["source1"]
        assert existing["group"] == ["source1"]
        api.update_card("source2", {"protection": ""})
        rows = app.read_catalogue(tmp_path)[1]
        assert measurement_review.requests(tmp_path, rows)["source1"] == existing
        assert evidence_checks.holds(tmp_path, rows, grading=True)["source1"] == "measurement_hold"


@pytest.mark.parametrize("pull", [True, False])
def test_ordinary_edit_stays_undoable_after_measurement_apply_and_undo(tmp_path, monkeypatch, pull):
    row = _make_card_row(
        tmp_path, "u1", front_clip="", back_clip="",
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "u1")
        if pull:
            rescan_center.pull(api, {"card_id": "u1", "stamp": row["scanned_at"], "pulled": True})
            edit_id = activity.history(tmp_path)["items"][0]["id"]
        else:
            edit_id = api.update_card("u1", {"own_grade": "8"})["activity_id"]
        query = "SELECT record FROM rescan_queue WHERE card_id='u1'"
        before = catalogue.review_data(tmp_path, query)
        r2 = _preview(api, scope="card", card_id="u1")
        measurement_review.decide(api, dict(run_id=r2["id"], action="apply", card_ids=["u1"]))
        measurement_review.decide(api, dict(run_id=r2["id"], action="undo", card_ids=["u1"]))
        assert catalogue.review_data(tmp_path, query) == before
        activity.undo(api, {"id": edit_id})
        assert not measurement_review.queue_records(tmp_path)["u1"].get("pulled")
        assert app.read_catalogue(tmp_path)[1][0]["own_grade"] == ""


def test_first_measurement_undo_and_clear_request_keep_queue_consistent(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "fu1", front_clip="", back_clip="")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        with monkeypatch.context() as patch:
            patch.setattr(app, "measured_row", lambda *a: {scan_backing.COLUMN: "scale"})
            assert _preview(api, scope="card", card_id="fu1")["protected"] == 1
        r2 = _preview(api, scope="card", card_id="fu1")
        measurement_review.decide(api, dict(run_id=r2["id"], action="apply", card_ids=["fu1"]))
        # An empty request should leave no row behind.
        assert catalogue.review_data(tmp_path, "SELECT record FROM rescan_queue WHERE card_id='fu1'") == []
        measurement_review.decide(api, dict(run_id=r2["id"], action="undo", card_ids=["fu1"]))
        restored = app.read_catalogue(tmp_path)[1][0]
        assert measurement_review.active(restored, measurement_review.queue_records(tmp_path)["fu1"])
        assert restored not in api.waiting([restored])[app.STEP_MEASURE]
        assert not api._measure_waiting(app.Job("Measure", False))
    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        rows = app.read_catalogue(tmp_path)[1]
        assert set(measurement_review.requests(tmp_path, rows)) == {"fu1"}
        assert not reopened.waiting(rows)[app.STEP_MEASURE]


def test_stale_rotation_request_does_not_break_activity_undo(tmp_path, monkeypatch):
    row = _make_card_row(
        tmp_path, "rt1", upside_down=True,
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]", measured_sites="",
    )
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "rt1")
        t1 = api.rotate_card("rt1", "front", 180)
        t2 = api.rotate_card("rt1", "back", 180)
        query = "SELECT record FROM rescan_queue WHERE card_id='rt1'"
        stale = catalogue.review_data(tmp_path, query)
        with monkeypatch.context() as patch:
            read = app.measured_row
            patch.setattr(app, "measured_row", lambda *a: linked_reading(read(*a) | {"centering_worst": "55"}, *a))
            r2 = _preview(api, scope="card", card_id="rt1")
        assert r2["pending"] == 1
        for action in ("apply", "undo"):
            measurement_review.decide(api, dict(run_id=r2["id"], action=action, card_ids=["rt1"]))
            assert not measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])
        assert catalogue.review_data(tmp_path, query) == stale
        activity.undo(api, {"id": t2["activity_id"]})
        activity.undo(api, {"id": t1["activity_id"]})
        assert set(measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])) == {"rt1"}


def _unrated_warning(api, monkeypatch, cid):
    with monkeypatch.context() as patch:
        patch.setattr(app, "measured_row", lambda *a: {scan_backing.COLUMN: "scale"})
        failed = _preview(api, scope="card", card_id=cid)
        assert failed["protected"] == 1
        record = measurement_review.queue_records(api.library)[cid]
        assert not record["grading_hold"]
        return record


def test_new_unrated_warning_blocks_undo_without_losing_either_request(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "rh1", corners_seen="4", back_corners_seen="4", centering_worst="54")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        first = _unrated_warning(api, monkeypatch, "rh1")
        with monkeypatch.context() as patch:
            plain = dict(corners_seen="4", back_corners_seen="4", centering_worst="53",
                         feed_edge_ceilings="[]", measured_sites=ALL_SITES)
            patch.setattr(app, "measured_row", lambda *a: linked_reading(plain, *a))
            r2 = _preview(api, scope="card", card_id="rh1")
        assert r2["pending"] == 1
        measurement_review.decide(api, dict(run_id=r2["id"], action="apply", card_ids=["rh1"]))
        later = _unrated_warning(api, monkeypatch, "rh1")
        with pytest.raises(app.ApiError, match="newer"):
            measurement_review.decide(api, dict(run_id=r2["id"], action="undo", card_ids=["rh1"]))
        saved = measurement_review._load(tmp_path, r2["id"])["changes"][0]
        assert saved["state"] == "saved"
        assert saved["_retired_request"]["hold_run"] == first["hold_run"]
        assert measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])["rh1"] == later


def test_unrated_warning_during_automatic_measurement_blocks_stale_write(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "race1")
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        from card_grading import app_pipeline

        def intervening(library, todo, rows, *, stop, on_progress):
            _unrated_warning(api, monkeypatch, "race1")
            todo[0].update(corners_seen="4", back_corners_seen="4", scan_grade="10")
            on_progress(1, 1)

        monkeypatch.setattr(app_pipeline, "measure_centering", intervening)
        assert api._measure_waiting(app.Job("Measure", False)) == 0
        current = app.read_catalogue(tmp_path)[1][0]
        assert not current.get("corners_seen")
        assert measurement_review.active(current, measurement_review.queue_records(tmp_path)["race1"])
    with closing(_open_app(tmp_path, monkeypatch)) as reopened:
        assert set(measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])) == {"race1"}
        assert not reopened._measure_waiting(app.Job("Measure", False))



def test_measurement_undo_keeps_new_pulls_and_hides_undo_record_from_history(tmp_path, monkeypatch):
    row = _make_card_row(tmp_path, "place1")
    app_cards.measure_centering(tmp_path, [row])
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        _force_warning(api, monkeypatch, "place1")
        request = measurement_review.queue_records(tmp_path)["place1"]
        run = _preview(api, scope="card", card_id="place1")
        options = dict(run_id=run["id"], card_ids=["place1"])
        measurement_review.decide(api, options | {"action": "apply"})
        shown = measurement_review.history(tmp_path, run["id"])["changes"][0]
        assert not any(key.startswith("_") for key in shown)
        rescan_center.pull(api, {"card_id": "place1", "stamp": row["scanned_at"], "pulled": True})
        measurement_review.decide(api, options | {"action": "undo"})
        restored = measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])["place1"]
        assert restored == request | {"pulled": True, "pulled_revision": run["id"]}
        assert not any(key.startswith("_") for key in measurement_review.history(tmp_path, run["id"])["changes"][0])


@pytest.mark.parametrize("kind", ["manual", "legacy", "early", "detached"])
def test_an_excluded_protected_peer_cannot_clear_the_independent_request(tmp_path, monkeypatch, kind):
    root = _make_card_row(tmp_path, "src1")
    app_cards.measure_centering(tmp_path, [root])
    peer = _make_card_row(tmp_path, "src2", duplicate="rescan", same_as="src1", protection="manual", shade=3)
    app.write_catalogue(tmp_path, [], [root, peer])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        if kind == "manual":
            request = {"stamp": root["scanned_at"], "manual": True, "priority": 0,
                       "reason": "Check this corner.", "locations": ["front top-left corner"]}
        else:
            _force_warning(api, monkeypatch, "src1")
            request = _strip_new_queue_fields(tmp_path, "src1")
            if kind != "legacy":
                request.pop("hold_run", None)
                request.pop("grading_hold", None)
                request["priority"] = 0
        catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, "src1", request))
        assert measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])["src1"] == request
        if kind == "detached":
            result = api.update_card("src1", {"player": "CORRECTED PLAYER"})
        else:
            result = api.update_card("src2", {"protection": ""})
        rows = app.read_catalogue(tmp_path)[1]
        current = measurement_review.queue_records(tmp_path)["src1"]
        assert measurement_review.active(rows[0], current, library=tmp_path)
        assert current["reason"] == request["reason"]
        if kind != "manual":
            assert evidence_checks.holds(tmp_path, rows, grading=True)["src1"] == "measurement_hold"
        if kind == "detached":
            # The detached pass still awaits a decision. Do not ask the owner for a third pass.
            assert "src1" in capture.saved_targets(tmp_path, rows)
            assert "src1" not in measurement_review.requests(tmp_path, rows)
        else:
            assert measurement_review.requests(tmp_path, rows)["src1"] == current
        activity.undo(api, {"id": result["activity_id"]})
        assert measurement_review.requests(tmp_path, app.read_catalogue(tmp_path)[1])["src1"] == request


def test_reused_protected_face_withdraws_its_contribution_to_an_approved_pair(tmp_path, monkeypatch):
    first = _make_card_row(tmp_path, "mr1", front_clip="top", back_clip="", upside_down=False)
    app_cards.measure_centering(tmp_path, [first])
    peer = _make_card_row(tmp_path, "mr2", front_clip="bottom", back_clip="", upside_down=False, shade=2,
                          scanned_at="2026-02-02T10:00:02", duplicate="rescan", same_as="mr1")
    third = _make_card_row(tmp_path, "mr3", front_clip="bottom", back_clip="", upside_down=False, shade=2,
                           scanned_at="2026-02-03T10:00:03", player="OTHER PLAYER", card_number="99",
                           card_code="1981-TOPPS-99-OTHER")
    (tmp_path / third["front_file"]).write_bytes((tmp_path / peer["front_file"]).read_bytes())
    third["front_input_sha256"] = peer["front_input_sha256"]
    app.write_catalogue(tmp_path, [], [first, peer, third])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        run = _preview(api, scope="card", card_id="mr1")
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["mr1"]))
        _force_warning(api, monkeypatch, "mr1")
        before = app.read_catalogue(tmp_path)[1]
        warning = measurement_review.queue_records(tmp_path)["mr1"]
        assert before[0]["corners_seen"] == "4"
        result = api.update_card("mr3", {"protection": "manual"})
        original, reused, donor = app.read_catalogue(tmp_path)[1]
        assert reused["protection"] == "reused" and donor["protection"] == "manual"
        assert not reused["corners_seen"] and not reused["scan_grade"]
        assert original["corners_seen"] == "2"
        assert not measurement_review.queue_records(tmp_path).get("mr1", {}).get("reason")
        activity.undo(api, {"id": result["activity_id"]})
        restored = app.read_catalogue(tmp_path)[1]
        assert restored[0]["corners_seen"] == "4" and not restored[1].get("protection")
        assert measurement_review.queue_records(tmp_path)["mr1"] == warning


@pytest.mark.parametrize("face", ["front", "back"])
def test_replayed_receipt_cannot_authorize_fewer_corners_in_an_old_preview(tmp_path, monkeypatch, face):
    row = _make_card_row(tmp_path, "m1", **{face + "_clip": "bottom"})
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        assert api._measure_waiting(app.Job("Measure", False)) == 1
        columns, rows = app.read_catalogue(tmp_path)
        old = rows[0]
        field = "corners_seen" if face == "front" else "back_corners_seen"
        assert old[field] == "2" and old[scan_backing.MEASURE_MEDIA]
        old.update({field: "4", "measured_sites": "", "condition_grade": "9", "scan_grade": "9"})
        app.write_catalogue(tmp_path, columns, rows)
        run = _preview(api, scope="card", card_id="m1")
        saved = measurement_review._load(tmp_path, run["id"])
        change, = saved["changes"]
        assert change["after"][scan_backing.MEASURE_MEDIA] == old[scan_backing.MEASURE_MEDIA]
        assert change["after"][field] == "2"
        # A previous version could leave this proposal pending. Recheck the
        # underlying counts even when no protection marker was recorded.
        change.update(state="pending", hold_run="")
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(saved, db))
        held, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert held.get("remeasure") and held["new"] is None
        with pytest.raises(app.ApiError):
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=["m1"]))
        assert app.read_catalogue(tmp_path)[1] == rows
