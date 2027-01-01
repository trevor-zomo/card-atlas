"""Guided session freshness across multi-peer mutations, disk tampers, cut-border v1, and exact groups."""

from __future__ import annotations

import base64
import io
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    catalogue,
    grader,
    guided,
    measurement_review,
    prices,
    rescan_center,
    scan_backing,
    storage,
)
from prior_seal import prior_seal
from test_review_queue_freshness import (
    _add_guided_rescan,
    _card_image,
    _make_card_row,
    _open_app,
    _preview,
)


def _tamper_jpeg_pixels(path: Path) -> None:
    """Rewrite a saved JPEG with visibly altered pixels so file bytes and signatures change."""
    with Image.open(path) as img:
        edited = img.convert("RGB")
        comment = img.info.get("comment", b"")
    edited.putpixel((edited.width // 2, edited.height // 2), (255, 0, 255))
    edited.putpixel((edited.width // 2 + 1, edited.height // 2), (0, 255, 255))
    edited.save(path, format="JPEG", quality=95, dpi=(600, 600), **({"comment": comment} if comment else {}))


def _encode_jpeg_b64(side: str, *, clip: str = "", shade: int = 5) -> str:
    buf = io.BytesIO()
    img = _card_image(side, clip=clip, shade=shade)
    comment = img.info.get("comment", b"")
    img.save(buf, format="JPEG", quality=95, dpi=(600, 600), **({"comment": comment} if comment else {}))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _add_pending_guided_scan(
    api: app.CardApp,
    session: dict,
    *,
    scan_id: str,
    front_clip: str,
    back_clip: str = "",
    upside_down: bool = False,
    shade: int = 6,
    identified: bool = True,
) -> dict:
    """Insert a guided capture and stop at compare/identify before linking."""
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
        shade=shade,
        scanned_at="2026-02-02T12:00:00",
        player=original["player"] if identified else "",
        year=original["year"] if identified else "",
        brand=original["brand"] if identified else "",
        card_number=original["card_number"] if identified else "",
        card_code=original["card_code"] if identified else "",
        price_product=prices.BY_HAND,
        price_ungraded="0.50",
        price_psa9="",
        price_psa10="",
    ) | meta
    app.write_catalogue(api.library, columns, rows + [scan])
    if identified:
        rescan_center.join(api, app.Job("Combine", False))
    return guided.view(api.library, app.read_catalogue(api.library)[1])


def _seed_multi_peer_card(
    library: Path,
    *,
    orig_id: str = "c1",
    with_loose_peer: bool = True,
    with_protected_peer: bool = True,
    orig_note: str = "",
) -> list[dict]:
    """Create a realistic clipped original measured singly, plus optional loose and protected linked peers.

    Measuring orig singly (mirroring a prior unapplied/protected rescan) keeps orig's own
    row_binding unchanged when peers are unlinked, rotated, or unprotected, exercising the
    exact multi-peer freshness paths rather than relying on an incidental orig row change.
    """
    cheap = dict(price_product=prices.BY_HAND, price_ungraded="0.50", price_psa9="", price_psa10="")
    orig = _make_card_row(
        library, orig_id, front_clip="top", back_clip="", upside_down=False, shade=0,
        scanned_at="2026-02-01T10:00:01", note=orig_note, **cheap,
    )
    app_cards.measure_centering(library, [orig])
    rows = [orig]
    if with_loose_peer:
        peer = _make_card_row(
            library, "p1", front_clip="top", back_clip="", upside_down=False, shade=2,
            scanned_at="2026-02-01T10:00:02", duplicate="rescan", same_as=orig_id, **cheap,
        )
        app_cards.measure_centering(library, [peer])
        rows.append(peer)
    if with_protected_peer:
        prot = _make_card_row(
            library, "p_prot", front_clip="bottom", back_clip="", upside_down=False, shade=4,
            scanned_at="2026-02-01T10:00:03", duplicate="rescan", same_as=orig_id,
            protection="manual", **cheap,
        )
        rows.append(prot)
    app.write_catalogue(library, [], rows)
    return rows


def _assert_changed_blocks_advance_and_retains_recovery(
    api: app.CardApp,
    stale_session: dict,
    *,
    card_id: str,
    step: str,
    expected_message: str = "",
    recovery: str = "skip",
) -> dict:
    """Verify changed evidence blocks accept/retry/capture/feed and preserves recovery actions."""
    _, rows = app.read_catalogue(api.library)
    shown = guided.view(api.library, rows)
    assert shown is not None
    cur = shown["current"]
    assert cur["phase"] == "changed"
    assert not cur.get("ok")
    assert "new" not in cur
    if expected_message:
        assert expected_message in cur["message"]

    # Stale version cannot accept or retry.
    with pytest.raises(app.ApiError, match="session changed") as stale_accept:
        guided.update(api, dict(action="accept", version=stale_session["version"]))
    assert stale_accept.value.status == 409
    with pytest.raises(app.ApiError, match="session changed") as stale_retry:
        guided.update(api, dict(action="retry", version=stale_session["version"]))
    assert stale_retry.value.status == 409

    # Refreshed changed view still blocks accept and retry.
    with pytest.raises(app.ApiError, match="missing evidence") as err_accept:
        guided.update(api, dict(action="accept", version=shown["version"]))
    assert err_accept.value.status == 409
    with pytest.raises(app.ApiError, match="Open the current card"):
        guided.update(api, dict(action="retry", version=shown["version"]))

    # Capture token, prepare, and upload are all rejected without issuing a token.
    with pytest.raises(app.ApiError, match="moved on") as err_cap:
        guided.capture_options(api.library, rows, card_id, step)
    assert err_cap.value.status == 412
    prep_opts = dict(batch="Box1", second_look=True, rescan_target=card_id, rescan_step=step)
    with pytest.raises(app.ApiError, match="moved on|Check the scan pair|protected|original") as err_prep:
        rescan_center.prepare(api.library, prep_opts)
    assert err_prep.value.status == 412
    with pytest.raises(app.ApiError) as err_upload:
        api.upload_cards(prep_opts | {"cards": [{"front": _encode_jpeg_b64("front"),
                                                 "back": _encode_jpeg_b64("back")}]})
    assert err_upload.value.status == 412

    # Recovery controls remain usable; set-aside on a changed card does not mark it pulled.
    if recovery == "aside":
        after = guided.update(api, dict(action="aside", version=shown["version"]))["session"]
        assert after["aside"] == 1 and not after["step"]
        assert not measurement_review.queue_records(api.library).get(card_id, {}).get("pulled")
    elif recovery == "end":
        after = guided.update(api, dict(action="end", version=shown["version"]))["session"]
        assert not after["step"]
    else:
        after = guided.update(api, dict(action="skip", version=shown["version"]))["session"]
        assert after["skipped"] == 1 and not after["step"]
    closed = guided.update(api, dict(action="close", version=after["version"]))["session"]
    assert closed is None
    return shown


@pytest.mark.parametrize("mutation", [
    "unlink_update_card",
    "unlink_decide_duplicates",
    "delete_peer",
    "protect_peer",
    "rotate_peer",
    "swap_peer",
    "peer_disk_pixels",
    "orig_disk_pixels",
    "scan_disk_pixels",
    "newly_eligible_peer",
    "orig_protection_cycle",
])
def test_protected_result_detects_peer_unlink_rotation_pixels_and_membership_changes(
    tmp_path, monkeypatch, mutation
):
    """A protected guided result must become phase='changed' after any peer/pixel/membership change."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="top")
        assert res["current"]["phase"] == "result"
        assert res["current"]["state"] == "protected"
        assert res["current"]["ok"] is False

        if mutation == "unlink_update_card":
            api.update_card("p1", {"duplicate": "copy"})
        elif mutation == "unlink_decide_duplicates":
            api.decide_duplicates({"card_ids": ["p1"], "duplicate": "copy"})
        elif mutation == "delete_peer":
            api.delete_card("p1")
        elif mutation == "protect_peer":
            api.update_card("p1", {"protection": "manual"})
        elif mutation == "rotate_peer":
            api.rotate_card("p1", "front", 180)
        elif mutation == "swap_peer":
            api.swap_card("p1")
        elif mutation == "peer_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/p1_front.jpg")
        elif mutation == "orig_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/c1_front.jpg")
        elif mutation == "scan_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/s3_front.jpg")
        elif mutation == "newly_eligible_peer":
            api.update_card("p_prot", {"protection": ""})
        elif mutation == "orig_protection_cycle":
            api.update_card("c1", {"protection": "manual"})
            api.update_card("c1", {"protection": ""})

        recovery = "aside" if mutation in ("unlink_update_card", "peer_disk_pixels") else "skip"
        _assert_changed_blocks_advance_and_retains_recovery(
            api, res, card_id="c1", step=step, recovery=recovery,
        )


@pytest.mark.parametrize("mutation", [
    "orig_disk_pixels",
    "peer_disk_pixels",
    "scan_disk_pixels",
    "rotate_peer",
    "unlink_peer",
    "protect_peer",
    "newly_eligible_peer",
    "newer_protected_hold",
])
def test_pending_result_runs_full_check_signature_and_exact_group(tmp_path, monkeypatch, mutation):
    """A pending guided result must enforce measurement_review._check, signature, and exact group."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        assert res["current"]["phase"] == "result"
        assert res["current"]["state"] == "pending"
        assert res["current"]["ok"] is True
        run_id = res["current"]["run_id"]
        before_orig = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "c1")
        assert before_orig["corners_seen"] == "2"

        if mutation == "orig_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/c1_front.jpg")
        elif mutation == "peer_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/p1_front.jpg")
        elif mutation == "scan_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/s3_front.jpg")
        elif mutation == "rotate_peer":
            api.rotate_card("p1", "front", 180)
        elif mutation == "unlink_peer":
            api.update_card("p1", {"duplicate": "copy"})
        elif mutation == "protect_peer":
            api.update_card("p1", {"protection": "manual"})
        elif mutation == "newly_eligible_peer":
            api.update_card("p_prot", {"protection": ""})
        elif mutation == "newer_protected_hold":
            partial = dict(
                corners_seen="2", back_corners_seen="4", condition_grade="9", centering_worst="52",
                feed_edge_ceilings="[]", measured_sites="front bottom-left corner|front bottom-right corner",
            )
            with monkeypatch.context() as patch:
                patch.setattr(app, "measured_row", lambda *a: partial)
                assert _preview(api, scope="card", card_id="c1")["protected"] == 1

        _assert_changed_blocks_advance_and_retains_recovery(api, res, card_id="c1", step=step, recovery="skip")
        after_orig = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "c1")
        assert after_orig["corners_seen"] == "2"
        # The orphaned pending run remains dismissible in Measurement history.
        assert measurement_review.decide(api, dict(run_id=run_id, action="dismiss", card_ids=["c1"]))["dismissed"] == 1


