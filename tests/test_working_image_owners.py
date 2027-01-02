"""Editing one legacy scan must never change a second owner's crop or retained image."""

import os
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    app_settings,
    capture,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    identify,
    identity_drafts,
    identity_review,
    local_reader,
    match_evidence,
    measurement_review,
    prices,
    protection,
    repairs,
    rescan_center,
    scanner_evidence,
    sets,
)
from test_local_reader import PAIR, answer
from test_repairs import ROSE, card, encoded


@pytest.fixture
def library(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner, reader or background work")

    def start(name, work, writes_catalogue, *, kind="tool", stoppable=False, **kwargs):
        job = app_settings.Job(name, writes_catalogue, kind=kind)
        job.stoppable = stoppable
        return work(job)

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", lambda *args: ({"player": ROSE["player"]}, ROSE.copy()))
    monkeypatch.setattr(identify, "upright_rotation",
                        lambda image, prompt, *args: 90 if prompt == identify.FRONT_UPRIGHT_PROMPT else 0)
    monkeypatch.setattr(app, "measured_row", lambda *args: {"condition_grade": "7"})
    for folder in ("images", "originals"):
        (tmp_path / folder / "Box").mkdir(parents=True)
    rows = []
    for i in (1, 2):
        cid = f"Box-{i:04d}"
        row = dict(card_id=cid, batch="Box", position=str(i), scanned_at="today", status="ok")
        for j, side in enumerate(("front", "back"), 1):
            row[side + "_file"] = f"images/Box/{cid}_{side}.jpg"
            card(8 * i + j).save(tmp_path / row[side + "_file"], quality=95)
        rows.append(row)
    rows[1].update(read_by="hand", player="Second", centering_worst="64", condition_grade="5",
                   image_revision="unchanged")
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.start = start
        api._go_on = forbidden
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}
        yield api, rows


def _change(api, row, route, monkeypatch):
    cid = row["card_id"]
    if route == "rotate":
        api.rotate_card(cid, "front", 90)
    elif route == "swap":
        api.swap_card(cid)
    elif route == "photo":
        data = dict(card_id=cid, side="front", version=repairs.detail(api, cid)["card"]["version"],
                    photo=encoded(card(99)))
        preview = repairs.preview(api, data)
        repairs.apply(api, data | dict(preview=preview["preview"], verified=True))
    elif route == "device":
        api.device_read_card(cid, ROSE | dict(front_rotation=90, read_by="Mac"))
    elif route == "reader":
        identify.identify_library(api.library, url="", model="mock", workers=1)
    elif route == "pending":
        api.reader_state = lambda **kw: {"reachable": True}
        monkeypatch.setattr(identity_review, "measure_centering", lambda *args: None)
        monkeypatch.setattr(rescan_center, "join", lambda *args, **kw: None)
        identity_review.read_missing(api, {"card_id": cid})
    elif route == "assess":
        # Only the first card needs measuring. The second still owns its image.
        monkeypatch.setattr(capture, "backs_first", lambda margins: [True for _ in margins])
        monkeypatch.setattr(measurement_review, "measure", lambda *args, **kw: (0, None))
        api.assess({})
    else:
        assert route == "mac"
        api.mac_reader = api.library / "stub"
        api.mac_reader_only = True
        answer(monkeypatch, payload=PAIR | dict(front_rotation=90))
        version = identity_review._item(api.library, row, {})["version"]
        body = dict(batch="", targets=[dict(card_id=cid, version=version)])
        local_reader.start(api, body, dashboard.source(api.library)["key"])


def _owned_paths(root, row):
    paths = set()
    for side in ("front", "back"):
        if rel := row.get(side + "_file"):
            norm = Path(os.path.normpath(rel))
            paths.add(root / norm)
            if norm.parts[:1] == ("images",):
                paths.add(root / "originals" / norm.relative_to("images"))
        if orig := row.get(side + "_original"):
            paths.add(root / Path(os.path.normpath(orig)))
    return paths


