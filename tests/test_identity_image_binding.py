"""Byte-binding guards and shared linked-rescan consistency across identity review paths."""

from __future__ import annotations

import io
import json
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
    dashboard,
    duplicates,
    identify,
    identity_drafts,
    identity_review,
    inbox,
    local_reader,
    match_evidence,
    reader_images,
    rescan_center,
    sets,
)
from card_grading.identify import _identify_row as read_saved_files

ROSE = dict(year="1975", brand="TOPPS MINI", card_number="320", player="PETE ROSE")
AARON = dict(year="1975", brand="TOPPS MINI", card_number="1", player="HANK AARON")
ROSE_CODE = "1975-TOPPSMINI-320-ROSE"
AARON_CODE = "1975-TOPPSMINI-1-AARON"
PROOF_MATCH = dict(front="PETE ROSE", back="PETE ROSE", number="320", warning="", sure=True, twin=False)
PROOF_CLUE = dict(front="Pete Rose", back="TOTAL BASES", number="320", warning="", sure=False, twin=False)
DISPUTE_WARNING = match_evidence.DIFFERENT_NAMES
DISPUTE_PROOF = dict(front="PETE ROSE", back="HANK AARON", number="320", warning=DISPUTE_WARNING,
                     sure=False, twin=False)
DISPUTE_READING = dict(year="", brand="", card_number="320", player="", team="", player_position="",
                       read_by="Mac", identify_note=DISPUTE_WARNING, evidence=DISPUTE_PROOF)


@pytest.mark.parametrize("image_format", ["JPEG", "TIFF", "PNG"])
def test_read_rotation_preserves_format_and_density_in_memory(image_format):
    source = io.BytesIO()
    original = Image.new("RGB", (48, 64), (40, 100, 140))
    original.putpixel((2, 3), (10, 5, 21))
    original.save(source, format=image_format, dpi=(600, 600))
    data = source.getvalue()
    target = io.BytesIO()
    capture.render_turn(source, target, 90)
    with Image.open(target) as after:
        assert after.size == (64, 48)
        assert after.format == image_format
        assert tuple(map(float, after.info["dpi"])) == pytest.approx((600, 600), abs=0.02)
        if image_format != "JPEG":
            assert after.tobytes() == original.transpose(Image.Transpose.ROTATE_270).tobytes()
    assert source.getvalue() == data


def _save_face(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (680, 950)) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", dpi=(300, 300), quality=95)
    return path.read_bytes()


def _mutate_file(root: Path, rel: str, mode: str, *, color: tuple[int, int, int] = (240, 20, 240)) -> None:
    path = root / rel
    if mode == "replace":
        tmp = path.with_suffix(".new.jpg")
        _save_face(tmp, color)
        tmp.replace(path)
    elif mode == "inplace_utime":
        st0 = path.stat()
        orig = path.read_bytes()
        mutated = orig[:-2] + bytes([orig[-2] ^ 0xFF, orig[-1]])
        assert len(mutated) == len(orig)
        with path.open("r+b") as fh:
            fh.write(mutated)
        os.utime(path, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    elif mode == "delete":
        path.unlink()
    elif mode == "symlink_same_bytes":
        copy = root / "copy_outside_images.jpg"
        copy.write_bytes(path.read_bytes())
        path.unlink()
        os.symlink(os.path.relpath(copy, path.parent), path)
    else:
        raise AssertionError(f"Unknown mutation mode: {mode}")


def _snapshot(root: Path):
    files = {
        p.relative_to(root): p.read_bytes()
        for folder in ("images", "originals", "old cards")
        if (root / folder).exists()
        for p in (root / folder).rglob("*")
        if p.is_file() and not p.is_symlink()
    }
    return (
        app.read_catalogue(root),
        catalogue._mirror_hash(root / "cards.csv"),
        identity_drafts.records(root),
        activity.history(root),
        files,
    )


def _pair_payload(api, row: dict) -> dict:
    body = dict(review_only=True, _version=activity.version(row), reading=DISPUTE_READING,
                front_rotation=90, back_rotation=0, suggestions=[ROSE])
    if duplicates.pending(row):
        body["device_review_version"] = identity_drafts.signature(api.library, row)
    else:
        body["version"] = identity_review.item_version(
            api.library, app.read_catalogue(api.library)[1], row, {}, exact=True
        )
    return body


def _make_library(tmp_path: Path, monkeypatch, count: int = 11):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner, network, or hardware call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "_identify_row", forbidden)
    monkeypatch.setattr(app, "measured_row", lambda *args: dict(
        centering_worst="52", condition_grade="7", corners_seen="4", back_corners_seen="4"))

    root = tmp_path / "lib"
    for folder in ("images", "originals"):
        (root / folder / "Box").mkdir(parents=True)
    for brand in ("Topps", "Topps Mini"):
        sets.add_set(root, "1975", brand, ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    rows = []
    for i in range(1, count + 1):
        cid = f"Box-{i:04d}"
        row = dict(
            card_id=cid, batch="Box", position=str(i), scanned_at="today", status="ok",
            note=f"note-{i}", condition_grade="6", scan_grade="6", centering_worst="58",
            dpi="300", card_size="mini",
        )
        for j, side in enumerate(("front", "back"), 1):
            rel = f"images/Box/{cid}_{side}.jpg"
            _save_face(root / rel, ((20 * i + j * 15) % 250, (40 + i * 10) % 250, (60 + j * 20) % 250))
            row[side + "_file"] = rel
        rows.append(row)
    # Last 7 cards confirmed in Box so box_hint triggers cleanup_clue cleanly.
    for row in rows[4:]:
        row.update(ROSE, card_code=ROSE_CODE, read_by=identify.BY_HAND)
    app.save_settings(root, {"auto": False, "notify": False})
    return root, rows


@pytest.fixture
def env(tmp_path, monkeypatch):
    root, rows = _make_library(tmp_path, monkeypatch)
    with closing(app.CardApp(root, "", "")) as api:
        api._go_on = lambda: None
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}
        yield api, rows


