"""A verified crop can only match a full raster with the same two dimensions."""

import os

import pytest
from PIL import Image

from card_grading import page_identity, protection, scanner_evidence


def _pair(root, number):
    cid = f"Box-{number:04d}"
    row = dict(card_id=cid, batch="Box", load_id="a" * 32, capture_source="photo", scan_pairing="direct")
    for count, side in enumerate(("front", "back"), 1):
        original = root / "originals/Box" / f"{cid}_source_{count}.png"
        crop = root / "images/Box" / f"{cid}_{side}.jpg"
        original.parent.mkdir(parents=True, exist_ok=True)
        crop.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (133, 198), (number, count, 243)).save(original)
        face = Image.new("RGB", (63, 94), (number * 35, count * 75, 95))
        face.paste("ivory", (3, 9, 29, 36))
        tags = Image.Exif()
        tags[274] = 6
        face.save(crop, exif=tags, comment=b"local note")
        row[side + "_original"] = original.relative_to(root).as_posix()
        row[side + "_input_sha256"] = scanner_evidence.digest(original)
        row[side + "_file"] = crop.relative_to(root).as_posix()
        row[side + "_crop_sha256"] = scanner_evidence.digest(crop)
    return row


def _review(root, rows):
    result = page_identity.review(root, rows)
    # The general-purpose index still needs every crop for incoming pages and repairs.
    reference = page_identity._Index(root, rows)
    assert result == (page_identity.disputed(root, rows, index=reference),
                      protection.shared(root, rows, index=reference))
    return result


def _decoded(monkeypatch):
    decoded = []
    real = page_identity.raster

    def record(image):
        decoded.append(image.format)
        return real(image)

    monkeypatch.setattr(page_identity, "raster", record)
    return decoded


def test_review_avoids_disjoint_jpeg_decodes_only_while_all_sources_are_known(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    row = _pair(root, 1)
    decoded = _decoded(monkeypatch)
    assert not any(page_identity.review(root, [row]))
    assert decoded == ["PNG", "PNG"]

    # An older missing original has no independently established raster dimensions.
    legacy = row | {"back_original": ""}
    assert not any(page_identity.review(root, [legacy]))
    assert decoded.count("JPEG") == 2


@pytest.mark.parametrize("quarter_turn", range(4))
def test_protected_crop_as_new_original_still_disputes_a_rewrapped_image(tmp_path, quarter_turn):
    root = tmp_path.resolve()
    owner, other = _pair(root, 1), _pair(root, 2)
    owner["protection"] = protection.MANUAL
    assert not any(page_identity.review(root, [owner, other]))
    crop, new_source = root / owner["front_file"], root / other["back_original"]
    with Image.open(crop) as image:
        image.convert("RGB").rotate(quarter_turn * 90, expand=True).save(new_source)
    other["back_input_sha256"] = scanner_evidence.digest(new_source)
    rows = [owner, other]
    assert owner["front_crop_sha256"] != other["back_input_sha256"]
    expected = ({other["card_id"]}, {other["card_id"]: owner["card_id"]})
    assert _review(root, rows) == expected

    # Even with an unchanged catalogue a replaced crop cannot lend its old identity.
    saved, stamp = crop.read_bytes(), crop.stat()
    crop.write_bytes(saved.replace(b"local note", b"other note"))
    os.utime(crop, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert not scanner_evidence.intact_crop(root, owner, "front")
    assert not any(_review(root, rows))
    crop.write_bytes(saved)
    assert _review(root, rows) == expected

    # A legitimate strictly different sample at the same dimensions removes that dispute.
    with Image.open(new_source) as source:
        changed = source.copy()
    changed.putpixel((7, 7), (1, 3, 5))
    changed.save(new_source)
    other["back_input_sha256"] = scanner_evidence.digest(new_source)
    assert not any(_review(root, rows))


def test_unsealed_pair_still_compares_working_images_to_one_another(tmp_path):
    root = tmp_path.resolve()
    first, second = _pair(root, 1), _pair(root, 2)
    first.pop("front_crop_sha256")
    (root / first["front_file"]).write_bytes((root / second["front_file"]).read_bytes())
    assert _review(root, [first, second]) == ({first["card_id"]}, {})


def test_screening_a_library_cannot_hide_a_later_submission_of_a_working_image(tmp_path):
    root = tmp_path.resolve()
    first = _pair(root, 1)
    assert not any(page_identity.review(root, [first]))
    crop = root / first["back_file"]
    key = page_identity.pixels(crop)
    raw = scanner_evidence.digest(crop)
    assert page_identity.conflicts(root, [(raw, "b" * 64)], [first], {raw: key}) == {0}
    assert page_identity._crop(root, first, "back") == key


def test_a_protected_crop_can_match_a_second_crop_even_when_neither_matches_a_source(tmp_path):
    root = tmp_path.resolve()
    owner, other, third = _pair(root, 1), _pair(root, 2), _pair(root, 3)
    owner["protection"] = protection.MANUAL
    rows = [owner, other, third]
    assert _review(root, rows) == (set(), {})
    source, target = root / owner["front_file"], root / other["back_file"]
    target.write_bytes(source.read_bytes())
    # A broken receipt cannot lend a new page identity.
    assert _review(root, rows) == (set(), {})
    other["back_crop_sha256"] = scanner_evidence.digest(target)
    assert _review(root, rows) == (set(), {other["card_id"]: owner["card_id"]})
    assert protection.mark_repeats(root, rows, {owner["card_id"]}) == {other["card_id"]}
    assert other["protected_input_sha256"] == other["back_input_sha256"]
    assert not protection.held(third)
