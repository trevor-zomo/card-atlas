"""Decoded content can be shared only after checking each file's own receipt."""

import os

import pytest
from PIL import Image, PngImagePlugin

from card_grading import page_identity, protection, scanner_evidence


def _pairs(root):
    archive = root / "originals/Box"
    archive.mkdir(parents=True)
    rows = []
    for n in (1, 2):
        cid = f"Box-{n:04d}"
        row = dict(card_id=cid, batch="Box", load_id="b" * 32)
        for i, side in enumerate(("front", "back"), 1):
            path = archive / f"{cid}_source_{i}.png"
            Image.new("RGB", (41, 58), (i * 50, 121, 53)).save(path)
            row[side + "_file"] = f"images/Box/{cid}_{side}.jpg"
            row[side + "_original"] = path.relative_to(root).as_posix()
            row[side + "_input_sha256"] = scanner_evidence.digest(path)
        rows.append(row)
    return rows


def test_repeated_files_only_share_verified_decodes_inside_one_index(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    rows = _pairs(root)
    reads = []
    real = page_identity.raster

    def decode(image):
        reads.append(image.size)
        return real(image)

    monkeypatch.setattr(page_identity, "raster", decode)
    for count in (2, 4):
        # Clear the existing file-stamp cache. No cross-index content cache may supply a result.
        page_identity._pixels.cache_clear()
        index = page_identity._Index(root, rows)
        assert index.archived_pairs == {r["card_id"] for r in rows}
        assert len(reads) == count
    assert not any(page_identity.review(root, rows))


@pytest.mark.parametrize("change", ["wrong_bytes", "missing", "alias"])
def test_repeat_cannot_supply_the_receipt_for_an_invalid_peer(tmp_path, change):
    root = tmp_path.resolve()
    a, b = rows = _pairs(root)
    before = page_identity._Index(root, rows)
    assert before.archived_pairs == {a["card_id"], b["card_id"]}
    path = root / b["front_original"]
    saved, stamp = path.read_bytes(), path.stat()
    if change == "wrong_bytes":
        path.write_bytes(saved[:-1] + b"X")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    else:
        path.unlink()
        if change == "alias":
            path.symlink_to(root / a["front_original"])
    assert page_identity._Index(root, rows).archived_pairs == {a["card_id"]}
    path.unlink(missing_ok=True)
    path.write_bytes(saved)
    assert page_identity._Index(root, rows).archived_pairs == before.archived_pairs


def test_source_changed_after_resolution_cannot_use_a_successful_peer(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    a, b = rows = _pairs(root)
    resolve = page_identity._source

    def changing(library, row, side):
        found = resolve(library, row, side)
        if row is b and side == "back":
            Image.new("RGB", (41, 58), "gold").save(found)
        return found

    monkeypatch.setattr(page_identity, "_source", changing)
    assert page_identity._Index(root, rows).archived_pairs == {a["card_id"]}


def test_different_metadata_is_decoded_and_a_subsequent_edit_is_rechecked(tmp_path):
    root = tmp_path.resolve()
    a, b = rows = _pairs(root)
    a["protection"] = protection.MANUAL
    dest = root / b["front_original"]
    with Image.open(dest) as image:
        face = image.copy()
    tags = PngImagePlugin.PngInfo()
    tags.add_text("Description", "new wrapper")
    face.transpose(Image.Transpose.ROTATE_90).save(dest, pnginfo=tags)
    b["front_input_sha256"] = scanner_evidence.digest(dest)
    assert b["front_input_sha256"] != a["front_input_sha256"]
    assert page_identity.review(root, rows) == (set(), {b["card_id"]: a["card_id"]})
    face.putpixel((3, 8), (1, 2, 3))
    face.save(dest)
    b["front_input_sha256"] = scanner_evidence.digest(dest)
    # Only the back is still common, now with two different partners.
    assert page_identity.review(root, rows) == ({a["card_id"], b["card_id"]}, {b["card_id"]: a["card_id"]})