def _configure_sync_reader(api, monkeypatch, *, rotation=(0, 0), reading=None, on_read=None):
    api.reader_state = lambda **kw: {"reachable": True}
    api.await_guide = lambda: None
    api.start = lambda name, work, **kw: work(app.Job(name, False))
    payload = reading or (ROSE | dict(card_code=ROSE_CODE, read_front="PETE ROSE",
                                      read_back="PETE ROSE", read_number="320"))

    def fake_reader(row, *args, found, **kw):
        if on_read is not None:
            on_read(row)
        found[row["card_id"]] = rotation
        return dict(payload), False, ""

    monkeypatch.setattr(identify, "_identify_row", fake_reader)


# ---- F57 #1: stage_device_pair HTTP review_only (absent observed)


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("mode", ["replace", "inplace_utime", "delete", "symlink_same_bytes"])
@pytest.mark.parametrize("when", ["before_stage", "before_commit"])
def test_stage_device_pair_http_rejects_and_rolls_back_byte_changes(env, monkeypatch, pending, mode, when):
    api, rows = env
    root = api.library
    first, _, third = rows[:3]
    if pending:
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    else:
        first.update(ROSE, identify_note="uncertain",
                     price_product="price guide: Pete Rose #320", price_ungraded="2.50")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    cur = app.read_catalogue(root)[1][0]
    body = _pair_payload(api, cur)
    key = dashboard.source(root)["key"]
    injected = False

    if when == "before_stage":
        orig_stage = identity_review._stage

        def mutate_then_stage(*args, **kwargs):
            nonlocal injected
            if not injected:
                injected = True
                _mutate_file(root, cur["back_file"], mode)
            return orig_stage(*args, **kwargs)

        monkeypatch.setattr(identity_review, "_stage", mutate_then_stage)
    else:
        orig_event = activity._event

        def mutate_before_commit(*args, **kwargs):
            nonlocal injected
            orig_event(*args, **kwargs)
            if not injected:
                injected = True
                _mutate_file(root, cur["back_file"], mode)

        monkeypatch.setattr(activity, "_event", mutate_before_commit)

    with pytest.raises(app.ApiError) as caught:
        api.device_read_card(cur["card_id"], body, library_key=key)

    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


@pytest.mark.parametrize("link_kind", ["rescan", "suspended"])
def test_stage_device_pair_http_guards_linked_owner_bytes_and_preserves_valid_and_hints(env, monkeypatch, link_kind):
    api, rows = env
    root = api.library
    first, peer, hint = rows[:3]
    if link_kind == "rescan":
        peer.update(duplicate=duplicates.RESCAN, same_as=first["card_id"])
    else:
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=first["card_id"],
                    rescan_moved=json.dumps([first["card_id"], [{"own_grade": "8"}]]))
    # Separate copy is a hint, not a linked owner.
    hint.update(duplicate=duplicates.COPY, same_as=first["card_id"])
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    cur = app.read_catalogue(root)[1][0]
    body = _pair_payload(api, cur)
    key = dashboard.source(root)["key"]

    # Mutating a confirmed/suspended linked owner right before commit rolls back with 409.
    orig_event = activity._event
    injected = False

    def mutate_peer(*args, **kwargs):
        nonlocal injected
        orig_event(*args, **kwargs)
        if not injected:
            injected = True
            _mutate_file(root, peer["front_file"], "inplace_utime")

    monkeypatch.setattr(activity, "_event", mutate_peer)
    with pytest.raises(app.ApiError) as caught:
        api.device_read_card(cur["card_id"], body, library_key=key)
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]

    # Mutating an unrelated separate-copy hint does NOT block valid unchanged stage_device_pair.
    monkeypatch.setattr(activity, "_event", orig_event)
    _mutate_file(root, hint["front_file"], "replace", color=(10, 220, 40))
    res = api.device_read_card(cur["card_id"], _pair_payload(api, app.read_catalogue(root)[1][0]), library_key=key)
    assert res["review_only"] is True and res["check_pair"] is True and res["activity_id"]
    activity.undo(api, {"id": res["activity_id"]})
    assert not identity_drafts.records(root)


