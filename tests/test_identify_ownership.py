"""Ownership, linked-peer, media-integrity, and retry safeguards for identify_library."""

from __future__ import annotations

import csv
import json
import os
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import (  # noqa: E402
    activity,
    app,
    capture,
    catalogue,
    duplicates,
    identify,
    identity_drafts,
    reader_images,
    repairs,
)
from test_repairs import encoded  # noqa: E402

FRONT = {"player": "STEVE NICOSIA", "team": "Pirates", "position": "CATCHER"}
BACK = {
    "player": "STEVE NICOSIA",
    "team": "PIRATES\u2014CATCHER",
    "card_number": "371",
    "year": "\u00a9 1981",
    "brand": "FLEER CORP., PHILA. PA",
}


def _make_face(seed: int, *, back: bool = False, rotation: int = 0) -> Image.Image:
    base = (110, 60, (40 + seed * 17) % 160) if back else (120, (40 + seed * 23) % 160, 40)
    image = Image.new("RGB", (750, 1050), base)
    image.paste((255, 255, 255), (0, 0, 60, 60))  # upright corner marker
    image.paste(((seed * 53) % 150, (seed * 97) % 150, 180), (120, 200, 220, 300))
    if rotation:
        image = image.rotate(rotation, expand=True)
    return image


def _same_size_jpeg(original_bytes: bytes, seed: int) -> bytes:
    """Create a valid distinct JPEG with the exact same byte length as ``original_bytes``."""
    import io

    image = _make_face(seed + 100, back=False, rotation=0)
    for quality in (85, 80, 75, 70, 60, 50, 40):
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=quality, dpi=(300, 300))
        data = buf.getvalue()
        if len(data) + 4 <= len(original_bytes):
            # Insert a valid JPEG COM (0xFFFE) segment right after SOI (0xFFD8) to match exact byte length.
            pad_total = len(original_bytes) - len(data)
            assert pad_total >= 4
            payload_len = pad_total - 4
            comment = b"\xff\xfe" + (payload_len + 2).to_bytes(2, "big") + (b"X" * payload_len)
            patched = data[:2] + comment + data[2:]
            assert len(patched) == len(original_bytes) and patched != original_bytes
            with Image.open(io.BytesIO(patched)) as check:
                check.load()
            return patched
    raise AssertionError("Could not build a smaller JPEG to pad to exact length")


def _overwrite_same_size(path: Path, seed: int) -> bytes:
    """Replace ``path`` in place with a distinct valid JPEG of identical byte length and mtime."""
    before_bytes = path.read_bytes()
    st = path.stat()
    replacement = _same_size_jpeg(before_bytes, seed)
    path.write_bytes(replacement)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert path.stat().st_size == st.st_size
    assert path.stat().st_mtime_ns == st.st_mtime_ns
    assert path.read_bytes() == replacement
    return replacement


