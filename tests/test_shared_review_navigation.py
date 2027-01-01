"""Shared-file review navigation must never trap Cleanup or Inbox or leak checklist clues."""

import base64
import io
import os
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    capture,
    catalogue,
    cleanup,
    guided,
    identify,
    identity_drafts,
    identity_review,
    inbox,
    measurement_review,
    prices,
    repairs,
    sets,
)

ROSE = dict(year="1975", brand="TOPPS MINI", card_number="320", player="PETE ROSE")
AARON = dict(year="1975", brand="TOPPS MINI", card_number="1", player="HANK AARON")


def _face(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (680, 950), color).save(path, dpi=(300, 300), quality=95)


def _encoded_face(color: tuple[int, int, int]) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (680, 950), color).save(buf, format="JPEG", dpi=(300, 300), quality=95)
    return base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner, reader or background work")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    for brand in ("Topps", "Topps Mini"):
        sets.add_set(tmp_path, "1975", brand, ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    rows = []
    # Seven confirmed cards give the box a unique 1975 TOPPS MINI hint so cleanup_clue can fire.
    for i in range(7):
        cid = f"Box-{i:04d}"
        front, back = f"images/box/{cid}_front.jpg", f"images/box/{cid}_back.jpg"
        _face(tmp_path / front, (60 + i * 5, 45, 30))
        _face(tmp_path / back, (30, 55 + i * 5, 70))
        rows.append(dict(
            card_id=cid, batch="box", position=str(i + 1), scanned_at="old", status="ok",
            front_file=front, back_file=back, dpi="300", card_size="mini",
            read_by=identify.BY_HAND, card_code="1975-TOPPSMINI-320-ROSE", **ROSE,
        ))
    # A: unassigned card; B: assigned card with saved grade; C: independent review + urgent rescan;
    # D: independent normal pair-flagged card.
    specs = [
        ("A", {}),
        ("B", AARON | dict(card_code="1975-TOPPSMINI-1-AARON", read_by=identify.BY_HAND,
                           centering_worst="64", condition_grade="5")),
        ("C", dict(identify_note="Check name")),
        ("D", dict(identify_note="Check sides", capture_checks='[{"code":"pair","side":""}]')),
    ]
    for offset, (cid, extra) in enumerate(specs, start=10):
        front, back = f"images/box/{cid}_front.jpg", f"images/box/{cid}_back.jpg"
        _face(tmp_path / front, (90 + offset * 4, 40, 25))
        _face(tmp_path / back, (25, 40, 90 + offset * 4))
        rows.append(dict(
            card_id=cid, batch="box", position=str(offset), scanned_at="old", status="ok",
            front_file=front, back_file=back, dpi="300", card_size="mini", **extra,
        ))
    assert not activity.shared_images(tmp_path, rows)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    app.write_catalogue(tmp_path, [], rows)

    def queue_rescan(db):
        measurement_review.save_record(db, "C", dict(stamp="old", reason="Check corner.", priority=0, manual=True))

    catalogue.commit_review(tmp_path, queue_rescan)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api._go_on = forbidden
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}
        yield api


def _stage_clue_draft(api, cid="A", *, warning=""):
    proof = dict(front="Pete Rose", back="TOTAL BASES", number="320", warning=warning, sure=False, twin=False)
    detail = identity_review.detail(api, cid)
    identity_review.decide(api, dict(
        action="stage", card_id=cid, version=detail["version"],
        reading=ROSE | dict(evidence=proof), suggestions=[ROSE],
    ))


def _share_a_and_b(api, mode="dot"):
    columns, rows = app.read_catalogue(api.library)
    first = next(r for r in rows if r["card_id"] == "A")
    second = next(r for r in rows if r["card_id"] == "B")
    saved_back = second["back_file"]
    a_front = api.library / first["front_file"]
    b_back = api.library / saved_back if saved_back else None
    saved_bytes = b_back.read_bytes() if b_back and b_back.is_file() else b""
    if mode == "dot":
        second["back_file"] = "./" + first["front_file"]
    elif mode == "symlink":
        assert b_back is not None
        b_back.unlink()
        os.symlink(a_front.name, b_back)
    elif mode == "hardlink":
        assert b_back is not None
        b_back.unlink()
        os.link(a_front, b_back)
    elif mode == "self":
        saved_back = first["back_file"]
        saved_bytes = (api.library / saved_back).read_bytes()
        first["back_file"] = "./" + first["front_file"]
    elif mode == "album":
        second["back_file"] = "./" + first["front_file"]
    app.write_catalogue(api.library, columns, rows)
    return saved_back, saved_bytes