# ---- F57 #1: read_missing pending branch (upright and rotated)


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("face", ["front", "back"])
def test_suggestion_must_describe_the_actual_photo_opened_by_the_reader(env, monkeypatch, pending, face):
    from test_identify_ownership import _fake_model

    api, rows = env
    first, other, third = rows[:3]
    if pending:
        third.update(ROSE, card_code=ROSE_CODE, read_by=identify.BY_HAND)
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    app.write_catalogue(api.library, [], rows)
    before = _snapshot(api.library)
    api.reader_state = lambda **kw: {"reachable": True}
    api.await_guide = lambda: None
    api.start = lambda name, work, **kw: work(app.Job(name, False))
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: [])
    calls = _fake_model(monkeypatch)
    path = api.library / first[face + "_file"]
    original = path.read_bytes()
    replacement = (api.library / other[face + "_file"]).read_bytes()
    assert original != replacement

    def read_transient_copy(*args, **kwargs):
        path.write_bytes(replacement)
        try:
            return read_saved_files(*args, **kwargs)
        finally:
            path.write_bytes(original)

    monkeypatch.setattr(identify, "_identify_row", read_transient_copy)
    result = identity_review.read_missing(api, {"card_id": first["card_id"]})
    assert calls
    assert "changed" in result
    assert _snapshot(api.library) == before


@pytest.mark.parametrize("mode", ["replace", "inplace_utime", "delete", "symlink_same_bytes"])
def test_read_missing_pending_upright_rejects_late_byte_change(env, monkeypatch, mode):
    api, rows = env
    root = api.library
    first, _, third = rows[:3]
    third.update(ROSE, card_code=ROSE_CODE, read_by=identify.BY_HAND)
    first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)

    _configure_sync_reader(api, monkeypatch, rotation=(0, 0))
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: pytest.fail("join must not run after rollback"))
    orig_mark = catalogue._mark_changed
    injected = False

    def mutate_before_commit(conn):
        nonlocal injected
        orig_mark(conn)
        if not injected:
            injected = True
            _mutate_file(root, first["back_file"], mode)

    monkeypatch.setattr(catalogue, "_mark_changed", mutate_before_commit)
    with pytest.raises(app.ApiError) as caught:
        identity_review.read_missing(api, {"card_id": first["card_id"]})

    assert injected and caught.value.status == 409
    after = _snapshot(root)
    assert after[:4] == before[:4]
    assert not app.read_catalogue(root)[1][0].get("card_code")
    assert not app.read_catalogue(root)[1][0].get("price_ungraded")


@pytest.mark.parametrize("target_side", ["front_pre_turn", "front_post_turn", "back_unrotated", "kept_original"])
def test_read_missing_pending_rotated_rejects_and_restores_media_on_byte_change(env, monkeypatch, target_side):
    api, rows = env
    root = api.library
    first, _, third = rows[:3]
    third.update(ROSE, card_code=ROSE_CODE, read_by=identify.BY_HAND)
    first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    orig_front = (root / first["front_file"]).read_bytes()
    orig_back = (root / first["back_file"]).read_bytes()

    _configure_sync_reader(api, monkeypatch, rotation=(90, 0))
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: pytest.fail("join must not run after rollback"))
    injected = False

    if target_side == "front_pre_turn":
        orig_turn = reader_images.turn_verified

        def mutate_before_turn(*args, **kwargs):
            nonlocal injected
            if not injected:
                injected = True
                _mutate_file(root, first["front_file"], "inplace_utime")
            return orig_turn(*args, **kwargs)

        monkeypatch.setattr(reader_images, "turn_verified", mutate_before_turn)
    else:
        orig_mark = catalogue._mark_changed

        def mutate_at_commit(conn):
            nonlocal injected
            orig_mark(conn)
            if not injected:
                injected = True
                if target_side == "front_post_turn":
                    _mutate_file(root, first["front_file"], "replace", color=(15, 240, 15))
                elif target_side == "back_unrotated":
                    _mutate_file(root, first["back_file"], "inplace_utime")
                else:
                    kept = str(Path("originals") / Path(first["front_file"]).relative_to("images"))
                    _mutate_file(root, kept, "replace", color=(200, 200, 50))

        monkeypatch.setattr(catalogue, "_mark_changed", mutate_at_commit)

    with pytest.raises(app.ApiError) as caught:
        identity_review.read_missing(api, {"card_id": first["card_id"]})

    assert injected and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    assert _snapshot(root)[:4] == before[:4]
    assert (root / first["front_file"]).read_bytes() == orig_front
    if target_side != "back_unrotated":
        assert (root / first["back_file"]).read_bytes() == orig_back
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


