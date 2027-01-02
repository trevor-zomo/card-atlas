"""Read-only reconciliation of a stopped FF-680W pilot, in original transport order.

A matched position establishes file and receipt integrity only. It says nothing
about which physical card went through, its orientation, edges or condition.
Only completed original files enter the independent transfer inventory.
Fragment names describe what remains on disk and carry no channel proof.
The result has no publication, retry, removal or selection authority.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from card_grading import capture, card_driver, card_replies, strict_jpeg
from card_grading import scanner_evidence as evidence
from card_grading.scanner_guard import CaptureError

_RECEIPTS = {evidence.ACQUISITION, evidence.SPOOL_ORIGIN, "request.json", "sane.json", card_replies.FILE}
_PARTS = (".part", ".tif.part")
_ORIGINALS = (".jpg", ".tif")


def _snapshot(folder: Path) -> tuple:
    if folder.resolve() != folder or not folder.is_dir():
        raise CaptureError("Select the original saved scan in this library.")
    marker = folder / capture.RUNNING_SCAN_FILE
    if ((marker.exists() or marker.is_symlink()) and (capture.fcntl is None or not evidence.file_stamp(marker))
            or not capture.is_saved_scan(folder)):
        raise CaptureError("Wait for the scan to stop before reviewing the saved load.")
    directory = folder.stat()
    files = {path.name: evidence.file_stamp(path) for path in folder.iterdir()}
    if not all(files.values()):
        raise CaptureError("Wait for the scan to stop and keep only regular files in its folder.")
    return directory.st_dev, directory.st_ino, directory.st_ctime_ns, files


def _metadata(library: Path, folder: Path) -> tuple[dict, dict]:
    meta = evidence.acquisition_settings(library, folder)
    if not meta.get("pilot_cards") or "load_id" not in meta:
        raise CaptureError("This review needs the original FF-680W pilot receipt in this library.")
    original = folder.parent / meta["spool"]
    if original != folder and (original.exists() or original.is_symlink()):
        raise CaptureError("Keep both copies and check the original saved scan.")
    if "request_id" in meta:
        request = evidence.read_object(evidence._request_path(library, meta["request_id"]))
        if not evidence.same_settings(request.get("card_count", meta["pilot_cards"]), meta["pilot_cards"]):
            raise CaptureError("The confirmed card count disagrees with the pilot receipt.")
    return meta, evidence.read_object(evidence.intent_path(library, meta["load_id"]))


def _readback(folder: Path, names: set[str], meta: dict, received: object) -> tuple[dict, list]:
    """Check the independent stop record before trusting even one completed pair."""
    if received is None:
        raise CaptureError("The scan stopped before the library recorded the file checksums.")
    if not isinstance(received, dict) or not isinstance(received.get("files"), dict):
        raise CaptureError("The library has no readable transfer inventory.")
    hashes = received["files"]
    sealed = {name for name in names if name in _RECEIPTS or name.endswith(_ORIGINALS)}
    if (set(hashes) != sealed or any(not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
                                     for h in hashes.values())
            or any(not evidence.matches(folder / name, hashes[name]) for name in sealed & _RECEIPTS)):
        raise CaptureError("The saved file list or scanner receipts changed after the pass.")
    tiffs = sorted(name for name in names if name.endswith(".tif"))
    assigned, incomplete, unassigned = evidence.page_inventory(folder)
    expected = {"files": hashes, "page_count": assigned, "pages": None if received.get("pages") is None else tiffs}
    if incomplete or unassigned:
        expected.update(incomplete=incomplete, unassigned=unassigned)
    if not evidence.same_settings(received, expected):
        raise CaptureError("The page order or fragment counts disagree with the library receipt.")
    request = evidence.read_object(folder / "request.json")
    if not evidence.same_settings(request, evidence.pilot_request(meta)):
        raise CaptureError("The original FF-680W request and acquisition disagree.")
    if "sane.json" not in sealed:
        raise CaptureError("No scanner page receipt was saved.")
    driver = evidence.read_object(folder / "sane.json")
    pages = driver.get("pages")
    if (not evidence.same_settings(driver.get("pilot_cards"), meta["pilot_cards"])
            or driver.get("img_reader") != "v2" or not isinstance(driver.get("settings"), dict)
            or not isinstance(pages, list) or len(pages) % 2 or len(pages) > 2 * meta["pilot_cards"]):
        raise CaptureError("The scanner settings or number of page slots disagree with this pass.")
    # The worker writes two slots per position. Either channel can finish first.
    # Never shift the surviving channel into the empty slot, or pair it with a later page.
    # The original requested count remains unchanged. Readback describes only
    # whole scanner records. The independent inventory still covers every file.
    complete = pages[:-2] if None in pages[-2:] else pages
    if (not complete or not all(isinstance(info, dict) for info in complete)
            or not evidence._private_readback(driver | {"pages": complete}, request, {}, 600, len(complete),
                                               pilot=True)):
        raise CaptureError("No complete duplex readback could be confirmed.")
    return hashes, complete


class _PairChecks:
    """One operation's successful pixel checks. No file identity or receipt validation is cached."""

    def __init__(self):
        self._verified: set[str] = set()

    def verify(self, tiff: Path, jpeg: Path, info: dict) -> None:
        # _page first checks both SHA-256 fields against the independent inventory and files.
        # Include every readback field and preserve JSON types (True, 1 and 1.0 differ).
        key = json.dumps(info, sort_keys=True, allow_nan=False)
        if key not in self._verified:
            evidence._check_pair(tiff, jpeg, info, 600, pilot=True, window=list(card_driver.PILOT_WINDOW), detail=True)
            self._verified.add(key)


