"""Keep a saved calibration result tied to its original pages and inspection files."""

from __future__ import annotations

import hashlib
import io
import json
import re
from functools import lru_cache
from pathlib import Path

import cv2
from PIL import Image, ImageChops

from card_grading import capture, card_driver, scanner_evidence

VERSION = "evidence_version"
FILES = re.compile(r"(?:page_00(0[1-9]|1\d|20)\.(?:tif|jpg)|(?:crop_([1-9]|1\d|20)\.jpg)"
                   r"|(?:raw|saved)_([1-9]|1\d|20)\.png|report\.json)")
CHANGED = "The saved calibration files changed. Keep the originals and check the capture before another pass."


def inventory(folder: Path) -> tuple[int, int, int]:
    """The retained shorter TIFF is the same scanner side, even in a failed diagnostic."""
    assigned, incomplete, unassigned = scanner_evidence.page_inventory(folder)
    for old in folder.glob("page_*.tif.original"):
        if not old.is_file() or not re.fullmatch(r"page_00(?:0[1-9]|1\d|20)\.tif\.original", old.name):
            continue
        current = old.with_suffix("")
        # A transfer can outlive the repaired TIFF. Its JPEG or partial stream
        # already accounts for the corresponding side and its incomplete state.
        if any(current.with_suffix(ext).is_file() for ext in (".tif", ".jpg", ".tif.part", ".jpg.part", ".part")):
            assigned -= 1
        else:
            incomplete += 1
    return assigned, incomplete, unassigned


def valid_dimensions(value) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(type(v) is int and v > 0 for v in value)


def render(path: Path, image: Image.Image, face: dict, *, replay: bool, **options) -> bytes:
    """Bind the encoded inspection to its measurement before any progress callback can run."""
    stream = io.BytesIO()
    image.save(stream, format="JPEG" if path.suffix == ".jpg" else "PNG", **options)
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    face.setdefault("inspection_sha256", {})[path.name] = digest
    if replay:
        if not scanner_evidence.matches(path, digest):
            raise capture.CaptureError(CHANGED)
    else:
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise capture.CaptureError(CHANGED)
        path.write_bytes(data)
    return data


def measured_crop(path: Path, face: dict) -> bytes:
    """Inspect only the same JPEG bytes that supplied the saved margins."""
    if not scanner_evidence.file_stamp(path):
        raise capture.CaptureError(CHANGED)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != face["inspection_sha256"][path.name]:
        raise capture.CaptureError(CHANGED)
    return data


def _required(pages: list[dict]) -> set[str]:
    expected = set()
    for face in pages:
        n = face["number"]
        if "raw" in face:
            expected.add(f"raw_{n}.png")
        if "saved" in face:
            expected.add(f"saved_{n}.png")
        if "saved" in face or face.get("protection"):
            expected.add(f"crop_{n}.jpg")
    return expected


def _inspections(files: dict) -> set[str]:
    return {name for name in files if name.startswith(("crop_", "raw_", "saved_"))}