def _check(api, rows, route, monkeypatch, *, independent=False):
    root = api.library
    app.write_catalogue(root, [], rows)
    first, second = app.read_catalogue(root)[1]
    assert all(app_cards.intact_sources(root, row) for row in (first, second))
    original = (root / first["front_file"]).read_bytes()
    original_back = (root / first["back_file"]).read_bytes()
    owned = _owned_paths(root, second)
    if not independent:
        owned |= _owned_paths(root, first)
    before = {path: path.read_bytes() if path.exists() else None for path in owned}
    raised = None
    try:
        _change(api, first, route, monkeypatch)
    except (app.ApiError, capture.CaptureError, identify.IdentifyError) as err:
        if independent:
            raise
        raised = err
    edited, untouched = app.read_catalogue(root)[1]
    if independent:
        assert (root / edited["front_file"]).read_bytes() != original
    else:
        if route in ("rotate", "swap", "photo", "device"):
            assert isinstance(raised, app.ApiError) and raised.status == 409
            assert "share a file" in str(raised)
        assert edited == first
        assert (root / edited["front_file"]).read_bytes() == original
        assert (root / edited["back_file"]).read_bytes() == original_back
    changed = sorted(path.relative_to(root) for path, data in before.items()
                     if (path.read_bytes() if path.exists() else None) != data)
    assert not changed, f"Another card's files changed during {route}: {changed}"
    assert all(untouched[key] == second[key] for key in ("condition_grade", "back_file", "image_revision"))
    assert app_cards.intact_sources(root, untouched)
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("route", ["rotate", "swap", "photo", "device", "reader", "mac", "pending", "assess"])
@pytest.mark.parametrize("alias", ["same", "dot", "parent", "hardlink", "symlink", "equal-bytes"])
def test_legacy_edit_keeps_other_row(library, monkeypatch, route, alias):
    api, rows = library
    first, second = rows
    if route == "pending":
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=second["card_id"],
                     rescan_stamp="today")
    if route == "mac":
        sets.add_set(api.library, "1975", "Topps", ["Pete Rose #320|2.50|4|5"], "test")
    first_front = api.library / first["front_file"]
    second_back = api.library / second["back_file"]
    if alias == "equal-bytes":
        second_back.write_bytes(first_front.read_bytes())
    elif alias == "hardlink":
        second_back.unlink()
        os.link(first_front, second_back)
    elif alias == "symlink":
        second_back.unlink()
        os.symlink(first_front.name, second_back)
    elif alias == "parent":
        second["back_file"] = "images/Box/../Box/" + first_front.name
    else:
        second["back_file"] = ("./" if alias == "dot" else "") + first["front_file"]
    if route in ("swap", "assess"):
        for i, side in enumerate(("front", "back"), 20):
            card(i).save(api.library / "originals" / Path(first[side + "_file"]).relative_to("images"))
    _check(api, rows, route, monkeypatch, independent=alias == "equal-bytes")


@pytest.mark.parametrize("route", ["rotate", "reader", "swap"])
def test_direct_original_cannot_double_as_an_edit_destination(library, monkeypatch, route):
    api, rows = library
    root = api.library
    for row in rows:
        row["scan_pairing"] = "direct"
        for i, side in enumerate(("front", "back"), 1):
            source = f"originals/Box/{row['card_id']}_source_{i}.jpg"
            row[side + "_original"] = source
            (root / source).write_bytes((root / row[side + "_file"]).read_bytes())
            row[side + "_input_sha256"] = row[side + "_crop_sha256"] = scanner_evidence.digest(root / source)
    first, second = rows
    source = root / second["back_original"]
    if route == "swap":
        # A working image's implicit backup can be another card's explicit original.
        rel = "images/Box/" + source.name
        (root / first["front_file"]).rename(root / rel)
        first["front_file"] = rel
    else:
        source.unlink()
        os.link(root / first["front_file"], source)
        second["back_input_sha256"] = scanner_evidence.digest(source)
    _check(api, rows, route, monkeypatch)


