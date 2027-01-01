"""Late shared-file ownership changes before commit must roll back across identity and linked-group paths."""

from __future__ import annotations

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
    dashboard,
    duplicates,
    grader,
    identify,
    identity_drafts,
    identity_review,
    inbox,
    local_reader,
    match_evidence,
    protection,
    reader_images,
    repairs,
    rescan_center,
    sets,
)
from independent_faces import linked_key
from test_local_reader import PAIR, answer
from test_repairs import AARON, ROSE, card, encoded

PROOF = dict(front="PETE ROSE", back="PETE ROSE", number="320", warning="", sure=True, twin=False)
DISPUTE_WARNING = match_evidence.DIFFERENT_NAMES
DISPUTE_PROOF = dict(front="PETE ROSE", back="HANK AARON", number="320", warning=DISPUTE_WARNING,
                     sure=False, twin=False)
DISPUTE_READING = dict(year="", brand="", card_number="320", player="", team="", player_position="",
                       read_by="Mac", identify_note=DISPUTE_WARNING, evidence=DISPUTE_PROOF)


def _make_library(tmp_path: Path, monkeypatch, count: int = 4):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner, reader or background work")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "_identify_row", forbidden)
    monkeypatch.setattr(app, "measured_row", lambda *args: dict(
        centering_worst="52", condition_grade="7", corners_seen="4", back_corners_seen="4"))

    root = tmp_path / "library"
    for folder in ("images", "originals"):
        (root / folder / "Box").mkdir(parents=True)
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    rows = []
    for i in range(1, count + 1):
        cid = f"Box-{i:04d}"
        row = dict(
            card_id=cid, batch="Box", position=str(i), scanned_at="today", status="ok",
            note=f"note-{i}", condition_grade="6", scan_grade="6", centering_worst="58",
        )
        for j, side in enumerate(("front", "back"), 1):
            row[side + "_file"] = f"images/Box/{cid}_{side}.jpg"
            card(10 * i + j).save(root / row[side + "_file"], quality=95)
        rows.append(row)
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


def _inject_alias(root: Path, src_rel: str, dst_rel: str, alias: str) -> None:
    src = root / src_rel
    dst = root / dst_rel
    dst.unlink(missing_ok=True)
    if alias == "hardlink":
        os.link(src, dst)
    elif alias == "symlink":
        os.symlink(os.path.relpath(src, dst.parent), dst)
    else:
        raise AssertionError(f"Unknown alias kind: {alias}")


def _patch_late_alias(monkeypatch, root: Path, src_rel: str, dst_rel: str, alias: str = "hardlink",
                      *, point: str = "event"):
    injected = []
    if point == "event":
        original = activity._event

        def wrapped(*args, **kwargs):
            original(*args, **kwargs)
            if not injected:
                injected.append(True)
                _inject_alias(root, src_rel, dst_rel, alias)

        monkeypatch.setattr(activity, "_event", wrapped)
    elif point == "mark_changed":
        original = catalogue._mark_changed

        def wrapped(conn):
            original(conn)
            if not injected:
                injected.append(True)
                _inject_alias(root, src_rel, dst_rel, alias)

        monkeypatch.setattr(catalogue, "_mark_changed", wrapped)
    else:
        raise AssertionError(f"Unknown injection point: {point}")
    return injected


def _pair_payload(api, row: dict) -> dict:
    body = dict(review_only=True, _version=activity.version(row), reading=DISPUTE_READING,
                front_rotation=90, back_rotation=0, suggestions=[ROSE])
    if duplicates.pending(row):
        body["device_review_version"] = identity_drafts.signature(api.library, row)
    else:
        body["version"] = identity_drafts.version(api.library, row, {})
    return body