def _forbid_hardware(monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected hardware, scanner, or network call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(
        app,
        "measured_row",
        lambda *args: dict(centering_worst="52", condition_grade="7", corners_seen="4", back_corners_seen="4"),
    )


def _fake_model(monkeypatch, *, upright_rotation: int = 0, on_ask=None, back_override=None, front_override=None):
    """Offline mock model matching test_identify.fake_model."""
    asked: list[str] = []

    def corner_is_white(image: Image.Image, rotation: int) -> bool:
        x, y = {0: (5, 5), 90: (5, -6), 180: (-6, -6), 270: (-6, 5)}[rotation]
        return image.getpixel((x % image.width, y % image.height))[0] > 200

    def ask(images, prompt, schema, url, model):
        asked.append(prompt)
        if on_ask is not None:
            on_ask(prompt, asked)
        if prompt in (identify.FRONT_UPRIGHT_PROMPT, identify.UPRIGHT_PROMPT):
            rotation = 0 if prompt == identify.FRONT_UPRIGHT_PROMPT else upright_rotation
            first, second = (corner_is_white(image, rotation) for image in images)
            return {"upright": "second" if second and not first else "first"}
        if prompt == identify.BACK_PROMPT:
            return dict(BACK) | (back_override or {})
        return dict(FRONT) | (front_override or {})

    monkeypatch.setattr(identify, "_ask", ask)
    return asked


def _make_legacy_library(tmp_path: Path, count: int = 4, *, batch: str = "Box1",
                         turns: dict[int, tuple[int, int]] | None = None) -> tuple[Path, list[dict]]:
    """Build a legacy library (no crop_sha256 / source_digest) so intact_sources alone cannot spot byte swaps."""
    root = tmp_path / "library"
    (root / "images" / batch).mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for i in range(1, count + 1):
        cid = f"{batch}-{i:04d}"
        rot_f, rot_b = (turns or {}).get(i, (0, 0))
        front_rel = f"images/{batch}/{cid}_front.jpg"
        back_rel = f"images/{batch}/{cid}_back.jpg"
        _make_face(i * 2, back=False, rotation=rot_f).save(root / front_rel, quality=95, dpi=(300, 300))
        _make_face(i * 2 + 1, back=True, rotation=rot_b).save(root / back_rel, quality=95, dpi=(300, 300))
        rows.append({
            "card_id": cid,
            "batch": batch,
            "position": str(i),
            "scanned_at": "2026-12-20T10:00:00",
            "status": "ok",
            "front_file": front_rel,
            "back_file": back_rel,
            "note": f"note-{cid}",
        })
    app.save_settings(root, {"auto": False, "notify": False})
    capture.write_catalogue(root / capture.CATALOGUE_FILE, list(rows[0]), rows)
    return root, rows


def _make_direct_library(tmp_path: Path, count: int = 2, *,
                         turns: dict[int, tuple[int, int]] | None = None) -> Path:
    root = tmp_path / "library"
    folder = tmp_path / "scans"
    folder.mkdir()
    for i in range(1, count + 1):
        rot_f, rot_b = (turns or {}).get(i, (0, 0))
        _make_face(i * 2, back=False, rotation=rot_f).save(folder / f"box_{i:04d}.jpg", dpi=(300, 300), quality=95)
        _make_face(i * 2 + 1, back=True, rotation=rot_b).save(folder / f"box_{i:04d}_b.jpg", dpi=(300, 300), quality=95)
    capture.import_cards(capture.pair_scans(list(folder.iterdir())), root, "box01", preserve_sides=True)
    app.save_settings(root, {"auto": False, "notify": False})
    return root


def _by_id(root: Path) -> dict[str, dict]:
    return {row["card_id"]: row for row in capture.read_catalogue(root / capture.CATALOGUE_FILE)[1]}


def _csv_by_id(root: Path) -> dict[str, dict]:
    with (root / capture.CATALOGUE_FILE).open(newline="", encoding="utf-8") as handle:
        return {row["card_id"]: row for row in csv.DictReader(handle)}


def _file_tree(root: Path) -> dict[Path, bytes]:
    return {
        p.relative_to(root): p.read_bytes()
        for folder in ("images", "originals")
        if (root / folder).exists()
        for p in (root / folder).rglob("*")
        if p.is_file() and not p.is_symlink()
    }


def _snapshot(root: Path):
    return (
        capture.read_catalogue(root / capture.CATALOGUE_FILE),
        catalogue._mirror_hash(root / capture.CATALOGUE_FILE),
        identity_drafts.records(root),
        _file_tree(root),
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


def _patch_at_mark_changed(monkeypatch, action):
    """Run ``action()`` inside SQLite commit preparation right before ``before_commit``."""
    original = catalogue._mark_changed
    fired: list[bool] = []

    def wrapped(conn):
        original(conn)
        if not fired:
            fired.append(True)
            action()

    monkeypatch.setattr(catalogue, "_mark_changed", wrapped)
    return fired


@pytest.mark.parametrize("turn_images", [True, False])
@pytest.mark.parametrize("topology", [
    "direct_rescan_shared",
    "direct_original_shared",
    "chain_leaf_shared",
    "sibling_rescan_shared",
    "cycle_shared",
    "dangling_chain_shared",
    "suspended_transfer_shared",
    "suspended_original_shared",
    "cross_box_chain_shared",
])
def test_confirmed_and_suspended_linked_peers_of_shared_images_are_held_while_unrelated_card_reads(
    tmp_path, monkeypatch, turn_images, topology
):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(
        tmp_path, count=6, turns={i: (180, 0) for i in range(1, 7)}
    )
    # Row 0..2: group; Row 3: outsider; Row 4: clean unrelated; Row 5: separate copy sharing with outsider (control).
    a, b, c, outsider, clean, sep_copy = rows
    outsider["batch"] = "Box3"

    if topology == "direct_rescan_shared":
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        outsider["back_file"] = b["front_file"]
        group = [a, b]
        extra = [c]
    elif topology == "direct_original_shared":
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        outsider["back_file"] = "./" + a["front_file"]
        group = [a, b]
        extra = [c]
    elif topology == "chain_leaf_shared":
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        c.update(duplicate=duplicates.RESCAN, same_as=b["card_id"])
        _inject_alias(root, c["front_file"], outsider["back_file"], "hardlink")
        group = [a, b, c]
        extra = []
    elif topology == "sibling_rescan_shared":
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        c.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        _inject_alias(root, b["front_file"], outsider["back_file"], "symlink")
        group = [a, b, c]
        extra = []
    elif topology == "cycle_shared":
        a.update(duplicate=duplicates.RESCAN, same_as=b["card_id"])
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        c.update(duplicate=duplicates.RESCAN, same_as=b["card_id"])
        outsider["back_file"] = c["front_file"]
        group = [a, b, c]
        extra = []
    elif topology == "dangling_chain_shared":
        b.update(duplicate=duplicates.RESCAN, same_as="Deleted-0001")
        c.update(duplicate=duplicates.RESCAN, same_as=b["card_id"])
        outsider["back_file"] = b["front_file"]
        group = [b, c]
        extra = [a]
    elif topology == "suspended_transfer_shared":
        moved = json.dumps([a["card_id"], [{"own_grade": "8"}]])
        b.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=a["card_id"], rescan_moved=moved)
        outsider["back_file"] = b["front_file"]
        group = [a, b]
        extra = [c]
    elif topology == "suspended_original_shared":
        moved = json.dumps([a["card_id"], [{"own_grade": "8"}]])
        b.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=a["card_id"], rescan_moved=moved)
        outsider["back_file"] = a["front_file"]
        group = [a, b]
        extra = [c]
    else:
        assert topology == "cross_box_chain_shared"
        b.update(duplicate=duplicates.RESCAN, same_as=a["card_id"])
        c.update(batch="Box2", duplicate=duplicates.RESCAN, same_as=b["card_id"])
        outsider["back_file"] = c["front_file"]
        group = [a, b, c]
        extra = []

    # Separate copy linked to clean must NOT block clean when sep_copy is healthy (and check equal-bytes control).
    sep_copy.update(duplicate=duplicates.COPY, same_as=clean["card_id"])
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)
    before_rows = _by_id(root)
    before_files = _file_tree(root)

    _fake_model(monkeypatch, upright_rotation=0)
    messages: list[str] = []
    batch = "Box1" if topology == "cross_box_chain_shared" else None
    read_rows, _ = identify.identify_library(
        root, batch=batch, turn_images=turn_images, workers=1, say=messages.append
    )
    read_ids = {r["card_id"] for r in read_rows}
    after_rows = _by_id(root)
    after_files = _file_tree(root)

    assert any(activity.SHARED_SCAN in m for m in messages)
    # Every member of the shared linked group (plus outsider) stays completely untouched.
    for row in (*group, outsider):
        cid = row["card_id"]
        assert cid not in read_ids
        assert after_rows[cid]["card_code"] == ""
        assert activity.version(after_rows[cid]) == activity.version(before_rows[cid])
        if Path(row["front_file"]) in before_files:
            assert after_files[Path(row["front_file"])] == before_files[Path(row["front_file"])]
        assert not (root / "originals" / Path(row["front_file"]).relative_to("images")).exists()

    # Unrelated clean card (and any extra independent cards) are read cleanly.
    assert clean["card_id"] in read_ids
    assert after_rows[clean["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    if turn_images:
        with Image.open(root / clean["front_file"]) as img:
            assert img.getpixel((5, 5))[0] > 200
    else:
        assert after_files[Path(clean["front_file"])] == before_files[Path(clean["front_file"])]
    for row in extra:
        assert row["card_id"] in read_ids


def test_shared_separate_copy_and_equal_bytes_independent_file_do_not_falsely_block_original(tmp_path, monkeypatch):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=4, turns={1: (180, 0), 4: (180, 0)})
    orig, copy_row, outsider, equal_bytes = rows
    # copy_row is a separate physical copy (duplicate="copy"), NOT a rescan; sharing it must not block orig.
    copy_row.update(duplicate=duplicates.COPY, same_as=orig["card_id"])
    outsider["back_file"] = copy_row["front_file"]
    # equal_bytes has distinct files with identical bytes to orig: negative control must NOT be blocked.
    (root / equal_bytes["front_file"]).write_bytes((root / orig["front_file"]).read_bytes())
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)

    _fake_model(monkeypatch, upright_rotation=0)
    read_rows, _ = identify.identify_library(root, workers=1)
    read_ids = {r["card_id"] for r in read_rows}
    after = _by_id(root)
    assert read_ids == {orig["card_id"], equal_bytes["card_id"]}
    assert after[orig["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    assert after[equal_bytes["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    assert after[copy_row["card_id"]]["card_code"] == ""
    assert after[outsider["card_id"]]["card_code"] == ""


def test_unrelated_identify_does_not_detach_or_mutate_preexisting_held_copy_group(tmp_path, monkeypatch):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=4)
    clean, orig, rescan, outsider = rows
    orig.update(
        card_code="1981-FLEER-371-NICOSIA", year="1981", brand="FLEER", card_number="371",
        player="STEVE NICOSIA", own_grade="8",
    )
    rescan.update(
        card_code="1981-FLEER-200-SEAVER", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVER", duplicate=duplicates.RESCAN, same_as=orig["card_id"],
        rescan_moved=json.dumps([orig["card_id"], [{"own_grade": "8"}]]),
    )
    outsider.update(
        card_code="1981-FLEER-1-AARON", year="1981", brand="FLEER", card_number="1",
        player="HANK AARON", back_file=rescan["front_file"],
    )
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)
    (root / identify.WATCHLIST_FILE).write_text("year,brand,card_number,player,reason\n,,,nicosia,watch\n")
    before = _by_id(root)

    _fake_model(monkeypatch, upright_rotation=0)
    read_rows, _ = identify.identify_library(root, workers=1, turn_images=False)
    assert [r["card_id"] for r in read_rows] == [clean["card_id"]]
    after = _by_id(root)
    assert after[clean["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    # Pre-existing shared linked group stays completely untouched (not detached, no same_as/alert rewritten).
    for cid in (orig["card_id"], rescan["card_id"], outsider["card_id"]):
        assert activity.version(after[cid]) == activity.version(before[cid])


@pytest.mark.parametrize("turn_images", [True, False])
@pytest.mark.parametrize("replaced_side", ["front", "back"])
def test_same_size_replacement_during_slow_read_blocks_commit_and_turn_while_unrelated_card_saves(
    tmp_path, monkeypatch, turn_images, replaced_side
):
    """Legacy cards have no crop_sha256; same-size replacement during slow read must still be rejected."""
    _forbid_hardware(monkeypatch)
    # Front needs 180° turn, Back needs 0° (tests both turning the replaced face and turning the OTHER face!).
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (180, 0)})
    target, clean = rows
    target_front_before = (root / target["front_file"]).read_bytes()
    target_back_before = (root / target["back_file"]).read_bytes()
    replaced_bytes: list[bytes] = []

    def on_ask(prompt, asked):
        # Replace target's image during the first card's reading.
        if prompt == identify.BACK_PROMPT and not replaced_bytes:
            path = root / target[f"{replaced_side}_file"]
            replaced_bytes.append(_overwrite_same_size(path, seed=77))

    _fake_model(monkeypatch, upright_rotation=0, on_ask=on_ask)
    read_rows, _ = identify.identify_library(root, turn_images=turn_images, workers=1)
    assert replaced_bytes
    after = _by_id(root)

    # Target was NOT committed, NOT turned, and NO originals created for it.
    assert target["card_id"] not in {r["card_id"] for r in read_rows}
    assert after[target["card_id"]]["card_code"] == ""
    assert after[target["card_id"]]["player"] == ""
    assert after[target["card_id"]]["identify_note"] == ""
    if replaced_side == "front":
        assert (root / target["front_file"]).read_bytes() == replaced_bytes[0]
        assert (root / target["back_file"]).read_bytes() == target_back_before
    else:
        assert (root / target["front_file"]).read_bytes() == target_front_before
        assert (root / target["back_file"]).read_bytes() == replaced_bytes[0]
    for side in ("front", "back"):
        assert not (root / "originals" / Path(target[f"{side}_file"]).relative_to("images")).exists()

    # Unrelated clean card still saved cleanly.
    assert clean["card_id"] in {r["card_id"] for r in read_rows}
    assert after[clean["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    if turn_images:
        with Image.open(root / clean["front_file"]) as img:
            assert img.getpixel((5, 5))[0] > 200


@pytest.mark.parametrize("action", ["repair_photo", "swap_sides"])
@pytest.mark.parametrize("turn_images", [True, False])
def test_concurrent_repair_or_swap_during_slow_read_blocks_stale_identity_and_preserves_edit(
    tmp_path, monkeypatch, action, turn_images
):
    """Repairs and swaps keep intact_sources() True, yet the old reading no longer represents the card."""
    _forbid_hardware(monkeypatch)
    root = _make_direct_library(tmp_path, count=2, turns={1: (180, 0), 2: (180, 0)})
    first, second = capture.read_catalogue(root / capture.CATALOGUE_FILE)[1]
    mutated: list[dict] = []

    with closing(app.CardApp(root, "", "")) as api:
        api._go_on = lambda: None
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}

        def on_ask(prompt, asked):
            if prompt == identify.BACK_PROMPT and not mutated:
                if action == "repair_photo":
                    detail = repairs.detail(api, first["card_id"])
                    req = dict(
                        card_id=first["card_id"], side="front", version=detail["card"]["version"],
                        photo=encoded(_make_face(99)),
                    )
                    shown = repairs.preview(api, req)
                    repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
                else:
                    api.swap_card(first["card_id"])
                mutated.append(_by_id(root)[first["card_id"]])
                mutated.append({
                    "front": (root / first["front_file"]).read_bytes(),
                    "back": (root / first["back_file"]).read_bytes(),
                })

        _fake_model(monkeypatch, upright_rotation=0, on_ask=on_ask)
        read_rows, _ = identify.identify_library(root, turn_images=turn_images, workers=1)

    assert mutated
    expected_row, expected_bytes = mutated
    after = _by_id(root)
    assert first["card_id"] not in {r["card_id"] for r in read_rows}
    assert after[first["card_id"]]["card_code"] == ""
    assert after[first["card_id"]]["identify_note"] == ""
    assert activity.version(after[first["card_id"]]) == activity.version(expected_row)
    assert (root / first["front_file"]).read_bytes() == expected_bytes["front"]
    assert (root / first["back_file"]).read_bytes() == expected_bytes["back"]
    # Unrelated second card still succeeded.
    assert second["card_id"] in {r["card_id"] for r in read_rows}
    assert after[second["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"


@pytest.mark.parametrize("mode", ["single_turn_with_other_turn", "double_turn_and_undo_second", "undo_prior_turn"])
def test_concurrent_legitimate_owner_turns_via_activity_are_preserved(tmp_path, monkeypatch, mode):
    _forbid_hardware(monkeypatch)
    # Front upside down (180), back sideways (270 -> needs 90 CCW, i.e., upright_rotation=0).
    root = _make_direct_library(tmp_path, count=1, turns={1: (180, 90)})
    (row,) = capture.read_catalogue(root / capture.CATALOGUE_FILE)[1]
    cid = row["card_id"]

    with closing(app.CardApp(root, "", "")) as api:
        api._go_on = lambda: None
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}
        prior_receipt = None
        if mode == "undo_prior_turn":
            prior_receipt = api.rotate_card(cid, "front", 180)
            # Now front is upright; during reading owner will undo that turn back to 180.

        acted: list[bytes] = []

        def on_ask(prompt, asked):
            if prompt == identify.FRONT_PROMPT and not acted:
                if mode == "single_turn_with_other_turn":
                    api.rotate_card(cid, "front", 180)
                elif mode == "double_turn_and_undo_second":
                    api.rotate_card(cid, "front", 180)
                    r2 = api.rotate_card(cid, "front", 90)
                    activity.undo(api, {"id": r2["activity_id"]})
                else:
                    assert prior_receipt is not None
                    activity.undo(api, {"id": prior_receipt["activity_id"]})
                acted.append((root / row["front_file"]).read_bytes())

        _fake_model(monkeypatch, upright_rotation=0, on_ask=on_ask)
        read_rows, _ = identify.identify_library(root, workers=1)

    assert acted
    assert [r["card_id"] for r in read_rows] == [cid]
    after = _by_id(root)[cid]
    assert after["card_code"] == "1981-FLEER-371-NICOSIA"
    # Front was left exactly as the owner's activity turn left it (not turned a second time).
    assert (root / row["front_file"]).read_bytes() == acted[0]
    # Back (untouched by owner) WAS turned upright by identify_library!
    with Image.open(root / row["back_file"]) as back_img:
        assert back_img.getpixel((5, 5))[0] > 200


@pytest.mark.parametrize("tamper", ["replay_undone_turn_bytes", "owner_turn_then_replace"])
def test_unverified_or_replayed_turn_bytes_are_rejected(tmp_path, monkeypatch, tamper):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=1, turns={1: (180, 0)})
    (row,) = rows
    cid = row["card_id"]
    front_path = root / row["front_file"]

    with closing(app.CardApp(root, "", "")) as api:
        api._go_on = lambda: None
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}
        old_turned_bytes = b""
        if tamper == "replay_undone_turn_bytes":
            r1 = api.rotate_card(cid, "front", 180)
            old_turned_bytes = front_path.read_bytes()
            activity.undo(api, {"id": r1["activity_id"]})
            assert front_path.read_bytes() != old_turned_bytes

        done: list[bytes] = []

        def on_ask(prompt, asked):
            if prompt == identify.BACK_PROMPT and not done:
                if tamper == "replay_undone_turn_bytes":
                    front_path.write_bytes(old_turned_bytes)
                    done.append(old_turned_bytes)
                else:
                    api.rotate_card(cid, "front", 180)
                    done.append(_overwrite_same_size(front_path, seed=88))

        _fake_model(monkeypatch, upright_rotation=0, on_ask=on_ask)
        read_rows, _ = identify.identify_library(root, workers=1)

    assert done
    assert read_rows == []
    assert not _by_id(root)[cid].get("card_code")
    assert front_path.read_bytes() == done[0]