@pytest.mark.parametrize("state", ["pending", "saved"])
def test_optional_defaults_in_legacy_before_snapshot_remain_acceptable(tmp_path, monkeypatch, state):
    """Legacy runs omitting optional backing/reading columns from change['before'] stay usable."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=False)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        run_id = res["current"]["run_id"]
        if state == "saved":
            measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["c1"]))
        # Strip optional columns that were empty in change['before'] to mimic a pre-backing persisted run.
        stored = measurement_review._load(tmp_path, run_id)
        for snap in stored["changes"][0]["before"].values():
            for key in measurement_review._OPTIONAL_DEFAULTS:
                if not snap.get(key):
                    snap.pop(key, None)
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))

        shown = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert shown["current"]["phase"] == "result"
        assert shown["current"]["state"] == state
        assert shown["current"]["ok"] is True
        accepted = guided.update(api, dict(action="accept", version=shown["version"]))["session"]
        assert accepted["accepted"] == 1
        final = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "c1")
        assert (final["corners_seen"], final["back_corners_seen"]) == ("4", "4")


@pytest.mark.parametrize("state", ["pending", "saved"])
@pytest.mark.parametrize("obsolete_kind", ["cut_border_v1", "missing_media_seal"])
@pytest.mark.parametrize("with_loose_peer", [False, True])
def test_obsolete_cut_border_v1_blocked_and_hidden_in_pending_and_saved(
    tmp_path, monkeypatch, state, obsolete_kind, with_loose_peer
):
    """Both pending and saved cut-border v1 / outdated proposals must hide obsolete grade and block accept."""
    _seed_multi_peer_card(
        tmp_path, with_loose_peer=with_loose_peer, with_protected_peer=False, orig_note=capture.NOTE_CUT_OFF,
    )
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        assert res["current"]["phase"] == "result" and res["current"]["ok"] is True
        run_id = res["current"]["run_id"]
        if state == "saved":
            measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["c1"]))
            res = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
            assert res["current"]["state"] == "saved" and res["current"]["ok"] is True

        columns, rows = app.read_catalogue(tmp_path)
        group = measurement_review._groups(rows)["c1"]
        stored = measurement_review._load(tmp_path, run_id)
        change = stored["changes"][0]
        after = change["after"]
        after.update(centering_top_bottom="55/45", centering_worst="55", scan_grade="10")
        change["new"] = 10
        if obsolete_kind == "cut_border_v1":
            seals = []
            for member in group:
                src = grader.measurement_source(tmp_path, member)
                if capture.intake_cut(member):
                    seals.append(prior_seal(src, member, after, "cut-border-v1"))
                else:
                    seals.append(grader.measurement_seal(src, member, after))
            after[scan_backing.MEASURE_MEDIA] = "|".join(sorted(seals))
        else:
            after[scan_backing.MEASURE_MEDIA] = ""
        if state == "saved":
            for member in group:
                member.update(after, measurement_revision=run_id)
            app.write_catalogue(tmp_path, columns, rows)
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(stored, db))

        # Sanity: _cut_preview_outdated is True, and for saved runs _check itself still passes.
        live_rows = app.read_catalogue(tmp_path)[1]
        live_group = measurement_review._groups(live_rows)["c1"]
        assert measurement_review._cut_preview_outdated(tmp_path, change, live_group) is True
        if state == "saved":
            measurement_review._check(tmp_path, change, live_group, run_id)

        _assert_changed_blocks_advance_and_retains_recovery(
            api, res, card_id="c1", step=step, expected_message="Measure again", recovery="aside",
        )


@pytest.mark.parametrize("state", ["pending", "saved"])
def test_current_cut_border_v2_remains_acceptable_control(tmp_path, monkeypatch, state):
    """Negative control: a fresh cut-border v2 guided result remains acceptable in pending and saved."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=False, orig_note=capture.NOTE_CUT_OFF)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        run_id = res["current"]["run_id"]
        if state == "saved":
            measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["c1"]))
            res = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert res["current"]["phase"] == "result"
        assert res["current"]["state"] == state
        assert res["current"]["ok"] is True
        done = guided.update(api, dict(action="accept", version=res["version"]))["session"]
        assert done["accepted"] == 1


