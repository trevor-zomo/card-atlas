"""Pin stopped pilot evidence for an offline comparison. No import or catalogue access.

Only the original receipts can establish a prefix of complete scanner records.
They cannot establish physical card order, identity, suitability or uniqueness.
A new review must reconcile every physical position, including the unfinished
remainder, and check publication history before any future catalogue operation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from card_grading import capture, recovery_inventory
from card_grading import scanner_evidence as evidence
from card_grading.recovery_inventory import _PairChecks
from card_grading.scanner_guard import CaptureError


@dataclass(frozen=True, slots=True)
class PilotSource:
    """Private, in-memory evidence only. No transfer manifest, retry revision or inferred card count."""

    name: str
    load_id: str
    expected_positions: int
    page_pairs: tuple[tuple[int, int], ...]
    sealed: tuple[tuple[str, str], ...]
    observed_fragments: tuple[tuple[str, str], ...]
    _identity: tuple = field(repr=False)
    review_only: bool = field(default=True, init=False)
    physical_reconciliation_required: bool = field(default=True, init=False)

    def verify_unchanged(self, library: Path, _checks: _PairChecks | None = None) -> None:
        """Recheck all receipts, identities and bytes. A match is never publication authority."""
        if self != inspect_pilot_source(library, self.name, load_id=self.load_id, _checks=_checks):
            raise CaptureError("The saved sources changed. Review all positions again.")


def _check_copies(library: Path, folder: Path, load_id: str, intent: Path) -> None:
    """Reject evidence of another copy or publication. Absence is never a catalogue check."""
    archive = library / evidence.ARCHIVES / load_id
    if archive.resolve() != archive:
        raise CaptureError("Check the original archive location before comparing this load.")
    for path in (archive, intent.with_suffix(".media.json")):
        if path.exists() or path.is_symlink():
            raise CaptureError("This load has an archive or publication record. Check the existing transfer.")
    other = [p for p in folder.parent.iterdir() if p != folder and (p.is_symlink() or p.is_dir())]
    other.extend(entry / "pages" for entry in capture.retained_folders(library))
    for copy in other:
        if copy.is_symlink():
            raise CaptureError("Check the linked folder before comparing saved scans.")
        marker = copy / evidence.ACQUISITION
        if (marker.exists() or marker.is_symlink()) and evidence.read_object(marker).get("load_id") == load_id:
            raise CaptureError("More than one saved folder identifies this load. Keep both for review.")


def _ownership(library: Path, folder: Path, load_id: str) -> tuple:
    meta, intent = recovery_inventory._metadata(library, folder)
    capture.check_batch_name(meta["batch"])
    if (meta["load_id"] != load_id or meta["spool"] != folder.name or "request_id" not in meta
            or any(key in meta for key in evidence.RESCAN_FIELDS) or not isinstance(intent["received"], dict)):
        raise CaptureError("Check the original confirmed bulk pilot and its transfer inventory.")
    origin = evidence.read_object(folder / evidence.SPOOL_ORIGIN)
    if (set(origin) != {"token"} or not isinstance(origin["token"], str)
            or not re.fullmatch("[a-f0-9]{32}", origin["token"])):
        raise CaptureError("Cannot confirm the original saved folder.")
    record = evidence.intent_path(library, load_id)
    confirmation = evidence._request_path(library, meta["request_id"])
    request = evidence.read_object(confirmation)
    if (request.get("kind") != "ff680w" or request.get("loose_confirmed") is not True
            or request.get("second_look", False) is not False or request.get("protected", False) is not False
            or not evidence.same_settings(request.get("pilot_cards"), meta["pilot_cards"])):
        raise CaptureError("The original loose-card confirmation and pilot count are required.")
    _check_copies(library, folder, load_id, record)
    root = library.stat()
    return ((root.st_dev, root.st_ino), _pin(record), _pin(confirmation))


def _pin(path: Path) -> tuple:
    stamp = evidence.file_stamp(path)
    if not stamp or path.lstat().st_nlink != 1:
        raise CaptureError("Keep each original saved file separate and in its original folder.")
    sha = evidence.digest(path)
    if stamp != evidence.file_stamp(path):
        raise CaptureError("The saved files changed during review.")
    return stamp, sha


def _prefix(folder: Path, report: dict, sealed: dict, checks: _PairChecks | None) -> tuple[tuple[int, int], ...]:
    count = report["verified_prefix"]
    if (not 0 < count < report["expected_positions"] or report["unassigned"]
            or report["verified_positions"] != list(range(1, count + 1))):
        raise CaptureError("Only a short, consecutive run of complete duplex records can be compared.")
    # The worker can stop inside the next position. It cannot start a later
    # position while waiting for either channel. Never promote a lone side.
    tail = report["positions"][count:]
    if any(page["files"] for pair in tail[1:] for page in pair["pages"]):
        raise CaptureError("Saved files after a gap require separate review.")
    pages = evidence.read_object(folder / "sane.json")["pages"]
    pending = pages[count * 2:]
    if pending and (len(pending) != 2 or pending.count(None) != 1):
        raise CaptureError("Disputed scanner records follow the last verified pair.")
    for page in tail[0]["pages"]:
        number = page["page"]
        # A single finished side (including back first) is still part of the
        # incomplete position. Check its original receipt without assigning it.
        if number <= len(pages) and (info := pages[number - 1]) is not None:
            if (not isinstance(info, dict) or type(info.get("received_lines")) is not int
                    or recovery_inventory._page(
                        folder, number, set(sealed), sealed, pages, "", checks)["status"] != "verified"
                    or page["status"] != "blocked"):
                raise CaptureError("The scanner record for the unfinished position disagrees with its files.")
            continue
        stem = f"page_{number:04d}"
        if page["files"] not in ([], [stem + ".part"], [stem + ".jpg"], [stem + ".jpg", stem + ".tif.part"]):
            raise CaptureError("The unfinished position has conflicting files. Keep all originals for review.")
    return tuple((n * 2 - 1, n * 2) for n in range(1, count + 1))


def inspect_pilot_source(library: Path, name: str, *, load_id: str, _checks: _PairChecks | None = None) -> PilotSource:
    """Pin all originals and separately observe fragments, which have no scanner checksum.

    Do not serialize this as a transfer manifest. The full request and the original
    stop record remain authoritative. This view never selects files for publication.
    """
    if (not isinstance(name, str) or not name or name.startswith(".") or name != name.strip()
            or "/" in name or "\\" in name or "\0" in name):
        raise CaptureError("Choose a saved scan by name.")
    try:
        library = library.resolve(strict=True)
        intent = evidence.intent_path(library, load_id)
        folder = library / capture.FAILED_SCANS_DIR / name
        before = recovery_inventory._snapshot(folder)
        if capture.RUNNING_SCAN_FILE in before[-1]:
            raise CaptureError("The scan marker is still present. Keep the original files together.")
        owner = _ownership(library, folder, load_id)
        report = recovery_inventory.inspect_saved_pilot(library, name, load_id=load_id, _checks=_checks)
        recorded = evidence.read_object(intent)["received"]["files"]
        pairs = _prefix(folder, report, recorded, _checks)
        sealed, observed = {}, {}
        for filename in sorted(before[-1]):
            _, checksum = _pin(folder / filename)
            (observed if filename.endswith(".part") else sealed)[filename] = checksum
        if sealed != recorded:
            raise CaptureError("The saved files disagree with the original transfer receipt.")
        originals = [checksum for filename, checksum in sealed.items() if evidence.PAGE.fullmatch(filename)]
        if len(set(originals)) != len(originals):
            raise CaptureError("The same saved image appears more than once. Check the physical positions.")
        if owner != _ownership(library, folder, load_id) or before != recovery_inventory._snapshot(folder):
            raise CaptureError("The original scan or its receipts changed during review.")
        identity = owner, before[:-1], tuple(sorted(before[-1].items()))
        return PilotSource(name, load_id, report["expected_positions"], pairs,
                           tuple(sealed.items()), tuple(observed.items()), identity)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError) as error:
        raise CaptureError("Cannot verify this source. Keep every saved file for review.") from error