def _inbox_item(state, cid):
    return next(i for i in state["home"]["inbox"]["items"] if i["card_id"] == cid)


def _inbox_req(state, cid, action):
    return dict(
        library_key=state["home"]["source"]["key"],
        action=action,
        card_id=cid,
        version=_inbox_item(state, cid)["version"],
    )


def _cleanup_act(api, state_or_pass, action):
    current = state_or_pass["home"]["cleanup"] if "home" in state_or_pass else state_or_pass
    return cleanup.update(api, dict(action=action, version=current["version"]))["cleanup"]


@pytest.mark.parametrize("mode", ["dot", "symlink", "hardlink", "self", "album"])
def test_shared_files_never_leak_cleanup_clue_or_stale_pair_warning(workspace, mode):
    api = workspace
    if mode == "album":
        columns, rows = app.read_catalogue(api.library)
        first = next(r for r in rows if r["card_id"] == "A")
        legacy = api.library / "old cards" / "shared.jpg"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        (api.library / first["front_file"]).rename(legacy)
        first["front_file"] = "old cards/shared.jpg"
        app.write_catalogue(api.library, columns, rows)
    _stage_clue_draft(api, "A")
    # Independent card with the same draft exposes the unique printed clue.
    before = api.state()["home"]["cleanup"]
    assert before["current"]["card_id"] == "A"
    assert before["current"]["clue"] == ROSE

    _share_a_and_b(api, mode)
    state = api.state()
    step = state["home"]["cleanup"]["current"]
    assert step["card_id"] == "A" and step["kind"] == "pair"
    assert "clue" not in step
    assert step["reason"] == activity.SHARED_SCAN
    assert step["scan"]["warning"] == activity.SHARED_SCAN

    # Direct cleanup_clue call and cleanup.update must also withhold the clue and keep SHARED_SCAN.
    _, rows = app.read_catalogue(api.library)
    row_a = next(r for r in rows if r["card_id"] == "A")
    assert identity_review.cleanup_clue(api, rows, row_a, identity_drafts.records(api.library)) is None
    started = _cleanup_act(api, state, "start")
    assert started["current"]["card_id"] == "A"
    assert "clue" not in started["current"]
    assert started["current"]["reason"] == activity.SHARED_SCAN
    assert started["current"]["scan"]["warning"] == activity.SHARED_SCAN

    # Single app.state() and /api/identities detail agree and withhold unqueried suggestions.
    queued = next(i for i in state["identity_queue"]["items"] if i["card_id"] == "A")
    detail = identity_review.detail(api, "A")
    for field in ("card_id", "status", "version", "check_pair", "pair_hint", "can_read", "read"):
        assert detail[field] == queued[field]
    assert detail["status"] == "review" and detail["check_pair"] and not detail["can_read"]
    assert detail["pair_hint"] == activity.SHARED_SCAN and detail["warning"] == activity.SHARED_SCAN
    assert detail["quick"] is None and detail["clue"] is None and detail["candidates"] == []
    assert detail["shared_image"] is True
    peer = "A back" if mode == "self" else "B back"
    assert detail["shared_faces"] == f"A front · {peer}"
    shared_view = repairs.detail(api, "A")
    assert shared_view["card"]["shared_faces"] == detail["shared_faces"]
    assert not shared_view["card"].get("shared_retake")
    if mode != "self":
        other = next(n for n in shared_view["neighbors"] if n["card_id"] == "B")
        assert other["shared_faces"] == "B back · A front"
    # Explicit read-only search remains available without unlocking confirmation.
    searched = identity_review.detail(api, "A", "#320")
    assert searched["warning"] == activity.SHARED_SCAN and searched["quick"] is None and searched["clue"] is None
    assert any(c["player"] == "PETE ROSE" for c in searched["candidates"])