def test_read_missing_pending_valid_rotation_and_owner_note_edit_preserved(env, monkeypatch):
    api, rows = env
    root = api.library
    first, _, third = rows[:3]
    third.update(ROSE, card_code=ROSE_CODE, read_by=identify.BY_HAND)
    first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    app.write_catalogue(root, [], rows)
    orig_front = (root / first["front_file"]).read_bytes()
    orig_back = (root / first["back_file"]).read_bytes()
    joined = []
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: joined.append(kw.get("only")) or [])

    # Benign owner edit (note) while reader is running must be preserved.
    def owner_note(row):
        api.update_card(row["card_id"], {"note": "owner kept note"})

    _configure_sync_reader(api, monkeypatch, rotation=(90, 0), on_read=owner_note)
    msg = identity_review.read_missing(api, {"card_id": first["card_id"]})
    assert "Check the scan in Matches." in msg
    assert joined == [first["card_id"]]
    saved = app.read_catalogue(root)[1][0]
    assert saved["card_code"] == ROSE_CODE and saved["price_ungraded"] == "2.50"
    assert saved["note"] == "owner kept note"
    with Image.open(root / first["front_file"]) as img:
        assert img.size == (950, 680)
    assert (root / first["back_file"]).read_bytes() == orig_back
    kept = root / "originals" / Path(first["front_file"]).relative_to("images")
    assert kept.read_bytes() == orig_front


# ---- F57 #1: read_missing draft branch


@pytest.mark.parametrize("when", ["before_record", "before_commit"])
@pytest.mark.parametrize("mode", ["replace", "inplace_utime", "symlink_same_bytes"])
def test_read_missing_draft_rejects_byte_changes_without_binding_stale_reading(env, monkeypatch, when, mode):
    api, rows = env
    root = api.library
    first = rows[0]
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    _configure_sync_reader(api, monkeypatch, rotation=(0, 0))
    injected = False

    if when == "before_record":
        orig_record = identity_review._record

        def mutate_before_record(*args, **kwargs):
            nonlocal injected
            if not injected:
                injected = True
                _mutate_file(root, first["front_file"], mode)
            return orig_record(*args, **kwargs)

        monkeypatch.setattr(identity_review, "_record", mutate_before_record)
    else:
        orig_event = activity._event

        def mutate_before_commit(*args, **kwargs):
            nonlocal injected
            orig_event(*args, **kwargs)
            if not injected:
                injected = True
                _mutate_file(root, first["front_file"], mode)

        monkeypatch.setattr(activity, "_event", mutate_before_commit)

    with pytest.raises(app.ApiError) as caught:
        identity_review.read_missing(api, {"card_id": first["card_id"]})

    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]
    det = identity_review.detail(api, first["card_id"])
    assert det["status"] == "waiting" and det["quick"] is None


@pytest.mark.parametrize("link_kind", ["rescan", "suspended"])
def test_read_missing_draft_guards_linked_owner_bytes_and_skips_mid_read_changes(env, monkeypatch, link_kind):
    api, rows = env
    root = api.library
    first, peer, clean = rows[:3]
    if link_kind == "rescan":
        peer.update(duplicate=duplicates.RESCAN, same_as=first["card_id"])
    else:
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=first["card_id"],
                    rescan_moved=json.dumps([first["card_id"], [{"own_grade": "8"}]]))
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)

    # 1) Late byte change on linked owner right before commit rolls back draft with 409.
    _configure_sync_reader(api, monkeypatch, rotation=(0, 0))
    orig_event = activity._event
    injected = False

    def mutate_peer(*args, **kwargs):
        nonlocal injected
        orig_event(*args, **kwargs)
        if not injected:
            injected = True
            _mutate_file(root, peer["front_file"], "replace", color=(9, 9, 250))

    monkeypatch.setattr(activity, "_event", mutate_peer)
    with pytest.raises(app.ApiError) as caught:
        identity_review.read_missing(api, {"card_id": first["card_id"]})
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]

    # 2) Byte change during _identify_row skips only the changed card while clean card still gets a draft.
    monkeypatch.setattr(activity, "_event", orig_event)

    def mutate_during_read(row):
        if row["card_id"] == first["card_id"]:
            _mutate_file(root, peer["front_file"], "replace", color=(40, 220, 40))

    _configure_sync_reader(api, monkeypatch, rotation=(0, 0), on_read=mutate_during_read)
    msg = identity_review.read_missing(api, {"batch": "Box"})
    assert "1 changed cards skipped." in msg
    assert identity_review.detail(api, first["card_id"])["status"] == "waiting"
    assert identity_review.detail(api, clean["card_id"])["status"] == "suggested"


