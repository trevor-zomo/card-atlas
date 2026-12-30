"""Shared-file cards must not stage drafts, remeasure, or mutate unshared sides unless ownership resolves."""

import json
import os
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    duplicates,
    identify,
    identity_drafts,
    identity_review,
    page_history,
    page_identity,
    protection,
    quick_review,
    repairs,
    sets,
)
from test_repairs import AARON, ROSE, card, encoded


def _make_library(tmp_path, monkeypatch, count=4):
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
        row = dict(card_id=cid, batch="Box", position=str(i),
                   scanned_at="today" if i <= 3 else "yesterday", status="ok",
                   note=f"note-{i}", condition_grade="6", scan_grade="6", centering_worst="58")
        for j, side in enumerate(("front", "back"), 1):
            row[side + "_file"] = f"images/Box/{cid}_{side}.jpg"
            card(10 * i + j).save(root / row[side + "_file"], quality=95)
        rows.append(row)
    rows[1].update(read_by="hand", player="SECOND OWNER", condition_grade="5", scan_grade="5",
                   image_revision="keep-second")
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
    files = {p.relative_to(root): p.read_bytes() for folder in ("images", "originals", "old cards")
             if (root / folder).exists() for p in (root / folder).rglob("*") if p.is_file() and not p.is_symlink()}
    return (app.read_catalogue(root), identity_drafts.records(root), activity.history(root), files)


def _alias_front(root: Path, first: dict, second: dict, alias: str) -> None:
    first_front = root / first["front_file"]
    second_back = root / second["back_file"]
    if alias == "exact":
        second["back_file"] = first["front_file"]
    elif alias == "dot":
        second["back_file"] = "./" + first["front_file"]
    elif alias == "parent":
        second["back_file"] = "images/Box/../Box/" + first_front.name
    elif alias == "abs":
        second["back_file"] = str(first_front.resolve())
    elif alias == "hardlink":
        second_back.unlink()
        os.link(first_front, second_back)
    elif alias == "symlink_other":
        second_back.unlink()
        os.symlink(first_front.name, second_back)
    elif alias == "symlink_self":
        first_front.unlink()
        os.symlink(second_back.name, first_front)
    elif alias == "kept_original":
        capture.keep_original(root, first["front_file"])
        second["back_original"] = "originals/Box/" + first_front.name
    elif alias == "missing_alias":
        first_front.unlink()
        second["back_file"] = "./" + first["front_file"]
    elif alias == "legacy_album":
        legacy = root / "old cards" / "shared.jpg"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        first_front.rename(legacy)
        first["front_file"] = "old cards/shared.jpg"
        second["back_file"] = "./old cards/shared.jpg"
    else:
        raise AssertionError(f"Unknown alias: {alias}")