def test_inbox_defer_and_cleanup_navigation_work_without_409_traps(workspace):
    api = workspace
    _stage_clue_draft(api, "A")
    _share_a_and_b(api, "dot")

    # Deferring both unassigned (A) and assigned (B) shared-file cards in Inbox succeeds.
    s0 = api.state()
    assert _inbox_item(s0, "A")["kind"] == "pair" and _inbox_item(s0, "A")["reason"] == activity.SHARED_SCAN
    assert _inbox_item(s0, "B")["kind"] == "pair" and _inbox_item(s0, "B")["reason"] == activity.SHARED_SCAN
    # Pause bookmark on A in the pair group, then defer A: resume advances cleanly without 409.
    inbox.update(api, dict(
        action="pause", library_key=s0["home"]["source"]["key"], load_id="",
        group="pair", card_id="A", version=s0["home"]["inbox"]["resume_version"],
    ))
    inbox.update(api, _inbox_req(s0, "A", "later"))
    s1 = api.state()
    assert _inbox_item(s1, "A")["later"] is True
    assert _inbox_item(s1, "B")["later"] is False
    assert s1["home"]["inbox"]["resume_group"] == "pair"
    assert s1["home"]["inbox"]["resume_card"] != "A"
    # Stale Inbox version still fails cleanly with 409.
    with pytest.raises(app.ApiError) as stale:
        inbox.update(api, _inbox_req(s0, "A", "later"))
    assert stale.value.status == 409

    # Held item still stays held as status="review" in app.state() and /api/identities.
    queued = next(i for i in s1["identity_queue"]["items"] if i["card_id"] == "A")
    detail = identity_review.detail(api, "A")
    assert queued["status"] == detail["status"] == "review"
    assert queued["check_pair"] is detail["check_pair"] is True
    assert queued["pair_hint"] == detail["pair_hint"] == activity.SHARED_SCAN
    assert queued["can_read"] is detail["can_read"] is False

    # Defer B as well, then walk the entire Cleanup pass (start -> skip -> skip -> skip -> skip -> revisit -> finish).
    inbox.update(api, _inbox_req(s1, "B", "later"))
    s2 = api.state()
    assert _inbox_item(s2, "A")["later"] is True and _inbox_item(s2, "B")["later"] is True
    pass_state = _cleanup_act(api, s2, "start")
    seen = []
    while pass_state["current"]:
        step = pass_state["current"]
        seen.append((step["card_id"], step["kind"]))
        if step["card_id"] in ("A", "B"):
            assert "clue" not in step and step["reason"] == activity.SHARED_SCAN
        pass_state = _cleanup_act(api, pass_state, "skip")
    assert {cid for cid, _ in seen} == {"A", "B", "C", "D"}
    assert pass_state["remaining"] == 0 and pass_state["skipped"] == 4
    revisited = _cleanup_act(api, pass_state, "revisit")
    assert revisited["remaining"] == 4 and revisited["skipped"] == 0
    finished = _cleanup_act(api, revisited, "finish")
    assert finished["active"] is False

    # Guided rescan check (cleanup.require_rescan) works for an independent card in the same library.
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == "C")["identify_note"] = ""
    next(r for r in rows if r["card_id"] == "C")["card_code"] = "1975-TOPPSMINI-320-ROSE"
    app.write_catalogue(api.library, columns, rows)
    pass_state = _cleanup_act(api, api.state(), "start")
    while pass_state["current"]["card_id"] != "C":
        pass_state = _cleanup_act(api, pass_state, "skip")
    assert pass_state["current"]["kind"] == "rescan"
    session = guided.update(api, dict(action="start", cleanup_version=pass_state["version"], card_ids=["C"]))["session"]
    assert session["current"]["card_id"] == "C"

    # Resuming both shared cards in Inbox succeeds cleanly.
    s3 = api.state()
    inbox.update(api, _inbox_req(s3, "A", "resume"))
    s4 = api.state()
    assert _inbox_item(s4, "A")["later"] is False
    inbox.update(api, _inbox_req(s4, "B", "resume"))
    s5 = api.state()
    assert _inbox_item(s5, "B")["later"] is False