# ---- F57 #1: decide, hold_device_read, and commit_guard compatibility


@pytest.mark.parametrize("action", ["confirm", "stage"])
@pytest.mark.parametrize("link_kind", ["rescan", "suspended"])
def test_decide_guards_linked_owner_bytes_at_commit(env, monkeypatch, action, link_kind):
    api, rows = env
    root = api.library
    first, peer = rows[:2]
    if link_kind == "rescan":
        peer.update(duplicate=duplicates.RESCAN, same_as=first["card_id"])
    else:
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=first["card_id"],
                    rescan_moved=json.dumps([first["card_id"], [{"own_grade": "8"}]]))
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    det = identity_review.detail(api, first["card_id"])
    orig_event = activity._event
    injected = False

    def mutate_peer(*args, **kwargs):
        nonlocal injected
        orig_event(*args, **kwargs)
        if not injected:
            injected = True
            _mutate_file(root, peer["back_file"], "inplace_utime")

    monkeypatch.setattr(activity, "_event", mutate_peer)
    req = dict(action=action, card_id=first["card_id"], version=det["version"])
    if action == "confirm":
        req["fields"] = ROSE
    else:
        req.update(reading=ROSE | dict(evidence=PROOF_MATCH), suggestions=[ROSE])

    with pytest.raises(app.ApiError) as caught:
        identity_review.decide(api, req)
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


def test_hold_device_read_legacy_unobserved_guards_bytes_at_commit(env, monkeypatch):
    api, rows = env
    root = api.library
    first = rows[0]
    legacy = root / "old cards" / "front.jpg"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    (root / first["front_file"]).rename(legacy)
    first["front_file"] = "old cards/front.jpg"
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    orig_event = activity._event
    injected = False

    def mutate_legacy(*args, **kwargs):
        nonlocal injected
        orig_event(*args, **kwargs)
        if not injected:
            injected = True
            _mutate_file(root, first["front_file"], "inplace_utime")

    monkeypatch.setattr(activity, "_event", mutate_legacy)
    with pytest.raises(app.ApiError) as caught:
        api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", evidence=DISPUTE_PROOF))
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


def test_commit_guard_preserves_existing_caller_contract(env):
    api, rows = env
    root = api.library
    app.write_catalogue(root, [], rows)
    assert identity_review.commit_guard(root, rows, set()) is None
    guard = identity_review.commit_guard(root, rows, {rows[0]["card_id"]})
    assert callable(guard)
    guard()
    sig = identity_drafts.signature(root, rows[0])
    rev_guard = identity_review.commit_guard(root, rows, set(), reviewed=((rows[0].copy(), sig),))
    rev_guard()
    _mutate_file(root, rows[0]["front_file"], "replace")
    with pytest.raises(app.ApiError) as caught:
        rev_guard()
    assert caught.value.status == 409


# ---- F57 #6: queue, detail, cleanup_clue consistency on shared linked rescans & hints vs links