@pytest.mark.parametrize("with_loose_peer", [False, True])
@pytest.mark.parametrize("phase", ["ready", "identify", "compare", "separate"])
def test_ready_identify_compare_separate_reject_newly_eligible_loose_peer_and_no_token_issued(
    tmp_path, monkeypatch, with_loose_peer, phase
):
    """Clearing protection on a peer via real update_card invalidates every pre-result phase and blocks tokens."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=with_loose_peer, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        assert session["current"]["phase"] == "ready"
        # Control before mutation: ready issues a capture token.
        token = guided.capture_options(tmp_path, app.read_catalogue(tmp_path)[1], "c1", step)
        assert token["rescan_step"] == step

        if phase == "identify":
            shown = _add_pending_guided_scan(api, session, scan_id="s3", front_clip="bottom", identified=False)
            assert shown["current"]["phase"] == "identify"
        elif phase == "compare":
            shown = _add_pending_guided_scan(api, session, scan_id="s3", front_clip="bottom", identified=True)
            assert shown["current"]["phase"] == "compare"
        elif phase == "separate":
            shown = _add_pending_guided_scan(api, session, scan_id="s3", front_clip="bottom", identified=True)
            assert shown["current"]["phase"] == "compare"
            rescan_center.resolve(api, dict(card_id="s3", stamp="2026-02-02T12:00:00", decision="separate"))
            shown = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
            assert shown["current"]["phase"] == "separate"
        else:
            shown = session

        # Make the previously protected peer eligible via real update_card.
        api.update_card("p_prot", {"protection": ""})
        _assert_changed_blocks_advance_and_retains_recovery(api, shown, card_id="c1", step=step, recovery="skip")


@pytest.mark.parametrize("with_loose_peer", [False, True])
@pytest.mark.parametrize("apply_saved", [False, True])
def test_bypassed_link_after_newly_eligible_loose_peer_is_still_rejected_in_result(
    tmp_path, monkeypatch, with_loose_peer, apply_saved
):
    """Exact group check excludes ONLY the intended later pass; a peer added before link still fails result."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=with_loose_peer, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        comp = _add_pending_guided_scan(api, session, scan_id="s3", front_clip="bottom", identified=True)
        assert comp["current"]["phase"] == "compare"

        # Newly eligible loose peer enters c1's group before s3 is linked.
        api.update_card("p_prot", {"protection": ""})
        assert guided.view(tmp_path, app.read_catalogue(tmp_path)[1])["current"]["phase"] == "changed"

        # Even if a client bypasses guided UI and links (and applies) s3 directly, result stays changed!
        by_id = {r["card_id"]: r for r in app.read_catalogue(tmp_path)[1]}
        linked = rescan_center.resolve(
            api,
            dict(
                card_id="s3", stamp=by_id["s3"]["scanned_at"], decision="link",
                target_id="c1", target_stamp=by_id["c1"]["scanned_at"], code=by_id["s3"]["card_code"],
            ),
        )
        if apply_saved:
            measurement_review.decide(api, dict(run_id=linked["run_id"], action="apply", card_ids=["c1"]))
        _assert_changed_blocks_advance_and_retains_recovery(api, comp, card_id="c1", step=step, recovery="end")
        if not apply_saved:
            assert measurement_review.decide(
                api, dict(run_id=linked["run_id"], action="dismiss", card_ids=["c1"]),
            )["dismissed"] == 1