def test_identity_decide_blocks_shared_card_without_corrupting_reviews_or_images(workspace):
    api = workspace
    _stage_clue_draft(api, "A")
    _share_a_and_b(api, "dot")
    detail = identity_review.detail(api, "A")
    before_records = identity_drafts.records(api.library)
    before_csv = (api.library / "cards.csv").read_bytes()
    before_front = (api.library / "images/box/A_front.jpg").read_bytes()

    for payload in (
        dict(action="later"),
        dict(action="resume"),
        dict(action="stage", reading=ROSE, suggestions=[ROSE]),
        dict(action="confirm", fields=ROSE, checked_pair=True),
    ):
        with pytest.raises(app.ApiError, match="share a file") as caught:
            identity_review.decide(api, dict(card_id="A", version=detail["version"], **payload))
        assert caught.value.status == 409

    # Invalid action still fails with 400 validation error.
    with pytest.raises(app.ApiError) as bad:
        identity_review.decide(api, dict(card_id="A", version=detail["version"], action="invalid"))
    assert bad.value.status == 400

    assert identity_drafts.records(api.library) == before_records
    assert (api.library / "cards.csv").read_bytes() == before_csv
    assert (api.library / "images/box/A_front.jpg").read_bytes() == before_front
    # Cleanup and Inbox remain fully functional afterwards.
    started = _cleanup_act(api, api.state(), "start")
    assert started["active"] is True
    inbox.update(api, _inbox_req(api.state(), "A", "later"))
    assert _inbox_item(api.state(), "A")["later"] is True


def test_pre_conflict_later_surfaces_conflict_without_trap_and_restores_on_fix(workspace):
    api = workspace
    # Mark A later normally before any file conflict exists.
    d0 = identity_review.detail(api, "A")
    identity_review.decide(api, dict(action="later", card_id="A", version=d0["version"]))
    s_before = api.state()
    assert next(i for i in s_before["identity_queue"]["items"] if i["card_id"] == "A")["status"] == "later"
    assert _inbox_item(s_before, "A")["later"] is True
    assert s_before["home"]["cleanup"]["total"] == 2  # C and D only; A is later

    # Introduce file sharing without modifying A's row or image bytes (so A's saved draft signature still matches).
    saved_back, _ = _share_a_and_b(api, "dot")
    s_conflict = api.state()
    # The new shared-file conflict surfaces immediately in identity_queue, /api/identities, Cleanup and Inbox.
    queued = next(i for i in s_conflict["identity_queue"]["items"] if i["card_id"] == "A")
    detail = identity_review.detail(api, "A")
    assert queued["status"] == detail["status"] == "review"
    assert queued["check_pair"] is detail["check_pair"] is True
    assert _inbox_item(s_conflict, "A")["later"] is False
    assert _inbox_item(s_conflict, "A")["kind"] == "pair"
    assert s_conflict["home"]["cleanup"]["total"] == 4  # A, B, C, D

    # Neither Cleanup nor Inbox traps with 409 despite the pre-conflict identity_reviews.later flag.
    started = _cleanup_act(api, s_conflict, "start")
    skipped = _cleanup_act(api, started, "skip")
    assert skipped["skipped"] == 1
    _cleanup_act(api, skipped, "finish")
    inbox.update(api, _inbox_req(api.state(), "A", "later"))
    assert _inbox_item(api.state(), "A")["later"] is True
    inbox.update(api, _inbox_req(api.state(), "A", "resume"))
    assert _inbox_item(api.state(), "A")["later"] is False

    # Resolve the file conflict: A's original pre-conflict Later decision is preserved and resumable.
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == "B")["back_file"] = saved_back
    app.write_catalogue(api.library, columns, rows)
    s_fixed = api.state()
    assert next(i for i in s_fixed["identity_queue"]["items"] if i["card_id"] == "A")["status"] == "later"
    assert identity_review.detail(api, "A")["status"] == "later"
    assert _inbox_item(s_fixed, "A")["later"] is True
    inbox.update(api, _inbox_req(s_fixed, "A", "resume"))
    assert next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == "A")["status"] == "waiting"
    assert next(c for c in api.state()["cards"] if c["card_id"] == "B")["scan_grade"] == "5"