@pytest.mark.parametrize("alias", [
    "exact", "dot", "parent", "abs", "hardlink", "symlink_other", "symlink_self",
    "kept_original", "missing_alias", "legacy_album",
])
@pytest.mark.parametrize("mode", ["retake_offline", "retake_vision", "retake_reader", "exchange", "missing_back"])
def test_unshared_side_repair_is_blocked_without_staging_draft_or_erasing_evidence(env, monkeypatch, alias, mode):
    api, rows = env
    root = api.library
    first, second, third = rows[0], rows[1], rows[2]
    first.update(ROSE, card_code="1975-TOPPS-320-ROSE", price_ungraded="2.50", price_product="old guide")
    if mode == "missing_back":
        (root / first["back_file"]).unlink()
        first["back_file"] = ""
    _alias_front(root, first, second, alias)
    app.write_catalogue(root, [], rows)

    assert {first["card_id"], second["card_id"]}.issubset(activity.shared_images(root, app.read_catalogue(root)[1]))
    if mode == "retake_reader":
        api.reader_state = lambda **kw: {"reachable": True}
        monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: pytest.fail("Reader must not run"))

    saved_rows = app.read_catalogue(root)[1]
    records = identity_drafts.records(root)
    version = repairs._version(root, saved_rows[0], records)
    request = dict(card_id=first["card_id"], side="back", version=version)
    if mode == "exchange":
        request.update(other_id=third["card_id"], other_version=repairs._version(root, saved_rows[2], records))
    else:
        request["photo"] = encoded(card(99))
    if mode == "retake_vision":
        request["readings"] = {
            first["card_id"]: dict(
                reading=ROSE | {"evidence": dict(front="PETE ROSE", back="PETE ROSE", number="320")},
                suggestions=[ROSE],
            )
        }

    before = _snapshot(root)
    with pytest.raises(app.ApiError, match="share a file") as preview_err:
        repairs.preview(api, request)
    assert preview_err.value.status == 409

    with pytest.raises(app.ApiError, match="share a file") as apply_err:
        repairs.apply(api, request | dict(preview="forged", verified=True))
    assert apply_err.value.status == 409

    assert _snapshot(root) == before
    assert not identity_drafts.records(root)
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    # Resolving the other card later must not surface a draft staged while the file was shared.
    if alias in ("parent", "symlink_other"):
        cols, latest = app.read_catalogue(root)
        separated = root / "images/Box/Box-0002_back_separate.jpg"
        card(77).save(separated, quality=95)
        latest[1]["back_file"] = "images/Box/Box-0002_back_separate.jpg"
        app.write_catalogue(root, cols, latest)
    else:
        api.delete_card(second["card_id"])
    assert not identity_drafts.records(root)
    assert not quick_review._items(api, app.read_catalogue(root)[1], "", 10)


@pytest.mark.parametrize("flag", ["manual", "protected", "both"])
def test_manual_and_protected_shared_cards_cannot_repair_unshared_side(env, flag):
    api, rows = env
    root = api.library
    first, second = rows[0], rows[1]
    if flag in ("manual", "both"):
        first.update(ROSE, read_by=identify.BY_HAND, card_code="1975-TOPPS-320-ROSE")
    if flag in ("protected", "both"):
        first["protection"] = protection.MANUAL
    # Two catalogue cards sharing one physical front file must not accept a new back on one of them.
    second["front_file"] = "./" + first["front_file"]
    app.write_catalogue(root, [], rows)

    detail = repairs.detail(api, first["card_id"])
    assert detail["issues"][0]["advice"] == activity.SHARED_SCAN
    assert detail["suggestion"] is None
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(88)))
    before = _snapshot(root)
    with pytest.raises(app.ApiError, match="share a file") as err:
        repairs.preview(api, req)
    assert err.value.status == 409
    with pytest.raises(app.ApiError, match="share a file") as err:
        repairs.apply(api, req | dict(preview="forged", verified=True))
    assert err.value.status == 409
    assert _snapshot(root) == before


