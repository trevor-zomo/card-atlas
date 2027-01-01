"""Synthetic, offline interrupted-load evidence. No catalogue, scanner, server or publication."""
import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest

from card_grading import capture, recovery_archive
from card_grading import scanner_evidence as evidence
from card_grading.recovery_archive import RECOVERIES, archive_recovery, read_recovery, recovery_revision
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import images as images
from test_recovery_inventory import offline as offline
from test_recovery_inventory import pilot as pilot


@pytest.fixture(autouse=True)
def no_transaction(monkeypatch):
    from card_grading import catalogue

    def forbidden(*args, **kwargs):
        pytest.fail("No catalogue or media actions during archival review")

    for mod, names in ((catalogue, ("read_catalogue", "write_catalogue", "review_data")),
                       (capture, ("catalogue_lock", "recover_import")),
                       (evidence, ("publication", "confirm_publication", "recover_publication"))):
        for name in names:
            monkeypatch.setattr(mod, name, forbidden)


def _decision(source, statuses=("pair", "pair", "partial")):
    positions = []
    for number, status in enumerate(statuses, 1):
        item = dict(position=number, status=status, loose_card=True, reconciled=True, no_prior_association=True)
        if status == "pair":
            item.update(identity_matches=True, front_page=1 if number == 1 else 4,
                        front_rotation=180, back_rotation=90)
        positions.append(item)
    return {"version": 1, "load_id": source.load_id, "source_revision": recovery_revision(source),
            "expected_positions": source.expected_positions, "reconciled": True, "positions": positions}


@pytest.fixture
def review(tmp_path, pilot):
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, pilot, fragment=True))
    return source, _decision(source)


def _snapshot_originals(library):
    return _snapshot(library / capture.FAILED_SCANS_DIR), _snapshot(library / ".scan_requests")


@pytest.mark.parametrize("fragment", [False, True])
def test_one_immutable_package_keeps_the_original_receipts_and_every_byte(tmp_path, pilot, fragment):
    folder, meta = pilot
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, pilot, fragment=fragment))
    decision = _decision(source, ("pair", "pair", "partial" if fragment else "missing"))
    original = _snapshot_originals(tmp_path)
    proof = archive_recovery(tmp_path, source, decision)
    root = tmp_path / RECOVERIES / source.load_id
    record = evidence.read_object(root / "recovery.json")
    assert proof.digest == evidence.digest(root / "recovery.json")
    assert proof.review_only and proof.source_revision == recovery_revision(source)
    assert proof.expected_positions == 3 and proof.page_pairs == ((1, 2), (3, 4))
    assert proof.orientations == ((1, 180, 90), (4, 180, 90))
    assert record["decision"] == decision and record["version"] == 1 and record["review_only"] is True
    assert record["sealed"] == dict(source.sealed) and record["observed_fragments"] == dict(source.observed_fragments)
    assert not set(record["sealed"]).intersection(record["observed_fragments"])
    intent = evidence.intent_path(tmp_path, source.load_id)
    confirmation = evidence._request_path(tmp_path, meta["request_id"])
    files = {p.name: p for p in folder.iterdir()} | {"intent.json": intent, "confirmation.json": confirmation}
    assert {p.name for p in root.iterdir()} == {n + ".evidence" for n in files} | {"recovery.json"}
    for name, path in files.items():
        copy = root / (name + ".evidence")
        assert not copy.samefile(path) and path.read_bytes() == copy.read_bytes()
    saved = _snapshot(tmp_path)
    assert proof == archive_recovery(tmp_path, source, decision)
    assert proof == read_recovery(tmp_path, source.load_id, expected_digest=proof.digest)
    assert proof.verify_current(tmp_path) is None
    assert proof.original(4, "tif") == (root / "page_0004.tif.evidence").relative_to(tmp_path)
    assert proof.original(1, "jpg") == (root / "page_0001.jpg.evidence").relative_to(tmp_path)
    assert _snapshot_originals(tmp_path) == original and _snapshot(tmp_path) == saved

    # No normal archive, feeder inventory, actionable revision or removal proof was created.
    assert not (tmp_path / evidence.ARCHIVES).exists() and not (root / "manifest.json").exists()
    assert not evidence.numbered(list(root.iterdir()))
    assert not evidence.archived_page(proof.original(1, "tif"), proof.load_id)
    with pytest.raises(CaptureError):
        evidence._pages(root)
    with pytest.raises(CaptureError):
        evidence.verify_before_removal(folder, tmp_path, source.load_id)
    if fragment:
        with pytest.raises(CaptureError):
            evidence.saved_revision(tmp_path, folder, meta)
    assert evidence.saved_inventory(tmp_path, folder, meta) == ((5, 1, 0, 1) if fragment else (4, 0, 0, 2))
    assert _snapshot(tmp_path) == saved