def test_inbox_defer_during_conflict_resurfaces_after_file_fix_and_protects_notes_and_guards(workspace):
    api = workspace
    _stage_clue_draft(api, "A")
    # Defer B for an earlier non-shared issue (missing back) to prove a new shared-file conflict resurfaces it.
    columns, rows = app.read_catalogue(api.library)
    row_b = next(r for r in rows if r["card_id"] == "B")
    orig_b_back = row_b["back_file"]
    row_b["back_file"] = ""
    app.write_catalogue(api.library, columns, rows)
    inbox.update(api, _inbox_req(api.state(), "B", "later"))
    assert _inbox_item(api.state(), "B")["later"] is True

    # Introduce file sharing between A and B.
    _share_a_and_b(api, "dot")
    s1 = api.state()
    assert _inbox_item(s1, "B")["later"] is False and _inbox_item(s1, "B")["kind"] == "pair"
    # Defer A in Inbox during the conflict.
    inbox.update(api, _inbox_req(s1, "A", "later"))
    s2 = api.state()
    assert _inbox_item(s2, "A")["later"] is True

    # User notes remain editable and protected on shared cards without losing defer or authorizing edits.
    a_front_before = (api.library / "images/box/A_front.jpg").read_bytes()
    a_back_before = (api.library / "images/box/A_back.jpg").read_bytes()
    updated = api.update_card("A", {"note": "Keep separate from B until rescanned"})
    assert updated["note"] == "Keep separate from B until rescanned"
    s3 = api.state()
    assert _inbox_item(s3, "A")["later"] is True
    # Stale pre-note version is rejected; refreshed version succeeds.
    with pytest.raises(app.ApiError) as stale_note:
        inbox.update(api, _inbox_req(s2, "A", "resume"))
    assert stale_note.value.status == 409

    # Shared images, repairs, grades, pricing, and background reading remain strictly held.
    with pytest.raises(app.ApiError, match="share a file") as rot:
        api.rotate_card("A", "front", 90)
    assert rot.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as swap:
        api.swap_card("A")
    assert swap.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as repair_err:
        req = dict(
            card_id="A", side="front", version=repairs.detail(api, "A")["card"]["version"],
            photo=_encoded_face((140, 120, 90)),
        )
        preview = repairs.preview(api, req)
        repairs.apply(api, req | dict(preview=preview["preview"], verified=True))
    assert repair_err.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as edit_id:
        api.update_card("A", ROSE)
    assert edit_id.value.status == 409
    held_b = next(c for c in s3["cards"] if c["card_id"] == "B")
    assert not held_b.get("grade") and not held_b.get("scan_grade")
    assert held_b["grade_review"]["action"] == "verify"
    assert not any(cid in {"A", "B"} for group in api.waiting(app.read_catalogue(api.library)[1]).values()
                   for cid in (r["card_id"] for r in group))
    row_b_before = next(r for r in app.read_catalogue(api.library)[1] if r["card_id"] == "B")
    before_price = row_b_before.get("price_ungraded") or ""
    prices.price_library(api.library, redo=True)
    row_b_after = next(r for r in app.read_catalogue(api.library)[1] if r["card_id"] == "B")
    assert (row_b_after.get("price_ungraded") or "") == before_price
    assert (api.library / "images/box/A_front.jpg").read_bytes() == a_front_before
    assert (api.library / "images/box/A_back.jpg").read_bytes() == a_back_before

    # Resolve the file conflict: A (deferred only in inbox_later during the conflict) resurfaces automatically
    # with its user note intact, and B recovers its saved grade.
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == "B")["back_file"] = orig_b_back
    app.write_catalogue(api.library, columns, rows)
    s4 = api.state()
    assert _inbox_item(s4, "A")["later"] is False
    assert next(c for c in s4["cards"] if c["card_id"] == "A")["note"] == "Keep separate from B until rescanned"
    assert next(c for c in s4["cards"] if c["card_id"] == "B")["scan_grade"] == "5"
    assert s4["home"]["cleanup"]["current"]["card_id"] == "A"
    assert s4["home"]["cleanup"]["current"]["clue"] == ROSE