@pytest.mark.parametrize("turn_images", [True, False])
@pytest.mark.parametrize("kind", [
    "direct_hardlink",
    "direct_symlink",
    "linked_rescan_hardlink",
    "linked_rescan_detaching_hardlink",
    "linked_rescan_replacement",
    "linked_rescan_detaching_replacement",
    "suspended_peer_hardlink",
    "external_hardlink",
    "late_same_size_replacement",
])
def test_late_alias_or_replacement_before_commit_rolls_back_turns_and_no_turn_paths(
    tmp_path, monkeypatch, turn_images, kind
):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=3, turns={1: (180, 0), 2: (0, 0), 3: (0, 0)})
    orig, peer, bystander = rows
    orig["note"] = "keep-owner-note"

    if kind in ("linked_rescan_hardlink", "linked_rescan_replacement"):
        peer.update(duplicate=duplicates.RESCAN, same_as=orig["card_id"], read_by=identify.BY_HAND)
        bystander.update(read_by=identify.BY_HAND)
    elif kind in ("linked_rescan_detaching_hardlink", "linked_rescan_detaching_replacement"):
        # Orig had old SEAVER code; reading NICOSIA will detach peer right before commit!
        orig.update(card_code="1981-FLEER-200-SEAVER", year="1981", brand="FLEER", card_number="200",
                    player="TOM SEAVER")
        peer.update(card_code="1981-FLEER-200-SEAVER", year="1981", brand="FLEER", card_number="200",
                    player="TOM SEAVER", duplicate=duplicates.RESCAN, same_as=orig["card_id"],
                    read_by=identify.BY_HAND)
        bystander.update(read_by=identify.BY_HAND)
    elif kind == "suspended_peer_hardlink":
        moved = json.dumps([orig["card_id"], [{"own_grade": "8"}]])
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=orig["card_id"],
                    rescan_moved=moved, read_by=identify.BY_HAND)
        bystander.update(read_by=identify.BY_HAND)
    else:
        peer.update(read_by=identify.BY_HAND)
        bystander.update(read_by=identify.BY_HAND)

    # Pre-existing original on bystander (must remain preserved), none on orig (must be rolled back).
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)
    before = _snapshot(root)
    orig_front_before = (root / orig["front_file"]).read_bytes()
    orig_back_before = (root / orig["back_file"]).read_bytes()
    outside = tmp_path / "outside_hardlink.jpg"
    replaced: list[bytes] = []

    def inject():
        if kind == "direct_hardlink":
            _inject_alias(root, orig["front_file"], bystander["back_file"], "hardlink")
        elif kind == "direct_symlink":
            _inject_alias(root, orig["front_file"], bystander["back_file"], "symlink")
        elif kind in ("linked_rescan_hardlink", "linked_rescan_detaching_hardlink", "suspended_peer_hardlink"):
            _inject_alias(root, peer["front_file"], bystander["back_file"], "hardlink")
        elif kind in ("linked_rescan_replacement", "linked_rescan_detaching_replacement"):
            replaced.append(_overwrite_same_size(root / peer["back_file"], seed=92))
        elif kind == "external_hardlink":
            os.link(root / orig["front_file"], outside)
        else:
            assert kind == "late_same_size_replacement"
            replaced.append(_overwrite_same_size(root / orig["back_file"], seed=91))

    fired = _patch_at_mark_changed(monkeypatch, inject)
    _fake_model(monkeypatch, upright_rotation=0)

    redo = kind in ("linked_rescan_detaching_hardlink", "linked_rescan_detaching_replacement")
    with pytest.raises(app.ApiError) as caught:
        identify.identify_library(root, redo=redo, turn_images=turn_images, workers=1)

    assert fired and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    assert not catalogue.review_data(root, "SELECT digest FROM activity_images")
    after = _snapshot(root)
    assert after[:3] == before[:3]
    # On turns path, orig's front was turned then restored to its exact pre-save bytes; no originals left behind!
    assert (root / orig["front_file"]).read_bytes() == orig_front_before
    if kind == "late_same_size_replacement":
        assert (root / orig["back_file"]).read_bytes() == replaced[0]
    else:
        assert (root / orig["back_file"]).read_bytes() == orig_back_before
    if kind in ("linked_rescan_replacement", "linked_rescan_detaching_replacement"):
        assert (root / peer["back_file"]).read_bytes() == replaced[0]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


