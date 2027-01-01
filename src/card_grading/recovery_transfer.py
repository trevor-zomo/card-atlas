"""Verified, explicit manual recovery of consecutive duplex positions.

The whole original stopped acquisition stays in Saved scans. Neither the
scanner's paper count nor its completion state is rewritten. This module
uses only the operator-confirmed pairs from an independently sealed copy.
"""
from __future__ import annotations

import base64
import io
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from PIL import Image

from card_grading import capture, catalogue, recovery_archive, recovery_reservations
from card_grading import scanner_evidence as evidence
from card_grading.recovery_archive import RecoveryArchive
from card_grading.recovery_inventory import _PairChecks
from card_grading.recovery_source import PilotSource, inspect_pilot_source
from card_grading.scanner_guard import CaptureError

_REVIEW = "The saved load changed. Check every position again. Do not feed these cards again."
_BAD_PAIR = "A complete loose-card pair could not be verified. Keep all pages for review."


def _preview(folder: Path, page: int, checksums: dict[str, str]) -> dict:
    """A bounded view of the original transport axes. Never use this preview for a measurement."""
    name = f"page_{page:04d}.jpg"
    path = folder / name
    if not evidence.matches(path, checksums[name]):
        raise CaptureError(_REVIEW)
    with Image.open(path, formats=["JPEG"]) as image:
        image.thumbnail((960, 960), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=92)
    if not evidence.matches(path, checksums[name]):
        raise CaptureError(_REVIEW)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"page": page, "preview": "data:image/jpeg;base64," + encoded}


def _positions(folder: Path, source: PilotSource) -> list[dict]:
    sealed = dict(source.sealed)
    files = sealed.keys() | dict(source.observed_fragments).keys()
    positions = []
    for n in range(1, source.expected_positions + 1):
        if n <= len(source.page_pairs):
            pages = [_preview(folder, i, sealed) for i in source.page_pairs[n - 1]]
            positions.append({"position": n, "status": "pair", "pages": pages})
        else:
            stems = (f"page_{2*n-1:04d}.", f"page_{2*n:04d}.")
            status = "partial" if any(name.startswith(stems) for name in files) else "missing"
            positions.append({"position": n, "status": status, "pages": []})
    return positions


def compare(library: Path, name: str, load_id: str) -> dict:
    """Check the current receipts and show no partial page as a candidate."""
    before = recovery_reservations.records(library).get(load_id)
    recovery_reservations.check_outcome(library, load_id, before)
    review = recovery_archive._Review()
    if before:
        review.check_archive(library, load_id)
    source = inspect_pilot_source(library, name, load_id=load_id, _checks=review.pairs)
    result = {"review_only": True, "name": name, "load_id": load_id,
              "expected_positions": source.expected_positions}
    revision = recovery_archive.recovery_revision(source)
    if before:
        package = recovery_reservations.historical(library, before)
        # A portable backup has different filesystem stamps. Existing published
        # positions still belong to their original load and can never run again.
        if (package.name != name or package.expected_positions != source.expected_positions
                or package.sealed != source.sealed or package.observed_fragments != source.observed_fragments):
            raise CaptureError(_REVIEW)
        if before.published:
            result.update(published=True, complete_positions=len(before.published),
                          card_ids=[cid for cid, _ in before.published])
        elif before.revision != revision:
            raise CaptureError(_REVIEW)
    if not before or not before.published:
        recovery_reservations.preflight(library, load_id, source.sealed, source.observed_fragments)
        positions = _positions(library / capture.FAILED_SCANS_DIR / name, source)
        result.update(published=False, source_revision=revision, positions=positions)
    source.verify_unchanged(library, review.pairs)
    if before:
        review.check_archive(library, load_id)
    if before != recovery_reservations.records(library).get(load_id):
        raise CaptureError(_REVIEW)
    return result