@pytest.mark.parametrize("alias", ["hardlink", "symlink"])
@pytest.mark.parametrize("operation", [
    "device_read_with_rotation",
    "device_read_without_rotation",
    "device_read_legacy_without_observed",
    "device_read_hold_dispute",
    "device_read_hold_product_warning",
    "device_read_pending_conflict",
    "identity_decide_confirm",
    "identity_decide_stage",
    "identity_decide_stage_retire_quote",
    "identity_decide_later",
    "identity_decide_resume",
    "stage_device_pair",
    "stage_device_pair_retire_quote",
    "stage_device_pair_pending",
    "update_card_identity",
    "update_card_team",
    "update_card_clear_miscut",
    "update_card_clear_protection",
    "update_card_note_cut_off",
])
def test_late_shared_owner_before_commit_rejects_and_rolls_back(env, monkeypatch, alias, operation):
    api, rows = env
    root = api.library
    first, second = rows[:2]

    if operation == "device_read_legacy_without_observed":
        legacy = root / "old cards" / "front.jpg"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        (root / first["front_file"]).rename(legacy)
        first["front_file"] = "old cards/front.jpg"
    elif operation == "device_read_hold_product_warning":
        sets.add_set(root, "1975", "Topps Chrome", ["Pete Rose #320|15.00|40|80"], "rival")
    elif operation in ("device_read_pending_conflict", "stage_device_pair_pending"):
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=rows[2]["card_id"],
                     rescan_stamp="today")
    elif operation in ("identity_decide_stage_retire_quote", "stage_device_pair_retire_quote"):
        first.update(ROSE, identify_note="uncertain", price_product="price guide: Pete Rose #320",
                     price_ungraded="2.50")
    elif operation == "update_card_clear_miscut":
        first.update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by=identify.BY_HAND, miscut="marked")
    elif operation == "update_card_clear_protection":
        first.update(protection=protection.MANUAL, condition_grade="", scan_grade="", centering_worst="")

    app.write_catalogue(root, [], rows)
    if operation == "identity_decide_resume":
        d0 = identity_review.detail(api, first["card_id"])
        identity_review.decide(api, dict(action="later", card_id=first["card_id"], version=d0["version"]))

    before = _snapshot(root)
    current_first = app.read_catalogue(root)[1][0]
    injected = _patch_late_alias(monkeypatch, root, current_first["front_file"], second["back_file"], alias)
    key = dashboard.source(root)["key"]

    with pytest.raises(app.ApiError, match="share a file") as caught:
        if operation == "device_read_with_rotation":
            api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", front_rotation=90, evidence=PROOF))
        elif operation in ("device_read_without_rotation", "device_read_legacy_without_observed",
                           "device_read_hold_product_warning"):
            api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", evidence=PROOF))
        elif operation in ("device_read_hold_dispute", "device_read_pending_conflict"):
            api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", evidence=DISPUTE_PROOF))
        elif operation == "identity_decide_confirm":
            detail = identity_review.detail(api, first["card_id"])
            identity_review.decide(api, dict(action="confirm", card_id=first["card_id"],
                                             version=detail["version"], fields=ROSE))
        elif operation == "identity_decide_stage":
            detail = identity_review.detail(api, first["card_id"])
            identity_review.decide(api, dict(action="stage", card_id=first["card_id"],
                                             version=detail["version"], reading=ROSE | dict(evidence=PROOF),
                                             suggestions=[ROSE]))
        elif operation == "identity_decide_stage_retire_quote":
            detail = identity_review.detail(api, first["card_id"])
            identity_review.decide(api, dict(action="stage", card_id=first["card_id"],
                                             version=detail["version"], reading=ROSE | dict(evidence=DISPUTE_PROOF),
                                             suggestions=[ROSE]))
        elif operation in ("identity_decide_later", "identity_decide_resume"):
            detail = identity_review.detail(api, first["card_id"])
            action = "later" if operation.endswith("later") else "resume"
            identity_review.decide(api, dict(action=action, card_id=first["card_id"], version=detail["version"]))
        elif operation in ("stage_device_pair", "stage_device_pair_retire_quote", "stage_device_pair_pending"):
            api.device_read_card(first["card_id"], _pair_payload(api, current_first), library_key=key)
        elif operation == "update_card_identity":
            api.update_card(first["card_id"], ROSE)
        elif operation == "update_card_team":
            api.update_card(first["card_id"], {"team": "REDS"})
        elif operation == "update_card_clear_miscut":
            api.update_card(first["card_id"], {"miscut": ""})
        elif operation == "update_card_clear_protection":
            api.update_card(first["card_id"], {"protection": ""})
        elif operation == "update_card_note_cut_off":
            api.update_card(first["card_id"], {"note": capture.NOTE_CUT_OFF})
        else:
            raise AssertionError(operation)

    assert injected and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert after[:4] == before[:4]
    assert (root / current_first["front_file"]).read_bytes() == before[4][Path(current_first["front_file"])]
    assert (root / current_first["back_file"]).read_bytes() == before[4][Path(current_first["back_file"])]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