@pytest.mark.parametrize("mutation", ["unlink_peer", "rotate_peer", "peer_disk_pixels", "newly_eligible_peer"])
def test_saved_result_detects_peer_mutations_and_membership_changes(tmp_path, monkeypatch, mutation):
    """A saved guided result must reject peer unlink, rotation, pixel tamper, and newly eligible peers."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        run_id = res["current"]["run_id"]
        measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["c1"]))
        saved_view = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert saved_view["current"]["phase"] == "result"
        assert saved_view["current"]["state"] == "saved"
        assert saved_view["current"]["ok"] is True

        if mutation == "unlink_peer":
            api.update_card("p1", {"duplicate": "copy"})
        elif mutation == "rotate_peer":
            api.rotate_card("p1", "front", 180)
        elif mutation == "peer_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/p1_front.jpg")
        elif mutation == "newly_eligible_peer":
            api.update_card("p_prot", {"protection": ""})

        _assert_changed_blocks_advance_and_retains_recovery(api, saved_view, card_id="c1", step=step, recovery="skip")


@pytest.mark.parametrize("outcome_state", ["dismissed", "undone"])
@pytest.mark.parametrize("mutation", ["rotate_peer", "newly_eligible_peer", "peer_disk_pixels"])
def test_dismissed_and_undone_results_treat_changed_evidence_as_changed(
    tmp_path, monkeypatch, outcome_state, mutation
):
    """Dismissed or undone results must not allow retry once evidence or peer membership changes."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        res = _add_guided_rescan(api, session, scan_id="s3", front_clip="bottom")
        run_id = res["current"]["run_id"]
        if outcome_state == "dismissed":
            measurement_review.decide(api, dict(run_id=run_id, action="dismiss", card_ids=["c1"]))
        else:
            measurement_review.decide(api, dict(run_id=run_id, action="apply", card_ids=["c1"]))
            measurement_review.decide(api, dict(run_id=run_id, action="undo", card_ids=["c1"]))
        inactive = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert inactive["current"]["phase"] == "result"
        assert inactive["current"]["state"] == outcome_state
        assert inactive["current"]["ok"] is False

        if mutation == "rotate_peer":
            api.rotate_card("p1", "front", 180)
        elif mutation == "newly_eligible_peer":
            api.update_card("p_prot", {"protection": ""})
        elif mutation == "peer_disk_pixels":
            _tamper_jpeg_pixels(tmp_path / "images/p1_front.jpg")

        _assert_changed_blocks_advance_and_retains_recovery(api, inactive, card_id="c1", step=step, recovery="skip")


