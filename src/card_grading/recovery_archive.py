"""An immutable, review-only package for a physically reconciled, interrupted FF-680W pilot.

Never pass this evidence to the ordinary feeder, import or removal paths. One
load ID owns at most one decision. Its digest must be pinned outside the
package for durable replay protection. Neither a digest nor a human assertion
proves uniqueness in the catalogue. No catalogue or scanner is opened here.
"""
from __future__ import annotations

import copy
import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from card_grading import capture, card_driver, card_replies
from card_grading import scanner_evidence as evidence
from card_grading.recovery_inventory import _PairChecks
from card_grading.recovery_source import PilotSource, inspect_pilot_source
from card_grading.scanner_guard import CaptureError

RECOVERIES = Path("originals/recoveries")
_RECORD = "recovery.json"
_INTENT = "intent.json"
_CONFIRMATION = "confirmation.json"
_SUFFIX = ".evidence"
_SPOOL = {evidence.ACQUISITION, evidence.SPOOL_ORIGIN, "request.json", "sane.json", card_replies.FILE} | {
    f"page_{n:04d}{suffix}" for n in range(1, 2 * max(card_driver.PILOT_COUNTS) + 1)
    for suffix in (".jpg", ".tif", ".part", ".tif.part")
}
_ALLOWED = {_RECORD} | {name + _SUFFIX for name in _SPOOL | {_INTENT, _CONFIRMATION}}
_STALE = "The source or its ownership changed. Keep the evidence and review every physical position again."
_CONFLICT = "This load has different recovery evidence. Keep both copies for review."
_INVALID = "Confirm the entire original load and each physical position against these exact saved files."
_FAILURES = (OSError, RuntimeError, ValueError, TypeError, LookupError, OverflowError, AttributeError)


@dataclass(slots=True)
class _Review:
    """Private to a single import. File identities never enter the portable archive."""

    pairs: _PairChecks = field(default_factory=_PairChecks)
    archive: tuple | None = None

    def pin(self, snapshot: tuple) -> None:
        if self.archive is not None and self.archive != snapshot:
            raise CaptureError(_CONFLICT)
        self.archive = snapshot

    def check_archive(self, library: Path, load_id: str) -> None:
        try:
            self.pin(_snapshot(_target(library, load_id)))
        except _FAILURES as error:
            raise CaptureError(_CONFLICT) from error


@dataclass(frozen=True, slots=True)
class RecoveryArchive:
    """A historical decision. A portable read never establishes that today's source is unchanged."""

    name: str
    load_id: str
    expected_positions: int
    page_pairs: tuple[tuple[int, int], ...]
    source_revision: str
    digest: str
    sealed: tuple[tuple[str, str], ...]
    observed_fragments: tuple[tuple[str, str], ...]
    # One per complete pair. Transport page showing the card front, then clockwise degrees per face.
    orientations: tuple[tuple[int, int, int], ...]
    review_only: bool = field(default=True, init=False)

    def verify_current(self, library: Path, *, _review: _Review | None = None) -> None:
        """Recheck both copies. A future transaction must do so under its own publication lock."""
        try:
            review = _review or _Review()
            checks = review.pairs
            root = _target(library, self.load_id)
            before = _snapshot(root)
            review.pin(before)
            if self != read_recovery(library, self.load_id, expected_digest=self.digest, _checks=checks):
                raise CaptureError(_CONFLICT)
            source = inspect_pilot_source(library, self.name, load_id=self.load_id, _checks=checks)
            if self.source_revision != recovery_revision(source):
                raise CaptureError(_STALE)
            if before != _snapshot(root):
                raise CaptureError(_CONFLICT)
        except _FAILURES as error:
            raise CaptureError(_CONFLICT) from error

    def original(self, page: int, extension: str) -> Path:
        """Library-relative path for a complete original side only. Never a fragment or lone channel."""
        if (type(page) is not int or not 1 <= page <= 2 * len(self.page_pairs)
                or extension not in ("jpg", "tif") or not re.fullmatch("[0-9a-f]{32}", self.load_id)):
            raise CaptureError("Choose a recorded side of a complete pair.")
        return RECOVERIES / self.load_id / f"page_{page:04d}.{extension}{_SUFFIX}"