def test_device_read_retire_unsupported_quote_rolls_back_on_late_alias(env, monkeypatch):
    api, rows = env
    root = api.library
    first, second = rows[:2]
    app.write_catalogue(root, [], rows)
    api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", evidence=PROOF))
    sets.add_set(root, "1975", "Topps Chrome", ["Pete Rose #320|15.00|40|80"], "rival")
    before = _snapshot(root)
    injected = _patch_late_alias(monkeypatch, root, first["front_file"], second["back_file"], "hardlink")

    with pytest.raises(app.ApiError, match="share a file") as caught:
        api.device_read_card(first["card_id"], ROSE | dict(
            read_by="Mac", evidence=PROOF | dict(number="", sure=False)))
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


def _start_sync(name, work, writes_catalogue=False, *, kind="tool", stoppable=False, **kwargs):
    job = app.Job(name, writes_catalogue, kind=kind)
    job.stoppable = stoppable
    return work(job)


@pytest.mark.parametrize("operation", ["device_read_observed", "device_read_unobserved", "rotate_card"])
@pytest.mark.parametrize("alias", ["hardlink", "symlink_other", "symlink_self"])
def test_pre_turn_alias_before_rotation_write_preserves_both_owners(env, monkeypatch, operation, alias):
    """A hardlink or symlink appearing after media journal open must be caught before turning writes."""
    api, rows = env
    root = api.library
    first, second = rows[:2]
    if operation == "device_read_unobserved":
        first["back_file"] = ""
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    second_back_before = (root / second["back_file"]).read_bytes()
    first_front_before = (root / first["front_file"]).read_bytes()
    real_keep = capture.keep_original
    injected = False

    def keep_and_alias(library, rel):
        nonlocal injected
        real_keep(library, rel)
        if not injected:
            injected = True
            if alias == "hardlink":
                _inject_alias(root, first["front_file"], second["back_file"], "hardlink")
            elif alias == "symlink_other":
                _inject_alias(root, first["front_file"], second["back_file"], "symlink")
            else:
                # Replace first's front with a symlink to a file with identical bytes.
                twin = root / second["back_file"]
                twin.write_bytes(first_front_before)
                _inject_alias(root, second["back_file"], first["front_file"], "symlink")

    monkeypatch.setattr(capture, "keep_original", keep_and_alias)
    with pytest.raises(app.ApiError) as caught:
        if operation == "rotate_card":
            api.rotate_card(first["card_id"], "front", 90)
        else:
            reading = ROSE | dict(read_by="Mac", front_rotation=90)
            if operation == "device_read_observed":
                reading["evidence"] = PROOF
            api.device_read_card(first["card_id"], reading)

    assert injected
    assert _snapshot(root)[:4] == before[:4]
    if alias in ("hardlink", "symlink_other"):
        assert caught.value.status == 409 and "share a file" in str(caught.value)
        assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
        assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]
        assert (root / first["front_file"]).read_bytes() == first_front_before
        assert (root / second["back_file"]).read_bytes() == first_front_before
        assert second_back_before != first_front_before
    else:
        # activity.recover refuses to overwrite through a symlink created at the edited path itself;
        # the target file and catalogue still remain unmutated.
        assert (root / second["back_file"]).read_bytes() == first_front_before