@pytest.mark.parametrize("stage", ["during_read", "during_commit"])
def test_late_shared_alias_on_unshared_side_rejects_and_rolls_back(env, monkeypatch, stage):
    api, rows = env
    root = api.library
    app.write_catalogue(root, [], rows)
    first_id, second_id = rows[0]["card_id"], rows[1]["card_id"]
    detail = repairs.detail(api, first_id)
    req = dict(card_id=first_id, side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    before = _snapshot(root)
    injected = False

    if stage == "during_read":
        api.reader_state = lambda **kw: {"reachable": True}

        def read_and_alias(*args, **kwargs):
            nonlocal injected
            injected = True
            cols, current = app.read_catalogue(root)
            current[1]["back_file"] = "./" + current[0]["front_file"]
            app.write_catalogue(root, cols, current)
            return ROSE | dict(read_front="PETE ROSE", read_back="PETE ROSE", read_number="320"), 0, ""

        monkeypatch.setattr(identify, "_identify_row", read_and_alias)
    else:
        original_event = activity._event

        def link_before_commit(*args, **kwargs):
            nonlocal injected
            original_event(*args, **kwargs)
            if not injected:
                injected = True
                second_back = root / rows[1]["back_file"]
                second_back.unlink()
                os.link(root / rows[0]["front_file"], second_back)

        monkeypatch.setattr(activity, "_event", link_before_commit)

    with pytest.raises(app.ApiError, match="share a file") as err:
        repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    assert injected and err.value.status == 409
    assert not identity_drafts.records(root)
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    current_rows = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    assert current_rows[first_id] == {r["card_id"]: r for r in before[0][1]}[first_id]
    assert (root / rows[0]["back_file"]).read_bytes() == before[3][Path(rows[0]["back_file"])]
    assert not list((root / "originals").rglob("*_source_*"))
    if stage == "during_read":
        assert current_rows[second_id]["back_file"] == "./" + rows[0]["front_file"]
    else:
        assert (root / rows[1]["back_file"]).samefile(root / rows[0]["front_file"])


def test_detail_and_suggestions_never_propose_exchanging_shared_file_cards(env):
    api, rows = env
    root = api.library
    rows[1]["read_by"] = ""
    app.write_catalogue(root, [], rows)
    first_id, second_id, fourth_id = rows[0]["card_id"], rows[1]["card_id"], rows[3]["card_id"]
    for cid, front, back in ((first_id, ROSE, AARON), (second_id, AARON, ROSE)):
        reading = front | {"evidence": dict(front=front["player"], back=back["player"], number=back["card_number"])}
        identity_review.decide(api, dict(action="stage", card_id=cid, reading=reading,
                                         version=identity_review.detail(api, cid)["version"]))

    # Before sharing, a swap plan between Box-0001 and Box-0002 is suggested.
    pre_detail = repairs.detail(api, second_id)
    plan = pre_detail["suggestion"]
    assert plan and {m["target_id"] for m in plan["moves"]} == {first_id, second_id}
    stale_plan_req = dict(card_id=second_id, version=pre_detail["card"]["version"], side="back",
                          plan=plan["key"], library_key=api.state()["home"]["source"]["key"])

    # Now Box-0004 (in another load) shares Box-0001's front_file.
    cols, current = app.read_catalogue(root)
    current[3]["back_file"] = "./" + current[0]["front_file"]
    app.write_catalogue(root, cols, current)
    assert activity.shared_images(root, app.read_catalogue(root)[1]) == {first_id, fourth_id}

    shared_detail = repairs.detail(api, first_id)
    assert shared_detail["issues"][0]["code"] == "pair"
    assert shared_detail["issues"][0]["advice"] == activity.SHARED_SCAN
    assert shared_detail["suggestion"] is None

    neighbor_detail = repairs.detail(api, second_id)
    assert not neighbor_detail["suggestion"]["moves"]

    before = _snapshot(root)
    with pytest.raises(app.ApiError) as err:
        repairs.preview(api, stale_plan_req)
    assert err.value.status == 409
    assert _snapshot(root) == before


def _refuse_protected_grade(api, result):
    before = _snapshot(api.library)
    with pytest.raises(app.ApiError, match="marked protected") as error:
        activity.undo(api, {"id": result["activity_id"]})
    assert error.value.status == 409
    assert _snapshot(api.library) == before


@pytest.mark.parametrize(("case", "stale_grade"), [
    ("other_kept", False), ("other_working", False), ("own_front", False),
    ("protected_other_kept", False), ("protected_other_kept", True),
])
def test_safe_retake_resolving_original_ownership_succeeds_and_preserves_other_owner(env, case, stale_grade):
    api, rows = env
    root = api.library
    first, second, third = rows[0], rows[1], rows[2]
    if case in ("other_kept", "protected_other_kept"):
        capture.keep_original(root, second["front_file"])
        target = "originals/Box/" + Path(second["front_file"]).name
    elif case == "other_working":
        target = second["front_file"]
    else:
        target = first["front_file"]
    first["back_original"] = target
    if case == "protected_other_kept":
        first["protection"] = protection.MANUAL
        if not stale_grade:
            protection.withdraw_measurements(rows, {first["card_id"]})
    app.write_catalogue(root, [], rows)

    expected_shared = {first["card_id"]} if case == "own_front" else {first["card_id"], second["card_id"]}
    assert activity.shared_images(root, app.read_catalogue(root)[1]) == expected_shared

    target_path = root / target
    target_before = target_path.read_bytes()
    second_front_before = (root / second["front_file"]).read_bytes()

    # Repairing the unrelated opposite side does not resolve back_original ownership.
    detail = repairs.detail(api, first["card_id"])
    assert detail["card"]["shared_retake"] == "back"
    assert f"{first['card_id']} back" in detail["card"]["shared_faces"]
    other_side_req = dict(card_id=first["card_id"], side="front", version=detail["card"]["version"],
                          photo=encoded(card(98)))
    with pytest.raises(app.ApiError, match="share a file") as front_err:
        repairs.preview(api, other_side_req)
    assert front_err.value.status == 409

    # An exchange would transfer the colliding back_original onto Box-0003 instead of resolving ownership.
    third_detail = repairs.detail(api, third["card_id"])
    exchange_req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"],
                        other_id=third["card_id"], other_version=third_detail["card"]["version"])
    with pytest.raises(app.ApiError, match="share a file") as ex_err:
        repairs.preview(api, exchange_req)
    assert ex_err.value.status == 409

    # A photo retake replaces back_original with a new unique source file without touching the other owner.
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    result = repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    after_rows = app.read_catalogue(root)[1]
    assert not activity.shared_images(root, after_rows)
    assert after_rows[0]["back_original"] != target
    assert (root / after_rows[0]["back_original"]).is_file()
    assert after_rows[0]["note"] == "note-1"
    if case == "protected_other_kept":
        assert after_rows[0]["protection"] == protection.MANUAL
    assert target_path.read_bytes() == target_before
    assert (root / second["front_file"]).read_bytes() == second_front_before
    assert app_cards.intact_sources(root, after_rows[1])
    assert first["card_id"] in identity_drafts.records(root)

    if stale_grade:
        assert first["scan_grade"] == "6" and first["centering_worst"] == "58"
        _refuse_protected_grade(api, result)
        return
    # Undo cleanly restores pre-repair state without modifying the other owner's files.
    activity.undo(api, {"id": result["activity_id"]})
    restored = app.read_catalogue(root)[1]
    assert activity.shared_images(root, restored) == expected_shared
    assert restored[0]["back_original"] == target
    assert target_path.read_bytes() == target_before
    assert (root / second["front_file"]).read_bytes() == second_front_before