def test_portable_archive_does_not_make_a_restored_source_current(tmp_path, review):
    source, decision = review
    proof = archive_recovery(tmp_path, source, decision)
    portable = tmp_path / "backup"
    package = RECOVERIES / source.load_id
    shutil.copytree(tmp_path / package, portable / package)
    before = _snapshot(portable)
    assert read_recovery(portable, source.load_id, expected_digest=proof.digest) == proof
    with pytest.raises(CaptureError):
        proof.verify_current(portable)
    assert before == _snapshot(portable)
    for folder in (capture.FAILED_SCANS_DIR, ".scan_requests"):
        shutil.copytree(tmp_path / folder, portable / folder)
    restored = inspect_pilot_source(portable, source.name, load_id=source.load_id)
    assert restored.sealed == source.sealed and restored.observed_fragments == source.observed_fragments
    assert recovery_revision(restored) != proof.source_revision
    with pytest.raises(CaptureError):
        proof.verify_current(portable)
    with pytest.raises(CaptureError):
        archive_recovery(portable, restored, _decision(restored))
    assert before.items() <= _snapshot(portable).items()


def test_back_first_tail_and_partial_tiff_keep_all_original_ordinals(tmp_path, pilot):
    folder, meta = pilot
    driver = evidence.read_object(folder / "sane.json")
    driver["pages"] = driver["pages"][:2] + [None, driver["pages"][3]]
    evidence.atomic_json(folder / "sane.json", driver)
    for file in folder.glob("page_000[56].*"):
        file.unlink()
    (folder / "page_0003.tif").rename(folder / "page_0003.tif.part")
    evidence.record_transfer(tmp_path, folder, meta, None)
    source = inspect_pilot_source(tmp_path, folder.name, load_id=meta["load_id"])
    proof = archive_recovery(tmp_path, source, _decision(source, ("pair", "partial", "missing")))
    assert proof.page_pairs == ((1, 2),)
    assert "page_0003.jpg" in dict(proof.sealed) and "page_0004.tif" in dict(proof.sealed)
    assert dict(proof.observed_fragments) == {"page_0003.tif.part": evidence.digest(folder / "page_0003.tif.part")}
    for page, extension in ((0, "tif"), (True, "tif"), (1.0, "tif"), (1, "png"), (2, "../"), (3, "jpg"), (4, "tif")):
        with pytest.raises(CaptureError):
            proof.original(page, extension)


@pytest.mark.parametrize("change", [
    "wrong_version", "wrong_load", "wrong_revision", "wrong_count", "unconfirmed", "no_tail", "shifted",
    "hole", "omitted", "swapped", "loose", "uncertain", "identity", "association", "wrong_page", "boolean_page",
    "rotation", "bool_rotation", "unknown", "duplicate", "missing", "promoted", "extra", "non_list", "non_dict",
])
def test_decision_requires_explicit_matching_pair_proof_and_remainder(tmp_path, review, change):
    source, decision = review
    positions = decision["positions"]
    first, _, tail = positions
    adjustments = {
        "wrong_version": (decision, "version", True), "wrong_load": (decision, "load_id", "b" * 32),
        "wrong_revision": (decision, "source_revision", "c" * 64), "wrong_count": (decision, "expected_positions", 3.0),
        "unconfirmed": (decision, "reconciled", 1), "no_tail": (decision, "positions", positions[:-1]),
        "shifted": (tail, "position", 4), "hole": (first, "status", "missing"),
        "swapped": (decision, "positions", list(reversed(positions))),
        "loose": (tail, "loose_card", False), "uncertain": (tail, "reconciled", False),
        "identity": (first, "identity_matches", 1), "association": (first, "no_prior_association", False),
        "wrong_page": (first, "front_page", 3), "boolean_page": (first, "front_page", True),
        "rotation": (first, "back_rotation", -90), "bool_rotation": (first, "front_rotation", False),
        "unknown": (tail, "comment", "fixture"), "duplicate": (tail, "position", 2),
        "missing": (tail, "status", "missing"),
        "promoted": (tail, "status", "pair"), "extra": (decision, "positions", positions + [tail]),
        "non_list": (decision, "positions", tuple(positions)), "non_dict": (decision, "positions", [first, None, tail]),
    }
    if change == "omitted":
        del first["front_rotation"]
    else:
        obj, key, value = adjustments[change]
        obj[key] = value
    before = _snapshot(tmp_path)
    with pytest.raises(CaptureError):
        archive_recovery(tmp_path, source, decision)
    assert _snapshot(tmp_path) == before and not (tmp_path / "originals").exists()