@pytest.mark.parametrize("attack", ["hardlink", "symlink_other", "symlink_self", "same_size_replace"])
def test_pre_turn_alias_or_replacement_during_keep_original_prevents_overwriting_target(
    tmp_path, monkeypatch, attack
):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (0, 0)})
    first, second = rows
    second["read_by"] = identify.BY_HAND
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)
    before = _snapshot(root)
    first_front_before = (root / first["front_file"]).read_bytes()
    second_back_before = (root / second["back_file"]).read_bytes()
    real_write = activity.write_image
    injected: list[bytes] = []

    def change_after_archiving(path, data, **kwargs):
        real_write(path, data, **kwargs)
        if path.is_relative_to(root / capture.ORIGINALS_DIR) and not injected:
            if attack == "hardlink":
                _inject_alias(root, first["front_file"], second["back_file"], "hardlink")
                injected.append(first_front_before)
            elif attack == "symlink_other":
                _inject_alias(root, first["front_file"], second["back_file"], "symlink")
                injected.append(first_front_before)
            elif attack == "symlink_self":
                (root / second["back_file"]).write_bytes(first_front_before)
                _inject_alias(root, second["back_file"], first["front_file"], "symlink")
                injected.append(first_front_before)
            else:
                injected.append(_overwrite_same_size(root / first["front_file"], seed=66))

    monkeypatch.setattr(activity, "write_image", change_after_archiving)
    _fake_model(monkeypatch, upright_rotation=0)

    with pytest.raises(app.ApiError) as caught:
        identify.identify_library(root, turn_images=True, workers=1)

    assert injected
    assert _snapshot(root)[:3] == before[:3]
    if attack in ("hardlink", "symlink_other"):
        assert caught.value.status == 409 and "share a file" in str(caught.value)
        assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
        assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]
        assert (root / first["front_file"]).read_bytes() == first_front_before
        assert (root / second["back_file"]).read_bytes() == first_front_before
        assert second_back_before != first_front_before
    elif attack == "symlink_self":
        assert caught.value.status in (400, 409)
        assert (root / second["back_file"]).read_bytes() == first_front_before
    else:
        assert caught.value.status == 409
        assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
        assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]
        # Original file was NOT rotated over the replacement (recovery restores pre-save front bytes).
        assert (root / first["front_file"]).read_bytes() == first_front_before