@dataclass(frozen=True)
class Reconciled:
    library: Path
    package: RecoveryArchive
    _review: recovery_archive._Review = field(default_factory=recovery_archive._Review, repr=False, compare=False)

    @property
    def root(self) -> Path:
        return self.library / recovery_archive.RECOVERIES / self.package.load_id

    def cards(self) -> list[capture.CardScan]:
        pairs = []
        for (a, b), (front, _, _) in zip(self.package.page_pairs, self.package.orientations, strict=True):
            back = a if front == b else b
            pairs.append(capture.CardScan(self.library / self.package.original(front, "tif"),
                                          self.library / self.package.original(back, "tif")))
        return pairs

    def rotations(self) -> dict[Path, int]:
        return {path: angle for pair, (_, a, b) in zip(self.cards(), self.package.orientations, strict=True)
                for path, angle in ((pair.front, a), (pair.back, b))}

    def receipt(self, name: str) -> dict:
        """Use only the sealed acquisition or readback, even when opening between two full checks."""
        path = self.root / (name + ".evidence")
        stamp = evidence.file_stamp(path)
        if name not in ("acquisition.json", "sane.json") or not stamp or path.resolve() != path:
            raise CaptureError(_REVIEW)
        record = evidence.read_object(path)
        if not evidence.matches(path, dict(self.package.sealed)[name]) or stamp != evidence.file_stamp(path):
            raise CaptureError(_REVIEW)
        return record

    def boundaries(self) -> dict[str, dict]:
        """Read only the completed acquisition slots, preserving genuine unretained rows."""
        pages = self.receipt("sane.json")["pages"]
        result = {}
        for pair in self.package.page_pairs:
            for ordinal in pair:
                info = pages[ordinal - 1]
                result[self.package.original(ordinal, "tif").name] = {
                    "paper_end": info.get("expected_lines"), "retained": info["received_lines"],
                    "extra": info.get("jpeg_lines", info["received_lines"]) - info["received_lines"]}
        return result

    def check(self, rows: list[dict], *, final: bool = False) -> None:
        # Independently decode the archive again under the publication lock immediately before commit.
        review = replace(self._review, pairs=_PairChecks()) if final else self._review
        recovery_reservations.check_current(self.library, self.package, rows, _review=review)

    def check_crops(self, loaded: list) -> None:
        sealed = dict(self.package.sealed)
        for pair, pages in zip(self.cards(), loaded, strict=True):
            for expected, page in zip((pair.front, pair.back), pages, strict=True):
                if (not page or not page.path or page.source != expected or page.camera or page.protected
                        or page.note not in ("", capture.NOTE_CUT_OFF) or not page.surround
                        or page.dpi_or_source != 600 or page.input_sha256 != sealed[expected.stem]):
                    raise CaptureError(_BAD_PAIR)

    def commit(self, columns, all_rows, added) -> None:
        def receipt(db):
            catalogue.mark_import(db, self.library / catalogue.CATALOGUE_FILE)
            recovery_reservations.mark_added(db, self.package, added)
        with recovery_reservations.publishing(self.library, self.package, added):
            catalogue.commit_review(self.library, receipt, (columns, all_rows), publishing=True)


def recover(library: Path, name: str, load_id: str, decision: dict, *, stop_event=None, on_progress=None) -> list[dict]:
    """No feed, retry, inferred associations or original-file removal."""
    library = library.resolve(strict=True)
    review = recovery_archive._Review()
    source = inspect_pilot_source(library, name, load_id=load_id, _checks=review.pairs)
    if stop_event and stop_event.is_set():
        raise CaptureError("Import was stopped")
    package = recovery_reservations.reserve(library, source, decision, _review=review)
    candidate = Reconciled(library, package, review)
    batch = candidate.receipt("acquisition.json")["batch"]
    capture.check_batch_name(batch)
    session = capture.ImportSession(library, "recovery", candidate.root, activity=True)
    with tempfile.TemporaryDirectory(prefix="card_grading_recovery_") as crops:
        return capture._import_cards(candidate.cards(), library, batch, 600, (), False,
                                     stop_event, on_progress, Path(crops), preserve_sides=True,
                                     load_id=load_id, receipt=session, recovery=candidate)