def test_normal_later_behavior_is_preserved_for_independent_cards(workspace):
    api = workspace
    _share_a_and_b(api, "dot")

    # Even while A and B share a file, independent cards C and D preserve normal identity-backed Later + Undo.
    s0 = api.state()
    res_d = inbox.update(api, _inbox_req(s0, "D", "later"))
    assert res_d.get("activity_id")
    s1 = api.state()
    assert next(i for i in s1["identity_queue"]["items"] if i["card_id"] == "D")["status"] == "later"
    assert identity_review.detail(api, "D")["status"] == "later"
    assert _inbox_item(s1, "D")["later"] is True
    assert s1["home"]["cleanup"]["total"] == 3  # A, B, C (D excluded while later)

    # Cleanup works cleanly without D, and Undo restores D into Cleanup, Inbox, and identity_queue.
    started = _cleanup_act(api, s1, "start")
    assert started["total"] == 3
    _cleanup_act(api, started, "finish")
    activity.undo(api, {"id": res_d["activity_id"]})
    s2 = api.state()
    assert next(i for i in s2["identity_queue"]["items"] if i["card_id"] == "D")["status"] == "review"
    assert _inbox_item(s2, "D")["later"] is False
    assert s2["home"]["cleanup"]["total"] == 4

    # Normal Later -> Resume on C also delegates to identity_review.decide as before.
    res_c = inbox.update(api, _inbox_req(s2, "C", "later"))
    assert res_c.get("activity_id")
    s3 = api.state()
    assert _inbox_item(s3, "C")["later"] is True
    res_c2 = inbox.update(api, _inbox_req(s3, "C", "resume"))
    assert res_c2.get("activity_id")
    assert _inbox_item(api.state(), "C")["later"] is False


def test_shared_conflict_resurfaces_same_kind_pair_defer_on_assigned_card(workspace):
    api = workspace
    # Give B an independent linked rescan with a pair flag so B starts in Inbox as kind="pair"
    # without entering identity_review.queue, then defer B in inbox_later.
    columns, rows = app.read_catalogue(api.library)
    _face(api.library / "images/box/B_rescan_front.jpg", (120, 90, 45))
    _face(api.library / "images/box/B_rescan_back.jpg", (45, 90, 120))
    rows.append(dict(
        card_id="B_rescan", batch="box", position="99", scanned_at="old", status="ok",
        front_file="images/box/B_rescan_front.jpg", back_file="images/box/B_rescan_back.jpg",
        dpi="300", card_size="mini", duplicate="rescan", same_as="B",
        capture_checks='[{"code":"pair","side":""}]',
    ))
    app.write_catalogue(api.library, columns, rows)
    s0 = api.state()
    assert _inbox_item(s0, "B")["kind"] == "pair" and _inbox_item(s0, "B")["later"] is False
    inbox.update(api, _inbox_req(s0, "B", "later"))
    assert _inbox_item(api.state(), "B")["later"] is True

    # A new shared-file conflict on B changes the Inbox problem digest and resurfaces B.
    saved_back, _ = _share_a_and_b(api, "dot")
    s1 = api.state()
    assert _inbox_item(s1, "B")["kind"] == "pair"
    assert _inbox_item(s1, "B")["reason"] == activity.SHARED_SCAN
    assert _inbox_item(s1, "B")["later"] is False
    inbox.update(api, _inbox_req(s1, "B", "later"))
    assert _inbox_item(api.state(), "B")["later"] is True

    # Fixing the shared file resurfaces B's remaining pair issue instead of keeping the shared defer.
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == "B")["back_file"] = saved_back
    app.write_catalogue(api.library, columns, rows)
    s2 = api.state()
    assert _inbox_item(s2, "B")["kind"] == "pair" and _inbox_item(s2, "B")["later"] is False


def test_active_cleanup_session_handles_new_shared_conflict_without_409_trap(workspace):
    api = workspace
    # Start a Cleanup session while A is an ordinary uncertain identity (draft with clue).
    _stage_clue_draft(api, "A")
    started = _cleanup_act(api, api.state(), "start")
    assert started["current"]["card_id"] == "A" and started["current"]["clue"] == ROSE

    # Introduce file sharing mid-session: stale version rejects (409), refreshed version skips and finishes cleanly.
    _share_a_and_b(api, "dot")
    with pytest.raises(app.ApiError) as stale:
        _cleanup_act(api, started, "skip")
    assert stale.value.status == 409
    refreshed = api.state()["home"]["cleanup"]
    assert refreshed["active"] is True and refreshed["added"] == 1  # B added to next pass
    assert refreshed["current"]["card_id"] == "A"
    assert refreshed["current"]["kind"] == "pair"
    assert refreshed["current"]["reason"] == activity.SHARED_SCAN
    assert "clue" not in refreshed["current"]
    skipped = _cleanup_act(api, refreshed, "skip")
    assert skipped["skipped"] == 1
    finished = _cleanup_act(api, skipped, "finish")
    assert finished["active"] is False and finished["total"] == 4