@pytest.mark.parametrize("mode", ["pending_rotated", "draft"])
def test_read_missing_rejects_and_rolls_back_on_late_shared_owner(env, monkeypatch, mode):
    api, rows = env
    root = api.library
    first, second, third = rows[:3]
    if mode == "pending_rotated":
        third.update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by=identify.BY_HAND)
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"],
                     rescan_stamp="today")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)

    api.reader_state = lambda **kw: {"reachable": True}
    api.await_guide = lambda: None
    api.start = lambda name, work, **kw: work(app.Job(name, False))
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: pytest.fail("join must not run after rollback"))

    def fake_reader(row, *args, found, **kw):
        found[row["card_id"]] = (90, 0)
        return ROSE | dict(card_code="1975-TOPPS-320-ROSE", read_front="PETE ROSE",
                           read_back="PETE ROSE", read_number="320"), False, ""

    monkeypatch.setattr(identify, "_identify_row", fake_reader)
    point = "mark_changed" if mode == "pending_rotated" else "event"
    injected = _patch_late_alias(monkeypatch, root, first["front_file"], second["back_file"], "hardlink", point=point)

    with pytest.raises(app.ApiError, match="share a file") as caught:
        identity_review.read_missing(api, {"card_id": first["card_id"]})

    assert injected and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert after[:4] == before[:4]
    assert (root / first["front_file"]).read_bytes() == before[4][Path(first["front_file"])]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