def test_same_direction_retry_control_and_subsequent_peer_tamper_on_multi_peer_group(tmp_path, monkeypatch):
    """Same-direction protected retry advances cleanly to ready, then binds to the updated multi-peer group."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        # Pass 1: same-direction rescan -> protected, cannot accept, retry succeeds.
        same_dir = _add_guided_rescan(api, session, scan_id="s3", front_clip="top")
        assert same_dir["current"]["phase"] == "result"
        assert same_dir["current"]["state"] == "protected"
        assert same_dir["current"]["ok"] is False
        with pytest.raises(app.ApiError, match="missing evidence") as err:
            guided.update(api, dict(action="accept", version=same_dir["version"]))
        assert err.value.status == 409

        retried = guided.update(api, dict(action="retry", version=same_dir["version"]))["session"]
        assert retried["retries"] == 1
        assert retried["current"]["phase"] == "ready"
        assert retried["step"] != session["step"]

        # Pass 2: opposite-edge rescan succeeds on the updated [c1, p1, s3] group.
        opposite = _add_guided_rescan(api, retried, scan_id="s4", front_clip="bottom")
        assert opposite["current"]["phase"] == "result"
        assert opposite["current"]["state"] == "pending"
        assert opposite["current"]["ok"] is True
        accepted = guided.update(api, dict(action="accept", version=opposite["version"]))["session"]
        assert accepted["accepted"] == 1
        final = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == "c1")
        assert (final["corners_seen"], final["back_corners_seen"]) == ("4", "4")


def test_retry_group_rebinds_so_mutating_retried_pass_blocks_new_token(tmp_path, monkeypatch):
    """After retrying a protected pass, mutating that linked pass or unprotecting another peer blocks the new token."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        same_dir = _add_guided_rescan(api, session, scan_id="s3", front_clip="top")
        retried = guided.update(api, dict(action="retry", version=same_dir["version"]))["session"]
        assert retried["current"]["phase"] == "ready"
        step2 = retried["step"]

        # Rotating the first retried pass s3 (now part of the step-2 base group) invalidates step 2.
        api.rotate_card("s3", "front", 180)
        _assert_changed_blocks_advance_and_retains_recovery(api, retried, card_id="c1", step=step2, recovery="skip")