def test_shared_faces_are_held_without_erasing_the_saved_grade(library):
    api, rows = library
    first, second = rows
    root = api.library
    third = dict(card_id="Box-0003", batch="Box", position="3", scanned_at="today", status="ok",
                 front_file="images/Box/Box-0003_front.jpg", back_file="images/Box/Box-0003_back.jpg")
    # Independent equal-bytes card must never be caught in the ownership hold.
    for side in ("front", "back"):
        (root / third[side + "_file"]).write_bytes((root / first[side + "_file"]).read_bytes())
    all_rows = [first, second, third]
    saved_name = second["back_file"]
    second["back_file"] = "./" + first["front_file"]
    app.write_catalogue(root, [], all_rows)
    both = {first["card_id"], second["card_id"]}
    assert evidence_checks.holds(root, all_rows, grading=True) == dict.fromkeys(both, "pair")
    assert evidence_checks.holds(root, all_rows, only={first["card_id"]}) == {first["card_id"]: "pair"}
    assert evidence_checks.holds(root, all_rows, only={second["card_id"]}) == {second["card_id"]: "pair"}
    assert not evidence_checks.holds(root, all_rows, only={third["card_id"]})
    api.mac_reader = root / "stub"
    api.mac_reader_only = True
    state = api.state()
    assert not any(api.waiting(rows).values())
    assert {r["card_id"] for r in state["scan_repairs"] if r["reason"] == activity.SHARED_SCAN} == both
    flagged = next(i for i in state["identity_queue"]["items"] if i["card_id"] == first["card_id"])
    assert flagged["check_pair"] and not flagged["can_read"] and not flagged["can_read_local"]
    clear_item = next(i for i in state["identity_queue"]["items"] if i["card_id"] == third["card_id"])
    assert not clear_item["check_pair"] and clear_item["can_read_local"]
    held = next(i for i in state["cards"] if i["card_id"] == second["card_id"])
    assert not held.get("grade") and not held.get("scan_grade")
    assert app.read_catalogue(root)[1][1]["condition_grade"] == "5"
    second["back_file"] = saved_name
    app.write_catalogue(root, [], all_rows)
    assert not activity.shared_images(root, all_rows)
    assert not evidence_checks.holds(root, all_rows, grading=True)
    recovered = api.state()
    assert not [r for r in recovered["scan_repairs"] if r["reason"] == activity.SHARED_SCAN]
    assert next(i for i in recovered["cards"] if i["card_id"] == second["card_id"])["scan_grade"] == "5"
    assert next(i for i in recovered["identity_queue"]["items"] if i["card_id"] == first["card_id"])["can_read_local"]


def test_late_alias_cannot_be_overwritten_by_undo(library):
    api, rows = library
    app.write_catalogue(api.library, [], rows)
    first, second = app.read_catalogue(api.library)[1]
    path = api.library / first["front_file"]
    original = path.read_bytes()
    receipt = api.rotate_card(first["card_id"], "front", 90, activity.version(first))
    columns, current = app.read_catalogue(api.library)
    newer = path.read_bytes()
    assert newer != original
    current[1]["back_file"] = "./" + first["front_file"]
    app.write_catalogue(api.library, columns, current)
    with pytest.raises(app.ApiError, match="share a file") as caught:
        activity.undo(api, {"id": receipt["activity_id"]})
    assert caught.value.status == 409 and path.read_bytes() == newer
    assert not catalogue.review_data(api.library, "SELECT files FROM image_recovery")
    current[1]["back_file"] = second["back_file"]
    app.write_catalogue(api.library, columns, current)
    undo = activity.undo(api, {"id": receipt["activity_id"]})
    assert undo["card_id"] == first["card_id"] and undo["id"]
    assert path.read_bytes() == original


def test_repeated_catalogue_name_does_not_compare_every_pair(library, monkeypatch):
    api, rows = library
    copies = [dict(rows[0], card_id=f"Duplicate-{i}") for i in range(500)]
    count = 0
    original = activity._file_identity

    def record(root, name):
        nonlocal count
        count += 1
        return original(root, name)

    monkeypatch.setattr(activity, "_file_identity", record)
    assert activity.shared_images(api.library, copies) == {row["card_id"] for row in copies}
    assert count == 4  # Two working paths and their two potential pre-edit copies.