def _encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _hash(value: object) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _header(source: PilotSource, identity: str) -> dict:
    # D16 pins the independent transfer and the app/CLI confirmation separately
    # from the spool's own acquisition, origin, scanner request and readback.
    _, (_, intent), (_, confirmation) = source._identity[0]
    return {"format": "cardatlas-interrupted-ff680w", "version": 1, "review_only": True,
            "load_id": source.load_id, "spool_sha256": _hash(source.name),
            "expected_positions": source.expected_positions, "page_pairs": source.page_pairs,
            "sealed": dict(source.sealed),
            "observed_fragments": dict(source.observed_fragments),
            "ownership": {_INTENT: intent, _CONFIRMATION: confirmation}, "source_identity": identity}


def recovery_revision(source: PilotSource) -> str:
    """Bind a single physical review to this particular source. Not an ordinary saved-load revision."""
    return _hash(_header(source, _hash(source._identity)))


def _decision(source: PilotSource, revision: str, decision: dict) -> tuple[tuple[int, int, int], ...]:
    """Require explicit per-position confirmation. Never infer a face or generate a default decision."""
    if (type(decision) is not dict or type(decision.get("positions")) is not list
            or len(decision["positions"]) != source.expected_positions):
        raise CaptureError(_INVALID)
    wanted = {"version": 1, "load_id": source.load_id, "source_revision": revision,
              "expected_positions": source.expected_positions, "reconciled": True, "positions": []}
    names = dict(source.sealed).keys() | dict(source.observed_fragments).keys()
    orientations = []
    for position, answer in enumerate(decision["positions"], 1):
        if type(answer) is not dict:
            raise CaptureError(_INVALID)
        item = {"position": position, "reconciled": True, "loose_card": True, "no_prior_association": True}
        if position <= len(source.page_pairs):
            front = answer.get("front_page")
            degrees = answer.get("front_rotation"), answer.get("back_rotation")
            if (type(front) is not int or front not in source.page_pairs[position - 1]
                    or any(type(n) is not int or n not in (0, 90, 180, 270) for n in degrees)):
                raise CaptureError(_INVALID)
            item.update(status="pair", identity_matches=True, front_page=front,
                        front_rotation=degrees[0], back_rotation=degrees[1])
            orientations.append((front, *degrees))
        else:
            stems = (f"page_{2 * position - 1:04d}.", f"page_{2 * position:04d}.")
            item["status"] = "partial" if any(n.startswith(stems) for n in names) else "missing"
        wanted["positions"].append(item)
    if _encode(decision) != _encode(wanted):
        raise CaptureError(_INVALID)
    return tuple(orientations)


def _proof(source: PilotSource, identity: str, decision: dict) -> tuple[RecoveryArchive, bytes]:
    if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}", identity):
        raise CaptureError(_INVALID)
    header = _header(source, identity)
    revision = _hash(header)
    orientations = _decision(source, revision, decision)
    data = _encode(header | {"decision": decision})
    return RecoveryArchive(source.name, source.load_id, source.expected_positions, source.page_pairs,
                           revision, hashlib.sha256(data).hexdigest(), source.sealed,
                           source.observed_fragments, orientations), data


def _target(library: Path, load_id: str) -> Path:
    if not isinstance(load_id, str) or not re.fullmatch("[0-9a-f]{32}", load_id):
        raise CaptureError("Choose an original load ID.")
    target = library.resolve(strict=True) / RECOVERIES / load_id
    if target.resolve() != target:
        raise CaptureError("Keep recovery evidence in this library without links.")
    return target