@pytest.mark.parametrize("topology", ["direct_rescan", "two_hop_chain", "suspended_transfer"])
@pytest.mark.parametrize("alias", ["dot", "hardlink", "symlink"])
def test_shared_linked_rescan_held_consistently_with_actionable_route(env, topology, alias):
    api, rows = env
    root = api.library
    a, r1, r2, bystander = rows[:4]
    if topology == "direct_rescan":
        r1.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        shared_peer = r1
        expected_kind, expected_action = "rescan", "separate_copy"
    elif topology == "two_hop_chain":
        r1.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        r2.update(duplicate=duplicates.RESCAN, same_as=r1["card_id"])
        shared_peer = r2
        expected_kind, expected_action = "rescan", "separate_copy"
    else:
        r1.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=a["card_id"],
                  rescan_moved=json.dumps([a["card_id"], [{"own_grade": "8"}]]))
        shared_peer = r1
        expected_kind, expected_action = "suspended", "resolve_match"
    app.write_catalogue(root, [], rows)

    # Stage a clear matching suggestion before sharing the linked scan.
    d0 = identity_review.detail(api, a["card_id"])
    identity_review.decide(api, dict(
        action="stage", card_id=a["card_id"], version=d0["version"],
        reading=ROSE | dict(evidence=PROOF_MATCH), suggestions=[ROSE],
    ))
    assert identity_review.detail(api, a["card_id"])["quick"] == ROSE

    # Introduce sharing on the linked scan (NOT on A's own files).
    cols, cur = app.read_catalogue(root)
    by_id = {r["card_id"]: r for r in cur}
    orig_bystander_back = by_id[bystander["card_id"]]["back_file"]
    src = root / by_id[shared_peer["card_id"]]["front_file"]
    dst = root / orig_bystander_back
    if alias == "dot":
        by_id[bystander["card_id"]]["back_file"] = "./" + by_id[shared_peer["card_id"]]["front_file"]
    elif alias == "hardlink":
        dst.unlink()
        os.link(src, dst)
    else:
        dst.unlink()
        os.symlink(os.path.relpath(src, dst.parent), dst)
    app.write_catalogue(root, cols, cur)

    api.mac_reader = root / "stub"
    state = api.state()
    q_a = next(i for i in state["identity_queue"]["items"] if i["card_id"] == a["card_id"])
    det_a = identity_review.detail(api, a["card_id"])

    # Queue and detail agree completely and never offer confirmation/reading/clues that fail 409.
    for field in ("card_id", "status", "version", "check_pair", "pair_hint", "can_read", "read", "shared_image"):
        assert det_a[field] == q_a[field]
    assert q_a["status"] == "review" and q_a["check_pair"] is True and q_a["can_read"] is False
    assert q_a["can_read_local"] is False and q_a["shared_image"] is True
    assert det_a["quick"] is None and det_a["clue"] is None and det_a["candidates"] == []
    assert shared_peer["card_id"] in det_a["warning"] and det_a["warning"] == q_a["pair_hint"]
    assert det_a["shared_faces"] == f"{shared_peer['card_id']} front · {bystander['card_id']} back"
    assert det_a["shared_links"] == [{"card_id": shared_peer["card_id"], "kind": expected_kind,
                                      "action": expected_action}]

    # Explicit read-only search remains available without unlocking quick/clue.
    searched = identity_review.detail(api, a["card_id"], "#320")
    assert searched["shared_image"] is True and searched["quick"] is None and searched["clue"] is None
    assert any(c["player"] == "PETE ROSE" for c in searched["candidates"])

    # cleanup_clue withholds clues directly and through Cleanup view.
    _, latest_rows = app.read_catalogue(root)
    assert identity_review.cleanup_clue(api, latest_rows, latest_rows[0], identity_drafts.records(root)) is None
    pass_state = state["home"]["cleanup"]
    if pass_state["current"] and pass_state["current"]["card_id"] == a["card_id"]:
        assert "clue" not in pass_state["current"]

    # Mutating actions on A remain strictly rejected (409).
    with pytest.raises(app.ApiError, match="share a file") as e_confirm:
        identity_review.decide(api, dict(action="confirm", card_id=a["card_id"], version=det_a["version"], fields=ROSE))
    assert e_confirm.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e_read:
        identity_review.read_missing(api, {"card_id": a["card_id"]})
    assert e_read.value.status == 409

    # Inbox defer/resume works without 409 trap for both confirmed and suspended links.
    inbox_a = next(i for i in state["home"]["inbox"]["items"] if i["card_id"] == a["card_id"])
    inbox.update(api, dict(library_key=state["home"]["source"]["key"], action="later",
                           card_id=a["card_id"], version=inbox_a["version"]))
    s_later = api.state()
    inbox_a2 = next(i for i in s_later["home"]["inbox"]["items"] if i["card_id"] == a["card_id"])
    assert inbox_a2["later"] is True
    q_later = next(i for i in s_later["identity_queue"]["items"] if i["card_id"] == a["card_id"])
    d_later = identity_review.detail(api, a["card_id"])
    assert q_later["status"] == d_later["status"] == "later"
    assert q_later["shared_image"] is d_later["shared_image"] is True and d_later["quick"] is None
    inbox.update(api, dict(library_key=s_later["home"]["source"]["key"], action="resume",
                           card_id=a["card_id"], version=inbox_a2["version"]))
    assert identity_review.detail(api, a["card_id"])["status"] == "review"

    # Following the advertised actionable route unblocks A immediately.
    if expected_action == "separate_copy":
        api.update_card(shared_peer["card_id"], {"duplicate": duplicates.COPY})
    else:
        rescan_center.resolve(api, dict(card_id=shared_peer["card_id"], decision="separate",
                                        stamp=shared_peer["scanned_at"]))

    recovered_state = api.state()
    q_rec = next(i for i in recovered_state["identity_queue"]["items"] if i["card_id"] == a["card_id"])
    det_rec = identity_review.detail(api, a["card_id"])
    assert not q_rec.get("shared_image") and not det_rec.get("shared_image")
    assert "shared_links" not in det_rec
    assert det_rec["quick"] == ROSE and q_rec["can_read"] is True
    confirmed = identity_review.decide(api, dict(action="confirm", card_id=a["card_id"],
                                                 version=det_rec["version"], fields=ROSE))
    assert confirmed["confirmed"] is True and confirmed["price"] == "2.50"