def _snapshot(folder: Path, *, inputs: bool, preserved: frozenset[str] = frozenset()) -> dict[str, tuple]:
    """Record the whole set as well as individual file identities. Ignore private notes."""
    result = {}
    for path in folder.iterdir():
        name = path.name
        if name not in ("request.json", "sane.json") and name not in preserved:
            if not FILES.fullmatch(name):
                # A stopped packet or extra image with data is still evidence.
                # Empty, out-of-range placeholders cannot represent a page.
                label = name.lower().lstrip(".")
                if (label.endswith((".part", ".tmp", ".raw")) or label == "sane.json.original" or (
                        (label.startswith("page_") or path.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff"))
                        and (not (stamp := scanner_evidence.file_stamp(path)) or stamp[2]))):
                    raise capture.CaptureError(CHANGED)
                continue
            if name == "report.json" or (inputs and not name.startswith("page_")):
                continue
        stamp = scanner_evidence.file_stamp(path)
        if not stamp or not stamp[2]:
            raise capture.CaptureError(CHANGED)
        result[name] = stamp
    return result


def before_measurement(folder: Path, report: dict) -> dict[str, tuple]:
    """New passes record their evidence version in both the request and report."""
    if VERSION not in report:
        return {}
    inputs = _snapshot(folder, inputs=True)
    request = scanner_evidence.read_object(folder / "request.json")
    if (inputs != _snapshot(folder, inputs=False) or (folder / "report.json").exists()
            or type(request.get(VERSION)) is not int or request.get(VERSION) != 1
            or any(request.get(key) != report.get(key)
            for key in ("session", "id", "edge", "profile", "card_count", "feed", "flipped", "device", "dpi"))):
        raise capture.CaptureError(CHANGED)
    return inputs


def _checksum(report: dict, files: dict) -> str:
    readings = {k: v for k, v in report.items() if k != "evidence"}
    encoded = json.dumps([readings, files], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def record(folder: Path, report: dict, before: dict[str, tuple], rendered: dict[str, str]) -> None:
    """Reject a transfer that changed during analysis. Never rewrite the originals."""
    if not before:
        return
    try:
        stamps = _snapshot(folder, inputs=False)
        if ((folder / "report.json").exists() or before != _snapshot(folder, inputs=True)
                or rendered.keys() != _required(report["pages"])
                or stamps.keys() != before.keys() | rendered.keys()):
            raise capture.CaptureError(CHANGED)
        files = {name: scanner_evidence.digest(folder / name) for name in sorted(stamps)}
        if any(files[name] != digest for name, digest in rendered.items()):
            raise capture.CaptureError(CHANGED)
        if (stamps != _snapshot(folder, inputs=False)
                or scanner_evidence.page_inventory(folder) != (len(report["pages"]), 0, 0)):
            raise capture.CaptureError(CHANGED)
    except OSError as exc:
        raise capture.CaptureError(CHANGED) from exc
    # This statement is itself covered by the checksum. Earlier v1 writers could seal
    # an already-substituted crop, so readers replay those passes before trusting them.
    report["inspection_bound"] = True
    report["evidence"] = {"sha256": _checksum(report, files), "files": files}


@lru_cache(maxsize=1024)
def _jpeg_matches(jpeg: Path, page: Path, stamps: tuple) -> bool:
    """Old transfers may have no hashes. Their TIFF must still decode to the JPEG's actual prefix."""
    if max(s[2] for s in stamps) > card_driver.MAX_BYTES:
        return False
    with Image.open(jpeg, formats=["JPEG"]) as raw, Image.open(page, formats=["TIFF"]) as saved:
        return (raw.mode == saved.mode == "RGB" and saved.n_frames == 1
                and saved.width == raw.width and saved.height <= raw.height
                and ImageChops.difference(saved, raw.crop((0, 0, *saved.size))).getbbox() is None)


@lru_cache(maxsize=512)
def _replay(folder: Path, position: int, dpi: int, stamps: tuple, optional: tuple) -> bytes:
    """Replay on file identity changes only. Keep a digest, never images or mutable results."""
    from card_grading import calibration

    return _readings(calibration.analyse_pair(folder, dpi, position, replay=True), optional)


def _bands(face: dict) -> dict:
    # The older zero-width controls sampled a different colour curve. No band was detected,
    # and compatible() never compares those samples. Preserve every positive band measurement.
    return {edge: data if data["width"] else {k: v for k, v in data.items() if k != "curve"}
            for edge, data in face.get("bands", {}).items()}


def _readings(pages: list[dict], optional: tuple) -> bytes:
    # Session ordering and manual notes changed over time. Only compare measured quantities.
    fields = ("number", "pixels", "status", "feed", "raw", "saved", "tight_mm", "saved_mm", "margins_mm",
              "flagged", "end", "skew_deg", "side", "size", "corners", "reasons", "excluded_edge",
              "fingerprint", "rotated", "protection")
    measurements = [[_bands(p), *[p.get(key) for key in fields + extra]]
                    for p, extra in zip(pages, optional, strict=True)]
    return hashlib.sha256(json.dumps(measurements, sort_keys=True, allow_nan=False).encode()).digest()


def _consistent(folder: Path, report: dict, stamps: dict) -> bool:
    """These reports predate manifests. Do not mint one from whatever files happen to remain."""
    pages = report["pages"]
    if _inspections(stamps) != _required(pages):
        return False
    if not any("status" in face for face in pages):
        return not report.get("usable") and not report.get("summary")
    if len(pages) not in (2, 20) or report.get("dpi") not in (300, 600):
        return False
    for offset in range(0, len(pages), 2):
        pair = pages[offset:offset + 2]
        if any(not valid_dimensions(p.get("pixels")) for p in pair):
            return False
        # A past failure with neither measured face nor output files can only document a failed attempt.
        if not report.get("usable") and all(p.get("status") == "unknown" and not p.get("raw")
                                            and not p.get("fingerprint") and not p.get("corners") for p in pair):
            continue
        names = _required(pair) | {f"page_{n:04d}.tif" for n in (offset + 1, offset + 2)}
        inputs = tuple((name, stamps[name]) for name in sorted(names))
        # Validate newer diagnostic fields wherever recorded. Old passes predate the fields.
        extras = ("surround", "corner_views", "skew_span_mm", "fit_overhang_px", "shadows", "outer_ink")
        optional = tuple(tuple(k for k in extras if k in face) for face in pair)
        if _readings(pair, optional) != _replay(folder, offset // 2 + 1, report["dpi"], inputs, optional):
            return False
    return True


def _same_transfer(jpeg: Path, full: Path, initial: Path, info: dict) -> bool:
    """A diagnostic may display only actual decoded rows, including the exact original short page."""
    if any((not (stamp := scanner_evidence.file_stamp(path)) or stamp[2] > card_driver.MAX_BYTES
            or not scanner_evidence.matches(path, info[key])) for path, key in (
            (jpeg, "jpeg_sha256"), (full, "tiff_sha256"), (initial, "initial_tiff_sha256"))):
        return False
    with jpeg.open("rb") as stream:
        card_driver.check_jpeg_stream(stream.read(card_driver.MAX_BYTES + 1))
    with (Image.open(jpeg, formats=["JPEG"]) as raw, Image.open(full, formats=["TIFF"]) as current,
          Image.open(initial, formats=["TIFF"]) as old):
        return (old.mode == current.mode == raw.mode == "RGB" and old.n_frames == current.n_frames == 1
                and raw.size == current.size == (info["width"], info["received_lines"])
                and old.size == (raw.width, info["initial_lines"]) and old.height < raw.height
                and ImageChops.difference(current, raw).getbbox() is None
                and ImageChops.difference(old, raw.crop((0, 0, *old.size))).getbbox() is None)


def _preserved_pages(folder: Path, report: dict, driver: dict) -> frozenset[str]:
    """Retained pre-repair TIFFs are historical evidence, never additional feeder pages."""
    previous = [dict(page) for page in driver.get("pages", [])]
    kept = set()
    for i, info in enumerate(previous, 1):
        if not info.keys() & {"initial_tiff_sha256", "initial_lines"}:
            continue
        codes = report.get("trial_top_codes")
        stem = folder / f"page_{i:04d}"
        short = stem.with_suffix(".tif.original")
        if (driver.get("compact_window") is not True or report.get("dpi") != 600
                or not isinstance(codes, list) or len(codes) != 2 or any(type(v) is not int for v in codes)
                or not -118 <= codes[0] < 0 or codes[0] != codes[1] or info.get("transfer") != "JPEG"
                or not all(type(info[k]) is int and info[k] > 0 for k in (
                    "width", "initial_lines", "expected_lines", "received_lines", "backing_checked_from"))
                or info["backing_checked_from"] >= info["received_lines"]
                or info["initial_lines"] != info["expected_lines"] or info.get("card_crosses_paper_end") is not True
                or info["backing_checked_from"] != info["initial_lines"] + round(-codes[0] * report["dpi"] / 1000)
                or not _same_transfer(stem.with_suffix(".jpg"), stem.with_suffix(".tif"), short, info)):
            raise capture.CaptureError(CHANGED)
        kept.add(short.name)
        del info["backing_checked_from"], info["card_crosses_paper_end"]
        info.update(received_lines=info.pop("initial_lines"), tiff_sha256=info.pop("initial_tiff_sha256"))
    if kept:
        if scanner_evidence.read_object(folder / "sane.json.original") != driver | {"pages": previous}:
            raise capture.CaptureError(CHANGED)
        kept.add("sane.json.original")
    return frozenset(kept)


def _legacy_files(folder: Path, report: dict) -> bool:
    request = folder / "request.json"
    if request.is_symlink():
        return False
    if request.exists():
        original = scanner_evidence.read_object(request)
        # Older versions could regroup a session, detect the feed axis or
        # correct a flipped stack. Compare invariant acquisition fields.
        if VERSION in original or any(original[k] != report.get(k) for k in (
                "id", "device", "profile", "card_count", "captured", "dpi", "edge", "capture_options",
                "driver_crop_requested", "crop_margin_mm", "reference") if k in original):
            return False
        if ("trial_top_codes" in original or "trial_top_codes" in report or "restored_top_codes" in report
                or (folder / "restored.json").exists()):
            codes = report.get("trial_top_codes")
            restored = scanner_evidence.read_object(folder / "restored.json")
            if (any(not isinstance(pair, list) or len(pair) != 2 or not all(type(v) is int for v in pair)
                    for pair in (codes, original.get("trial_top_codes"), restored.get("trial"),
                                 restored.get("original"), report.get("restored_top_codes")))
                    or original["trial_top_codes"] != codes or restored["trial"] != codes
                    or restored["original"] != report["restored_top_codes"]
                    or any(restored.get(k) != report.get(k) for k in ("id", "device", "reference"))):
                return False
    elif "session" in report and ("trial_top_codes" in report or "restored_top_codes" in report
                                  or (folder / "restored.json").exists()):
        return False
    if "summary" not in report:
        # Source-only TIFF previews and standalone artwork references have no verdict.
        return not request.exists() and ("usable" not in report or not any(folder.glob("page_*")))
    driver = report.get("driver", {})
    receipt = folder / "sane.json"
    if (driver or receipt.exists()) and scanner_evidence.read_object(receipt) != driver:
        return False
    pages = report["pages"]
    if not any("pixels" in face for face in pages):
        return (not report.get("usable") and not any(folder.glob("page_*"))
                and all(p.get("status") == "unknown" and not p.get("corners") for p in pages))
    preserved = _preserved_pages(folder, report, driver)
    stamps = _snapshot(folder, inputs=False, preserved=preserved)
    assigned = len(pages) + len(preserved - {"sane.json.original"})
    if scanner_evidence.page_inventory(folder) != (assigned, 0, 0):
        return False
    for face, info in zip(pages, driver.get("pages", [{} for _ in pages]), strict=True):
        n = face["number"]
        page = folder / f"page_{n:04d}.tif"
        if not scanner_evidence.readable_tiff(page, stamps[page.name]):
            return False
        if info.get("transfer") == "JPEG":
            jpeg = folder / f"page_{n:04d}.jpg"
            if (stamps[jpeg.name][2] != info["bytes"]
                    or not _jpeg_matches(jpeg, page, (stamps[jpeg.name], stamps[page.name])) or any(
                    key in info and not scanner_evidence.matches(jpeg, info[key])
                    for key in ("sha256", "jpeg_sha256"))):
                return False
    return _consistent(folder, report, stamps) and stamps == _snapshot(folder, inputs=False, preserved=preserved)


def intact(folder: Path, report: dict) -> bool:
    """Verify accidental corruption and replacement. This does not attest the scanner's identity."""
    try:
        if VERSION not in report and "evidence" not in report:
            return _legacy_files(folder, report)
        proof = report.get("evidence")
        if (type(report.get(VERSION)) is not int or report[VERSION] != 1
                or not isinstance(proof, dict) or not isinstance(proof.get("files"), dict)):
            return False
        files = proof["files"]
        stamps = _snapshot(folder, inputs=False)
        return bool("request.json" in files and stamps.keys() == files.keys()
                    and _required(report["pages"]) == _inspections(files)
                    and proof.get("sha256") == _checksum(report, files)
                    and all(scanner_evidence.matches(folder / name, value) for name, value in files.items())
                    and (report.get("inspection_bound") is True or _consistent(folder, report, stamps))
                    and stamps == _snapshot(folder, inputs=False))
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, ArithmeticError,
            Image.DecompressionBombError, SyntaxError, cv2.error, capture.CaptureError):
        return False
