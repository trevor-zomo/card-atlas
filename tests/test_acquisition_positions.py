"""A historical feeder position is a reason to keep copies apart. No hardware or service calls."""
import json
import shutil

import pytest
from PIL import Image

from card_grading import activity, capture, catalogue, recovery_transfer
from card_grading import scanner_evidence as evidence
from card_grading.acquisition_positions import Position, resolve
from card_grading.recovery_source import inspect_pilot_source
from test_recovery_archive import _decision
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import pilot as pilot
from test_recovery_transfer import images as images


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A position check must not start a scanner or look for one")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


def _rows(load, *, record=True):
    root = load.pages[0].parent
    stride = 1 if load.record["settings"].get("single_sided") else 2
    rows = []
    for i in range(load.record["cards"]):
        row = dict(card_id=f"Stack-{i + 1:04d}", batch="Stack", scanned_at="2026-12-28T12:00:00",
                   load_id=load.key, manifest_sha256=evidence.digest(root / "manifest.json"),
                   capture_source="scanner", source_digest=load.record["source_digest"], position=i + 6)
        paths = load.pages[i * stride:(i + 1) * stride]
        for side, page in zip(("front", "back")[:len(paths)], paths, strict=True):
            row[side + "_original"] = page.relative_to(load.library).as_posix()
            row[side + "_input_sha256"] = load.record["files"][page.name]
        rows.append(row)
    if record:
        activity.added(load.library, rows)
    return rows


def _ordinary(library, *, single=False, key="a" * 32, record=True):
    folder = library / "Stack-20261228-120000-000001"
    folder.mkdir(parents=True)
    (library / ".scan_requests/loads").mkdir(parents=True)
    meta = evidence.start_acquisition(library, folder, dict(
        batch="Stack", spool=folder.name, load_id=key, dpi=300, single_sided=single, turned_sides=["front"]))
    for n in range(1, 5):
        Image.new("RGB", (47, 59), (n, 22, 4)).save(folder / f"page_{n:04d}.tif", dpi=(300, 300))
    evidence.record_transfer(library, folder, meta, sorted(folder.glob("*.tif")))
    load = evidence.archive(folder, library, {})
    return load.pages[0].parent, _rows(load, record=record)


def _resolve(library, *rows):
    result = resolve(library, iter(rows))
    return [result[row["card_id"]] for row in rows]


@pytest.mark.parametrize("single", [False, True])
def test_independent_local_passes_even_with_identical_pixels_and_a_numbered_folder(tmp_path, single):
    left, right, digital = (tmp_path / label for label in ("left", "right", "digital"))
    root, rows = _ordinary(left, single=single)
    _, second = _ordinary(right, single=single, key="b" * 32)
    before = _snapshot(left)
    positions = _resolve(left, *rows)
    assert [p.ordinal for p in positions] == list(range(1, len(rows) + 1))
    assert positions[0].feed_ids and len({p.feed_ids for p in positions}) == 1
    assert not positions[0].feed_ids.intersection(_resolve(right, second[0])[0].feed_ids)
    assert _resolve(left, rows[1] | {"batch": "Other", "position": 1}) == [positions[1]]
    assert _snapshot(left) == before

    folder = tmp_path / "TIFFs"
    folder.mkdir()
    for page in root.glob("*.tif"):
        shutil.copyfile(page, folder / page.name)
    numbered = _rows(evidence.archive(folder, digital, {"single_sided": single}))
    assert numbered[0]["source_digest"] == rows[0]["source_digest"]
    assert _resolve(digital, *numbered) == [Position()] * len(numbered)


def test_named_digital_pairs_and_photos_are_neutral_even_with_a_shared_load_key(tmp_path):
    row = dict(capture_source="scanner", load_id="5" * 32, folder_originals="yes", scan_pairing="named",
               front_original="originals/loads/Stack-0001_source_1.jpg")
    rows = [row | {"card_id": cid} for cid in ("Stack-0001", "Stack-0002")]
    rows.append(dict(card_id="Phone-0001", capture_source="photo"))
    assert _resolve(tmp_path, *rows) == [Position()] * 3
    assert not list(tmp_path.iterdir())