def test_linked_shared_later_surfaces_pre_conflict_and_resurfaces_on_change_or_fix(env):
    api, rows = env
    root = api.library
    a, rescan, bystander, fourth = rows[:4]
    rescan.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
    app.write_catalogue(root, [], rows)

    # 1) Pre-conflict Later on A.
    d0 = identity_review.detail(api, a["card_id"])
    identity_review.decide(api, dict(action="later", card_id=a["card_id"], version=d0["version"]))
    assert identity_review.detail(api, a["card_id"])["status"] == "later"

    # 2) Linked rescan becomes shared -> pre-conflict Later surfaces immediately.
    cols, cur = app.read_catalogue(root)
    orig_back = cur[2]["back_file"]
    cur[2]["back_file"] = "./" + cur[1]["front_file"]
    app.write_catalogue(root, cols, cur)
    s_conf = api.state()
    assert identity_review.detail(api, a["card_id"])["status"] == "review"
    assert next(i for i in s_conf["home"]["inbox"]["items"] if i["card_id"] == a["card_id"])["later"] is False

    # 3) Fixing without touching A restores pre-conflict Later.
    cur[2]["back_file"] = orig_back
    app.write_catalogue(root, cols, cur)
    assert identity_review.detail(api, a["card_id"])["status"] == "later"

    # 4) Re-introduce conflict, defer during conflict in Inbox, then change conflict -> resurfaces!
    cur[2]["back_file"] = "./" + cur[1]["front_file"]
    app.write_catalogue(root, cols, cur)
    s1 = api.state()
    item1 = next(i for i in s1["home"]["inbox"]["items"] if i["card_id"] == a["card_id"])
    inbox.update(api, dict(library_key=s1["home"]["source"]["key"], action="later",
                           card_id=a["card_id"], version=item1["version"]))
    assert identity_review.detail(api, a["card_id"])["status"] == "later"
    # Overwrite shared file bytes in place -> linked shared key changes -> resurfaces!
    _mutate_file(root, rescan["front_file"], "inplace_utime")
    assert identity_review.detail(api, a["card_id"])["status"] == "review"

    # 5) Defer again during conflict, then fix conflict -> resurfaces (does not stay hidden!).
    s2 = api.state()
    item2 = next(i for i in s2["home"]["inbox"]["items"] if i["card_id"] == a["card_id"])
    inbox.update(api, dict(library_key=s2["home"]["source"]["key"], action="later",
                           card_id=a["card_id"], version=item2["version"]))
    assert identity_review.detail(api, a["card_id"])["status"] == "later"
    cols, cur = app.read_catalogue(root)
    cur[2]["back_file"] = orig_back
    app.write_catalogue(root, cols, cur)
    assert identity_review.detail(api, a["card_id"])["status"] == "waiting"
    # Also verify Cleanup can skip and finish cleanly when A is linked-shared.
    cur[2]["back_file"] = "./" + cur[1]["front_file"]
    app.write_catalogue(root, cols, cur)
    c0 = cleanup.update(api, dict(action="start", version=api.state()["home"]["cleanup"]["version"]))["cleanup"]
    c1 = cleanup.update(api, dict(action="skip", version=c0["version"]))["cleanup"]
    assert c1["skipped"] == 1
    assert cleanup.update(api, dict(action="finish", version=c1["version"]))["cleanup"]["active"] is False


