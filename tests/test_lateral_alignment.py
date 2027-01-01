"""Exercise real receipt, orientation and custody checks using artificial scanner rasters."""

import json
from threading import Lock
from types import SimpleNamespace

import pytest
from PIL import Image

from card_grading import (
    activity,
    capture,
    lateral_print,
    page_identity,
    rescan_center,
    scan_backing,
    scanner_evidence,
    scans,
)
from card_grading.app_settings import read_catalogue, write_catalogue
from test_lateral_print import original


def _capture(root, number, shifts, *, back_extra=None):
    source = root / f"source{number}"
    source.mkdir()
    row = dict(card_id=f"Box-{number:04d}", batch="Box", scanned_at=str(number), capture_source="scanner",
               year="1981", brand="FLEER", card_number="533", player="NOLAN RYAN", card_code="1981-FLEER-533-RYAN",
               card_size=scans.STANDARD, status="ok", sides=capture.SIDES_CHECKED, dpi="300")
    pages = []
    for i, (side, shift) in enumerate(zip(page_identity.SIDES, shifts, strict=True), 1):
        raw = original(seed=i * 169, shift=shift, dx=4 * number)
        jpeg = source / f"page_{i:04d}.jpg"
        tiff = jpeg.with_suffix(".tif")
        raw.save(jpeg, quality=100, subsampling=1)
        short = side == "back" and back_extra is not None
        extra = back_extra if short else 0
        trailing = 4 if short else 7
        retained = raw.height - extra
        with Image.open(jpeg) as decoded:
            decoded.crop((0, 0, raw.width, retained)).save(tiff, dpi=(300, 300))
            x = 273 + 4 * number
            crop = decoded.crop((x - 7, 6, x + 757, 1063 + trailing))
        pages.append(dict(page=i, side=side, transfer="JPEG", width=raw.width, expected_lines=retained,
                          received_lines=retained, jpeg_lines=raw.height, bytes=jpeg.stat().st_size,
                          sha256=scanner_evidence.digest(jpeg), tiff_sha256=scanner_evidence.digest(tiff)))
        scans.mark_edge(crop, "top")
        path = root / "images/Box" / (row["card_id"] + "_" + side + ".jpg")
        path.parent.mkdir(exist_ok=True, parents=True)
        crop.save(path, quality=95, dpi=(300, 300), comment=crop.info["comment"])
        row[side + "_file"] = str(path.relative_to(root))
        row[side + "_crop_sha256"] = scanner_evidence.digest(path)
        row[side + "_backing"] = json.dumps(dict(
            dpi=300, cut=False, raw=dict(leading=13, trailing=118 - extra, left=x, right=raw.width - x - 750),
            saved=dict.fromkeys(scan_backing.EDGES, 7) | {"trailing": trailing},
            shadows=[], overhang=dict(leading=0, trailing=0),
            ends={}, paired=True, paper_end=retained, retained=retained, extra=extra))
    scanner_evidence.atomic_json(source / "sane.json", dict(
        backend="epsonds-card-v1", mode="native", advertised_modes=["native"], overscan_requested=False,
        verified_window_px=[625, 0, 1296, 1181], verified_dpi=300, verified_color_bits=24,
        settings={"adf-crp": 0, "adf-skew": 0, "resolution": 300, "tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100},
        pages=pages))
    load = scanner_evidence.archive(source, root, {})
    assert load.supports_margins()
    row.update(load_id=load.key, source_digest=load.record["source_digest"],
               manifest_sha256=scanner_evidence.digest(load.pages[0].parent / "manifest.json"))
    for side, page in zip(page_identity.SIDES, load.pages, strict=True):
        row[side + "_original"] = str(page.relative_to(root))
        row[side + "_input_sha256"] = load.record["files"][page.name]
        row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
    return row


@pytest.fixture
def pair(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Comparing two saved transfers must not start the scanner")

    for name in ("find_scanner", "list_scanners", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)
    rows = [_capture(tmp_path, 1, (0, 0)), _capture(tmp_path, 2, (-9, 14))]
    write_catalogue(tmp_path, list(rows[0]), rows)
    return SimpleNamespace(lock=Lock(), library=tmp_path), read_catalogue(tmp_path)[1]


def _open(service, rows):
    return rescan_center.alignment(service, rows[1]["card_id"], rows[0]["card_id"])


def test_only_opened_alignment_reports_print_placement(pair, monkeypatch):
    service, rows = pair
    before = {p: scanner_evidence.file_stamp(p) for p in service.library.rglob("*") if p.is_file()}
    measure = lateral_print.compare_lateral_print

    def unlocked(*args, **kwargs):
        assert not service.lock.locked()
        return measure(*args, **kwargs)

    monkeypatch.setattr(lateral_print, "compare_lateral_print", unlocked)
    assert rescan_center._compare_sources(service.library, *rows) == {"half_turn": []}
    result = _open(service, rows)
    assert result["half_turn"] == []
    assert result["lateral_versions"] == {"target": activity.version(rows[0]), "scan": activity.version(rows[1])}
    for name, shift in (("front", -9), ("back", 14)):
        hint = result["lateral_print"][name]
        assert hint["offset_mm"] == pytest.approx(shift * 25.4 / 300, abs=.08)
        assert hint["range_mm"][0] <= hint["offset_mm"] <= hint["range_mm"][1]
    assert before == {p: scanner_evidence.file_stamp(p) for p in service.library.rglob("*") if p.is_file()}


def test_unverified_rows_never_reach_geometry(pair, monkeypatch):
    service, (target, scan) = pair
    monkeypatch.setattr(lateral_print, "compare_lateral_print", lambda *a: pytest.fail("Unsupported pair"))
    for change in ({"capture_source": "photo"}, {"protection": "manual"}, {"card_size": "mini"},
                   {"dpi": "72"}, {"read_warning": "Check"}, {"read_size": "mini"}, {"status": "needs_review"},
                   {"card_code": ""}, {"player": "MIKE RYAN"}, {"sides": ""}, {"capture_checks": "[null]"},
                   {"recovery_position": "1"}, {"load_id": target["load_id"]}, {"manifest_sha256": ""},
                   {"back_original": "../missing.tif"}, {"back_input_sha256": ""}, {"front_crop_sha256": ""},
                   {"back_backing": ""}, {"back_backing_sha256": ""}, {"read_media_sha256": "stale"}):
        rows = [target, scan | change]
        monkeypatch.setattr(rescan_center, "read_catalogue", lambda root, rows=rows: ([], rows))
        assert _open(service, rows) == {"half_turn": []}, change


@pytest.mark.parametrize("source", ["back_file", "front_original", "companion", "manifest", "driver", "protected"])
def test_missing_or_malformed_evidence_drops_both_hints(pair, source):
    service, rows = pair
    scan = rows[1]
    original = service.library / scan["back_original"]
    if source == "protected":
        marker = service.library / ".scan_requests/protected" / (scan["source_digest"] + ".json")
        marker.parent.mkdir(parents=True)
        scanner_evidence.atomic_json(marker, {"source_digest": scan["source_digest"], "protected": True})
    elif source in ("manifest", "driver"):
        name = "manifest.json" if source == "manifest" else "sane.json"
        path = original.with_name(name)
        path.write_text('{"pages":[],"pages":null}')
        # Also change the outer checksums. The readback must establish a real duplex receipt.
        manifest = original.with_name("manifest.json")
        if source == "driver":
            data = scanner_evidence.read_object(manifest)
            data["files"][name] = scanner_evidence.digest(path)
            scanner_evidence.atomic_json(manifest, data)
        scan["manifest_sha256"] = scanner_evidence.digest(manifest)
        write_catalogue(service.library, list(scan), rows)
    elif source == "companion":
        original.with_suffix(".jpg").unlink()
    else:
        (service.library / scan[source]).unlink()
    assert _open(service, rows) == rescan_center._compare_sources(service.library, *rows) == {"half_turn": []}


@pytest.mark.parametrize("change", ["catalogue", "library", "original", "companion", "driver", "crop"])
def test_change_after_measurement_withdraws_hint_even_when_bytes_restored(pair, monkeypatch, change):
    service, rows = pair
    scan = rows[1]
    measure = lateral_print.opened

    def race(*args):
        result = measure(*args)
        assert set(result) == {"front", "back"}
        if change == "library":
            service.library = service.library / "other"
        elif change == "catalogue":
            write_catalogue(service.library, list(scan), [rows[0] | {"status": "needs_review"}, scan])
        else:
            page = service.library / scan["back_original"]
            path = {"original": page, "companion": page.with_suffix(".jpg"),
                    "driver": page.with_name("sane.json"), "crop": service.library / scan["back_file"]}[change]
            replaced = path.with_name("changed")
            replaced.write_bytes(path.read_bytes())
            replaced.replace(path)
        return result

    monkeypatch.setattr(lateral_print, "opened", race)
    assert _open(service, rows) == {"half_turn": []}


def test_rotations_follow_the_target_and_ambiguous_faces_withdraw_both(pair):
    service, rows = pair
    base = _open(service, rows)["lateral_print"]

    def rotate(index, side, degrees):
        row = rows[index]
        path = service.library / row[side + "_file"]
        with Image.open(path) as image:
            image = scans.rotated_card(image, degrees)
        image.save(path, quality=95, dpi=(300, 300), comment=image.info["comment"])
        scanner_evidence.record_crop(service.library, row, side)
        write_catalogue(service.library, list(row), rows)
        return _open(service, rows)

    first = rotate(0, "front", 180)
    assert first["half_turn"] == ["front"]
    assert first["lateral_print"]["front"]["offset_mm"] == -base["front"]["offset_mm"]
    assert first["lateral_print"]["front"]["range_mm"] == [-x for x in base["front"]["range_mm"][::-1]]
    turned = rotate(1, "back", 180)
    assert turned["half_turn"] == ["front", "back"]
    assert turned["lateral_print"]["back"] == base["back"]
    assert rotate(0, "front", 90) == {"half_turn": ["back"]}


def test_inconclusive_print_is_not_a_supported_correspondence(pair, monkeypatch):
    service, rows = pair
    rescan_center._compare_sources(service.library, *rows)
    monkeypatch.setattr(lateral_print.rescan_print, "print_disagreement", lambda *a: None)
    assert _open(service, rows) == {"half_turn": []}


def test_resealed_wrong_companion_cannot_substitute_for_the_original_jpeg(pair):
    service, rows = pair
    scan = rows[1]
    page = service.library / scan["back_original"]
    companion = page.with_suffix(".jpg")
    companion.write_bytes((service.library / scan["front_original"]).with_suffix(".jpg").read_bytes())
    receipt = page.with_name("sane.json")
    data = scanner_evidence.read_object(receipt)
    data["pages"][1].update(sha256=scanner_evidence.digest(companion), bytes=companion.stat().st_size)
    scanner_evidence.atomic_json(receipt, data)
    manifest = page.with_name("manifest.json")
    outer = scanner_evidence.read_object(manifest)
    for changed in (receipt, companion):
        outer["files"][changed.name] = scanner_evidence.digest(changed)
    scanner_evidence.atomic_json(manifest, outer)
    scan["manifest_sha256"] = scanner_evidence.digest(manifest)
    write_catalogue(service.library, list(scan), rows)
    assert _open(service, rows) == {"half_turn": []}