def test_later_identifies_the_exact_shared_faces_even_across_other_owners(workspace):
    api = workspace
    old_back, _ = _share_a_and_b(api, "dot")
    inbox.update(api, _inbox_req(api.state(), "A", "later"))
    deferred = api.state()
    assert _inbox_item(deferred, "A")["later"]
    columns, rows = app.read_catalogue(api.library)
    by_id = {r["card_id"]: r for r in rows}
    a, b, c, d = (by_id[cid] for cid in "ABCD")
    c_front = c["front_file"]
    # Changing a peer's personal note does not change the shared file problem.
    b["note"] = "keep with the other reds"
    app.write_catalogue(api.library, columns, rows)
    assert _inbox_item(api.state(), "A")["later"]
    # The earlier decision never covered the other side.
    c["front_file"] = "./" + a["back_file"]
    app.write_catalogue(api.library, columns, rows)
    expanded = api.state()
    assert not _inbox_item(expanded, "A")["later"]
    assert _inbox_item(expanded, "A")["shared_faces"] == "A front · A back · B back · C front"
    assert _inbox_item(expanded, "B")["shared_image"] is True
    assert _inbox_item(expanded, "B")["shared_faces"] == "B back · A front"
    assert not _inbox_item(expanded, "D").get("shared_image")
    with pytest.raises(app.ApiError) as err:
        inbox.update(api, _inbox_req(deferred, "A", "resume"))
    assert err.value.status == 409
    inbox.update(api, _inbox_req(expanded, "A", "later"))
    assert _inbox_item(api.state(), "A")["later"]
    b["back_file"], c["front_file"] = old_back, c_front
    app.write_catalogue(api.library, columns, rows)
    assert not _inbox_item(api.state(), "A")["later"]
    d["front_file"] = "./" + a["back_file"]
    app.write_catalogue(api.library, columns, rows)
    issue = _inbox_item(api.state(), "A")
    assert issue["kind"] == "pair" and not issue["later"]


@pytest.mark.parametrize("in_place", [False, True])
@pytest.mark.parametrize("name", ["A_front", "A_back", "B_front"])
def test_later_does_not_follow_a_replacement_at_the_same_paths(workspace, in_place, name):
    api = workspace
    _share_a_and_b(api, "dot")
    inbox.update(api, _inbox_req(api.state(), "A", "later"))
    old = api.state()
    assert _inbox_item(old, "A")["later"]
    target = api.library / f"images/box/{name}.jpg"
    other = target.with_name("new.jpg")
    _face(other, (15, 30, 90))
    if in_place:
        target.write_bytes(other.read_bytes())
    else:
        other.replace(target)
    assert not _inbox_item(api.state(), "A")["later"]
    with pytest.raises(app.ApiError) as error:
        inbox.update(api, _inbox_req(old, "A", "resume"))
    assert error.value.status == 409


@pytest.mark.parametrize("changed", ["A_back", "B_front"])
def test_cleanup_skip_expires_when_either_other_face_changes(workspace, changed):
    api = workspace
    _stage_clue_draft(api, "A")
    _cleanup_act(api, api.state(), "start")
    _share_a_and_b(api, "dot")
    skipped = _cleanup_act(api, api.state()["home"]["cleanup"], "skip")
    assert skipped["skipped"] == 1
    _face(api.library / f"images/box/{changed}.jpg", (25, 100, 202))
    now = api.state()["home"]["cleanup"]
    assert now["current"]["card_id"] == "A" and now["skipped"] == 0
    with pytest.raises(app.ApiError) as error:
        _cleanup_act(api, skipped, "finish")
    assert error.value.status == 409