@pytest.mark.parametrize("present", [False, True])
def test_filtered_assessment_cannot_fill_a_protected_original(library, monkeypatch, present):
    api, rows = library
    first, inactive = rows
    root = api.library
    inactive.update(protection=protection.MANUAL, scan_pairing="direct")
    for i, side in enumerate(("front", "back"), 1):
        source = f"originals/Box/Box-0002_source_{i}.jpg"
        inactive[side + "_original"] = "./" + source
        path = root / source
        path.write_bytes((root / inactive[side + "_file"]).read_bytes())
        inactive[side + "_crop_sha256"] = inactive[side + "_input_sha256"] = scanner_evidence.digest(path)
    target = "images/Box/Box-0002_source_2.jpg"
    (root / first["front_file"]).rename(root / target)
    first["front_file"] = target
    app.write_catalogue(root, [], rows)
    assert all(app_cards.intact_sources(root, row) for row in rows)
    if not present:
        path.unlink()
    before = {p: p.read_bytes() for p in root.glob("*/*/*.jpg")}
    monkeypatch.setattr(capture, "backs_first", lambda margins: [True for _ in margins])
    monkeypatch.setattr(measurement_review, "measure", lambda *args, **kw: (0, None))
    api.assess({})
    assert {p: p.read_bytes() for p in root.glob("*/*/*.jpg")} == before
    assert path.exists() == present
    with pytest.raises(app.ApiError, match="share a file"):
        capture.fix_sides(root, [first], owners=rows)
    assert {p: p.read_bytes() for p in root.glob("*/*/*.jpg")} == before


@pytest.mark.parametrize("operation", ["delete", "rotate", "swap"])
@pytest.mark.parametrize("field, folder", [("file", "Images"), ("original", "Originals"), ("original", "images")])
def test_protected_legacy_owner_is_preserved_across_folder_spellings(library, field, folder, operation):
    api, rows = library
    first, other = rows
    root = api.library
    capture.keep_original(root, first["front_file"])
    relative = Path(folder) / Path(first["front_file"]).relative_to("images")
    # On a case-sensitive volume, this spelling is a separate file.
    path = root / relative
    exists = path.is_file()
    if not exists:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((root / first["front_file"]).read_bytes())
    before = path.read_bytes()
    first_before = (root / first["front_file"]).read_bytes()
    kept_path = root / "originals" / Path(first["front_file"]).relative_to("images")
    kept_before = kept_path.read_bytes()
    other["protection"] = protection.MANUAL
    other["back_" + field] = str(relative)
    app.write_catalogue(root, [], rows)
    if field == "file":
        # A distinct album owns its JPEG, but only an alias of images/ reserves the same backup.
        kept = str(kept_path.relative_to(root))
        owners = activity.media_references(root, [kept], [other])
        assert owners.get(kept, set()) == ({(other["card_id"], "back", "kept")} if exists else set())
    if exists and operation != "delete":
        with pytest.raises(app.ApiError, match="share a file") as caught:
            if operation == "rotate":
                api.rotate_card(first["card_id"], "front", 90)
            else:
                api.swap_card(first["card_id"])
        assert caught.value.status == 409
        assert (root / first["front_file"]).read_bytes() == first_before
    else:
        if operation == "delete":
            api.delete_card(first["card_id"])
            remaining = app.read_catalogue(root)[1]
            assert [r["card_id"] for r in remaining] == [other["card_id"]]
            assert app_cards.intact_sources(root, remaining[0])
            if exists and (field == "file" or folder == "Originals"):
                assert kept_path.read_bytes() == kept_before
        elif operation == "rotate":
            api.rotate_card(first["card_id"], "front", 90)
        else:
            api.swap_card(first["card_id"])
    assert path.read_bytes() == before
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("alias", ["symlink", "hardlink"])
def test_delete_preserves_symlinked_and_hardlinked_second_owner(library, alias):
    api, rows = library
    first, other = rows
    root = api.library
    target = root / first["front_file"]
    other_back = root / other["back_file"]
    before = target.read_bytes()
    other_back.unlink()
    if alias == "symlink":
        os.symlink(target.name, other_back)
    else:
        os.link(target, other_back)
    app.write_catalogue(root, [], rows)
    api.delete_card(first["card_id"])
    remaining = app.read_catalogue(root)[1]
    assert [r["card_id"] for r in remaining] == [other["card_id"]]
    assert other_back.exists() and other_back.read_bytes() == before
    assert app_cards.intact_sources(root, remaining[0])


