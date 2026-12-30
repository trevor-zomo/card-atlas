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
    identity_review,
    local_reader,
    measurement_review,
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


def _check(api, rows, route, monkeypatch, *, independent=False):
    root = api.library
    app.write_catalogue(root, [], rows)
    first, second = app.read_catalogue(root)[1]
    assert all(app_cards.intact_sources(root, row) for row in (first, second))
    original = (root / first["front_file"]).read_bytes()
    other = root / second["back_file"]
    kept = root / "originals" / Path(second["back_file"]).relative_to("images")
    owned = {other, kept} | {root / second[s + "_original"] for s in ("front", "back") if second.get(s + "_original")}
    before = {path: path.read_bytes() if path.exists() else None for path in owned}
    try:
        _change(api, first, route, monkeypatch)
    except (app.ApiError, capture.CaptureError, identify.IdentifyError):
        if independent:
            raise
    edited, untouched = app.read_catalogue(root)[1]
    if independent:
        assert (root / edited["front_file"]).read_bytes() != original
    changed = sorted(path.relative_to(root) for path, data in before.items()
                     if (path.read_bytes() if path.exists() else None) != data)
    assert not changed, f"Another card's files changed during {route}: {changed}"
    assert all(untouched[key] == second[key] for key in ("condition_grade", "back_file", "image_revision"))
    assert app_cards.intact_sources(root, untouched)
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("route", ["rotate", "swap", "photo", "device", "reader", "mac", "pending", "assess"])
@pytest.mark.parametrize("alias", ["same", "dot", "equal-bytes"])
def test_legacy_edit_keeps_other_row(library, monkeypatch, route, alias):
    api, rows = library
    first, second = rows
    if route == "pending":
        first.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=second["card_id"],
                     rescan_stamp="today")
    if route == "mac":
        sets.add_set(api.library, "1975", "Topps", ["Pete Rose #320|2.50|4|5"], "test")
    if alias == "equal-bytes":
        (api.library / second["back_file"]).write_bytes((api.library / first["front_file"]).read_bytes())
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
    saved_name = second["back_file"]
    second["back_file"] = "./" + first["front_file"]
    root = api.library
    app.write_catalogue(root, [], rows)
    both = {r["card_id"] for r in rows}
    assert evidence_checks.holds(root, rows, grading=True) == dict.fromkeys(both, "pair")
    assert evidence_checks.holds(root, rows, only={first["card_id"]}) == {first["card_id"]: "pair"}
    api.mac_reader = root / "stub"
    api.mac_reader_only = True
    state = api.state()
    assert not any(api.waiting(rows).values())
    assert {r["card_id"] for r in state["scan_repairs"] if r["reason"] == activity.SHARED_SCAN} == both
    flagged = next(i for i in state["identity_queue"]["items"] if i["card_id"] == first["card_id"])
    assert flagged["check_pair"] and not flagged["can_read"] and not flagged["can_read_local"]
    held = next(i for i in state["cards"] if i["card_id"] == second["card_id"])
    assert not held.get("grade") and not held.get("scan_grade")
    assert app.read_catalogue(root)[1][1]["condition_grade"] == "5"
    second["back_file"] = saved_name
    app.write_catalogue(root, [], rows)
    assert not activity.shared_images(root, rows)
    assert not evidence_checks.holds(root, rows, grading=True)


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
    original = scanner_evidence.file_stamp

    def record(path):
        nonlocal count
        count += 1
        return original(path)

    monkeypatch.setattr(scanner_evidence, "file_stamp", record)
    assert activity.shared_images(api.library, copies) == {row["card_id"] for row in copies}
    assert count <= 4 * len(copies)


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
    other["protection"] = protection.MANUAL
    other["back_" + field] = str(relative)
    app.write_catalogue(root, [], rows)
    try:
        if operation == "delete":
            api.delete_card(first["card_id"])
        elif operation == "rotate":
            api.rotate_card(first["card_id"], "front", 90)
        else:
            api.swap_card(first["card_id"])
    except app.ApiError as error:
        assert exists and error.status == 409 and operation != "delete"
    assert path.read_bytes() == before
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