def test_cleanup_skip_is_scoped_to_the_visible_conflict_and_its_owners(workspace):
    api = workspace
    _stage_clue_draft(api, "A")
    _cleanup_act(api, api.state(), "start")
    _share_a_and_b(api, "dot")
    before = api.state()["home"]["cleanup"]
    assert before["current"]["card_id"] == "A"
    scan = before["current"]["scan"]
    assert scan["shared_image"] and scan["shared_faces"] == "A front · B back"
    assert not scan.get("shared_retake")
    skipped = _cleanup_act(api, before, "skip")
    assert skipped["skipped"] == 1 and skipped["current"]["card_id"] != "A"
    columns, rows = app.read_catalogue(api.library)
    by_id = {r["card_id"]: r for r in rows}
    by_id["B"]["front_file"] = by_id["A"]["back_file"]
    app.write_catalogue(api.library, columns, rows)
    now = api.state()["home"]["cleanup"]
    assert now["current"]["card_id"] == "A" and now["skipped"] == 0
    assert now["current"]["scan"]["shared_faces"] == "A front · A back · B front · B back"
    with pytest.raises(app.ApiError) as conflict:
        _cleanup_act(api, skipped, "finish")
    assert conflict.value.status == 409
    assert _cleanup_act(api, now, "skip")["skipped"] == 1
    assert api.state()["home"]["cleanup"]["skipped"] == 1


@pytest.mark.parametrize("where", ["inbox", "cleanup"])
@pytest.mark.parametrize("in_place", ["", "A_front", "A_back", "B_front"])
def test_late_alias_rolls_back_defer_or_skip(workspace, monkeypatch, where, in_place):
    api = workspace
    _stage_clue_draft(api, "A")
    _cleanup_act(api, api.state(), "start")
    _share_a_and_b(api, "dot")
    state = api.state()
    assert state["home"]["cleanup"]["current"]["card_id"] == "A"
    original = catalogue.commit_review

    def change(library, callback, *args, **kwargs):
        def record(db):
            callback(db)
            if in_place:
                _face(library / f"images/box/{in_place}.jpg", (25, 100, 202))
                return
            replaced = library / "images/box/B_front.jpg"
            replaced.unlink()
            replaced.hardlink_to(library / "images/box/A_back.jpg")
        return original(library, record, *args, **kwargs)

    monkeypatch.setattr(catalogue, "commit_review", change)
    with pytest.raises(app.ApiError) as conflict:
        if where == "inbox":
            inbox.update(api, _inbox_req(state, "A", "later"))
        else:
            _cleanup_act(api, state, "skip")
    assert conflict.value.status == 409
    assert not catalogue.review_data(api.library, "SELECT card_id FROM inbox_later WHERE card_id='A'")
    assert not cleanup._load(api.library)["skipped"]


def test_skip_resets_when_shared_bytes_are_overwritten_in_place(workspace):
    api = workspace
    _stage_clue_draft(api, "A")
    _cleanup_act(api, api.state(), "start")
    _share_a_and_b(api, "dot")
    before = api.state()["home"]["cleanup"]
    assert before["current"]["card_id"] == "A"
    skipped = _cleanup_act(api, before, "skip")
    assert skipped["skipped"] == 1
    target = api.library / "images/box/A_front.jpg"
    stamp = target.stat()
    _face(target, (25, 100, 202))
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert target.stat().st_ino == stamp.st_ino
    now = api.state()["home"]["cleanup"]
    assert now["current"]["card_id"] == "A" and now["skipped"] == 0
    with pytest.raises(app.ApiError) as error:
        _cleanup_act(api, skipped, "finish")
    assert error.value.status == 409


def test_new_conflict_outside_cleanup_plan_invalidates_start(workspace, monkeypatch):
    api = workspace
    _stage_clue_draft(api, "A")
    state = api.state()
    assert not cleanup._load(api.library)
    old = catalogue.commit_review

    def change(library, callback, *args, **kwargs):
        def record(db):
            callback(db)
            dst = library / "images/box/Box-0001_front.jpg"
            dst.unlink()
            dst.hardlink_to(library / "images/box/Box-0000_back.jpg")
        return old(library, record, *args, **kwargs)

    monkeypatch.setattr(catalogue, "commit_review", change)
    with pytest.raises(app.ApiError) as error:
        _cleanup_act(api, state, "start")
    assert error.value.status == 409
    assert not cleanup._load(api.library)