def test_shared_images_empty_missing_and_distinct_path_spellings(library, monkeypatch):
    api, rows = library
    root = api.library
    # Empty filenames across multiple cards must not false-positive.
    blanks = [dict(card_id=f"Blank-{i}", batch="Box", status="ok") for i in range(5)]
    assert not activity.shared_images(root, blanks)
    # Missing file referenced via normalized alias must still flag both owners.
    first, second = rows
    (root / first["front_file"]).unlink()
    second["back_file"] = "./" + first["front_file"]
    assert activity.shared_images(root, [first, second]) == {first["card_id"], second["card_id"]}
    # Each distinct spelling should require only one filesystem lookup.
    varied = [
        dict(rows[0], card_id=f"Spell-{i}", front_file=f"images/Box/missing_{i}_front.jpg",
             back_file=f"images/Box/missing_{i}_back.jpg")
        for i in range(500)
    ]
    count = 0
    original = activity._file_identity

    def record(library, name):
        nonlocal count
        count += 1
        return original(library, name)

    monkeypatch.setattr(activity, "_file_identity", record)
    assert not activity.shared_images(root, varied)
    assert count == 4 * len(varied)


@pytest.mark.parametrize("alias", ["dot", "symlink", "hardlink"])
def test_swap_undo_rejects_late_back_or_symlink_alias(library, alias):
    api, rows = library
    root = api.library
    app.write_catalogue(root, [], rows)
    first, second = app.read_catalogue(root)[1]
    front_path, back_path = root / first["front_file"], root / first["back_file"]
    front_orig, back_orig = front_path.read_bytes(), back_path.read_bytes()
    receipt = api.swap_card(first["card_id"])
    columns, current = app.read_catalogue(root)
    front_swapped, back_swapped = front_path.read_bytes(), back_path.read_bytes()
    assert (front_swapped, back_swapped) != (front_orig, back_orig)
    second_back = root / current[1]["back_file"]
    if alias == "dot":
        current[1]["back_file"] = "./" + first["back_file"]
    elif alias == "symlink":
        second_back.unlink()
        os.symlink(back_path.name, second_back)
    else:
        second_back.unlink()
        os.link(back_path, second_back)
    app.write_catalogue(root, columns, current)
    with pytest.raises(app.ApiError, match="share a file") as caught:
        activity.undo(api, {"id": receipt["activity_id"]})
    assert caught.value.status == 409
    assert (front_path.read_bytes(), back_path.read_bytes()) == (front_swapped, back_swapped)
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")