def test_harmless_owner_edits_and_already_protected_peer_do_not_invalidate_guided_session(tmp_path, monkeypatch):
    """Negative control: harmless owner/triage/pull edits and keeping p_prot protected never trigger false changes."""
    _seed_multi_peer_card(tmp_path, with_loose_peer=True, with_protected_peer=True)
    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        assert session["current"]["phase"] == "ready"

        # Harmless owner/value/triage/pull edits on c1 and keeping p_prot protected stay valid.
        api.update_card("c1", {"own_grade": "8", "value": "5.00", "note": "harmless note"})
        api.set_triage({"card_ids": ["c1"], "triage": "evaluate"})
        state = api.state()
        card_v = next(c for c in state["cards"] if c["card_id"] == "c1")
        pull_info = next(p for p in state["home"]["storage"]["pulls"] if p["card_id"] == "c1")
        storage.mark(api, dict(
            card_id="c1", action="pull", kinds=pull_info["kinds"], version=pull_info["version"],
            library_key=state["home"]["source"]["key"], _versions={"c1": card_v["edit_version"]},
        ))
        api.update_card("p_prot", {"note": "still in penny sleeve"})

        ready = guided.view(tmp_path, app.read_catalogue(tmp_path)[1])
        assert ready["current"]["phase"] == "ready"
        res = _add_guided_rescan(api, ready, scan_id="s3", front_clip="bottom")
        assert res["current"]["phase"] == "result"
        assert res["current"]["state"] == "pending"
        assert res["current"]["ok"] is True
        done = guided.update(api, dict(action="accept", version=res["version"]))["session"]
        assert done["accepted"] == 1


