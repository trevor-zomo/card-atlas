"""Catalogue receipts for manually reconciled positions of a stopped pilot.

The transfer, review decision and catalogue publication are separate events.
A review never shortens the requested count. The last receipt is permanent,
including after a card is removed from the active collection.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from card_grading import card_driver, catalogue, recovery_archive
from card_grading import scanner_evidence as evidence
from card_grading.scanner_guard import CaptureError

_INVALID = "Cannot verify the recovery history. Keep the library and all original pages together."
_USED = "These pages overlap an earlier import or recovery. Check the original load and catalogue."
_SELECT = "SELECT load_id,digest,revision,requested,pairs,pages,published FROM pilot_recoveries"


@dataclass(frozen=True)
class Reservation:
    load_id: str
    digest: str
    revision: str
    requested: int
    pairs: int
    pages: tuple[tuple[str, str], ...]
    published: tuple[tuple[str, str], ...] = ()
    fragments: tuple[tuple[str, str], ...] = ()

    @property
    def claims(self) -> tuple[tuple[str, str], ...]:
        """A partial write can itself be a decodable image. It can never supply a face."""
        return self.pages + self.fragments

    @classmethod
    def for_package(cls, package: recovery_archive.RecoveryArchive) -> Reservation:
        pages = tuple((name, value) for name, value in package.sealed if evidence.PAGE.fullmatch(name))
        return cls(package.load_id, package.digest, package.source_revision, package.expected_positions,
                   len(package.page_pairs), pages, fragments=package.observed_fragments)

    def matches(self, package: recovery_archive.RecoveryArchive) -> bool:
        other = Reservation.for_package(package)
        return self == other.with_cards(self.published)

    def with_cards(self, cards: tuple[tuple[str, str], ...]) -> Reservation:
        return replace(self, published=cards)

    def encode(self) -> tuple:
        return (self.load_id, self.digest, self.revision, self.requested, self.pairs,
                json.dumps(self.claims), json.dumps(self.published))

    @classmethod
    def decode(cls, values: tuple) -> Reservation:
        key, digest, revision, count, pairs, pages, added = values
        if (not re.fullmatch("[0-9a-f]{32}", key) or not re.fullmatch("[0-9a-f]{64}", digest)
                or not re.fullmatch("[0-9a-f]{64}", revision) or type(count) is not int
                or count not in card_driver.PILOT_COUNTS or type(pairs) is not int or not 0 < pairs < count):
            raise CaptureError(_INVALID)
        claims = tuple(map(tuple, json.loads(pages)))
        if not all(isinstance(name, str) for name, _ in claims):
            raise CaptureError(_INVALID)
        record = cls(key, digest, revision, count, pairs,
                     tuple(item for item in claims if not item[0].endswith(".part")),
                     tuple(map(tuple, json.loads(added))),
                     tuple(item for item in claims if item[0].endswith(".part")))
        expected = {f"page_{n:04d}.{ext}" for n in range(1, 2 * pairs + 1) for ext in ("jpg", "tif")}
        allowed = expected | {f"page_{n:04d}.{ext}" for n in (2*pairs + 1, 2*pairs + 2) for ext in ("jpg", "tif")}
        partial = {f"page_{n:04d}.{ext}" for n in (2*pairs + 1, 2*pairs + 2) for ext in ("part", "tif.part")}
        if (record.encode() != values or not expected <= dict(record.pages).keys() <= allowed
                or not dict(record.fragments).keys() <= partial
                or not all(re.fullmatch("[0-9a-f]{64}", value) for _, value in claims)
                or len(claims) != len(dict(claims))
                or len({value for _, value in record.pages}) != len(record.pages)
                or record.published and (len(record.published) != pairs or len(dict(record.published)) != pairs
                    or not all(isinstance(s, str) and s for pair in record.published for s in pair))):
            raise CaptureError(_INVALID)
        return record


def _records(db: sqlite3.Connection) -> dict[str, Reservation]:
    values = {row[0]: Reservation.decode(row) for row in db.execute(_SELECT)}
    hashes = [sha for item in values.values() for _, sha in item.pages]
    if len(set(hashes)) != len(hashes):
        raise CaptureError(_USED)
    return values


def records(library: Path, *, settled: bool = False, _check=None) -> dict[str, Reservation]:
    """Read even a historical backup without migrating, rebuilding or creating a catalogue."""
    file = library / catalogue.CATALOGUE_DB_FILE
    try:
        sidecars = [file.with_name(file.name + suffix) for suffix in catalogue.DB_TRANSIENT_SUFFIXES]
        if file.is_symlink() or any(path.is_symlink() for path in sidecars):
            raise CaptureError(_INVALID)
        # mode=ro alone creates WAL sidecars even on an old, closed catalogue.
        # Never use immutable when there may be uncheckpointed writes.
        before = evidence.file_stamp(file)
        closed = not any(path.exists() for path in sidecars)
        if not before:
            if file.exists() or not closed:
                raise CaptureError(_INVALID)
            if _check:
                _check(None, set(), {})
            return {}
        def snapshot(immutable: bool):
            uri = file.absolute().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("BEGIN")
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if (settled and "import_publications" in tables and db.execute(
                        "SELECT 1 FROM import_publications WHERE slot IN ('pending','committed')").fetchone()):
                    raise CaptureError("An interrupted import needs review. Keep both libraries.")
                known = _records(db) if "pilot_recoveries" in tables else {}
                if _check:
                    _check(db, tables, known)
                return known

        def current():
            stamp = evidence.file_stamp(file)
            if stamp[:2] != before[:2] or any(path.is_symlink() for path in sidecars):
                raise CaptureError(_INVALID)
            return stamp

        result = snapshot(closed)
        after = current()
        if closed and (before != after or any(path.exists() for path in sidecars)):
            # The work lane and live card view can open the database together.
            # Discard the cold result and ask SQLite for a fresh WAL snapshot.
            # A closed backup or a different database must never pass this way.
            if settled:
                raise CaptureError(_INVALID)
            # A quick writer can also commit and close between the two stamps.
            # In that case recheck the checkpoint without creating WAL files.
            cold = not any(path.exists() for path in sidecars)
            result = snapshot(cold)
            final = current()
            if cold and (after != final or any(path.exists() for path in sidecars)):
                raise CaptureError(_INVALID)
        return result
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
        raise CaptureError(_INVALID) from error


def _guard(library: Path, key: str) -> Path:
    return evidence.intent_path(library, key).with_suffix(".recovery")


def _outcome(item: Reservation) -> dict:
    return {"version": 1, "load_id": item.load_id, "digest": item.digest, "published": item.published}


def check_outcome(library: Path, key: str, item: Reservation | None) -> None:
    """The CSV and even a restored, valid database can predate an irreversible publication."""
    path = _guard(library, key)
    if item and item.published:
        stamp = evidence.file_stamp(path)
        if (not stamp or path.lstat().st_nlink != 1
                or not evidence.same_settings(evidence.read_object(path), _outcome(item))
                or stamp != evidence.file_stamp(path)):
            raise CaptureError(_INVALID)
    elif path.is_symlink() or path.exists():
        raise CaptureError(_INVALID)


def check_outcomes(library: Path, records: dict[str, Reservation],
                   incoming: dict[str, Reservation] | None = None) -> None:
    """A backup may already hold a matching guard from a copy cut off before the database install."""
    expected = {key: item for key, item in records.items() if item.published}
    root = library / ".scan_requests/loads"
    if root.resolve() != library.resolve() / ".scan_requests/loads":
        raise CaptureError(_INVALID)
    if root.exists():
        for path in root.iterdir():
            if path.suffix != ".recovery":
                continue
            key = path.stem
            check_outcome(library, key, expected.pop(key, None) or (incoming or {}).get(key))
    if expected:
        raise CaptureError(_INVALID)


@contextlib.contextmanager
def publishing(library: Path, package: recovery_archive.RecoveryArchive, rows: list[dict]):
    """Flush an independent guard before committing. Never infer a rollback after a restart."""
    item = Reservation.for_package(package)
    published = item.with_cards(tuple((row["card_id"], row["scanned_at"]) for row in rows))
    pending = "SELECT record FROM import_publications WHERE slot='pending'"
    journal = catalogue.review_data(library, pending)
    if not journal or json.loads(journal[0][0]).get("recovery") != package.digest:
        raise CaptureError(_INVALID)
    path = _guard(library, item.load_id)
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".receipt-", delete=False) as stream:
            temp = Path(stream.name)
            try:
                json.dump(_outcome(published), stream, sort_keys=True, allow_nan=False)
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
                stream.close()
                recovery_archive._install(temp, path)  # no replacement, fsync the parent
                if temp.exists():
                    raise CaptureError(_INVALID)
            finally:
                temp.unlink(missing_ok=True)
    except OSError as error:
        raise CaptureError(_INVALID) from error
    stamp = evidence.file_stamp(path)
    check_outcome(library, item.load_id, published)
    try:
        yield
    except BaseException:
        # Only this writer can identify its own failed attempt. A later pending
        # snapshot might instead be an older DB restored over a successful one.
        with contextlib.suppress(Exception):
            if (records(library).get(item.load_id) == item and catalogue.review_data(library, pending) == journal
                    and stamp == evidence.file_stamp(path)):
                path.unlink()
        raise


def _check_archives(library: Path, known: dict[str, Reservation], checksums: set[str], own: str = "") -> None:
    """An interruption after directory install can leave a package without its SQLite pin."""
    if any(sha in checksums for key, item in known.items() if key != own for _, sha in item.claims):
        raise CaptureError(_USED)
    try:
        check_outcomes(library, known)
        root = library / recovery_archive.RECOVERIES
        if root.resolve() != library.resolve() / recovery_archive.RECOVERIES:
            raise CaptureError("Cannot verify original pages outside this library. Check the originals folder.")
        if not root.exists():
            return
        for path in root.iterdir():
            # Ordinary images can also belong to a batch named "recoveries".
            if path.name in known or path.name == own or not re.fullmatch("[a-fA-F0-9]{32}", path.name):
                continue
            package = recovery_archive.read_recovery(library, path.name)
            if any(sha in checksums for _, sha in Reservation.for_package(package).claims):
                raise CaptureError(_USED)
    except (OSError, RuntimeError) as error:
        raise CaptureError(_INVALID) from error


def check_pages(library: Path, checksums: set[str]) -> None:
    """An ordinary folder, copied JPEG or re-upload cannot consume a reserved position."""
    _check_archives(library, records(library), checksums)


_DELETES = "SELECT payload FROM activity WHERE kind='delete' AND undone_by=''"


def _owners(load_id: str, active: set[str], rows, deletions) -> None:
    for row in rows:
        if not isinstance(row, dict):
            raise CaptureError(_INVALID)
        if row.get("load_id") == load_id or any(row.get(f"{s}_input_sha256") in active for s in ("front", "back")):
            raise CaptureError(_USED)
    # A deletion keeps an undoable card and all of its original evidence.
    # Recovering those same bytes first would make undo count a card twice.
    for (raw,) in deletions:
        try:
            for change in json.loads(raw)["cards"].values():
                if "index" not in change:
                    continue
                old = {key: pair[0] for key, pair in change["values"].items()}
                if (old.get("load_id") == load_id or any(
                        old.get(side + "_input_sha256") in active for side in ("front", "back"))):
                    raise CaptureError(_USED)
        except (TypeError, AttributeError, ValueError, KeyError, IndexError, RecursionError) as error:
            raise CaptureError(_INVALID) from error


def _other_packages(library: Path, load_id: str, pages: set[str], active: set[str],
                    known: dict[str, Reservation]) -> None:
    # Two separate interruptions can produce identical empty fragments. They
    # cannot supply evidence, even when their bytes happen to match a page.
    if any(sha in active for key, other in known.items() if key != load_id for _, sha in other.pages):
        raise CaptureError(_USED)
    _check_archives(library, known, pages, load_id)


def preflight(library: Path, load_id: str, sealed, fragments) -> None:
    """Reject known conflicts before physical review. Never migrate a CSV, reserve or publish here."""
    originals = {name: sha for name, sha in sealed if evidence.PAGE.fullmatch(name)}
    pages = set(originals.values())
    if len(pages) != len(originals):
        raise CaptureError("The same saved image appears more than once. Check the physical positions.")
    parts = dict(fragments)
    active = pages | set(parts.values())

    def check(db, tables, known):
        prior = known.get(load_id)
        if prior and (dict(prior.pages) != originals or dict(prior.fragments) != parts):
            raise CaptureError(_USED)
        if prior and prior.published:
            check_outcome(library, load_id, prior)
            return  # Compare verifies and returns the permanent receipt instead of offering Add.
        for table in ("import_acks", "upload_media"):
            if table in tables and db.execute(f"SELECT 1 FROM {table} WHERE load_id=?", (load_id,)).fetchone():
                raise CaptureError(_USED)
        if "cards" in tables:
            rows = (json.loads(raw) for raw, in db.execute("SELECT data_json FROM cards"))
        else:
            path = library / catalogue.CATALOGUE_FILE
            if path.is_symlink():
                raise CaptureError(_INVALID)
            _, rows = catalogue._read_csv_raw(path)
        _owners(load_id, active, rows, db.execute(_DELETES) if "activity" in tables else ())

    known = records(library, _check=check)
    if load_id not in known or not known[load_id].published:
        _other_packages(library, load_id, pages, active, known)


def _unclaimed(library: Path, item: Reservation, rows: list[dict], known: dict[str, Reservation]) -> None:
    previous = known.get(item.load_id)
    if previous is not None and item != previous:
        raise CaptureError(_USED)
    active = {value for _, value in item.claims}
    _owners(item.load_id, active, rows, catalogue.review_data(library, _DELETES))
    _other_packages(library, item.load_id, {sha for _, sha in item.pages}, active, known)


def reserve(library: Path, source, decision: dict, *,
            _review: recovery_archive._Review | None = None) -> recovery_archive.RecoveryArchive:
    """Record one explicit review, with no publication. A crash may leave an unclaimed package."""
    from card_grading import capture, import_publication

    with capture.catalogue_lock(library):
        item = Reservation.for_package(recovery_archive.proposed(source, decision))
        before = records(library)
        check_outcome(library, item.load_id, before.get(item.load_id))
        import_publication.recover_import(library)
        path = library / catalogue.CATALOGUE_FILE
        _, rows = capture.read_catalogue(path)
        _unclaimed(library, item, rows, before)
        package = recovery_archive.archive_recovery(library, source, decision, _review=_review)
        if not item.matches(package):
            raise CaptureError(_INVALID)
        if not capture.catalogue_exists(library):
            capture.write_catalogue(path, [], [])

        def write(db):
            current = _records(db)
            if before != current:
                raise CaptureError(_USED)
            if item.load_id in current:
                return
            if (db.execute("SELECT 1 FROM import_acks WHERE load_id=?", (item.load_id,)).fetchone()
                    or db.execute("SELECT 1 FROM upload_media WHERE load_id=?", (item.load_id,)).fetchone()):
                raise CaptureError(_USED)
            db.execute("INSERT INTO pilot_recoveries VALUES (?,?,?,?,?,?,?)", item.encode())

        catalogue.commit_review(library, write)
        return package


def check_current(library: Path, package: recovery_archive.RecoveryArchive, rows: list[dict], *,
                  _review: recovery_archive._Review | None = None) -> None:
    """Validate the entire reservation again under the same lock as media publication."""
    receipts = records(library)
    item = Reservation.for_package(package)
    if receipts.get(item.load_id) != item:
        raise CaptureError(_USED)
    check_outcome(library, item.load_id, item)
    _unclaimed(library, item, rows, receipts)
    package.verify_current(library, _review=_review)


def mark_added(db: sqlite3.Connection, package: recovery_archive.RecoveryArchive, rows: list[dict]) -> None:
    """Set the permanent receipt in the transaction which publishes all working images."""
    item = Reservation.for_package(package)
    if (_records(db).get(item.load_id) != item or len(rows) != item.pairs or any(
            row.get("load_id") != item.load_id or row.get("manifest_sha256") != item.digest
            or str(row.get("recovery_position")) != str(i) for i, row in enumerate(rows, 1))):
        raise CaptureError(_USED)
    published = item.with_cards(tuple((row["card_id"], row["scanned_at"]) for row in rows))
    encoded = Reservation.decode(published.encode()).encode()[-1]
    if db.execute("UPDATE pilot_recoveries SET published=? WHERE load_id=? AND published='[]'",
                  (encoded, item.load_id)).rowcount != 1:
        raise CaptureError(_USED)


def _stamps(root: Path) -> tuple:
    *folder, files = recovery_archive._snapshot(root)
    return (*folder, tuple(sorted(files.items())))


@lru_cache(maxsize=64)
def _verified(library: Path, item: Reservation, stamps: tuple) -> recovery_archive.RecoveryArchive:
    """Memoize verified metadata only. Never cache original media or a failed check."""
    package = recovery_archive.read_recovery(library, item.load_id, expected_digest=item.digest)
    if not item.matches(package):
        raise CaptureError(_INVALID)
    return package


def historical(library: Path, item: Reservation) -> recovery_archive.RecoveryArchive:
    """A replacement, removal or addition invalidates the complete package verification."""
    try:
        root = recovery_archive._target(library, item.load_id)
        before = _stamps(root)
        package = _verified(library, item, before)
        if before != _stamps(root):
            raise CaptureError(_INVALID)
        return package
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        raise CaptureError(_INVALID) from error


def moved_pair(row: dict) -> bool:
    """Only the two original pages of a published position share its physical review.

    Turning or reversing those faces preserves the pair. The ordinary source
    checks verify each page, even when an exchange has moved it to another card.
    """
    if not row.get("recovery_position") or not (row.get("front_backing") or row.get("back_backing")):
        return False
    try:
        n = 2 * int(row["recovery_position"])
        root = recovery_archive.RECOVERIES / row["load_id"]
        expected = {str(root / f"page_{page:04d}.tif.evidence") for page in (n - 1, n)}
        pages = [row.get(s + "_original") for s in ("front", "back") if row.get(s + "_backing")]
        return len(set(pages)) != len(pages) or not expected.issuperset(pages)
    except (TypeError, ValueError, KeyError):
        return True


def original(library: Path, row: dict, side: str, *, jpeg: bool = False,
             pins: dict[str, Reservation] | None = None) -> Path:
    """Ordinary retakes have a working image only. Never serve their old scanner page."""
    path = _source(library, row, side, jpeg=jpeg, pins=records(library) if pins is None else pins)
    if path is None:
        raise CaptureError(_INVALID)
    return path


def _source(library: Path, row: dict, side: str, *, pins: dict[str, Reservation], jpeg: bool = False) -> Path | None:
    """Bind every repair to its historical position, even after both scans have been replaced."""
    from card_grading import capture, protection, scan_backing

    item = pins.get(row.get("load_id") or "")
    if (not item or item.revision != row.get("source_digest") or item.digest != row.get("manifest_sha256")
            or not item.published or row.get("folder_originals")):
        raise CaptureError(_INVALID)
    check_outcome(library, item.load_id, item)
    entries = {(cid, stamp): str(i) for i, (cid, stamp) in enumerate(item.published, 1)}
    ordinal = entries.get((row["card_id"], row["scanned_at"]))
    if not ordinal or str(row.get("recovery_position")) != ordinal:
        raise CaptureError(_INVALID)
    package = historical(library, item)
    path = Path(row.get(side + "_original") or "")
    if path.suffix != ".evidence":
        # A protected retake keeps its own source bytes. Neither kind of photo
        # establishes a physical scale or a right to use a reserved scanner page.
        raw = row.get(side + "_input_sha256") or ""
        crop = row.get(side + "_crop_sha256") or ""
        if (jpeg or row.get("capture_source") != "photo" or row.get("dpi") or row.get("card_size")
                or row.get("sides") != capture.SIDES_BY_HAND
                or not re.fullmatch("[0-9a-f]{32}", row.get("image_revision") or "")
                or row.get(side + "_backing") or row.get(side + "_backing_sha256") or not row.get(side + "_file")
                or not all(re.fullmatch("[0-9a-f]{64}", value) for value in (raw, crop))
                or any(sha in (raw, crop) for pin in pins.values() for _, sha in pin.claims)):
            raise CaptureError(_INVALID)
        if not row.get(side + "_original"):
            return None
        owner, _, token = path.stem.rpartition("_source_")
        saved = capture.photo_source(library, row, side)
        if owner not in dict(item.published) or len(token) != 32 or not saved or not evidence.matches(saved, raw):
            raise CaptureError(_INVALID)
        return saved
    for pair in package.page_pairs:
        for page in pair:
            if package.original(page, "tif") == path:
                expected = dict(item.pages)[f"page_{page:04d}.tif"]
                if row.get(side + "_input_sha256") != expected:
                    raise CaptureError(_INVALID)
                if not scan_backing.intact_reading(row, side):
                    raise CaptureError(_INVALID)
                if (row.get(side + "_file") and not protection.held(row)
                        and scan_backing.read(row, side).get("paired") is not True):
                    raise CaptureError(_INVALID)
                return library / package.original(page, "jpg" if jpeg else "tif")
    raise CaptureError(_INVALID)


def intact(library: Path, row: dict, *, pins: dict[str, Reservation] | None = None) -> bool:
    try:
        pins = records(library) if pins is None else pins
        for side in ("front", "back"):
            _source(library, row, side, pins=pins)
        return row["front_input_sha256"] != row["back_input_sha256"]
    except (CaptureError, OSError, RuntimeError, TypeError, ValueError, KeyError):
        return False