def test_original_order_survives_changed_faces_and_removed_rows(tmp_path):
    root, (a, b) = _ordinary(tmp_path)
    first, second = _resolve(tmp_path, a, b)
    swapped = a.copy()
    for field in ("original", "input_sha256"):
        swapped["front_" + field], swapped["back_" + field] = a["back_" + field], a["front_" + field]
    assert _resolve(tmp_path, swapped) == [first]
    raw = [a[s + "_input_sha256"] for s in ("front", "back")]
    prior = json.dumps([[digest, digest, "", "", True] for digest in raw])
    retaken = a | {"capture_source": "photo", "prior_pages": prior, "position": 8,
                   "front_original": "", "back_original": "", "front_input_sha256": "f" * 64,
                   "back_input_sha256": "d" * 64}
    assert _resolve(tmp_path, b, retaken) == [second, first]
    exchanged = a | {"front_original": b["front_original"], "front_input_sha256": b["front_input_sha256"]}
    assert _resolve(tmp_path, exchanged | {"prior_pages": prior}) == [first]
    assert _resolve(tmp_path, exchanged)[0].uncertain
    (root / "page_0001.tif").unlink()
    assert _resolve(tmp_path, retaken)[0].uncertain


def test_pre_activity_archive_uses_the_intact_pair_only(tmp_path):
    _, (a, b) = _ordinary(tmp_path, record=False)
    assert [p.ordinal for p in _resolve(tmp_path, b, a)] == [2, 1]
    assert _resolve(tmp_path, a | {"front_original": b["front_original"],
                                  "front_input_sha256": b["front_input_sha256"]})[0].uncertain
    assert _resolve(tmp_path, a | {"front_original": "", "back_original": ""})[0].uncertain