def test_late_alias_on_unrelated_cards_does_not_block_clean_card_commit(tmp_path, monkeypatch):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=3, turns={1: (180, 0)})
    target, other_a, other_b = rows
    other_a["read_by"] = identify.BY_HAND
    other_b["read_by"] = identify.BY_HAND
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)

    fired = _patch_at_mark_changed(
        monkeypatch, lambda: _inject_alias(root, other_a["front_file"], other_b["back_file"], "hardlink")
    )
    _fake_model(monkeypatch, upright_rotation=0)
    read_rows, _ = identify.identify_library(root, turn_images=True, workers=1)

    assert fired
    assert [r["card_id"] for r in read_rows] == [target["card_id"]]
    assert _by_id(root)[target["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"


@pytest.mark.parametrize("error_kind", ["late_alias", "turn_oserror"])
def test_mid_run_save_error_does_not_retry_stale_pending_in_finally(tmp_path, monkeypatch, error_kind):
    """When save(pending) fails at SAVE_EVERY, finally must NOT retry the failed pending batch."""
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (180, 0)})
    first, second = rows
    before = _snapshot(root)
    monkeypatch.setattr(identify, "SAVE_EVERY", 1)
    _fake_model(monkeypatch, upright_rotation=0)

    attempts = 0
    if error_kind == "late_alias":
        real_commit = catalogue.commit_review

        def fail_once(library, review, cat=None, *, publishing=False, before_commit=None):
            nonlocal attempts
            if cat is None:
                return real_commit(library, review, cat, publishing=publishing, before_commit=before_commit)
            attempts += 1

            def wrapped_before():
                if attempts == 1:
                    _inject_alias(root, first["front_file"], second["back_file"], "hardlink")
                if before_commit is not None:
                    before_commit()

            return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

        monkeypatch.setattr(catalogue, "commit_review", fail_once)
        expected_exc = app.ApiError
    else:
        real_turn = reader_images.turn_verified

        def turn_fail_once(library, file, rotation, *proof):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("transient disk error")
            return real_turn(library, file, rotation, *proof)

        monkeypatch.setattr(reader_images, "turn_verified", turn_fail_once)
        expected_exc = identify.IdentifyError

    with pytest.raises(expected_exc):
        identify.identify_library(root, turn_images=True, workers=1)

    # Exactly ONE attempt — finally must NOT have retried stale pending!
    assert attempts == 1
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    after = _snapshot(root)
    assert after[:3] == before[:3]
    assert (root / first["front_file"]).read_bytes() == before[3][Path(first["front_file"])]
    assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]