@pytest.mark.parametrize("target", ["same_working", "same_kept"])
def test_same_side_original_collision_is_still_protected_from_overwrite(env, target):
    api, rows = env
    root = api.library
    first = rows[0]
    if target == "same_working":
        first["back_original"] = first["back_file"]
    else:
        capture.keep_original(root, first["back_file"])
        first["back_original"] = "originals/Box/" + Path(first["back_file"]).name
    app.write_catalogue(root, [], rows)

    detail = repairs.detail(api, first["card_id"])
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    before = _snapshot(root)
    with pytest.raises(app.ApiError, match="share a file") as err:
        repairs.preview(api, req)
    assert err.value.status == 409
    assert _snapshot(root) == before


@pytest.mark.parametrize(("protected", "stale_grade"), [(False, False), (True, False), (True, True)])
def test_equal_bytes_on_independent_files_still_repair_normally(env, protected, stale_grade):
    api, rows = env
    root = api.library
    first, second, third = rows[0], rows[1], rows[2]
    # Equal bytes across separate paths and distinct inodes are not shared ownership.
    for side in ("front", "back"):
        (root / second[side + "_file"]).write_bytes((root / first[side + "_file"]).read_bytes())
    if protected:
        first["protection"] = protection.MANUAL
        if not stale_grade:
            protection.withdraw_measurements(rows, {first["card_id"]})
    app.write_catalogue(root, [], rows)

    assert not activity.shared_images(root, app.read_catalogue(root)[1])
    second_before = {s: (root / second[s + "_file"]).read_bytes() for s in ("front", "back")}

    detail = repairs.detail(api, first["card_id"])
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    result = repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    after = app.read_catalogue(root)[1]
    assert first["card_id"] in identity_drafts.records(root)
    assert after[0]["note"] == "note-1"
    if protected:
        assert after[0]["protection"] == protection.MANUAL
    assert {s: (root / second[s + "_file"]).read_bytes() for s in ("front", "back")} == second_before
    if stale_grade:
        assert first["scan_grade"] == "6" and first["centering_worst"] == "58"
        _refuse_protected_grade(api, result)
        return
    activity.undo(api, {"id": result["activity_id"]})

    # Exchange between independent equal-bytes card and third card also succeeds.
    d1, d3 = repairs.detail(api, first["card_id"]), repairs.detail(api, third["card_id"])
    ex = dict(card_id=first["card_id"], side="back", version=d1["card"]["version"],
              other_id=third["card_id"], other_version=d3["card"]["version"])
    shown_ex = repairs.preview(api, ex)
    res_ex = repairs.apply(api, ex | dict(preview=shown_ex["preview"], verified=True))
    assert set(res_ex["card_ids"]) == {first["card_id"], third["card_id"]}
    assert {s: (root / second[s + "_file"]).read_bytes() for s in ("front", "back")} == second_before