def test_shared_faces_block_review_detail_quick_confirm_and_bulk_pricing(library):
    """Adversarial check: detail quick-confirm, checked_pair confirm, and price_library on shared files."""
    api, rows = library
    first, second = rows
    root = api.library
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|30|999"], "test")
    card_fields = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
    second.update(card_fields | dict(read_by="", read_source="reader", read_front="PETE ROSE",
                                     read_back="PETE ROSE", read_number="320", card_code="1975-TOPPS-320-ROSE"))
    app.write_catalogue(root, [], rows)
    proof = dict(front="PETE ROSE", back="PETE ROSE", number="320", warning="", sure=True, twin=False)
    identity_review.decide(api, dict(action="stage", card_id=first["card_id"],
                                     reading=card_fields | dict(evidence=proof), suggestions=[card_fields],
                                     version=identity_drafts.version(root, first, {})))
    assert identity_review.detail(api, first["card_id"])["quick"]
    second["back_file"] = "./" + first["front_file"]
    app.write_catalogue(root, [], rows)
    detail = identity_review.detail(api, first["card_id"])
    assert detail["check_pair"] and not detail["quick"]
    assert detail["warning"] == activity.SHARED_SCAN and not detail["can_read"]
    with pytest.raises(app.ApiError, match="share a file"):
        identity_review.decide(api, dict(action="stage", card_id=first["card_id"],
                                         reading=card_fields | dict(evidence=proof), version=detail["version"]))
    with pytest.raises(app.ApiError) as caught:
        identity_review.decide(api, dict(action="confirm", card_id=first["card_id"], fields=card_fields,
                                         checked_pair=True, version=detail["version"]))
    assert caught.value.status == 409
    single = dict(second)
    prices.price_row(single, root, redo=True)
    assert not single.get("price_ungraded")
    assert prices.price_library(root, redo=True)[1] == 0
    assert not app.read_catalogue(root)[1][1].get("price_ungraded")


@pytest.mark.parametrize("route", ["identity", "team", "device", "disagreement"])
@pytest.mark.parametrize("folder", ["images/Box", ".", "old cards"])
def test_legacy_image_alias_holds_all_identity_routes_without_blocking_notes(library, folder, route):
    api, rows = library
    root = api.library
    first, second = rows
    cid = first["card_id"]
    old = root / folder / "shared.jpg"
    old.parent.mkdir(exist_ok=True)
    (root / first["front_file"]).rename(old)
    first["front_file"] = str(old.relative_to(root))
    second["back_file"] = "./" + first["front_file"]
    app.write_catalogue(root, [], rows)
    current = app.read_catalogue(root)
    row = current[1][0]
    before = (identity_drafts.records(root), old.read_bytes())
    with pytest.raises(app.ApiError, match="share a file") as caught:
        if route == "identity":
            api.update_card(cid, ROSE)
        elif route == "team":
            api.update_card(cid, dict(team="CINCINNATI"))
        elif route == "device":
            api.device_read_card(cid, ROSE | dict(read_by="Mac"))
        else:
            proof = dict(front="PETE ROSE", back="BILL BUTLER", number="320", sure=False, twin=False, warning="")
            reading = ROSE | dict(read_by="Mac", identify_note=match_evidence.DIFFERENT_NAMES, evidence=proof)
            body = dict(review_only=True, _version=activity.version(row), reading=reading, suggestions=[ROSE],
                        version=identity_drafts.version(root, row, {}))
            api.device_read_card(cid, body, library_key=dashboard.source(root)["key"])
    assert caught.value.status == 409 and app.read_catalogue(root) == current
    assert (identity_drafts.records(root), old.read_bytes()) == before
    api.update_card(cid, dict(note="Compare both backs before accepting"))
    assert app.read_catalogue(root)[1][0]["note"] == "Compare both backs before accepting"


@pytest.mark.parametrize("role", ["file", "original"])
def test_legacy_local_absolute_reference_protects_the_relative_owner(library, role):
    api, rows = library
    root = api.library
    first, second = rows
    path = (root / first["front_file"]).resolve()
    second["back_" + role] = str(path)
    app.write_catalogue(root, [], rows)
    before = path.read_bytes()
    assert activity.shared_images(root, rows) == {first["card_id"], second["card_id"]}
    with pytest.raises(app.ApiError, match="share a file"):
        api.rotate_card(first["card_id"], "front", 90)
    assert path.read_bytes() == before


def test_absolute_reference_outside_the_library_is_never_an_ownership_probe(library, monkeypatch):
    api, rows = library
    outside = api.library.parent / "elsewhere.jpg"
    rows[1]["back_file"] = str(outside)
    identity = activity._file_identity

    def inside(directory, name):
        assert (directory / name).is_relative_to(directory)
        return identity(directory, name)

    monkeypatch.setattr(activity, "_file_identity", inside)
    assert not activity.shared_images(api.library, rows)