def _snapshot(root: Path) -> tuple:
    if root.resolve(strict=True) != root or not root.is_dir() or root.name not in os.listdir(root.parent):
        raise CaptureError(_CONFLICT)
    info = root.stat()
    files = {}
    for path in root.iterdir():
        stamp = evidence.file_stamp(path)
        if not stamp or path.lstat().st_nlink != 1 or path.name not in _ALLOWED:
            raise CaptureError(_CONFLICT)
        files[path.name] = stamp
    return info.st_dev, info.st_ino, info.st_ctime_ns, files


def _copy(original: Path, dest: Path, *, durable: bool) -> None:
    if original.resolve(strict=True) != original:
        raise CaptureError(_STALE)
    with os.fdopen(os.open(original, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CaptureError(_STALE)
        with dest.open("xb") as saved:
            shutil.copyfileobj(src, saved, length=1024 * 1024)
            if durable:
                saved.flush()
                os.fchmod(saved.fileno(), 0o400)
                os.fsync(saved.fileno())


def _files(library: Path, source: PilotSource) -> dict[str, Path]:
    folder = library / capture.FAILED_SCANS_DIR / source.name
    intent = evidence.intent_path(library, source.load_id)
    confirmation = evidence._request_path(library, evidence.read_object(intent)["request_id"])
    return {_INTENT: intent, _CONFIRMATION: confirmation,
            **{name: folder / name for name, _ in (*source.sealed, *source.observed_fragments)}}


def _inspect_copy(root: Path, load_id: str, filenames: set[str], scratch: Path,
                  checks: _PairChecks | None) -> PilotSource:
    """Re-use all D16 checks on private byte copies. Never rebuild, complete or shorten any receipt."""
    intent = evidence.read_object(root / (_INTENT + _SUFFIX))
    name = intent["spool"]
    capture.check_batch_name(intent["batch"])
    if not isinstance(name, str) or not re.fullmatch(re.escape(intent["batch"]) + r"-\d{8}-\d{6}-\d{6}", name):
        raise CaptureError(_CONFLICT)
    spool = scratch / capture.FAILED_SCANS_DIR / name
    spool.mkdir(parents=True)
    transfer = evidence.intent_path(scratch, load_id)
    transfer.parent.mkdir(parents=True)
    confirmation = evidence._request_path(scratch, intent["request_id"])
    _copy(root / (_INTENT + _SUFFIX), transfer, durable=False)
    _copy(root / (_CONFIRMATION + _SUFFIX), confirmation, durable=False)
    for original in _SPOOL:
        if original + _SUFFIX in filenames:
            _copy(root / (original + _SUFFIX), spool / original, durable=False)
    request = evidence.read_object(confirmation)
    # Exclude auxiliary rescan and calibration fields even on an otherwise
    # consistent receipt. The direct CLI can explicitly store null targets.
    flipped = intent["turned_sides"] == ["back"]
    expected = {"single_sided": False, "resolution": 600, "full_area": False, "flip": flipped, "flipped": flipped}
    if (not isinstance(request.get("batch"), str) or request["batch"].strip() != intent["batch"]
            or any(k in request and not evidence.same_settings(request[k], v) for k, v in expected.items())
            or any(request.get(k) is not None for k in (*evidence.RESCAN_FIELDS[1:], "rescan_revision", "closer_ids"))
            or any(k in request for k in ("profile", "edge", "feed", "calibration"))):
        raise CaptureError("Only the original loose bulk pilot can be reconciled.")
    return inspect_pilot_source(scratch, name, load_id=load_id, _checks=checks)


def _read(root: Path, load_id: str, expected_digest: str | None, checks: _PairChecks | None = None) -> RecoveryArchive:
    before = _snapshot(root)
    path = root / _RECORD
    digest = evidence.digest(path)
    if expected_digest is not None and digest != expected_digest:
        raise CaptureError(_CONFLICT)
    record = evidence.read_object(path)
    # A backup need not retain the old file identities, or even a live queue.
    # Recover every original byte in a private temporary folder for verification.
    with tempfile.TemporaryDirectory(prefix=".cardatlas-verify-") as scratch:
        source = _inspect_copy(root, load_id, set(before[-1]), Path(scratch).resolve(), checks)
        proof, _ = _proof(source, record["source_identity"], record["decision"])
    if digest != proof.digest or before != _snapshot(root):
        raise CaptureError(_CONFLICT)
    return proof


def read_recovery(library: Path, load_id: str, *, expected_digest: str | None = None,
                  _checks: _PairChecks | None = None) -> RecoveryArchive:
    """Verify a self-contained historical package. Supply a separately retained digest when available."""
    try:
        return _read(_target(library, load_id), load_id, expected_digest, _checks)
    except _FAILURES as error:
        raise CaptureError("Cannot verify the recovery package. Keep the original scan and all evidence.") from error


def _install(stage: Path, target: Path) -> None:
    """Atomic no-replace directory rename. Plain rename can silently replace an empty directory."""
    if sys.platform not in ("darwin", "linux"):
        raise CaptureError("Atomic recovery storage is unavailable on this system.")
    lib = ctypes.CDLL(None, use_errno=True)
    rename = lib.renameatx_np if sys.platform == "darwin" else lib.renameat2
    flags = 4 if sys.platform == "darwin" else 1  # RENAME_EXCL / RENAME_NOREPLACE
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if rename(fd, os.fsencode(stage.name), fd, os.fsencode(target.name), flags):
            code = ctypes.get_errno()
            if code != errno.EEXIST:
                raise OSError(code, os.strerror(code))
        os.fsync(fd)
    finally:
        os.close(fd)


def proposed(source: PilotSource, decision: dict) -> RecoveryArchive:
    """Validate a complete decision before reserving any files. No authority to publish."""
    try:
        if type(source) is not PilotSource:
            raise CaptureError(_INVALID)
        return _proof(source, _hash(source._identity), copy.deepcopy(decision))[0]
    except _FAILURES as error:
        raise CaptureError(_INVALID) from error


def archive_recovery(library: Path, source: PilotSource, decision: dict, *,
                     _review: _Review | None = None) -> RecoveryArchive:
    """Seal one explicit decision. No action on the original spool, scanner, import queue or catalogue."""
    try:
        library = library.resolve(strict=True)
        if type(source) is not PilotSource:
            raise CaptureError(_INVALID)
        review = _review or _Review()
        checks = review.pairs
        target = _target(library, source.load_id)
        proof, data = _proof(source, _hash(source._identity), copy.deepcopy(decision))
        if target.exists():
            review.pin(_snapshot(target))
        source.verify_unchanged(library, checks)
        if review.archive is None and not target.exists():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".transfer-recovery-") as stage:
                folder = Path(stage)
                for name, path in _files(library, source).items():
                    _copy(path, folder / (name + _SUFFIX), durable=True)
                with (folder / _RECORD).open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o400)
                    os.fsync(stream.fileno())
                fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                before = _snapshot(folder)
                _read(folder, source.load_id, proof.digest, checks)
                source.verify_unchanged(library, checks)
                if _target(library, source.load_id) != target or before != _snapshot(folder):
                    raise CaptureError(_CONFLICT)
                _install(folder, target)
                if not folder.exists():
                    # Our directory moved. Its ctime may change on rename, its files must not.
                    # An existing winner leaves the stage intact and gets a full separate read below.
                    installed = _snapshot(target)
                    if installed[:2] != before[:2] or installed[-1] != before[-1]:
                        raise CaptureError(_CONFLICT)
                    review.pin(installed)
        proof.verify_current(library, _review=review)
        return proof
    except _FAILURES as error:
        raise CaptureError("Cannot store this package. Keep every saved file and check the archive.") from error