@pytest.mark.parametrize("operation", [
    "update_card_identity_stays_linked",
    "update_card_identity_detaches_rescan",
    "update_card_clear_miscut",
    "device_read_without_rotation",
    "device_read_with_rotation",
    "identity_decide_confirm_stays_linked",
    "identity_decide_confirm_detaches_rescan",
    "rotate_card",
    "swap_card",
    "ai_grade_card",
])
def test_late_shared_owner_on_linked_rescan_rejects_and_rolls_back(env, monkeypatch, operation):
    """If a confirmed linked rescan becomes shared before commit, editing the original must roll back."""
    api, rows = env
    root = api.library
    original, rescan, bystander = rows[:3]
    code = "1975-TOPPS-320-ROSE"

    if operation == "ai_grade_card":
        for row in (original, rescan):
            row.update(ROSE, card_code=code, read_by=identify.BY_HAND, dpi="600",
                       corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
                       measurement_revision="rev-1")
            for s_idx, side in enumerate(("front", "back")):
                path = root / row[side + "_file"]
                color = (40 + s_idx * 45, 70 + s_idx * 40, 110 + s_idx * 30)
                Image.new("RGB", (1500, 2100), color).save(path, dpi=(600, 600), quality=90)
        rescan.update(duplicate=duplicates.RESCAN, same_as=original["card_id"])
        joint = "|".join(sorted(linked_key(root, row) for row in (original, rescan)))
        for row in (original, rescan):
            row["measurement_media_sha256"] = joint
    elif operation in ("update_card_identity_stays_linked", "update_card_identity_detaches_rescan",
                       "rotate_card", "swap_card"):
        original.update(ROSE, card_code=code, read_by=identify.BY_HAND)
        rescan.update(ROSE, card_code=code, duplicate=duplicates.RESCAN, same_as=original["card_id"])
    elif operation == "update_card_clear_miscut":
        original.update(ROSE, card_code=code, read_by=identify.BY_HAND, miscut="marked")
        rescan.update(ROSE, card_code=code, duplicate=duplicates.RESCAN, same_as=original["card_id"],
                      miscut="marked")
    elif operation in ("device_read_without_rotation", "device_read_with_rotation"):
        original.update(ROSE, card_code=code, read_by="Mac")
        rescan.update(ROSE, card_code=code, duplicate=duplicates.RESCAN, same_as=original["card_id"])
    elif operation == "identity_decide_confirm_stays_linked":
        original.update(ROSE, card_code=code, capture_checks='[{"code":"pair","side":""}]')
        rescan.update(ROSE, card_code=code, duplicate=duplicates.RESCAN, same_as=original["card_id"])
    elif operation == "identity_decide_confirm_detaches_rescan":
        rescan.update(duplicate=duplicates.RESCAN, same_as=original["card_id"])

    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    # Alias the linked rescan's front face (NOT the original's own files!) right before commit.
    injected = _patch_late_alias(monkeypatch, root, rescan["front_file"], bystander["back_file"], "hardlink")

    with pytest.raises(app.ApiError, match="share a file") as caught:
        if operation == "update_card_identity_stays_linked":
            api.update_card(original["card_id"], ROSE | {"team": "REDS"})
        elif operation == "update_card_identity_detaches_rescan":
            api.update_card(original["card_id"], AARON)
        elif operation == "update_card_clear_miscut":
            api.update_card(original["card_id"], {"miscut": ""})
        elif operation == "device_read_without_rotation":
            api.device_read_card(original["card_id"], AARON | dict(
                read_by="Mac", evidence=dict(front="HANK AARON", back="HANK AARON", number="1",
                                             warning="", sure=True, twin=False)))
        elif operation == "device_read_with_rotation":
            api.device_read_card(original["card_id"], AARON | dict(
                read_by="Mac", front_rotation=90,
                evidence=dict(front="HANK AARON", back="HANK AARON", number="1",
                              warning="", sure=True, twin=False)))
        elif operation == "identity_decide_confirm_stays_linked":
            detail = identity_review.detail(api, original["card_id"])
            identity_review.decide(api, dict(action="confirm", card_id=original["card_id"],
                                             version=detail["version"], fields=ROSE, checked_pair=True))
        elif operation == "identity_decide_confirm_detaches_rescan":
            detail = identity_review.detail(api, original["card_id"])
            identity_review.decide(api, dict(action="confirm", card_id=original["card_id"],
                                             version=detail["version"], fields=ROSE))
        elif operation == "rotate_card":
            api.rotate_card(original["card_id"], "front", 90)
        elif operation == "swap_card":
            api.swap_card(original["card_id"])
        elif operation == "ai_grade_card":
            api.grader_state = lambda **kw: {"reachable": True, "url": "http://grader", "model": "stub"}
            monkeypatch.setattr(api, "settings", lambda: app.DEFAULT_SETTINGS | {"grader_url": "http://grader"})
            monkeypatch.setattr(grader, "grade_for_model", lambda *a, **kw: {
                "grade": 8, "expected_grade": 8.0, "probs": {8: 1.0}, "model": "stub"})
            api.ai_grade_card(original["card_id"])

    assert injected and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert after[:4] == before[:4]
    assert (root / original["front_file"]).read_bytes() == before[4][Path(original["front_file"])]
    assert (root / original["back_file"]).read_bytes() == before[4][Path(original["back_file"])]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


@pytest.mark.parametrize("rotation", [0, 90])
def test_edited_identity_must_not_drop_the_previous_rescan_check(env, monkeypatch, rotation):
    api, rows = env
    root = api.library
    first, second = rows[:2]
    first.update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by="Mac")
    second.update(ROSE, card_code=first["card_code"], same_as=first["card_id"], duplicate=duplicates.RESCAN)
    app.write_catalogue(root, [], rows)
    prior = _snapshot(root)
    event, changed = activity._event, []

    def replace(*args, **kwargs):
        event(*args, **kwargs)
        if not changed:
            card(99).save(root / second["front_file"], quality=95)
            changed.append(True)

    monkeypatch.setattr(activity, "_event", replace)
    with pytest.raises(app.ApiError) as error:
        api.device_read_card(first["card_id"], AARON | dict(
            read_by="Mac", front_rotation=rotation,
            evidence=dict(front="HANK AARON", back="HANK AARON", number="1", warning="", sure=True, twin=False)))
    assert changed and error.value.status == 409
    assert _snapshot(root)[:4] == prior[:4]
    assert (root / first["front_file"]).read_bytes() == prior[4][Path(first["front_file"])]
    assert (root / second["front_file"]).read_bytes() != prior[4][Path(second["front_file"])]


