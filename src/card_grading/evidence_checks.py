"""Current evidence holds, independent of the collector's saved measurement history."""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image

from card_grading import (
    capture,
    catalogue,
    duplicates,
    identity_drafts,
    protection,
    scan_backing,
    scanner_evidence,
    scans,
)


def _root(row):
    if row.get("duplicate") == duplicates.RESCAN and row.get("same_as"):
        return row["same_as"]
    return row["card_id"]


@lru_cache(maxsize=16384)
def _scale_conflict(path: Path, stamp: tuple, dpi: str, card_size: str) -> bool:
    """Read original header information only when this file or the recorded calibration changes."""
    if not stamp:
        return False
    try:
        if path.resolve() != path:
            return False
        with Image.open(path) as face:
            return scans.scale_conflict({"dpi": dpi, "card_size": card_size}, face)
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError):
        # File integrity and missing media have separate holds. They are not scale conflicts.
        return False


def inconsistent_scale(library: Path, row: dict) -> bool:
    """A changed working image can invalidate older measurements even without a scanner receipt."""
    if row.get("capture_source") == "photo":
        return False
    if scans.scale_conflict(row):
        return True
    for side in ("front", "back"):
        relative = Path(row.get(side + "_file") or "")
        if relative.is_relative_to("images") and ".." not in relative.parts:
            path = library / relative
            if _scale_conflict(path, scanner_evidence.file_stamp(path), row.get("dpi"), row.get("card_size")):
                return True
    return False


def holds(library: Path, rows: list[dict], only: set[str] | None = None) -> dict[str, str]:
    """A disputed member cannot keep supplying grade evidence to another capture of the same card.

    The returned map is for this operation only. In particular, do not write its projection back
    to the catalogue. Restoring the original files must restore the saved readings and history.
    """
    from card_grading import app_cards, confidence, identity_review, specimens

    originals = specimens.original_cards(rows)
    roots = {originals[cid]["card_id"] for cid in only if cid in originals} if only is not None else None
    unresolved = [cid for cid, root in originals.items()
                  if not root.get("card_code") and (roots is None or root["card_id"] in roots)]
    records = identity_drafts.records(library, ids=unresolved)
    groups, blocked = {}, {}
    expected, present = {}, {}
    for row in rows:
        root = originals[row["card_id"]]["card_id"]
        if protection.held(row) or (roots is not None and root not in roots):
            continue
        cid = row["card_id"]
        groups[cid] = root
        if row.get(scan_backing.ASSESSMENT):
            expected.setdefault(root, set()).update(str(row[scan_backing.ASSESSMENT]).split("|"))
            present.setdefault(root, set()).add(scan_backing.assessment_key(row, row))
        if (root != _root(row) or (root == cid and row.get("duplicate") == duplicates.RESCAN)
                or capture.pair_flagged(row) or confidence.repeated_image(row)
                or confidence.capture_issue(row) == confidence.PAIR_ISSUE
                or identity_review.needs_pair_check(library, row, records=records)):
            blocked[root] = "pair"
        elif not app_cards.intact_sources(library, row):
            blocked.setdefault(root, "missing")
        elif scan_backing.issue(row):
            blocked.setdefault(root, "missing")
        elif row.get(scan_backing.COLUMN) == "scale" or inconsistent_scale(library, row):
            blocked.setdefault(root, "scale")
    for root, checksums in expected.items():
        if checksums != present[root]:
            blocked.setdefault(root, "missing")
    return {cid: blocked[root] for cid, root in groups.items() if root in blocked}


def problem(library: Path, rows: list[dict], cid: str) -> str:
    return holds(library, rows, {cid}).get(cid, "")


@lru_cache(maxsize=1)
def _media_paths(library: Path, revision: str) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Only rebuild the list on a catalogue change. Polling never hashes entire scans."""
    names, archives = set(), set()
    query = "SELECT data_json FROM cards"
    for (data,) in catalogue.review_data(library, query):
        row = json.loads(data)
        if not row.get("source_digest") and not row.get("folder_originals") and row.get("capture_source") == "photo":
            continue
        for side in ("front", "back"):
            crop = Path(row.get(side + "_file") or "")
            if crop.is_relative_to("images") and ".." not in crop.parts:
                names.add(library / crop)
            page = Path(row.get(side + "_original") or "")
            if scanner_evidence.archived_page(page, row.get("load_id") or ""):
                archives.add(library / page.parent)
                names.add(library / page)
            elif row.get("folder_originals") and page.is_relative_to(capture.ORIGINALS_DIR) and ".." not in page.parts:
                names.add(library / page)
    return tuple(sorted(names)), tuple(sorted(a / "manifest.json" for a in archives))


@lru_cache(maxsize=4096)
def _companions(manifest: Path, stamp: tuple) -> tuple[Path, ...]:
    # A restored manifest may add receipts and scanner JPEGs without any catalogue
    # changes. Never freeze its initial (possibly missing) file list in _media_paths.
    try:
        if not stamp or manifest.resolve() != manifest:
            return ()
        files = scanner_evidence.read_object(manifest).get("files")
    except (OSError, RuntimeError, scanner_evidence.CaptureError):
        return ()
    if not isinstance(files, dict):
        return ()
    return tuple(manifest.parent / name for name in sorted(files)
                 if scanner_evidence.PAGE.fullmatch(name) or name in scanner_evidence.RECEIPTS)


def media_revision(library: Path, revision: str) -> str:
    """A vanished or replaced file must invalidate an open card and submission draft."""
    if not revision:
        return ""
    digest = hashlib.sha256()
    paths, manifests = _media_paths(library.resolve(), revision)
    for path in paths:
        digest.update(repr(scanner_evidence.file_stamp(path)).encode())
    for manifest in manifests:
        stamp = scanner_evidence.file_stamp(manifest)
        digest.update(repr(stamp).encode())
        for path in _companions(manifest, stamp):
            if path.suffix.lower() not in (".tif", ".tiff"):
                digest.update(repr(scanner_evidence.file_stamp(path)).encode())
    return digest.hexdigest()[:24]