def test_unrelated_shared_pair_does_not_block_healthy_repair_or_remeasure_shared_rescan(env):
    api, rows = env
    root = api.library
    first, third, fourth = rows[0], rows[2], rows[3]
    # Box-0003 is a linked rescan of healthy Box-0001, and shares a file with Box-0004.
    third.update(duplicate=duplicates.RESCAN, same_as=first["card_id"], condition_grade="5", scan_grade="5")
    fourth["back_file"] = "./" + third["front_file"]
    app.write_catalogue(root, [], rows)

    assert activity.shared_images(root, app.read_catalogue(root)[1]) == {third["card_id"], fourth["card_id"]}
    detail = repairs.detail(api, first["card_id"])
    req = dict(card_id=first["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    result = repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    assert result["card_ids"] == [first["card_id"]]
    after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    assert after[first["card_id"]]["condition_grade"] == "7"
    assert after[third["card_id"]]["second_look"] == duplicates.SECOND_LOOK_REVIEW
    # Shared detached rescan keeps its saved grade instead of being remeasured on a shared file.
    assert after[third["card_id"]]["condition_grade"] == "5"


@pytest.mark.parametrize("operation", ["turn other side", "swap"])
def test_shared_face_blocks_pair_edits_before_history_or_remeasure(env, monkeypatch, operation):
    api, rows = env
    _alias_front(api.library, rows[0], rows[1], "dot")
    app.write_catalogue(api.library, [], rows)
    before = _snapshot(api.library)
    monkeypatch.setattr(app, "measured_row", lambda *a: pytest.fail("Disputed images reached measurement"))
    with pytest.raises(app.ApiError, match="share a file") as error:
        if operation == "swap":
            api.swap_card(rows[0]["card_id"])
        else:
            api.rotate_card(rows[0]["card_id"], "back", 90)
    assert error.value.status == 409
    assert _snapshot(api.library) == before


def test_measure_all_skips_owners_and_preserves_recorded_values(env):
    api, rows = env
    _alias_front(api.library, rows[0], rows[1], "exact")
    app.write_catalogue(api.library, [], rows)
    _, rows = app.read_catalogue(api.library)
    owners = [dict(row) for row in rows[:2]]
    events = []
    assert app_cards.measure_centering(api.library, rows, rows,
                                       on_progress=lambda *args: events.append(args)) == 2
    assert rows[:2] == owners
    assert [row["condition_grade"] for row in rows[2:]] == ["7", "7"]
    assert events == [(1, 4), (2, 4), (3, 4), (4, 4)]


@pytest.mark.parametrize("operation", ["turn", "swap"])
def test_new_owner_before_edit_commit_keeps_history_and_edited_files_intact(env, monkeypatch, operation):
    api, rows = env
    root = api.library
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    original_event = activity._event
    first, second = rows[:2]

    def alias(*args, **kwargs):
        original_event(*args, **kwargs)
        path = root / second["back_file"]
        path.unlink()
        os.link(root / first["front_file"], path)

    monkeypatch.setattr(activity, "_event", alias)
    with pytest.raises(app.ApiError, match="share a file") as error:
        if operation == "swap":
            api.swap_card(first["card_id"])
        else:
            api.rotate_card(first["card_id"], "back", 90)
    assert error.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert before[:3] == after[:3]
    for side in ("front_file", "back_file"):
        path = Path(first[side])
        assert after[3][path] == before[3][path]


@pytest.mark.parametrize("layout,status", [
    ("destination", 409), ("reserved", 409), ("old_front", 400), ("old_back", 400),
    ("png", 400), ("dot", 400), ("hardlink", 409),
    ("recovery", 409), ("no_batch", 400), ("bad_batch", 400),
])
def test_no_retake_control_when_the_replacement_cannot_be_saved_safely(env, tmp_path, layout, status):
    api, rows = env
    root = api.library
    a, b = rows[:2]
    back = root / a["back_file"]
    if layout in ("destination", "reserved"):
        b["front_file"], a["back_file"] = a["back_file"], ""
        if layout == "reserved":
            back.unlink()
    elif layout.startswith("old_"):
        key = layout.removeprefix("old_") + "_file"
        target = root / "old cards/a.jpg"
        target.parent.mkdir()
        (root / a[key]).rename(target)
        a[key] = "old cards/a.jpg"
    elif layout == "png":
        a["back_file"] = "images/Box/Box-0001_back.png"
        card(12).save(root / a["back_file"], format="PNG")
        back.unlink()
    elif layout == "dot":
        a["back_file"] = "./" + a["back_file"]
    elif layout == "recovery":
        a.update(recovery_position="1", load_id="a" * 32)
    elif layout in ("no_batch", "bad_batch"):
        a["batch"] = "" if layout == "no_batch" else ".."
    else:
        os.link(back, tmp_path / "outside.jpg")
    a["back_original"] = b["front_file"]
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    item = repairs.detail(api, a["card_id"])["card"]
    assert item["shared_image"] and not item.get("shared_retake")
    assert not identity_review.detail(api, a["card_id"]).get("shared_retake")
    req = dict(card_id=a["card_id"], side="back", version=item["version"], photo=encoded(card(99)))
    with pytest.raises(app.ApiError) as error:
        repairs.preview(api, req)
    assert error.value.status == status
    assert _snapshot(root) == before


@pytest.mark.parametrize("block", [
    "same-raster", "reversed-raster", "retired", "working-copy", "file-images", "file-backup",
    "new-raster", "separate-history", "fresh-path",
])
def test_shared_photo_needs_a_free_partner_and_usable_directories(env, block):
    api, rows = env
    root = api.library
    first, second, third = rows[:3]
    first["back_original"] = second["front_file"]
    allowed = block in ("new-raster", "separate-history", "fresh-path")
    if block in ("file-backup", "file-images", "fresh-path"):
        if block == "file-images":
            # No working image yet. A new one will be created under the current batch.
            first.update(batch="NewBox", back_file="")
            (root / "images/NewBox").write_bytes(b"blocking file")
        else:
            # Backups follow the working image's path, uploads follow its current batch.
            moved = root / "images/OldBox/nested/back.jpg"
            moved.parent.mkdir(parents=True)
            (root / first["back_file"]).rename(moved)
            first["back_file"] = str(moved.relative_to(root))
            if block == "file-backup":
                (root / "originals/OldBox").mkdir()
                (root / "originals/OldBox/nested").write_bytes(b"blocking file")
    else:
        base, mate, different = (page_identity.raster(card(i)) for i in (70, 71, 72))
        retained = base
        if block in ("retired", "separate-history"):
            prior = different if allowed else base
            third[page_history.COLUMN] = json.dumps([["c" * 64, prior, "", mate, True]])
        else:
            left = different if allowed else base
            if block == "working-copy":
                with Image.open(root / third["front_file"]) as crop:
                    retained = page_identity.raster(crop)
            if block == "reversed-raster":
                left, mate = mate, left
            for side, digest, raster in (("front", "c" * 64, left), ("back", "d" * 64, mate)):
                third[side + "_input_sha256"] = digest
                third[side + "_page_pixels"] = f"{digest}:{raster}"
        first.update(front_input_sha256="a" * 64, front_page_pixels="a" * 64 + ":" + retained)
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    item = repairs.detail(api, first["card_id"])["card"]
    assert item["shared_image"]
    req = dict(card_id=first["card_id"], side="back", version=item["version"], photo=encoded(card(99)))
    if allowed:
        assert item["shared_retake"] == "back"
        repairs.preview(api, req)
    else:
        assert not item.get("shared_retake")
        assert not identity_review.detail(api, first["card_id"]).get("shared_retake")
        with pytest.raises(app.ApiError):
            repairs.preview(api, req)
    assert _snapshot(root) == before


@pytest.mark.parametrize("block", ["retained", "other-side", "directory-link", "directory-file"])
def test_impossible_fresh_photo_is_not_offered_for_a_shared_original(env, block):
    api, rows = env
    first, second, third = rows[:3]
    root = api.library
    first["back_original"] = second["front_file"]
    if block in ("retained", "other-side"):
        first["front_input_sha256"] = "a" * 64
        third["front_input_sha256"] = ("a" if block == "retained" else "b") * 64
        third["back_input_sha256"] = ("b" if block == "retained" else "a") * 64
    else:
        # The working image can live in a previous box. A new upload
        # belongs to originals/<current batch> whichever box that was.
        old = root / "images/OldBox/back.jpg"
        old.parent.mkdir()
        (root / first["back_file"]).rename(old)
        first["back_file"] = str(old.relative_to(root))
        folder = root / "originals/Box"
        folder.rmdir()
        if block == "directory-link":
            folder.symlink_to(root.parent)
        else:
            folder.write_bytes(b"other file")
    app.write_catalogue(root, [], rows)
    before = _snapshot(root)
    shown = repairs.detail(api, first["card_id"])["card"]
    assert shown["shared_image"] and not shown.get("shared_retake")
    assert _snapshot(root) == before
    with pytest.raises(app.ApiError):
        repairs.preview(api, dict(card_id=first["card_id"], side="back", version=shown["version"],
                                  photo=encoded(card(93))))
    assert _snapshot(root) == before


@pytest.mark.parametrize("mutation", ["link", "overwrite"])
def test_repair_rechecks_the_detached_scan_before_publishing_its_measurement(env, monkeypatch, mutation):
    api, rows = env
    parent, rescan, outsider = rows[:3]
    root = api.library
    rescan.update(duplicate=duplicates.RESCAN, same_as=parent["card_id"])
    app.write_catalogue(root, [], rows)
    detail = repairs.detail(api, parent["card_id"])
    req = dict(card_id=parent["card_id"], side="back", version=detail["card"]["version"], photo=encoded(card(99)))
    shown = repairs.preview(api, req)
    snapshot = _snapshot(root)
    original, changed = activity._event, []

    def after_measure(*args, **kwargs):
        original(*args, **kwargs)
        if not changed:
            target = root / rescan["front_file"]
            if mutation == "link":
                dst = root / outsider["back_file"]
                dst.unlink()
                dst.hardlink_to(target)
            else:
                target.write_bytes((root / outsider["front_file"]).read_bytes())
            changed.append(target.read_bytes())

    monkeypatch.setattr(activity, "_event", after_measure)
    with pytest.raises(app.ApiError) as error:
        repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
    assert error.value.status == 409 and changed
    after = _snapshot(root)
    assert after[:3] == snapshot[:3]
    for key in ("front_file", "back_file"):
        path = Path(parent[key])
        assert after[3][path] == snapshot[3][path]
    assert (root / rescan["front_file"]).read_bytes() == changed[0]
    if mutation == "link":
        assert (root / rescan["front_file"]).samefile(root / outsider["back_file"])