def test_upfront_shared_linked_rescan_blocks_identity_and_preserves_notes_inbox_separation_and_repairs(env):
    api, rows = env
    root = api.library
    original, rescan, bystander, fourth = rows
    # Rescan is confirmed linked to original and shares a file with bystander.
    rescan.update(duplicate=duplicates.RESCAN, same_as=original["card_id"], condition_grade="5", scan_grade="5")
    bystander["back_file"] = "./" + rescan["front_file"]
    # Fourth is only a separate copy (NOT a confirmed rescan); sharing it must NOT block original later.
    app.write_catalogue(root, [], rows)

    assert activity.shared_images(root, app.read_catalogue(root)[1]) == {rescan["card_id"], bystander["card_id"]}
    before = _snapshot(root)

    # Upfront identity/device/orientation paths on original are held while linked rescan is shared.
    with pytest.raises(app.ApiError, match="share a file") as e1:
        api.update_card(original["card_id"], ROSE)
    assert e1.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e2:
        api.device_read_card(original["card_id"], ROSE | dict(read_by="Mac", evidence=PROOF))
    assert e2.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e3:
        api.rotate_card(original["card_id"], "front", 90)
    assert e3.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e4:
        api.swap_card(original["card_id"])
    assert e4.value.status == 409
    detail = identity_review.detail(api, original["card_id"])
    with pytest.raises(app.ApiError, match="share a file") as e5:
        identity_review.decide(api, dict(action="confirm", card_id=original["card_id"],
                                         version=detail["version"], fields=ROSE))
    assert e5.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e6:
        identity_review.decide(api, dict(action="stage", card_id=original["card_id"],
                                         version=detail["version"], reading=ROSE | dict(evidence=PROOF),
                                         suggestions=[ROSE]))
    assert e6.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as e7:
        api.device_read_card(original["card_id"], _pair_payload(api, app.read_catalogue(root)[1][0]),
                             library_key=dashboard.source(root)["key"])
    assert e7.value.status == 409
    assert _snapshot(root) == before

    # Notes on both original and directly shared rescan remain editable (including cut-off text).
    assert api.update_card(original["card_id"], {"note": "check linked rescan"})["note"] == "check linked rescan"
    assert api.update_card(rescan["card_id"], {"note": capture.NOTE_CUT_OFF})["note"] == capture.NOTE_CUT_OFF
    # Manual price and protection mark on directly shared rescan remain allowed without publishing a guide quote.
    assert api.update_card(rescan["card_id"], {"price_ungraded": "5.00"})["price_ungraded"] == "5.00"
    assert api.update_card(rescan["card_id"], {"protection": protection.MANUAL})["protection"] == protection.MANUAL
    assert api.update_card(rescan["card_id"], {"protection": ""})["protection"] == ""

    # Inbox defer/resume on original (unassigned, not directly shared) must not 409-trap.
    state = api.state()
    item = next(i for i in state["home"]["inbox"]["items"] if i["card_id"] == original["card_id"])
    inbox.update(api, dict(library_key=state["home"]["source"]["key"], action="later",
                           card_id=original["card_id"], version=item["version"]))
    state2 = api.state()
    item2 = next(i for i in state2["home"]["inbox"]["items"] if i["card_id"] == original["card_id"])
    assert item2["later"] is True
    inbox.update(api, dict(library_key=state2["home"]["source"]["key"], action="resume",
                           card_id=original["card_id"], version=item2["version"]))

    # Separating the shared rescan via copy decision succeeds and restores identity edits on healthy original.
    api.update_card(rescan["card_id"], {"duplicate": duplicates.COPY})
    assert api.update_card(original["card_id"], ROSE)["card_code"] == "1975-TOPPS-320-ROSE"
    # Even when fourth is a shared separate copy of original, healthy original remains editable.
    cols, cur = app.read_catalogue(root)
    cur[3].update(ROSE, card_code="1975-TOPPS-320-ROSE", duplicate=duplicates.COPY, same_as=original["card_id"])
    cur[2]["front_file"] = "./" + cur[3]["front_file"]
    app.write_catalogue(root, cols, cur)
    assert api.update_card(original["card_id"], {"team": "REDS"})["team"] == "Reds"


