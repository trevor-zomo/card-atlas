"""Keep a saved calibration result tied to its original pages and inspection files."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops

from card_grading import capture, card_driver, duplicates, scanner_evidence

VERSION = "evidence_version"
FILES = re.compile(r"(?:page_00(0[1-9]|1\d|20)\.(?:tif|jpg)|(?:crop_([1-9]|1\d|20)\.jpg)"
                   r"|(?:raw|saved)_([1-9]|1\d|20)\.png|report\.json)")
CHANGED = "The saved calibration files changed. Keep the originals and check the capture before another pass."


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
    if (request.get(VERSION) != 1 or any(request.get(key) != report.get(key)
            for key in ("session", "id", "edge", "profile", "card_count", "feed", "flipped", "device", "dpi"))):
        raise capture.CaptureError(CHANGED)
    return inputs


def _checksum(report: dict, files: dict) -> str:
    readings = {k: v for k, v in report.items() if k != "evidence"}
    encoded = json.dumps([readings, files], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def record(folder: Path, report: dict, before: dict[str, tuple]) -> None:
    """Reject a transfer that changed during analysis. Never rewrite the originals."""
    if not before:
        return
    try:
        stamps = _snapshot(folder, inputs=False)
        if before != _snapshot(folder, inputs=True):
            raise capture.CaptureError(CHANGED)
        files = {name: scanner_evidence.digest(folder / name) for name in sorted(stamps)}
        if (stamps != _snapshot(folder, inputs=False)
                or scanner_evidence.page_inventory(folder) != (len(report["pages"]), 0, 0)):
            raise capture.CaptureError(CHANGED)
    except OSError as exc:
        raise capture.CaptureError(CHANGED) from exc
    report["evidence"] = {"sha256": _checksum(report, files), "files": files}


@lru_cache(maxsize=1024)
def _crop_matches(path: Path, stamp: tuple, straight: str, turned: str) -> bool:
    """Old reports stored artwork fingerprints, not file digests. Compare only what they recorded."""
    with Image.open(path, formats=["JPEG"]) as image:
        image.load()
        if straight and duplicates.fingerprint(image) != straight:
            return False
        if turned and duplicates.fingerprint(image.transpose(Image.Transpose.ROTATE_180)) != turned:
            return False
    return scanner_evidence.file_stamp(path) == stamp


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
    if request.exists():
        original = scanner_evidence.read_object(request)
        # Older versions could regroup a session, detect the feed axis or
        # correct a flipped stack. Compare invariant acquisition fields.
        if VERSION in original or any(original[k] != report.get(k) for k in (
                "id", "device", "profile", "card_count", "captured", "dpi", "edge") if k in original):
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
        return not report.get("usable")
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
            if (stamps[jpeg.name][2] != info["bytes"] or any(
                    key in info and not scanner_evidence.matches(jpeg, info[key])
                    for key in ("sha256", "jpeg_sha256"))):
                return False
        if face.get("saved") or face.get("fingerprint"):
            crop = folder / f"crop_{n}.jpg"
            if not _crop_matches(crop, stamps[crop.name], face.get("fingerprint", ""), face.get("rotated", "")):
                return False
    return stamps == _snapshot(folder, inputs=False, preserved=preserved)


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
                    and proof.get("sha256") == _checksum(report, files)
                    and all(scanner_evidence.matches(folder / name, value) for name, value in files.items())
                    and stamps == _snapshot(folder, inputs=False))
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, OverflowError,
            Image.DecompressionBombError, SyntaxError, capture.CaptureError):
        return False