def _page(folder: Path, number: int, names: set[str], hashes: dict, records: list, issue: str,
          checks: _PairChecks | None = None) -> dict:
    stem = f"page_{number:04d}"
    present = [stem + ext for ext in (*_ORIGINALS, *_PARTS) if stem + ext in names]
    page = {"page": number, "files": present}
    if not present:
        return page | {"status": "missing", "reason": "No file was saved for this page."}
    if any(name.endswith(".part") for name in present):
        return page | {"status": "partial", "reason": "The scan stopped before this page finished."}
    if len(present) != 2:
        return page | {"status": "failed", "reason": "The original JPEG or TIFF is absent."}
    if issue or number > len(records):
        return page | {"status": "blocked", "reason": issue or "The scanner did not finish both page receipts."}

    jpeg, tiff = present
    info = records[number - 1]
    channel = "front" if number % 2 else "back"
    if (type(info.get("page")) is not int or info["page"] != number or info.get("side") != channel
            or info.get("sha256") != hashes[jpeg] or info.get("tiff_sha256") != hashes[tiff]
            or any(type(info.get(key)) is not int for key in ("bytes", "width", "jpeg_table_match"))
            or "jpeg_lines" in info and type(info["jpeg_lines"]) is not int):
        return page | {"status": "failed", "reason": "The scanner receipt disagrees with this numbered page."}
    for name in present:
        if not evidence.matches(folder / name, hashes[name]):
            return page | {"status": "failed", "reason": f"{name} changed after acquisition."}
    try:
        (checks if type(checks) is _PairChecks else _PairChecks()).verify(folder / tiff, folder / jpeg, info)
    except CaptureError as error:
        status = "blocked" if isinstance(error.__cause__, strict_jpeg.Unavailable) else "failed"
        return page | {"status": status, "reason": str(error)}
    return page | {"status": "verified", "channel": channel}


def inspect_saved_pilot(library: Path, name: str, *, load_id: str | None = None,
                        _checks: _PairChecks | None = None, _preflight=None) -> dict:
    """Inspect one stopped load on demand. Return JSON-safe evidence, never an import or retry token."""
    if (not isinstance(name, str) or not name or name.startswith(".") or name != name.strip()
            or "/" in name or "\\" in name or "\0" in name):
        raise CaptureError("Choose a saved scan by name.")
    try:
        library = library.resolve()
        folder = library / capture.FAILED_SCANS_DIR / name
        before = _snapshot(folder)
        names = set(before[-1])
        meta, intent = _metadata(library, folder)
        if load_id is not None and meta["load_id"] != load_id:
            raise CaptureError("The saved load changed. Refresh and check the current files.")
        count = meta["pilot_cards"]
        allowed = _RECEIPTS | {capture.RUNNING_SCAN_FILE, "unassigned.part"} | {
            f"page_{n:04d}{ext}" for n in range(1, 2 * count + 1) for ext in (*_ORIGINALS, *_PARTS)
        }
        if names - allowed:
            raise CaptureError("Unexpected files or page numbers. Keep all files together and check their order.")
        issue = ""
        try:
            hashes, records = _readback(folder, names, meta, intent["received"])
        except CaptureError as error:
            hashes, records, issue = {}, [], str(error)
        positions, verified, prefix = [], [], 0
        for position in range(1, count + 1):
            pair = [_page(folder, number, names, hashes, records, issue, _checks)
                    for number in (position * 2 - 1, position * 2)]
            if all(p["status"] == "verified" for p in pair):
                verified.append(position)
                if position == prefix + 1:
                    prefix = position
            else:
                for page in pair:
                    if page["status"] == "verified":
                        del page["channel"]
                        page.update(status="blocked", reason="The other page in this position did not verify.")
            positions.append({"position": position, "pages": pair})
        advisory = {}
        if _preflight and 0 < prefix == len(verified) < count and "unassigned.part" not in names:
            # Keep the file verdicts even when a prior transfer owns one page of the prefix.
            fragments = [(path, evidence.digest(folder / path)) for path in names if path.endswith(".part")]
            try:
                _preflight(library, meta["load_id"], hashes.items(), fragments)
            except CaptureError as error:
                advisory["recovery_issue"] = str(error)
        if (before != _snapshot(folder)
                or not evidence.same_settings((meta, intent), _metadata(library, folder))):
            raise CaptureError("The saved scan changed during review. Check the current files again.")
        return {"review_only": True, "expected_positions": count, "verified_positions": verified,
                "verified_prefix": prefix, "unassigned": int("unassigned.part" in names),
                "positions": positions, **advisory, **({"issue": issue} if issue else {})}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError) as error:
        raise CaptureError("Cannot verify this saved scan. Keep the original files together for review.") from error