@pytest.mark.parametrize("continuous", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_catalogue_changed_retry_uses_unmutated_results_and_preserves_same_size_csv_edit(
    tmp_path, monkeypatch, continuous
):
    """A same-size/same-mtime external cards.csv edit at commit must not be overwritten or lose clean reads."""
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (180, 0)})
    first, second = rows
    first["note"] = "owner-note-00"
    second["note"] = "owner-note-00"
    capture.write_catalogue(root / capture.CATALOGUE_FILE, list(first), rows)
    mirror = root / capture.CATALOGUE_FILE

    edits = 0

    def edit_csv_same_size():
        nonlocal edits
        if continuous or not edits:
            data = mirror.read_bytes()
            st = mirror.stat()
            old_token = f"owner-note-{edits:02d}".encode()
            edits += 1
            new_token = f"owner-note-{edits:02d}".encode()
            assert len(old_token) == len(new_token)
            assert data.count(old_token) == 2
            updated = data.replace(old_token, new_token)
            mirror.write_bytes(updated)
            os.utime(mirror, ns=(st.st_atime_ns, st.st_mtime_ns))

    real_commit = catalogue.commit_review

    def commit_with_sheet_edit(library, review, cat=None, *, publishing=False, before_commit=None):
        if cat is None:
            return real_commit(library, review, cat, publishing=publishing, before_commit=before_commit)

        def wrapped_before():
            edit_csv_same_size()
            if before_commit is not None:
                before_commit()

        return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

    monkeypatch.setattr(catalogue, "commit_review", commit_with_sheet_edit)
    _fake_model(monkeypatch, upright_rotation=0)

    if continuous:
        with pytest.raises(catalogue.CatalogueChanged):
            identify.identify_library(root, turn_images=True, workers=1)
        assert edits >= 2
        saved = _csv_by_id(root)
        assert not saved[first["card_id"]].get("card_code")
        assert saved[first["card_id"]]["note"] == f"owner-note-{edits:02d}"
        assert not [p for p in (root / "originals").rglob("*") if p.is_file() or p.is_symlink()]
    else:
        read_rows, _ = identify.identify_library(root, turn_images=True, workers=1)
        assert edits == 1
        assert {r["card_id"] for r in read_rows} == {first["card_id"], second["card_id"]}
        saved = _by_id(root)
        assert saved[first["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
        assert saved[first["card_id"]]["note"] == "owner-note-01"
        assert saved[second["card_id"]]["note"] == "owner-note-01"
        for row in (first, second):
            with Image.open(root / row["front_file"]) as img:
                assert img.getpixel((5, 5))[0] > 200
            # Pre-turn original was preserved cleanly after retry (turned once, not twice!).
            orig_copy = root / "originals" / Path(row["front_file"]).relative_to("images")
            assert orig_copy.is_file()
            with Image.open(orig_copy) as orig_img:
                assert orig_img.getpixel((5, 5))[0] < 200


@pytest.mark.parametrize("peer_kind", ["confirmed_rescan", "suspended_transfer"])
@pytest.mark.parametrize("turn_images", [True, False])
def test_mid_read_linked_alias_and_hand_edit_preserve_owner_edits_while_unrelated_card_reads(
    tmp_path, monkeypatch, peer_kind, turn_images
):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(
        tmp_path, count=5, turns={1: (180, 0), 2: (0, 0), 3: (180, 0), 4: (180, 0), 5: (0, 0)}
    )
    orig, peer, hand_card, clean_note_card, outsider = rows
    if peer_kind == "confirmed_rescan":
        peer.update(duplicate=duplicates.RESCAN, same_as=orig["card_id"], read_by=identify.BY_HAND)
    else:
        moved = json.dumps([orig["card_id"], [{"own_grade": "8"}]])
        peer.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=orig["card_id"],
                    rescan_moved=moved, read_by=identify.BY_HAND)
    outsider["read_by"] = identify.BY_HAND
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)
    orig_front_before = (root / orig["front_file"]).read_bytes()
    hand_front_before = (root / hand_card["front_file"]).read_bytes()
    acted: list[bool] = []

    with closing(app.CardApp(root, "", "")) as api:
        api._go_on = lambda: None
        api.reader_state = lambda **kw: {"reachable": False}
        api.grader_state = lambda **kw: {"reachable": False}

        def on_ask(prompt, asked):
            if prompt == identify.BACK_PROMPT and not acted:
                acted.append(True)
                # Peer of orig becomes hardlinked to outsider mid-read.
                _inject_alias(root, peer["front_file"], outsider["back_file"], "hardlink")
                # hand_card is edited by hand mid-read.
                api.update_card(hand_card["card_id"], {"player": "TOM SEAVER"})
                # clean_note_card gets a non-identity owner note edit mid-read.
                api.update_card(clean_note_card["card_id"], {"note": "kept-owner-note"})

        _fake_model(monkeypatch, upright_rotation=0, on_ask=on_ask)
        read_rows, _ = identify.identify_library(root, turn_images=turn_images, workers=1)

    assert acted
    after = _by_id(root)
    assert [r["card_id"] for r in read_rows] == [clean_note_card["card_id"]]
    # orig and its newly aliased linked peer stay untouched.
    assert after[orig["card_id"]]["card_code"] == ""
    assert (root / orig["front_file"]).read_bytes() == orig_front_before
    assert not (root / "originals" / Path(orig["front_file"]).relative_to("images")).exists()
    # hand_card keeps its hand edit and unturned image.
    assert after[hand_card["card_id"]]["player"] == "TOM SEAVER"
    assert after[hand_card["card_id"]]["read_by"] == identify.BY_HAND
    assert (root / hand_card["front_file"]).read_bytes() == hand_front_before
    # clean_note_card succeeded and kept owner note edit.
    assert after[clean_note_card["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    assert after[clean_note_card["card_id"]]["note"] == "kept-owner-note"


def test_preexisting_original_file_is_preserved_on_late_rollback(tmp_path, monkeypatch):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (0, 0)})
    first, second = rows
    second["read_by"] = identify.BY_HAND
    cols = list(dict.fromkeys([k for r in rows for k in r]))
    capture.write_catalogue(root / capture.CATALOGUE_FILE, cols, rows)

    # Pre-existing original copy with distinct bytes (e.g. from an earlier scan/edit).
    orig_copy = root / "originals" / Path(first["front_file"]).relative_to("images")
    orig_copy.parent.mkdir(parents=True, exist_ok=True)
    _make_face(55, back=False, rotation=90).save(orig_copy, quality=95, dpi=(300, 300))
    orig_bytes = orig_copy.read_bytes()
    working_before = (root / first["front_file"]).read_bytes()
    assert orig_bytes != working_before

    fired = _patch_at_mark_changed(
        monkeypatch, lambda: _inject_alias(root, first["front_file"], second["back_file"], "hardlink")
    )
    _fake_model(monkeypatch, upright_rotation=0)

    with pytest.raises(app.ApiError, match="share a file") as caught:
        identify.identify_library(root, turn_images=True, workers=1)

    assert fired and caught.value.status == 409
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    assert orig_copy.read_bytes() == orig_bytes
    assert (root / first["front_file"]).read_bytes() == working_before
    assert not _by_id(root)[first["card_id"]].get("card_code")


