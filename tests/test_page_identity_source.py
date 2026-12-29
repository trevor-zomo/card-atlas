"""Only an unchanged, independently verifiable original can identify a peer."""

import os

import pytest
from PIL import Image

from card_grading import capture, page_identity, scanner_evidence


@pytest.mark.parametrize("scanner", [True, False])
def test_source_rechecks_file_receipt_and_directory_without_a_catalogue_edit(tmp_path, monkeypatch, scanner):
    root = tmp_path.resolve()
    key = "a" * 32
    folder = root / scanner_evidence.ARCHIVES / key if scanner else root / "originals/A"
    folder.mkdir(parents=True)
    source = folder / ("page_0001.tif" if scanner else "A-0001_source_1.jpg")
    source.write_bytes(b"registered source")
    digest = scanner_evidence.digest(source)
    row = dict(batch="A", load_id=key, back_original=str(source.relative_to(root)), back_input_sha256=digest)
    manifest = folder / "manifest.json"
    if scanner:
        scanner_evidence.atomic_json(manifest, {"load_id": key, "files": {source.name: digest}})
    lookups = []
    original = capture.archived_source

    def lookup(*args):
        lookups.append(args[-1])
        return original(*args)

    monkeypatch.setattr(capture, "archived_source", lookup)
    assert page_identity._source(root, row, "back") == source
    assert page_identity._source(root, row, "back") == source
    assert len(lookups) == 1
    assert not page_identity._source(root, row | {"back_input_sha256": "d" * 64}, "back")
    changed = {"load_id": "f" * 32} if scanner else {"batch": "B"}
    assert not page_identity._source(root, row | changed, "back")

    for path in (source, manifest) if scanner else (source,):
        data, stamp = path.read_bytes(), path.stat()
        path.write_bytes(b"x" * len(data))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert not page_identity._source(root, row, "back")
        path.unlink()
        assert not page_identity._source(root, row, "back")
        path.write_bytes(data)
        assert page_identity._source(root, row, "back") == source

    moved = folder.rename(root / "moved")
    folder.symlink_to(moved, target_is_directory=True)
    assert not page_identity._source(root, row, "back")


def test_restoring_a_manifest_restores_the_partner_dispute_immediately(tmp_path):
    root = tmp_path.resolve()
    key = "a" * 32
    folder = root / scanner_evidence.ARCHIVES / key
    folder.mkdir(parents=True)
    source = folder / "page_0001.tif"
    face = Image.new("RGB", (29, 40), "navy")
    face.save(source)
    exported = root / "same.png"
    face.save(exported)
    digest = scanner_evidence.digest(source)
    manifest = folder / "manifest.json"
    scanner_evidence.atomic_json(manifest, {"load_id": key, "files": {source.name: digest}})
    a = dict(card_id="A", load_id=key, front_file="images/a.jpg", back_file="images/b.jpg",
             front_input_sha256="a" * 64, back_original=str(source.relative_to(root)), back_input_sha256=digest)
    other = scanner_evidence.digest(exported)
    b = dict(card_id="B", front_file="images/c.jpg", back_file="images/d.jpg", front_input_sha256="c" * 64,
             back_input_sha256=other, back_page_pixels=other + ":" + page_identity.pixels(exported))
    saved = manifest.read_bytes()
    assert page_identity.disputed(root, [a, b]) == {"A", "B"}
    manifest.unlink()
    assert not page_identity.disputed(root, [a, b])
    manifest.write_bytes(saved)
    assert page_identity.disputed(root, [a, b]) == {"A", "B"}