@pytest.mark.parametrize("with_loose_peer", [False, True])
@pytest.mark.parametrize("trigger", ["unprotect_peer", "link_new_peer"])
def test_feeder_scan_endpoint_rejects_stale_membership_without_calling_scanner(
    tmp_path, monkeypatch, with_loose_peer, trigger
):
    """api.scan refuses to issue a feeder job when a newly eligible loose peer joins c1 in ready phase."""
    _seed_multi_peer_card(
        tmp_path, with_loose_peer=with_loose_peer, with_protected_peer=(trigger == "unprotect_peer"),
    )
    if trigger == "link_new_peer":
        columns, rows = app.read_catalogue(tmp_path)
        cheap = dict(price_product=prices.BY_HAND, price_ungraded="0.50", price_psa9="", price_psa10="")
        rows[0].update(scan_grade="6", condition_grade="6")
        # The ready feeder control starts from a bound individual reading.
        media = scan_backing.MEASURE_MEDIA
        rows[0][media] = grader.measurement_key(tmp_path, rows[0])
        assert grader.measurement_binding(tmp_path, rows[0]) == (rows[0][media], False)
        p_new = _make_card_row(
            tmp_path, "p_new", front_clip="bottom", back_clip="", upside_down=False, shade=5,
            scanned_at="2026-02-01T10:00:05", duplicate="copy", same_as="c1", **cheap,
        )
        app.write_catalogue(tmp_path, columns, rows + [p_new])

    with closing(_open_app(tmp_path, monkeypatch)) as api:
        session = guided.update(api, dict(action="start", card_ids=["c1"]))["session"]
        step = session["step"]
        assert session["current"]["phase"] == "ready"
        feeder_opts = dict(
            batch="Box1", resolution=600, single_sided=False, full_area=False,
            loose_confirmed=True, request_id="guided-freshness-1", device="mock:epson",
            second_look=True, rescan_target="c1", rescan_step=step,
        )
        if trigger == "link_new_peer":
            assert session["current"]["feeder_allowed"] is True
            assert rescan_center.prepare(tmp_path, feeder_opts, feeder_settings=api.settings())["rescan_step"] == step
        else:
            # While p_prot is still protected, photos/folder prepare issues the step token.
            assert rescan_center.prepare(tmp_path, feeder_opts)["rescan_step"] == step

        # Stub scanner discovery/feed so any attempt to invoke hardware fails immediately.
        for name in ("find_scanner", "inspect_scanner", "list_scanners", "scan_pages"):
            monkeypatch.setattr(capture, name, lambda *a, **kw: pytest.fail("scanner invoked"))
        if trigger == "unprotect_peer":
            # Clearing protection removes the feeder hold AND makes p_prot a newly eligible loose peer.
            api.update_card("p_prot", {"protection": ""})
        else:
            linked = api.update_card("p_new", {"duplicate": "rescan"})
            assert linked["measurement_run"]["pending"] == 1

        with pytest.raises(app.ApiError, match="moved on") as prep_err:
            rescan_center.prepare(tmp_path, feeder_opts, feeder_settings=api.settings())
        assert prep_err.value.status == 412
        with pytest.raises(app.ApiError, match="moved on") as scan_err:
            api.scan(feeder_opts)
        assert scan_err.value.status == 412
        assert not api.running("scan")