@pytest.mark.usefixtures("csv_mirror")
def test_catalogue_changed_retry_respects_concurrent_hand_edit_without_stale_mutation(tmp_path, monkeypatch):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=2, turns={1: (180, 0), 2: (180, 0)})
    first, second = rows
    first_front_before = (root / first["front_file"]).read_bytes()
    second_front_before = (root / second["front_file"]).read_bytes()
    mirror = root / capture.CATALOGUE_FILE
    edited = False

    def spreadsheet_edit():
        nonlocal edited
        if edited:
            return
        edited = True
        with mirror.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = list(reader.fieldnames or [])
            sheet = list(reader)
        for col in ("player", "card_code", "read_by"):
            if col not in fields:
                fields.append(col)
        sheet[0]["note"] = "sheet-note-1"
        sheet[1]["player"] = "CUSTOM HAND"
        sheet[1]["card_code"] = "1981-FLEER-999-HAND"
        sheet[1]["read_by"] = identify.BY_HAND
        with mirror.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, restval="")
            writer.writeheader()
            writer.writerows(sheet)

    real_commit = catalogue.commit_review

    def commit_once_stale(library, review, cat=None, *, publishing=False, before_commit=None):
        if cat is None:
            return real_commit(library, review, cat, publishing=publishing, before_commit=before_commit)

        def wrapped_before():
            spreadsheet_edit()
            if before_commit is not None:
                before_commit()

        return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

    monkeypatch.setattr(catalogue, "commit_review", commit_once_stale)
    _fake_model(monkeypatch, upright_rotation=0)

    read_rows, _ = identify.identify_library(root, turn_images=True, workers=1)
    assert edited
    assert [r["card_id"] for r in read_rows] == [first["card_id"]]
    after = _by_id(root)
    assert after[first["card_id"]]["card_code"] == "1981-FLEER-371-NICOSIA"
    assert after[first["card_id"]]["note"] == "sheet-note-1"
    assert (root / first["front_file"]).read_bytes() != first_front_before
    # Card 2 was marked read_by="hand" in the spreadsheet edit before retry -> untouched & unturned!
    assert after[second["card_id"]]["player"] == "CUSTOM HAND"
    assert after[second["card_id"]]["read_by"] == identify.BY_HAND
    assert (root / second["front_file"]).read_bytes() == second_front_before
    assert not (root / "originals" / Path(second["front_file"]).relative_to("images")).exists()