def _write_altered(path, data):
    # Model an external edit of a read-only package, not an application update.
    path.chmod(0o600)
    path.write_bytes(data)


@pytest.mark.parametrize("fault", [
    "intent", "confirmation", "acquisition", "origin", "driver", "request", "tiff", "jpeg", "partial", "fragment_name",
    "missing", "extra", "hardlink", "symlink", "linked_package", "duplicate_field", "review_only", "count", "version",
    "decision", "orientation", "pair", "unobserved", "owner", "unknown", "whitespace",
])
def test_reader_revalidates_all_evidence_and_never_replaces_a_conflict(tmp_path, review, fault):
    source, decision = review
    proof = archive_recovery(tmp_path, source, decision)
    root = tmp_path / RECOVERIES / proof.load_id
    partial = root / "page_0005.part.evidence"
    receipt = root / "recovery.json"
    record = evidence.read_object(receipt)
    files = {"intent": "intent.json", "confirmation": "confirmation.json", "acquisition": evidence.ACQUISITION,
             "origin": evidence.SPOOL_ORIGIN, "driver": "sane.json", "request": "request.json",
             "tiff": "page_0001.tif", "jpeg": "page_0002.jpg", "partial": "page_0005.part"}
    if fault in files:
        path = root / (files[fault] + ".evidence")
        _write_altered(path, path.read_bytes() + b" ")
    elif fault == "fragment_name":
        partial.rename(root / "page_0006.part.evidence")
    elif fault == "missing":
        partial.unlink()
    elif fault == "extra":
        (root / "manifest.json").touch()
    elif fault == "hardlink":
        (tmp_path / "also").hardlink_to(partial)
    elif fault == "symlink":
        moved = partial.rename(tmp_path / "external")
        partial.symlink_to(moved)
    elif fault == "linked_package":
        moved = root.rename(tmp_path / "relocated")
        root.symlink_to(moved, target_is_directory=True)
    elif fault == "duplicate_field":
        _write_altered(receipt, b'{"version":1,' + receipt.read_bytes()[1:])
    elif fault == "whitespace":
        _write_altered(receipt, receipt.read_bytes() + b"\n")
    else:
        if fault == "review_only":
            record["review_only"] = False
        if fault == "count":
            record["expected_positions"] = 2
        if fault == "version":
            record["version"] = True
        if fault == "decision":
            record["decision"]["positions"][1]["reconciled"] = False
        if fault == "orientation":
            record["decision"]["positions"][0]["front_page"] = 3
        if fault == "pair":
            record["page_pairs"][0] = [2, 1]
        if fault == "unobserved":
            record["sealed"].update(record.pop("observed_fragments"))
        if fault == "owner":
            record["ownership"].pop("intent.json")
        if fault == "unknown":
            record["comment"] = "unexpected"
        _write_altered(receipt, json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
    before = _snapshot(tmp_path)
    with pytest.raises(CaptureError):
        read_recovery(tmp_path, source.load_id)
    with pytest.raises(CaptureError):
        archive_recovery(tmp_path, source, decision)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("fault", ["rewrite", "replacement", "lost_ownership", "load_copy", "hole", "journal"])
def test_change_to_live_source_blocks_archive_and_replay(tmp_path, review, fault):
    source, decision = review
    folder = tmp_path / capture.FAILED_SCANS_DIR / source.name
    fragment = folder / "page_0005.part"
    if fault == "rewrite":
        fragment.write_bytes(b"x" * fragment.stat().st_size)
    if fault == "replacement":
        Path(shutil.copyfile(fragment, tmp_path / "next")).replace(fragment)
    if fault == "lost_ownership":
        (folder / evidence.ACQUISITION).unlink()
    if fault == "load_copy":
        shutil.copytree(folder, folder.with_name("duplicate"))
    if fault == "hole":
        (folder / "page_0002.jpg").unlink()
    if fault == "journal":
        evidence.intent_path(tmp_path, source.load_id).with_suffix(".media.json").touch()
    before = _snapshot(tmp_path)
    with pytest.raises(CaptureError):
        archive_recovery(tmp_path, source, decision)
    assert before == _snapshot(tmp_path) and not (tmp_path / "originals").exists()


@pytest.mark.parametrize("fault", ["copy", "source_change", "staged_change", "install", "lost_response", "empty_race"])
def test_interruption_or_race_never_replaces_or_completes_a_source(tmp_path, review, monkeypatch, fault):
    source, decision = review
    folder = tmp_path / capture.FAILED_SCANS_DIR / source.name
    original = _snapshot_originals(tmp_path)
    target = tmp_path / RECOVERIES / source.load_id
    copy, install = recovery_archive._copy, recovery_archive._install

    def copied(origin, dest, *, durable):
        copy(origin, dest, durable=durable)
        if not durable or origin.name != "page_0005.part":
            return
        if fault == "copy":
            raise OSError("disk full")
        if fault == "source_change":
            origin.write_bytes(b"late bytes")
        if fault == "staged_change":
            _write_altered(dest, b"truncated")

    def installed(stage, directory):
        if fault == "empty_race":
            directory.mkdir()
        if fault == "install":
            raise OSError("interrupted")
        install(stage, directory)
        if fault == "lost_response":
            raise OSError("lost response")

    with monkeypatch.context() as patch:
        patch.setattr(recovery_archive, "_copy", copied)
        patch.setattr(recovery_archive, "_install", installed)
        with pytest.raises(CaptureError):
            archive_recovery(tmp_path, source, decision)
    assert not list(target.parent.glob(".transfer-*"))
    if fault == "source_change":
        assert (folder / "page_0005.part").read_bytes() == b"late bytes"
    else:
        assert _snapshot_originals(tmp_path) == original
    if fault == "lost_response":
        existing = read_recovery(tmp_path, source.load_id)
        before = _snapshot(target)
        assert archive_recovery(tmp_path, source, decision) == existing and _snapshot(target) == before
    elif fault == "empty_race":
        assert target.is_dir() and not list(target.iterdir())
    else:
        assert not target.exists()


@pytest.mark.parametrize("different", [False, True])
def test_two_concurrent_physical_reviews_can_only_install_one_package(tmp_path, review, monkeypatch, different):
    source, decision = review
    other = _decision(source)
    if different:
        other["positions"][0]["front_rotation"] = 90
    barrier = Barrier(2, timeout=15)
    install = recovery_archive._install

    def simultaneous(*args):
        barrier.wait()
        install(*args)

    def attempt(answer):
        try:
            return archive_recovery(tmp_path, source, answer)
        except CaptureError:
            return None

    monkeypatch.setattr(recovery_archive, "_install", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(attempt, (decision, other)))
    proof = read_recovery(tmp_path, source.load_id)
    assert results.count(proof) == (1 if different else 2)
    assert results.count(None) == int(different)
    assert list((tmp_path / RECOVERIES).iterdir()) == [tmp_path / RECOVERIES / source.load_id]
    assert proof.verify_current(tmp_path) is None


def test_historical_digest_and_fresh_source_are_independent_guards(tmp_path, review):
    source, decision = review
    proof = archive_recovery(tmp_path, source, decision)
    path = tmp_path / RECOVERIES / source.load_id / "recovery.json"
    old = _snapshot(path.parent)
    decision["positions"][0]["front_page"] = 2
    with pytest.raises(CaptureError):
        archive_recovery(tmp_path, source, decision)
    assert old == _snapshot(path.parent)
    record = evidence.read_object(path)
    record["decision"] = decision
    data = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    _write_altered(path, data)
    # A syntactically valid substitute cannot be detected without the externally pinned digest.
    assert read_recovery(tmp_path, source.load_id).digest == hashlib.sha256(data).hexdigest() != proof.digest
    with pytest.raises(CaptureError):
        read_recovery(tmp_path, source.load_id, expected_digest=proof.digest)
    with pytest.raises(CaptureError):
        proof.verify_current(tmp_path)


def test_reread_fails_on_mutation_during_private_verification(tmp_path, review, monkeypatch):
    source, decision = review
    proof = archive_recovery(tmp_path, source, decision)
    original = tmp_path / proof.original(1, "tif")
    inspect = recovery_archive.inspect_pilot_source

    def changed(*args, **kwargs):
        result = inspect(*args, **kwargs)
        _write_altered(original, b"new bytes")
        return result

    monkeypatch.setattr(recovery_archive, "inspect_pilot_source", changed)
    with pytest.raises(CaptureError):
        read_recovery(tmp_path, proof.load_id, expected_digest=proof.digest)


def test_review_revision_includes_all_receipts_and_current_identity(tmp_path, review):
    source, decision = review
    for changed in (replace(source, name="renamed"), replace(source, load_id="b" * 32),
                    replace(source, expected_positions=5), replace(source, page_pairs=((1, 2),)),
                    replace(source, sealed=source.sealed[:-1]), replace(source, observed_fragments=())):
        assert recovery_revision(changed) != recovery_revision(source)
        with pytest.raises(CaptureError):
            archive_recovery(tmp_path, changed, decision)
    for bad_key in ("", False, "A" * 32, "../elsewhere", "a" * 31, "a\x00"):
        with pytest.raises(CaptureError):
            read_recovery(tmp_path, bad_key)
    assert not (tmp_path / RECOVERIES).exists()


@pytest.mark.parametrize("live", [False, True])
def test_guard_package_while_rechecking_the_live_source(tmp_path, review, monkeypatch, live):
    source, decision = review
    parent = tmp_path / RECOVERIES
    if live:
        proof = archive_recovery(tmp_path, source, decision)
    inspect = recovery_archive.inspect_pilot_source

    def altered(*args, **kwargs):
        result = inspect(*args, **kwargs)
        if args[0] == tmp_path:
            _write_altered(tmp_path / proof.original(1, "jpg"), b"changed during verification")
        return result

    def staged(*args):
        inspect_pilot_source(tmp_path, source.name, load_id=source.load_id)
        for folder in parent.glob(".transfer-*"):
            _write_altered(folder / "page_0001.jpg.evidence", b"changed during recheck")

    if live:
        monkeypatch.setattr(recovery_archive, "inspect_pilot_source", altered)
        with pytest.raises(CaptureError):
            proof.verify_current(tmp_path)
    else:
        monkeypatch.setattr(type(source), "verify_unchanged", staged)
        with pytest.raises(CaptureError):
            archive_recovery(tmp_path, source, decision)
        assert not list(parent.iterdir())


@pytest.mark.parametrize("field", ["closer_ids", "rescan_revision", "profile"])
def test_other_scan_actions_never_become_bulk_recovery_even_in_a_consistent_spool(tmp_path, images, field):
    folder = tmp_path / capture.FAILED_SCANS_DIR / "Review-20261228-120000-000001"
    shutil.copytree(images, folder)
    (tmp_path / ".scan_requests/loads").mkdir(parents=True)
    key = "test-confirmed-pilot"
    evidence.reserve_request(tmp_path, key, {"kind": "ff680w", "batch": "Review", "single_sided": False,
                                             "resolution": 600, "full_area": False, "pilot_cards": 3,
                                             "loose_confirmed": True, "flip": True, field: "another-action"})
    meta = evidence.start_acquisition(tmp_path, folder, {
        "batch": "Review", "spool": folder.name, "load_id": "b" * 32, "single_sided": False,
        "dpi": 600, "turned_sides": ["back"], "pilot_cards": 3, "request_id": key,
    })
    evidence.atomic_json(folder / "request.json", evidence.pilot_request(meta))
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, (folder, meta), fragment=True))
    before = _snapshot(tmp_path)
    with pytest.raises(CaptureError):
        archive_recovery(tmp_path, source, _decision(source))
    assert before == _snapshot(tmp_path)