@pytest.mark.parametrize("name", ["acquisition.json", ".spool.json", "page_0004.tif", "manifest.json", "intent"])
def test_verify_load_once_and_invalidate_when_an_original_or_receipt_changes(tmp_path, name, monkeypatch):
    root, rows = _ordinary(tmp_path)
    calls = []
    original = evidence.acquisition_settings

    def check(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(evidence, "acquisition_settings", check)
    assert all(p.feed_ids for p in _resolve(tmp_path, *rows))
    assert len(calls) == 1
    path = evidence.intent_path(tmp_path, root.name) if name == "intent" else root / name
    path.write_bytes(b"!" * path.stat().st_size)
    assert _resolve(tmp_path, rows[0])[0].uncertain


def test_changed_publication_identity_or_order_never_supplies_an_ordinal(tmp_path):
    _, rows = _ordinary(tmp_path)
    for change in ({"source_digest": ""}, {"manifest_sha256": "a" * 64}, {"scanned_at": "yesterday"},
                   {"load_id": "../bad"}, {"recovery_position": "1"}, {"folder_originals": "yes"},
                   {"prior_pages": "not valid JSON"}):
        assert _resolve(tmp_path, rows[0] | change)[0].uncertain
    bad = dict(ids=[r["card_id"] for r in rows[::-1]], scanned_at=rows[0]["scanned_at"], load_id=rows[0]["load_id"])
    catalogue.commit_review(tmp_path, lambda db: db.execute(
        "UPDATE activity SET payload=? WHERE kind='add'", (json.dumps(bad),)))
    assert all(p.uncertain for p in _resolve(tmp_path, *rows))


def test_portable_pilot_and_readback_only_share_the_same_device_history(tmp_path, pilot):
    folder, meta = pilot
    evidence.record_transfer(tmp_path, folder, meta, sorted(folder.glob("*.tif")))
    original = evidence.archive(folder, tmp_path, {})
    portable = evidence.archive(original.pages[0].parent, tmp_path / "portable", {})
    raw = tmp_path / "readback-only"
    raw.mkdir()
    for file in folder.iterdir():
        if file.name.startswith("page_") or file.name in ("sane.json", "request.json"):
            shutil.copyfile(file, raw / file.name)
    readback = evidence.archive(raw, tmp_path / "readback", {})
    assert original.key != portable.key == readback.key
    for load in (original, portable, readback):
        assert load.supports_margins()
    local, moved, earlier = [_resolve(load.library, *_rows(load)) for load in (original, portable, readback)]
    assert local == moved
    assert [p.ordinal for p in earlier] == [1, 2, 3]
    assert local[0].feed_ids & earlier[1].feed_ids
    assert len({p.feed_ids for p in earlier}) == 1
    # A rewritten outer manifest cannot rescue a contradictory private page order.
    root = readback.pages[0].parent
    receipt = evidence.read_object(root / "sane.json")
    receipt["pages"][0]["side"] = "back"
    evidence.atomic_json(root / "sane.json", receipt)
    readback.record["files"]["sane.json"] = evidence.digest(root / "sane.json")
    evidence.atomic_json(root / "manifest.json", readback.record)
    assert all(p.uncertain for p in _resolve(readback.library, *_rows(readback, record=False)))


def test_stopped_pilot_uses_publication_before_and_after_complete_photo_replacement(tmp_path, pilot):
    selected = _short_source(tmp_path, pilot, fragment=True)
    decision = _decision(inspect_pilot_source(tmp_path, **selected))
    a, b = recovery_transfer.recover(tmp_path, **selected, decision=decision)
    x, y = _resolve(tmp_path, a, b)
    assert x.feed_ids == y.feed_ids and (x.ordinal, y.ordinal) == (1, 2)
    edited = b | {"front_original": "", "back_original": "", "capture_source": "photo", "position": 1}
    assert _resolve(tmp_path, edited) == [y]
    assert _resolve(tmp_path, edited | {"recovery_position": "1"})[0].uncertain
    evidence.intent_path(tmp_path, b["load_id"]).with_suffix(".recovery").unlink()
    assert _resolve(tmp_path, edited)[0].uncertain


def test_checksum_only_digital_transfer_is_neutral_even_when_a_working_face_is_missing(tmp_path):
    folder = tmp_path / "TIFFs"
    folder.mkdir()
    for n in range(1, 5):
        Image.new("RGB", (47, 59), (n, 22, 4)).save(folder / f"page_{n:04d}.tif", dpi=(300, 300))
    checksums = {page.name: {"sha256": evidence.digest(page)} for page in folder.glob("*.tif")}
    evidence.atomic_json(folder / "transfer.json", {"files": checksums})
    load = evidence.archive(folder, tmp_path / "digital", {})
    rows = _rows(load)
    for row in rows:
        row.update(front_original="", front_input_sha256="")
        assert _resolve(load.library, *rows) == [Position(), Position()]
    # Even with a replaced manifest digest, inconsistent checksums stay uncertain.
    root = load.pages[0].parent
    checksums["page_0001.tif"]["sha256"] = "f" * 64
    evidence.atomic_json(root / "transfer.json", {"files": checksums})
    load.record["files"]["transfer.json"] = evidence.digest(root / "transfer.json")
    evidence.atomic_json(root / "manifest.json", load.record)
    assert all(p.uncertain for p in _resolve(load.library, *_rows(load, record=False)))


def test_older_local_settings_require_matching_independent_intent(tmp_path):
    root, rows = _ordinary(tmp_path)
    manifest = evidence.read_object(root / "manifest.json")
    for name in (evidence.ACQUISITION, evidence.SPOOL_ORIGIN):
        (root / name).unlink()
        del manifest["files"][name]
    settings = {"single_sided": False, "dpi": 300, "turned_sides": ["front"]}
    intent = evidence.intent_path(tmp_path, root.name)
    evidence.atomic_json(intent, settings)
    evidence.atomic_json(root / "manifest.json", manifest | {"settings": settings})
    for row in rows:
        row["manifest_sha256"] = evidence.digest(root / "manifest.json")
    assert [p.ordinal for p in _resolve(tmp_path, *rows)] == [1, 2]
    evidence.atomic_json(intent, settings | {"dpi": 600})
    assert all(p.uncertain for p in _resolve(tmp_path, *rows))
    intent.unlink()
    assert all(p.uncertain for p in _resolve(tmp_path, *rows))


def test_a_driver_filename_and_copied_manifest_are_not_a_transfer(tmp_path):
    source, _ = _ordinary(tmp_path / "physical")
    library = tmp_path / "digital"
    folder = tmp_path / "folder"
    folder.mkdir()
    for image in source.glob("page_*.tif"):
        shutil.copyfile(image, folder / image.name)
    load = evidence.archive(folder, library, {})
    root = load.pages[0].parent
    evidence.atomic_json(root / "sane.json", {"backend": "epsonds-card-v1", "pages": [{}] * 4})
    load.record["files"]["sane.json"] = evidence.digest(root / "sane.json")
    evidence.atomic_json(root / "manifest.json", load.record)
    assert all(p.uncertain for p in _resolve(library, *_rows(load)))


def test_older_calibration_session_without_per_page_hashes_still_has_one_position(tmp_path):
    from test_calibration_trial_import import restored_pair

    source, library = tmp_path / "pass", tmp_path / "library"
    restored_pair(source, [-50, -50])
    load = evidence.archive(source, library, {})
    assert load.supports_margins() and "transfer.json" not in load.record["files"]
    row, = _rows(load, record=False)
    position, = _resolve(library, row)
    assert position.feed_ids and position.ordinal == 1 and not position.uncertain
    # Replacing the manifest as well cannot reconcile two different session IDs.
    root = load.pages[0].parent
    request = evidence.read_object(root / "request.json")
    evidence.atomic_json(root / "request.json", request | {"session": "f" * 32})
    load.record["files"]["request.json"] = evidence.digest(root / "request.json")
    evidence.atomic_json(root / "manifest.json", load.record)
    assert _resolve(library, *_rows(load, record=False))[0].uncertain
