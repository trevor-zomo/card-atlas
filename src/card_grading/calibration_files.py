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

from card_grading import capture, card_driver, card_tone, scanner_evidence, strict_jpeg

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
                if (name.startswith(".receipt-") or label.endswith((".part", ".tmp", ".raw"))
                        or label in ("sane.json.original", "pending.json") or (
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
    coverage_issues = []
    try:
        stamps = _snapshot(folder, inputs=False)
        if ((folder / "report.json").exists() or before != _snapshot(folder, inputs=True)
                or not _transfers_match(folder, report, stamps, coverage_issues)
                or rendered.keys() != _required(report["pages"])
                or stamps.keys() != before.keys() | rendered.keys()):
            raise capture.CaptureError(CHANGED)
        files = {name: scanner_evidence.digest(folder / name) for name in sorted(stamps)}
        if any(files[name] != digest for name, digest in rendered.items()):
            raise capture.CaptureError(CHANGED)
        if (stamps != _snapshot(folder, inputs=False)
                or scanner_evidence.page_inventory(folder) != (len(report["pages"]), 0, 0)):
            raise capture.CaptureError(CHANGED)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, RuntimeError,
            Image.DecompressionBombError) as exc:
        raise capture.CaptureError(CHANGED) from exc
    if coverage_issues:
        report["usable"] = False
        report["issues"].extend(coverage_issues)
    # This statement is itself covered by the checksum. Earlier v1 writers could seal
    # an already-substituted crop, so readers replay those passes before trusting them.
    report["inspection_bound"] = True
    report["evidence"] = {"sha256": _checksum(report, files), "files": files}


@lru_cache(maxsize=1024)
def _jpeg_issue(page: Path, jpeg: Path, stamps: tuple, receipt: str, dpi: int, window: tuple, trial: bool,
                look: str = "") -> str:
    """Match the original transfer first. A faithful preview need not prove physical coverage."""
    if max(s[2] for s in stamps) > card_driver.MAX_BYTES:
        raise capture.CaptureError(CHANGED)
    info = json.loads(receipt)
    if trial and "initial_lines" in info:
        # Historical full-width repairs have no .original. Reproduce the actual crossing.
        scanner_evidence._check_pair(page, jpeg, info, dpi, pilot=False, trial=True, window=list(window), detail=True)
        return ""
    with jpeg.open("rb") as stream:
        data = stream.read(card_driver.MAX_BYTES + 1)
    card_driver.check_jpeg_stream(data)
    with Image.open(io.BytesIO(data), formats=["JPEG"]) as raw, Image.open(page, formats=["TIFF"]) as saved:
        end = info["expected_lines"]
        shown = card_tone.Look(json.loads(look)).apply(raw) if look else raw
        if (raw.mode != "RGB" or saved.mode != "RGB" or saved.n_frames != 1 or max(raw.size) > card_driver.MAX_EDGE
                or saved.size != (info["width"], info["received_lines"]) or raw.width != saved.width
                or not end <= saved.height <= raw.height or info.get("jpeg_lines", raw.height) != raw.height
                or (window and (raw.width != window[2] or saved.height > window[3]
                                or raw.height > window[3] + card_driver.JPEG_BLOCK_SLACK))
                or (info.get("jpeg_table_match") in (90, 100)
                    and raw.quantization != card_driver._jpeg_tables(info["jpeg_table_match"]))
                or ImageChops.difference(saved, shown.crop((0, 0, *saved.size))).getbbox() is not None):
            raise capture.CaptureError(CHANGED)
        if trial:
            return ""  # Never ranked. Compact repairs have their own two-TIFF check.
        try:
            strict_jpeg.verify(data, raw.size, required=True, rows=saved.height)
        except RuntimeError as error:
            return f"{jpeg.name} is for inspection only. {error}"
        if end < saved.height and (saved.size != window[2:] or saved.size != raw.size
                                   or not scanner_evidence._checked_tail(shown, end, info, trial=False)):
            return f"{jpeg.name} is for inspection only. Could not verify backing beyond the paper end."
    return ""


def _transfers_match(folder: Path, report: dict, stamps: dict, coverage_issues: list[str] | None,
                     preserved: frozenset[str] = frozenset()) -> bool:
    """A manifest can seal files already inconsistent at capture. Check the receipt and originals as well."""
    from card_grading import calibration

    driver = report.get("driver", {})
    pages = report["pages"]
    if driver or "sane.json" in stamps:
        if (not scanner_evidence.same_settings(scanner_evidence.read_object(folder / "sane.json"), driver)
                or not isinstance(driver.get("pages"), list) or len(driver["pages"]) != len(pages)):
            return False
    receipts = driver.get("pages", [{} for _ in pages])
    if (driver or VERSION not in report) and not calibration._source_inputs(folder, pages, receipts, report["dpi"]):
        return False
    trial = "trial_top_codes" in report
    look = json.dumps(driver["look"], sort_keys=True) if card_tone.used(driver) else ""
    for n, info in enumerate(receipts, 1):
        page = folder / f"page_{n:04d}.tif"
        jpeg = page.with_suffix(".jpg")
        side = "front" if n % 2 else "back"
        if (info.get("page", n) != n or info.get("side", side) != side
                or any(type(info[key]) is not int or info[key] <= 0
                       for key in ("page", "width", "bytes", "expected_lines", "received_lines", "jpeg_lines",
                                   "initial_lines", "backing_checked_from") if key in info)):
            return False
        kept = f"{page.name}.original" in preserved
        if not trial and (info.get("card_crosses_paper_end", False) is not False or "initial_tiff_sha256" in info
                          or ("initial_lines" in info) is not kept
                          or ("backing_checked_from" in info and info["received_lines"] <= info["expected_lines"])):
            return False
        if info.get("transfer") != "JPEG":
            if jpeg.name in stamps or info.keys() & {"jpeg_sha256", "jpeg_lines", "jpeg_table_match"}:
                return False
            continue
        if (jpeg.name not in stamps or stamps[jpeg.name][2] != info["bytes"]
                or any(key in info and not scanner_evidence.matches(jpeg, info[key])
                       for key in ("sha256", "jpeg_sha256"))):
            return False
        if trial and kept:
            continue  # The compact trial was checked against both TIFFs by _same_transfer.
        issue = _jpeg_issue(page, jpeg, (stamps[page.name], stamps[jpeg.name]), json.dumps(info, sort_keys=True),
                            report["dpi"], tuple(driver.get("verified_window_px", ())), trial, look)
        if issue and coverage_issues is not None:
            coverage_issues.append(issue)
    return True


@lru_cache(maxsize=512)
def _replay(folder: Path, position: int, dpi: int, stamps: tuple, optional: tuple) -> bytes:
    """Replay on file identity changes only. Keep a digest, never images or mutable results."""
    from card_grading import calibration

    return _readings(calibration.analyse_pair(folder, dpi, position, replay=True), optional)


def _bands(face: dict, recorded: bool) -> dict:
    # Some trials predate band measurements. A replay with no detections adds no new finding.
    if not recorded and all(b["width"] == b["hits"] == b["mm"] == 0 for b in face.get("bands", {}).values()):
        return {}
    # The older zero-width controls sampled a different colour curve. No band was detected,
    # and compatible() never compares those samples. Preserve every positive band measurement.
    return {edge: data if data["width"] else {k: v for k, v in data.items() if k != "curve"}
            for edge, data in face.get("bands", {}).items()}


def _readings(pages: list[dict], optional: tuple) -> bytes:
    # Session ordering and manual notes changed over time. Only compare measured quantities.
    fields = ("number", "pixels", "status", "feed", "raw", "saved", "tight_mm", "saved_mm", "margins_mm",
              "flagged", "end", "skew_deg", "side", "size", "corners", "reasons", "excluded_edge",
              "fingerprint", "rotated", "protection", "cut_edge_candidates")
    measurements = [[_bands(p, recorded), *[p.get(key) for key in fields + extra]]
                    for p, (extra, recorded) in zip(pages, optional, strict=True)]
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
        optional = tuple((tuple(k for k in extras if k in face), face.get("bands", {}) != {}) for face in pair)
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


def _same_start(short: Path, page: Path, info: dict) -> bool:
    """The page that recover_rows.py replaced is the exact start of the whole one."""
    stamp = scanner_evidence.file_stamp(short)
    if not stamp or stamp[2] > card_driver.MAX_BYTES:
        return False
    with Image.open(short, formats=["TIFF"]) as old, Image.open(page, formats=["TIFF"]) as whole:
        return (old.mode == whole.mode == "RGB" and old.n_frames == 1
                and old.size == (info["width"], info["initial_lines"])
                and ImageChops.difference(old, whole.crop((0, 0, *old.size))).getbbox() is None)


def _preserved_pages(folder: Path, report: dict, driver: dict) -> frozenset[str]:
    """Retained pre-repair TIFFs are historical evidence, never additional feeder pages."""
    previous = [dict(page) for page in driver.get("pages", [])]
    kept = set()
    for i, info in enumerate(previous, 1):
        if not info.keys() & {"initial_tiff_sha256", "initial_lines"}:
            if driver.get("compact_window") is not True and info.get("card_crosses_paper_end"):
                raise capture.CaptureError(CHANGED)
            continue
        codes = report.get("trial_top_codes")
        stem = folder / f"page_{i:04d}"
        short = stem.with_suffix(".tif.original")
        if "trial_top_codes" not in report:
            # A repaired ordinary page. _jpeg_issue checks its extra rows like those of any other page.
            if (info["initial_lines"] != info["expected_lines"] or info["initial_lines"] >= info["received_lines"]
                    or info.keys() & {"card_crosses_paper_end", "initial_tiff_sha256"}
                    or not _same_start(short, stem.with_suffix(".tif"), info)):
                raise capture.CaptureError(CHANGED)
            kept.add(short.name)
            del info["backing_checked_from"]
            info["received_lines"] = info.pop("initial_lines")
            continue
        if (report.get("dpi") != 600
                or not isinstance(codes, list) or len(codes) != 2 or any(type(v) is not int for v in codes)
                or not -118 <= codes[0] < 0 or codes[0] != codes[1] or info.get("transfer") != "JPEG"
                or not all(type(info[k]) is int and info[k] > 0 for k in (
                    "width", "initial_lines", "expected_lines", "received_lines", "backing_checked_from"))
                or info["backing_checked_from"] >= info["received_lines"]
                or info["initial_lines"] != info["expected_lines"] or info.get("card_crosses_paper_end") is not True
                or info["backing_checked_from"] != info["initial_lines"] + round(-codes[0] * report["dpi"] / 1000)
                or info["received_lines"] != info.get("jpeg_lines", info["received_lines"])):
            raise capture.CaptureError(CHANGED)
        if driver.get("compact_window") is not True:
            # The earlier full-width replay retained no .original files. _check_pair independently
            # verifies the crossing after the measured paper end against the unmodified JPEG.
            from card_grading import epson_trial

            if (driver.get("compact_window", False) is not False or tuple(codes) != epson_trial.EARLY_CODES
                    or driver.get("verified_window_px") != epson_trial.WINDOW
                    or "initial_tiff_sha256" in info or info.get("jpeg_table_match") != 100
                    or not (folder / "request.json").is_file() or len(previous) != 2):
                raise capture.CaptureError(CHANGED)
            continue
        if not _same_transfer(stem.with_suffix(".jpg"), stem.with_suffix(".tif"), short, info):
            raise capture.CaptureError(CHANGED)
        kept.add(short.name)
        del info["backing_checked_from"], info["card_crosses_paper_end"]
        info.update(received_lines=info.pop("initial_lines"), tiff_sha256=info.pop("initial_tiff_sha256"))
    if kept:
        if scanner_evidence.read_object(folder / "sane.json.original") != driver | {"pages": previous}:
            raise capture.CaptureError(CHANGED)
        kept.add("sane.json.original")
    return frozenset(kept)


def _legacy_files(folder: Path, report: dict, coverage_issues: list[str] | None) -> bool:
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
    pages = report["pages"]
    if not any("pixels" in face for face in pages):
        return (not report.get("usable") and not any(folder.glob("page_*"))
                and all(p.get("status") == "unknown" and not p.get("corners") for p in pages))
    preserved = _preserved_pages(folder, report, driver)
    stamps = _snapshot(folder, inputs=False, preserved=preserved)
    assigned = len(pages) + len(preserved - {"sane.json.original"})
    if scanner_evidence.page_inventory(folder) != (assigned, 0, 0):
        return False
    if not _transfers_match(folder, report, stamps, coverage_issues, preserved):
        return False
    for face in pages:
        page = folder / f"page_{face['number']:04d}.tif"
        if not scanner_evidence.readable_tiff(page, stamps[page.name]):
            return False
    return _consistent(folder, report, stamps) and stamps == _snapshot(folder, inputs=False, preserved=preserved)


def intact(folder: Path, report: dict, *, coverage_issues: list[str] | None = None) -> bool:
    """Verify accidental corruption and replacement. This does not attest the scanner's identity."""
    try:
        if VERSION not in report and "evidence" not in report:
            return _legacy_files(folder, report, coverage_issues)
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
                    and _transfers_match(folder, report, stamps, coverage_issues)
                    and (report.get("inspection_bound") is True or _consistent(folder, report, stamps))
                    and stamps == _snapshot(folder, inputs=False))
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, ArithmeticError,
            Image.DecompressionBombError, SyntaxError, cv2.error, capture.CaptureError):
        return False
