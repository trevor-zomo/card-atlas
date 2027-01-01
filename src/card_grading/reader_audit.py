"""Opt-in, read-only review of older Mac saves on a controlled local library.

The caller owns target selection, catalogue locks and any subsequent decision. Supply
a trusted executable, the frozen local guide and (only when witnessed for this row)
the original ordered request hashes. An unwitnessed image journal is not a receipt.
No result carries a replacement identity, price or instruction to edit a card.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
from PIL import Image

from card_grading import (
    activity,
    app_cards,
    capture,
    capture_quality,
    checklist_search,
    duplicates,
    identify,
    identity_review,
    local_reader,
    match_evidence,
    pricedb,
    prices,
    protection,
    reader_pipe,
    scanner_evidence,
    sets,
)
from card_grading.app_settings import ApiError, Job, _safe_card_id

POLICY = "mac-pair-audit-v1"
_SIDES = ("front", "back")
_WARNINGS = {
    "Different card numbers appear on this card. Check both faces.": "number_conflict",
    "Different publishers appear on this card. Check both faces and the set.": "publisher_conflict",
    "Different publisher dates appear on this card. Check the issue year.": "year_conflict",
    match_evidence.SPORT_CONFLICT: "sport_conflict",
    match_evidence.REPEATED_FACE: "repeated_pair",
}
_MEDIA_ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, ApiError, Image.DecompressionBombError,
                 cv2.error)
Status = Literal["supported", "disputed", "unresolved"]
Prior = tuple[str, str]


@dataclass(frozen=True)
class Finding:
    """An empty binding denotes unavailable or changing evidence. It can never be reused."""

    card_id: str
    status: Status
    reason: str
    binding: str


def warning(finding: Finding) -> str:
    """Map only positive disputes to messages already supported by pair review."""
    if finding.status != "disputed" or not finding.binding:
        return ""
    reasons = set(finding.reason.split("+"))
    if not reasons <= set(_WARNINGS.values()):
        return ""
    if len(reasons) > 1:
        return match_evidence.PAIR_DISPUTED
    return next(name for name, reason in _WARNINGS.items() if reason in reasons)


def eligible(row: dict) -> bool:
    """Exclude owner decisions and known holds before opening a single image."""
    return bool(row.get("card_id") and row.get("card_code") and row.get("read_by") == "Mac"
                and row.get("read_source") == "device" and row.get("price_product") != prices.BY_HAND
                and not protection.held(row) and duplicates.original(row)
                and not capture_quality.pair_flagged(row) and not match_evidence.pair_hold(row))


@dataclass(frozen=True)
class _File:
    path: Path
    stamp: tuple
    digest: str

    def read(self) -> bytes:
        if self.path.resolve(strict=True) != self.path or scanner_evidence.file_stamp(self.path) != self.stamp:
            raise ValueError
        with self.path.open("rb") as stream:
            data = stream.read(reader_pipe.MAX_IMAGE + 1)
        if len(data) > reader_pipe.MAX_IMAGE or hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError
        return data


def _file(path: Path, *, optional=False, jpeg=True) -> _File | None:
    if path.resolve() != path:
        raise ValueError
    try:
        path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    stamp = scanner_evidence.file_stamp(path)
    if not stamp or not stamp[2] or (jpeg and stamp[2] > reader_pipe.MAX_IMAGE):
        raise ValueError
    digest = scanner_evidence._digest_at(path, stamp)
    if not digest or scanner_evidence.file_stamp(path) != stamp:
        raise ValueError
    return _File(path, stamp, digest)


@dataclass(frozen=True)
class _Inputs:
    record: str
    working: tuple[_File, ...]
    kept: tuple[_File, ...]
    sources: tuple[_File, ...]
    witnessed: tuple[_File, ...] | None

    def binding(self, revision, status, reason) -> str:
        # Use ordered content, not machine-local paths or inodes. The row already binds
        # the relative filenames. Stamps are used separately to reject changes in flight.
        groups = [self.working, self.kept, self.sources, self.witnessed or ()]
        history = [a.path != b.path for a, b in zip(self.working, self.kept, strict=True)]
        return activity._hash([revision, self.record, history, [[f.digest for f in group] for group in groups],
                               status, reason])


def _inputs(library: Path, row: dict, prior: Prior | None) -> _Inputs:
    root = library.resolve(strict=True)
    if _safe_card_id(row["card_id"]) != row["card_id"] or not app_cards.intact_sources(root, row):
        raise ValueError
    working, kept, sources, witnessed, missing = [], [], [], [], []
    for side in _SIDES:
        relative = Path(row[side + "_file"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError
        journal = root / capture.ORIGINALS_DIR / relative.relative_to("images")
        current = _file(root / relative)
        working.append(current)
        historical = _file(journal, optional=True)
        if historical is None:
            missing.append(journal)
        kept.append(historical or current)
        candidates = [current, kept[-1]]
        if original := row.get(side + "_original"):
            name = Path(original)
            if not name.is_relative_to(capture.ORIGINALS_DIR) or ".." in name.parts:
                raise ValueError
            source = _file(root / name, jpeg=False)
            sources.append(source)
            if name.suffix.lower() in {".jpg", ".jpeg"} and source.digest == row.get(side + "_input_sha256"):
                candidates.append(source)
        if prior is not None:
            if not isinstance(prior, tuple) or len(prior) != 2:
                raise ValueError
            match = next((f for f in candidates if f.digest == prior[len(witnessed)]), None)
            if not match:
                raise ValueError
            witnessed.append(match)
    for pair in (working, kept, witnessed):
        if pair and pair[0].stamp[:2] == pair[1].stamp[:2]:
            raise ValueError
    # Recheck the entire set after the last digest, including a journal entry that
    # could have appeared while checking the back. A per-file check alone is stale.
    if library.resolve(strict=True) != root or any(_file(name, optional=True) is not None for name in missing):
        raise ValueError
    for file in set(working + kept + sources):
        if file.path.resolve(strict=True) != file.path or scanner_evidence.file_stamp(file.path) != file.stamp:
            raise ValueError
    return _Inputs(activity.version(row), tuple(working), tuple(kept), tuple(sources), tuple(witnessed) or None)


def _label(reading: dict, proof: dict) -> tuple:
    values = [reading.get(k) for k in identify.CODE_FIELDS] + [proof.get(k) for k in ("front", "back", "number")]
    return tuple((value or "").upper().strip() for value in values)


def _saved(row: dict) -> tuple | None:
    # The old title suffix could keep an apostrophe (MVP'S). Never remove a
    # character from the product or printed number to make a code fit.
    expected = identify.card_code(*(row.get(k) or "" for k in identify.CODE_FIELDS))
    if not expected:
        return None
    if row["card_code"] != expected:
        prefix, _, suffix = row["card_code"].rpartition("-")
        surname = next((word for word in reversed(identify._words(row["player"]))
                        if word not in identify.NAME_SUFFIXES and any(c.isalpha() for c in word)), "")
        if ("'" not in surname or suffix.replace("’", "'") != surname
                or prefix + "-" + surname.replace("'", "") != expected):
            return None
    return _label(row, {k: row.get("read_" + k) for k in ("front", "back", "number")})


@dataclass(frozen=True)
class _Observation:
    conflicts: tuple[str, ...] = ()
    supported: tuple | None = None


def _assess(decision: str, payload: dict | None, guide: checklist_search.Index) -> _Observation:
    if decision == "unreadable" and payload is None:
        return _Observation()
    if decision not in ("identify", "review", "dispute") or not isinstance(payload, dict):
        raise ApiError(reader_pipe.BAD_REPLY)
    data = payload.copy()
    verified = data.pop("verified_number", None)
    if (data.keys() != {"reading", "front_rotation", "back_rotation", "suggestions"}
            or any(data[side + "_rotation"] not in (0, 90, 180, 270) for side in _SIDES)):
        raise ApiError(reader_pipe.BAD_REPLY)
    reading = identity_review._device_pair(data | {"review_only": True})
    if reading["read_by"] != "Mac":
        raise ApiError(reader_pipe.BAD_REPLY)
    proof = reading["evidence"]
    conflicts = {_WARNINGS[t] for t in (proof["warning"], reading["identify_note"]) if t in _WARNINGS}
    if decision == "identify" and local_reader._wrong_sport(reading):
        conflicts.add("sport_conflict")
    if verified and proof["number"] != verified:
        conflicts.add("number_conflict")
    if conflicts or decision != "identify" or match_evidence.review_conflict(reading):
        return _Observation(tuple(sorted(conflicts)))
    if not verified and local_reader._other_year(reading, guide):
        return _Observation()
    # Materialize only this printed number from the supplied guide. Loading a live
    # SQLite checklist can synchronize imports, which is forbidden in an audit.
    key = pricedb.card_key(reading)
    numbered = guide.by_number.get(key[2], ())
    if sum(k[:3] == key for k in numbered) != 1:
        return _Observation()
    checklist = sets.Checklist([guide.by_key[k].card() for k in numbered])
    if not local_reader._supported(reading, checklist):
        return _Observation()
    return _Observation(supported=_label(reading, proof))


class Audit:
    """One frozen guide and one lazily opened local pipe. Reuse sequentially for a batch."""

    def __init__(self, helper: Path, guide: bytes, job: Job, stack: ExitStack):
        if job.stop.is_set():
            raise reader_pipe.Stopped
        if not helper.is_absolute() or not os.access(helper, os.X_OK) or not isinstance(guide, bytes):
            raise ValueError("Supply an explicit local Mac reader and a frozen guide.")
        self._path = helper
        self._helper = _file(helper.resolve(strict=True), jpeg=False)
        content = json.loads(guide, object_pairs_hook=reader_pipe._unique)
        content.pop("made_at", None)
        self._revision = POLICY, self._helper.digest, activity._hash(content)
        self._guide, self._job, self._stack = guide, job, stack
        self._reader = None
        self._reads: dict[tuple, _Observation] = {}

    def _check(self, root: Path) -> None:
        if self._job.stop.is_set():
            raise reader_pipe.Stopped
        if (self._helper.path.is_relative_to(root.resolve()) or self._path.resolve(strict=True) != self._helper.path
                or scanner_evidence.file_stamp(self._helper.path) != self._helper.stamp):
            raise ApiError("The Mac reader changed or is inside the collection. Stop the review.")

    def current(self, library: Path, row: dict, finding: Finding | None, *, prior: Prior | None = None) -> bool:
        """Call with a freshly loaded row and guide under the caller's lock. Never starts Vision."""
        if not finding or not finding.binding or finding.card_id != row.get("card_id") or not eligible(row):
            return False
        try:
            self._check(library)
            inputs = _inputs(library, row.copy(), prior)
            self._check(library)
            return (inputs.record == activity.version(row)
                    and finding.binding == inputs.binding(self._revision, finding.status, finding.reason))
        except _MEDIA_ERRORS:
            return False

    def _observe(self, pair: tuple[_File, ...]) -> _Observation:
        key = tuple(f.digest for f in pair)
        if key not in self._reads:
            try:
                blobs = tuple(f.read() for f in pair)
                repeated = local_reader._repeated(*blobs)
            except _MEDIA_ERRORS as error:
                raise ValueError from error
            if repeated:
                result = _Observation(("repeated_pair",))
            else:
                if self._reader is None:
                    pipe = reader_pipe.session(self._helper.path, self._job, self._guide)
                    self._reader = self._stack.enter_context(pipe)
                result = _assess(*self._reader.read(*blobs), checklist_search.index(self._guide))
            self._reads[key] = result
        return self._reads[key]

    def review(self, library: Path, row: dict, *, prior: Prior | None = None) -> Finding | None:
        """Read candidate pairs only. Pipe failures and cancellation stop the job."""
        if not eligible(row):
            return None
        saved = row.copy()
        cid = saved["card_id"]
        self._check(library)
        try:
            inputs = _inputs(library, saved, prior)
        except _MEDIA_ERRORS:
            return Finding(cid, "unresolved", "media_unverified", "")
        try:
            current = self._observe(inputs.working)
            observations = [current]
            if "repeated_pair" not in current.conflicts:
                observations.append(self._observe(inputs.kept))
                if inputs.witnessed:
                    observations.append(self._observe(inputs.witnessed))
        except ValueError:
            return Finding(cid, "unresolved", "media_unverified", "")
        self._check(library)
        try:
            if saved != row or not eligible(row) or inputs != _inputs(library, row, prior):
                return Finding(cid, "unresolved", "changed", "")
            label = _saved(saved)
        except _MEDIA_ERRORS:
            return Finding(cid, "unresolved", "media_unverified", "")
        self._check(library)
        conflicts = {reason for check in observations for reason in check.conflicts}
        if conflicts:
            status, reason = "disputed", "+".join(sorted(conflicts))
        elif not label or any(check.supported and check.supported != label for check in observations):
            status, reason = "unresolved", "identity_mismatch"
        elif inputs.witnessed and observations[-1].supported != label:
            status, reason = "unresolved", "historical_inconclusive"
        elif current.supported == label:
            status, reason = "supported", "exact_current"
        elif inputs.witnessed:
            status, reason = "supported", "exact_prior"
        else:
            status, reason = "unresolved", "current_inconclusive"
        return Finding(cid, status, reason, inputs.binding(self._revision, status, reason))


@contextmanager
def session(helper: Path, guide: bytes, job: Job):
    """Use a helper explicitly selected by the caller. Never start a network service."""
    with ExitStack() as stack:
        yield Audit(helper, guide, job, stack)