@pytest.mark.parametrize("hint_kind", [
    "undecided_same_as",
    "possible_duplicate",
    "separate_copy",
    "pending_target_hint",
    "pending_suggestion_hint",
])
def test_hints_do_not_propagate_shared_hold_to_healthy_original(env, hint_kind):
    api, rows = env
    root = api.library
    a, peer, bystander = rows[:3]
    if hint_kind == "undecided_same_as":
        peer.update(duplicate="", same_as=a["card_id"])
    elif hint_kind == "possible_duplicate":
        peer.update(duplicate="possible", same_as=a["card_id"])
    elif hint_kind == "separate_copy":
        peer.update(duplicate=duplicates.COPY, same_as=a["card_id"])
    elif hint_kind == "pending_target_hint":
        peer.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=a["card_id"], rescan_moved="")
    else:
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_suggestion=a["card_id"], rescan_moved="")
    app.write_catalogue(root, [], rows)

    # Stage a clean matching suggestion on A and a clue-eligible draft on a second healthy card D,
    # while peer shares a file with bystander: hints must not block either card.
    d_card = rows[3]
    d_a0 = identity_review.detail(api, a["card_id"])
    identity_review.decide(api, dict(
        action="stage", card_id=a["card_id"], version=d_a0["version"],
        reading=ROSE | dict(evidence=PROOF_MATCH), suggestions=[ROSE],
    ))
    if hint_kind == "undecided_same_as":
        d_card_extra = dict(duplicate="", same_as=d_card["card_id"])
    else:
        d_card_extra = None
    d_d0 = identity_review.detail(api, d_card["card_id"])
    identity_review.decide(api, dict(
        action="stage", card_id=d_card["card_id"], version=d_d0["version"],
        reading=ROSE | dict(evidence=PROOF_CLUE), suggestions=[ROSE],
    ))
    cols, cur = app.read_catalogue(root)
    cur[2]["back_file"] = "./" + cur[1]["front_file"]
    if d_card_extra:
        cur[1]["note"] = "hint-only"
    app.write_catalogue(root, cols, cur)

    state = api.state()
    q_a = next(i for i in state["identity_queue"]["items"] if i["card_id"] == a["card_id"])
    det_a = identity_review.detail(api, a["card_id"])
    assert not q_a.get("shared_image") and not det_a.get("shared_image")
    assert q_a["can_read"] is True and det_a["can_read"] is True
    assert det_a["quick"] == ROSE

    # Confirming A succeeds directly while hint peer is shared.
    res = identity_review.decide(api, dict(
        action="confirm", card_id=a["card_id"], version=det_a["version"], fields=ROSE,
    ))
    assert res["confirmed"] is True and res["price"] == "2.50"
    assert not local_reader._eligible(root, det_a, app.read_catalogue(root)[1][0])

    # Also verify cleanup_clue works on a healthy card with a clue draft alongside a shared hint peer.
    cols, cur = app.read_catalogue(root)
    if hint_kind == "undecided_same_as":
        cur[1].update(duplicate="", same_as=d_card["card_id"])
    elif hint_kind == "possible_duplicate":
        cur[1].update(duplicate="possible", same_as=d_card["card_id"])
    elif hint_kind == "separate_copy":
        cur[1].update(duplicate=duplicates.COPY, same_as=d_card["card_id"])
    elif hint_kind == "pending_target_hint":
        cur[1].update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=d_card["card_id"], rescan_moved="")
    else:
        cur[1].update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_suggestion=d_card["card_id"], rescan_moved="")
    app.write_catalogue(root, cols, cur)
    _, cur_rows = app.read_catalogue(root)
    det_d = identity_review.detail(api, d_card["card_id"])
    assert not det_d.get("shared_image") and det_d["clue"] == ROSE
    assert identity_review.cleanup_clue(api, cur_rows, cur_rows[3], identity_drafts.records(root)) == ROSE


@pytest.mark.parametrize("link_kind", ["rescan", "suspended"])
def test_unread_card_with_shared_linked_scan_is_not_offered_for_reading(env, monkeypatch, link_kind):
    api, rows = env
    root = api.library
    a, peer, bystander, clean = rows[:4]
    if link_kind == "rescan":
        peer.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
    else:
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=a["card_id"],
                    rescan_moved=json.dumps([a["card_id"], [{"own_grade": "8"}]]))
    bystander["back_file"] = "./" + peer["front_file"]
    app.write_catalogue(root, [], rows)

    api.mac_reader = root / "stub"
    state = api.state()
    q_a = next(i for i in state["identity_queue"]["items"] if i["card_id"] == a["card_id"])
    q_clean = next(i for i in state["identity_queue"]["items"] if i["card_id"] == clean["card_id"])
    det_a = identity_review.detail(api, a["card_id"])
    assert q_a["status"] == det_a["status"] == "review"
    assert q_a["can_read"] is det_a["can_read"] is False and q_a["can_read_local"] is False
    assert q_a["shared_image"] is det_a["shared_image"] is True
    assert q_clean["status"] == "waiting" and q_clean["can_read"] is True and q_clean["can_read_local"] is True

    # Batch read_missing skips A and reads clean card; targeted read_missing(A) rejects 409.
    seen = []
    _configure_sync_reader(api, monkeypatch, rotation=(0, 0), on_read=lambda r: seen.append(r["card_id"]))
    msg = identity_review.read_missing(api, {"batch": "Box"})
    assert "1 suggestions saved for review." in msg and seen == [clean["card_id"]]
    with pytest.raises(app.ApiError, match="share a file") as err:
        identity_review.read_missing(api, {"card_id": a["card_id"]})
    assert err.value.status == 409