def test_decide_duplicates_allows_separating_shared_rescan_and_guards_late_healthy_peer(env, monkeypatch):
    api, rows = env
    root = api.library
    original, rescan, bystander = rows[:3]
    rescan.update(duplicate=duplicates.RESCAN, same_as=original["card_id"], condition_grade="5", scan_grade="5")
    bystander["back_file"] = "./" + rescan["front_file"]
    app.write_catalogue(root, [], rows)

    # Separating an already-shared rescan from a healthy original succeeds without remeasuring the shared rescan.
    res = api.decide_duplicates({"card_ids": [rescan["card_id"]], "duplicate": duplicates.COPY})
    assert res["changed"] == 1
    after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    assert after[rescan["card_id"]]["duplicate"] == duplicates.COPY
    assert after[rescan["card_id"]]["condition_grade"] == "5"
    assert after[original["card_id"]]["condition_grade"] == "7"

    # Re-link without sharing; a late hardlink on the remeasured healthy original rolls back separation.
    cols, cur = app.read_catalogue(root)
    cur[2]["back_file"] = bystander["back_file"].removeprefix("./")
    card(32).save(root / "images/Box/Box-0003_back.jpg", quality=95)
    cur[2]["back_file"] = "images/Box/Box-0003_back.jpg"
    cur[1].update(duplicate=duplicates.RESCAN, same_as=original["card_id"], condition_grade="5", scan_grade="5")
    cur[0].update(condition_grade="6", scan_grade="6")
    app.write_catalogue(root, cols, cur)
    before = _snapshot(root)
    injected = _patch_late_alias(monkeypatch, root, original["front_file"], cur[2]["back_file"], "hardlink")
    with pytest.raises(app.ApiError, match="share a file") as caught:
        api.decide_duplicates({"card_ids": [rescan["card_id"]], "duplicate": duplicates.COPY})
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


@pytest.mark.parametrize("bulk", [True, False])
@pytest.mark.parametrize("member", [0, 1])
def test_split_without_measurements_checks_both_former_owners_at_commit(env, monkeypatch, bulk, member):
    api, rows = env
    root = api.library
    original, rescan, bystander = rows[:3]
    rescan.update(duplicate=duplicates.RESCAN, same_as=original["card_id"],
                  capture_checks='[{"code":"pair","side":""}]')
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    injected = _patch_late_alias(monkeypatch, root, rows[member]["front_file"], bystander["back_file"])
    with pytest.raises(app.ApiError, match="share a file") as caught:
        if bulk:
            api.decide_duplicates({"card_ids": [rescan["card_id"]], "duplicate": duplicates.COPY})
        else:
            api.update_card(rescan["card_id"], {"duplicate": duplicates.COPY})
    assert injected and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]


def test_allowed_repairs_still_succeed_with_shared_rescan_or_shared_retake(env):
    api, rows = env
    root = api.library
    first, second, third = rows[:3]
    # 1) Safe retake resolving a shared original reference succeeds.
    capture.keep_original(root, second["front_file"])
    first["back_original"] = "originals/Box/" + Path(second["front_file"]).name
    app.write_catalogue(root, [], rows)
    detail = repairs.detail(api, first["card_id"])
    assert detail["card"]["shared_retake"] == "back"
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    res = repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    assert res["card_ids"] == [first["card_id"]]
    assert not activity.shared_images(root, app.read_catalogue(root)[1])

    # 2) Repairing healthy first detaches a shared linked rescan without blocking first.
    cols, cur = app.read_catalogue(root)
    cur[2].update(duplicate=duplicates.RESCAN, same_as=first["card_id"], condition_grade="5", scan_grade="5")
    cur[1]["back_file"] = "./" + cur[2]["front_file"]
    app.write_catalogue(root, cols, cur)
    d2 = repairs.detail(api, first["card_id"])
    req2 = dict(card_id=first["card_id"], side="back", version=d2["card"]["version"], photo=encoded(card(98)))
    shown2 = repairs.preview(api, req2)
    res2 = repairs.apply(api, req2 | dict(preview=shown2["preview"], verified=True))
    assert res2["card_ids"] == [first["card_id"]]
    after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    assert after[third["card_id"]]["second_look"] == duplicates.SECOND_LOOK_REVIEW
    assert after[third["card_id"]]["condition_grade"] == "5"


@pytest.mark.parametrize("decision", ["identify", "review", "dispute"])
@pytest.mark.parametrize("when", ["event", "before_commit"])
def test_local_reader_respects_evidence_recheck_and_rolls_back_late_shared_owner(env, monkeypatch, decision, when):
    api, rows = env
    root = api.library
    first, second = rows[:2]
    app.write_catalogue(root, [], rows)
    api.mac_reader = root / "stub"
    api.mac_reader_only = True
    api.start = _start_sync
    before = _snapshot(root)

    payload = PAIR | ({"reading": DISPUTE_READING} if decision == "dispute" else {"front_rotation": 90})
    answer(monkeypatch, decision, payload)

    if when == "before_commit":
        ready = False
        orig_committed = reader_images.ReadPair.committed_images

        def mark_ready(*args):
            nonlocal ready
            orig_committed(*args)
            ready = True

        monkeypatch.setattr(reader_images.ReadPair, "committed_images", mark_ready)
        orig_mark = catalogue._mark_changed
        injected = []

        def alias_at_mark(conn):
            orig_mark(conn)
            if ready and not injected:
                injected.append(True)
                _inject_alias(root, first["front_file"], second["back_file"], "hardlink")

        monkeypatch.setattr(catalogue, "_mark_changed", alias_at_mark)
    else:
        injected = _patch_late_alias(monkeypatch, root, first["front_file"], second["back_file"], "hardlink")

    item = identity_review._item(root, app.read_catalogue(root)[1][0], {})
    body = dict(batch="", targets=[dict(card_id=first["card_id"], version=item["version"])])
    message = local_reader.start(api, body, dashboard.source(root)["key"])

    assert injected and "1 skipped" in message
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert after[:4] == before[:4]
    assert (root / first["front_file"]).read_bytes() == before[4][Path(first["front_file"])]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


def test_device_read_pending_conflict_also_rolls_back_on_late_byte_replacement(env, monkeypatch):
    """Pending conflict commit in device_read_card now also enforces ReadPair evidence recheck."""
    api, rows = env
    root = api.library
    first, third = rows[0], rows[2]
    first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=third["card_id"], rescan_stamp="today")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    orig_event = activity._event
    replaced = False

    def swap_bytes(*args, **kwargs):
        nonlocal replaced
        orig_event(*args, **kwargs)
        if not replaced:
            replaced = True
            target = root / first["back_file"]
            tmp = target.with_suffix(".new.jpg")
            card(99).save(tmp, quality=95)
            tmp.replace(target)

    monkeypatch.setattr(activity, "_event", swap_bytes)
    with pytest.raises(app.ApiError, match="saved pair changed") as caught:
        api.device_read_card(first["card_id"], ROSE | dict(read_by="Mac", evidence=DISPUTE_PROOF))

    assert replaced and caught.value.status == 409
    assert _snapshot(root)[:4] == before[:4]
