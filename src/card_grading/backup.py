"""Copy a card library to another folder, such as an external disk or a folder that syncs to the cloud.

USAGE:
    card-grading-backup --library ./my_cards --to /Volumes/Backup

The library goes to ``<to>/<name of the library>``. Unchanged files and saved loads are reused.
Each run keeps a dated copy of the catalogue (``catalogues/cards-20260101-120000.csv``). Replaced
or recovered loads move to ``catalogues/recovery-<timestamp>/`` with their old settings, outside
the queue for retry.
Two libraries whose folders have the same name need two folders to back up to: a backup that holds
none of the library's cards is taken for that of another one, and is left alone. So is one that was
opened in the app and worked in since: its cards are in no list that the backups keep.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from card_grading import backup_publication, pricedb, prices, recovery_archive, recovery_reservations, scanner_evidence
from card_grading import catalogue as catalogue_store
from card_grading.capture import (
    CATALOGUE_FILE,
    FAILED_META_FILE,
    FAILED_SCANS_DIR,
    LOCK_FILE,
    SET_ASIDE,
    _retained_receipt,
    catalogue_lock,
    is_saved_scan,
    recover_import,
    retained_folders,
)

# what is not worth a place in the backup: it is made again from the rest
SKIPPED_FOLDERS = ("training_data",)
RECOVERY_FILES = (FAILED_META_FILE, prices.PENDING_FILE)


class BackupError(Exception):
    """The backup could not be made; the message says why."""


def _same(a: Path, b: Path) -> bool:
    if not b.is_file() or a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as left, b.open("rb") as right:
        while chunk := left.read(1024 * 1024):
            if chunk != right.read(len(chunk)):
                return False
    return True


def _saved_loads(library: Path, *, destination: bool = False) -> dict[Path, set[Path]]:
    """Treat a spool as one unit, including partial pages and any scanner-specific receipts."""
    root = library / FAILED_SCANS_DIR
    if root.is_symlink():
        raise BackupError(f"Cannot back up linked saved scans in {library}")
    loads = {}
    try:
        retained = retained_folders(library)
    except (OSError, scanner_evidence.CaptureError) as error:
        raise BackupError(f"Check the retained pages in Originals. {error}") from error
    for item in [*root.glob("*"), *retained]:
        if item.name.startswith("."):
            continue   # an interrupted removal
        if item.is_symlink():
            raise BackupError(f"Cannot back up a linked saved scan: {item}")
        if item.is_dir() and not is_saved_scan(item / "pages" if item in retained else item):
            if destination:
                raise BackupError(f"A scan is running in {library}. Close the destination library first")
            continue
        # A jammed page can also be a file directly under failed_scans.
        files = set()
        for path in item.rglob("*") if item.is_dir() else (item,):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise BackupError(f"Expected a regular saved scan file: {path}")
            if path.is_file():
                files.add(path.relative_to(library))
        loads[item.relative_to(library)] = files
    return loads


def _recovery_files(library: Path, loads: dict[Path, set[Path]], stage: Path) -> dict[str, Path]:
    """Keep the shared settings for saved folders only. A scan in progress already has an entry."""
    sources = {name: library / name for name in RECOVERY_FILES if (library / name).is_file()}
    if FAILED_META_FILE in sources:
        path = sources[FAILED_META_FILE]
        try:
            settings = scanner_evidence.read_object(path)
        except scanner_evidence.CaptureError as error:
            raise BackupError(str(error)) from error
        # A retry may already have renamed its folder while waiting on the catalogue lock.
        names = {load.name for load in loads if load.parent == Path(FAILED_SCANS_DIR)}
        saved = {name: value for name, value in settings.items() if name in names}
        if not saved:
            del sources[FAILED_META_FILE]
        elif saved != settings:
            sources[FAILED_META_FILE] = stage / "saved-settings.json"
            scanner_evidence.atomic_json(sources[FAILED_META_FILE], saved)
    return sources


def _copy_receipt(source: Path, dest: Path) -> None:
    shutil.copy2(source, dest)
    if not _same(source, dest):
        raise BackupError(f"Could not verify the copy of {source.name}")


def _recovery_snapshot(library: Path, target: Path, stage: Path, history: Path, install) -> tuple[int, int]:
    """Stage complete changed loads. Keep the previous queue if catalogue publication fails."""
    current = _saved_loads(library)
    previous = _saved_loads(target, destination=True)
    changed = previous.keys() - current.keys()
    copied = total = 0
    for load, files in current.items():
        total += len(files)
        if files == previous.get(load) and all(_same(library / name, target / name) for name in files):
            continue
        changed.add(load)
        (stage / load).parent.mkdir(parents=True, exist_ok=True)
        if (library / load).is_dir():
            shutil.copytree(library / load, stage / load, symlinks=True)
        else:
            shutil.copy2(library / load, stage / load)
        copied += len(files)

    staged = _saved_loads(stage)
    if (staged != {load: current[load] for load in changed & current.keys()}
            or any(not _same(library / p, stage / p) for files in staged.values() for p in files)):
        raise BackupError("A saved scan changed while it was being copied. Try the backup again")

    for name in RECOVERY_FILES:
        for path in (library / name, target / name):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise BackupError(f"Expected a regular recovery file: {path}")
    sources = _recovery_files(library, current, stage)
    for name, source in sources.items():
        total += 1
        if not _same(source, target / name):
            _copy_receipt(source, stage / name)
            copied += 1

    retired = changed & previous.keys()
    # Save the original settings before the first rename, even when only the pages changed.
    for name in RECOVERY_FILES:
        keep_settings = name == FAILED_META_FILE and retired and name in sources
        if (target / name).is_file() and ((stage / name).exists() or keep_settings):
            saved = stage / f"previous-{name}"
            _copy_receipt(target / name, saved)
            install(saved, history / name)

    # Old pages leave first. Install the matching settings before exposing any new pages.
    for load in retired:
        install(target / load, history / load)
    for name in RECOVERY_FILES:
        old, new = target / name, stage / name
        if old.is_file() and name not in sources:
            install(old, history / name)
        elif new.exists():
            install(new, old)
    for load in staged:
        install(stage / load, target / load)
    return copied, total


def _package_path(relative: Path) -> bool:
    # A collector can also have an ordinary image batch called "recoveries".
    return (len(relative.parts) >= 3
            and tuple(s.casefold() for s in relative.parts[:2]) == recovery_archive.RECOVERIES.parts
            and re.fullmatch("[0-9a-fA-F]{32}", relative.parts[2]) is not None)


def _package_stamps(library: Path) -> dict[str, tuple]:
    root = library / recovery_archive.RECOVERIES
    if root.resolve() != root:
        raise BackupError("Cannot back up recovery packages through a link.")
    if not root.exists():
        return {}
    return {entry.name: recovery_archive._snapshot(entry)
            for entry in root.iterdir() if _package_path(entry.relative_to(library))}


@dataclass(frozen=True)
class _RecoveryPackages:
    """Both inventories are bound to the same historical decisions, independent of the live queue."""

    source: dict[str, tuple]
    destination: dict[str, tuple]
    current: dict[str, recovery_reservations.Reservation]
    previous: dict[str, recovery_reservations.Reservation]
    copied: int

    def verify(self, library: Path, target: Path) -> None:
        try:
            if (self.source != _package_stamps(library) or self.destination != _package_stamps(target)
                    or self.current != recovery_reservations.records(library)
                    or self.previous != recovery_reservations.records(target)):
                raise BackupError("A recovery package changed during the backup. Keep both copies.")
        except (OSError, RuntimeError, scanner_evidence.CaptureError) as error:
            raise BackupError("Cannot recheck the recovery packages. Keep both copies.") from error


def _copy_recovery(source: Path, dest: Path, stamp: tuple, digest: str) -> tuple:
    """Install one whole verified package. No per-file merge or replacement of an existing decision."""
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".transfer-recovery-") as temp:
        folder = Path(temp)
        for name in stamp[-1]:
            recovery_archive._copy(source / name, folder / name, durable=True)
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        before = recovery_archive._snapshot(folder)
        recovery_archive._read(folder, source.name, digest)
        if stamp != recovery_archive._snapshot(source) or before != recovery_archive._snapshot(folder):
            raise BackupError("A recovery package changed while copying. Keep both copies.")
        recovery_archive._install(folder, dest)
        installed = recovery_archive._snapshot(dest)
        recovery_archive._read(dest, source.name, digest)
        return installed


def _backup_packages(library: Path, target: Path) -> _RecoveryPackages:
    """Validate both sides before the first install, including unreserved evidence from an interrupted review."""
    try:
        source, destination = _package_stamps(library), _package_stamps(target)
        if destination.keys() - source.keys():
            raise BackupError("The backup holds a later recovery decision. Keep it and choose a different folder.")
        current = recovery_reservations.records(library)
        previous = recovery_reservations.records(target)
        recovery_reservations.check_outcomes(library, current)
        recovery_reservations.check_outcomes(target, previous, current)
        if (current.keys() - source.keys() or previous.keys() - destination.keys()
                or previous.keys() - current.keys()):
            raise BackupError("A reserved load or its package is missing. Keep both copies and check recovery history.")
        digests = {}
        for key in source:
            package = recovery_archive.read_recovery(library, key)
            digests[key] = package.digest
            if key in current and not current[key].matches(package):
                raise BackupError("The recovered files disagree with the catalogue. Keep both copies.")
            if key in previous and (not previous[key].matches(package)
                                    or previous[key].published and previous[key] != current[key]):
                raise BackupError("The backup has a later recovery decision. Keep both copies.")
        for key in destination:
            recovery_archive.read_recovery(target, key, expected_digest=digests[key])
        copied = 0
        for key in sorted(source.keys() - destination.keys()):
            original = recovery_archive._target(library, key)
            saved = recovery_archive._target(target, key)
            destination[key] = _copy_recovery(original, saved, source[key], digests[key])
            copied += len(source[key][-1])
        packages = _RecoveryPackages(source, destination, current, previous, copied)
        packages.verify(library, target)
        return packages
    except (*recovery_archive._FAILURES, scanner_evidence.CaptureError) as error:
        raise BackupError("Cannot verify the recovery packages. Keep both copies and check the saved scans.") from error


def _verify(db: Path) -> None:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        if (conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or conn.execute("PRAGMA foreign_key_check").fetchone()):
            raise BackupError(f"Snapshot verification failed for {db.name}")


def _originals(library: Path) -> dict:
    """A protected upload's immutable pages still need a backup if someone edited their CSV pointers."""
    originals = {}
    for load, record in catalogue_store.review_data(library, "SELECT load_id, files FROM upload_media"):
        for relative, checksum in json.loads(record)["files"].items():
            path = Path(relative)
            if path.parent.parent == Path("originals") and "_source_" in path.stem:
                cid = path.stem.rsplit("_source_", 1)[0]
                originals.setdefault((load, cid), {})[relative] = checksum
    return originals


def _verify_media(library: Path, rows: list[dict], originals: dict, *, pins=None) -> None:
    """Check every referenced image and all pages of each receipted transfer, including Epson streams."""
    expected: dict[Path, str] = {}

    def require(relative, checksum) -> None:
        path = library / relative
        if (not relative or Path(relative).is_absolute() or ".." in Path(relative).parts
                or path.resolve() != path or not scanner_evidence.file_stamp(path)
                or (checksum and expected.get(path) and expected[path] != checksum)):
            raise BackupError(f"Cannot verify {relative}. Check the original library before backing up.")
        expected[path] = checksum or expected.get(path, "")

    for row in rows:
        recorded = originals.get((row.get("load_id"), row.get("card_id")), {})
        for name, checksum in recorded.items():
            require(name, checksum)
        for side in ("front", "back"):
            for kind, digest in (("file", "crop"), ("fragment", "fragment"), ("original", "input")):
                relative = row.get(f"{side}_{kind}")
                checksum = row.get(f"{side}_{digest}_sha256")
                if (kind == "original" and checksum in recorded.values()
                        and relative in (row.get("front_file"), row.get("back_file"))):
                    # The working JPEG is checked separately. The receipt above binds
                    # the actual original, even when the sheet points at that JPEG.
                    continue
                if relative or (checksum and kind != "original"):
                    require(relative or "", checksum)
        if row.get("recovery_position") or any(
                Path(row.get(side + "_original") or "").suffix == ".evidence" for side in ("front", "back")):
            if not recovery_reservations.intact(library, row, pins=pins):
                raise BackupError("The recovered position and its original evidence disagree. Keep both copies.")
            continue
        if not row.get("source_digest"):
            continue
        key = row.get("load_id") or ""
        if not key or Path(key).name != key or key in (".", ".."):
            raise BackupError("Check the acquisition ID before backing up.")
        directory = scanner_evidence.ARCHIVES / key
        manifest = directory / "manifest.json"
        first = library / manifest not in expected
        require(manifest, row.get("manifest_sha256"))
        if first:
            try:
                record = scanner_evidence.read_object(library / manifest)
            except scanner_evidence.CaptureError as error:
                raise BackupError(str(error)) from error
            files = record.get("files")
            if (record.get("source_digest") != row["source_digest"] or record.get("load_id") != key
                    or not isinstance(files, dict) or not files):
                raise BackupError("The archive and catalogue disagree. Keep both copies and check the original load.")
            for name, checksum in files.items():
                if Path(name).name != name or not isinstance(checksum, str) or not checksum:
                    raise BackupError("Check the archived filenames and checksums before backing up.")
                require(directory / name, checksum)

    def check(item):
        path, checksum = item
        if checksum and not scanner_evidence.matches(path, checksum):
            raise BackupError(f"Could not verify {path.relative_to(library)}. Check the original files.")

    scanner_evidence._map_files(check, list(expected.items()))


def _scans(rows: list[dict]) -> dict[tuple, dict]:
    return {(row.get("card_id"), row.get("scanned_at")): row for row in rows}


def _told(rows: list[dict]) -> list[dict]:
    """What a list of the cards tells of them: no columns without a value, no lines without a card, and none of the
    spaces around the name of a column, which an earlier version kept."""
    told = [{name.strip(): value for name, value in row.items() if value and name.strip()} for row in rows]
    return [row for row in told if row]


def _goes_on_from(library: Path, copy: Path) -> bool:
    """Whether the library knows the last thing that the owner did in the copy: then it was made of it since."""
    newest = catalogue_store.review_data(
        copy, "SELECT id FROM activity WHERE kind != 'prices' ORDER BY seq DESC LIMIT 1")
    return bool(newest and catalogue_store.review_data(library, "SELECT 1 FROM activity WHERE id = ?", newest[0]))


def _saved_receipts(library: Path, *, destination: bool) -> dict[Path, Path]:
    """Find immutable receipts by acquisition ID, including a spool renamed by the collector."""
    known, unknown = {}, {}
    for load in _saved_loads(library, destination=destination):
        folder = library / load
        if load.parent == SET_ASIDE:
            _retained_receipt(library, folder)
            folder = folder / "pages"
        if not folder.is_dir():
            continue
        try:
            key = scanner_evidence.read_object(folder / scanner_evidence.ACQUISITION).get("load_id")
            known[scanner_evidence.intent_path(library, key)] = folder
        except scanner_evidence.CaptureError:
            unknown[load.name] = folder
    # A crash or missing portable marker need not destroy the independent
    # receipt. Search history only when a saved spool has no readable ID.
    if unknown:
        receipts = library / ".scan_requests/loads"
        if receipts.resolve() != receipts:
            raise BackupError("Cannot check saved scans through a link.")
        for old in receipts.glob("*.json"):
            with contextlib.suppress(scanner_evidence.CaptureError):
                record = scanner_evidence.read_object(old)
                name = record.get("spool")
                if isinstance(name, str) and name in unknown and record.get("load_id") == old.stem:
                    known[scanner_evidence.intent_path(library, old.stem)] = unknown[name]
    return known


def _require_saved_evidence(library: Path, target: Path) -> None:
    """Check a previous transfer before replacing any of its pages or independent receipts."""
    previous = _saved_receipts(target, destination=True)
    if not previous:
        return
    current = _saved_receipts(library, destination=False)
    for old, backup in previous.items():
        intent = scanner_evidence.intent_path(library, old.stem)
        if not intent.is_file() or (old.is_file() and not _same(old, intent)):
            raise BackupError(f"{target} holds a saved scan from another library or a changed acquisition. "
                              "Choose a different folder.")
        record = scanner_evidence.read_object(intent)
        if request := record.get("request_id"):
            confirmation = scanner_evidence._request_path(target, request)
            if confirmation.is_file() and not _same(confirmation, scanner_evidence._request_path(library, request)):
                raise BackupError("The original scan confirmation changed. Keep both copies.")
        folder = current.get(intent)
        if folder is None:
            continue  # Removed loads move into the backup history.
        meta = scanner_evidence.acquisition_settings(library, folder)
        if meta.get("load_id") != old.stem:
            raise BackupError("The saved scan lost its acquisition receipt. Keep both copies.")
        received = record.get("received")
        if isinstance(received, dict) and isinstance(received.get("files"), dict):
            for name, checksum in received["files"].items():
                if (Path(name).name != name or not isinstance(checksum, str)
                        or not scanner_evidence.matches(folder / name, checksum)):
                    raise BackupError("The saved pages changed after acquisition. Keep both copies.")
        elif received is None:
            # A process can die before it records any hashes.
            if any(not _same(path, folder / path.name) for path in backup.iterdir()
                   if scanner_evidence.PAGE.fullmatch(path.name)):
                raise BackupError("The interrupted scan changed. Keep both copies.")


def _same_acquisition(first: dict, second: dict) -> bool:
    # Old catalogues predate load IDs. Modern loads can share a position and second of capture.
    return not first.get("load_id") or not second.get("load_id") or first["load_id"] == second["load_id"]


def _reference_stamp(library: Path, copy: Path, *, standalone: bool) -> str:
    """Pin the closed snapshot, including older guides without a revision token."""
    digest = scanner_evidence.digest(copy / pricedb.DB_FILE)
    if not standalone:
        return digest  # The cards and Activity already identify the source library.
    source = library / pricedb.DB_FILE
    if not source.is_file() or not pricedb.revision(copy):
        return ""
    st = source.stat()
    return json.dumps([st.st_dev, st.st_ino, digest])


def _require_same_library(library: Path, target: Path, rows: list[dict]) -> None:
    """Refuse to overwrite another library, a changed backup or a recoverable saved load."""
    try:
        _require_saved_evidence(library, target)
        if not catalogue_store.catalogue_exists(target):
            if (target / pricedb.DB_FILE).is_file():
                raise BackupError("The destination already contains a reference database. Choose another folder.")
            return
        # Never rewrite a destination's pending journal or rebuild a damaged
        # destination from its CSV before checking its permanent receipts.
        recovery_reservations.records(target, settled=True)
        catalogue_store.refresh_mirror(target)
        sheet = target / CATALOGUE_FILE
        cards = catalogue_store.read_catalogue(sheet)[1]
        if (target / pricedb.DB_FILE).is_file():
            mark = catalogue_store.review_data(target, "SELECT value FROM meta WHERE key='reference_backup'")
            if mark:
                matches = mark[0][0] == _reference_stamp(library, target, standalone=not cards)
            else:
                matches = bool(cards)  # Older backups with cards predate stamps. The first update adds one.
            if not matches:
                raise BackupError("The destination has independent reference data. Keep both copies and choose "
                                  "another folder.")
        if not catalogue_store.csv_mirror() and sheet.is_file():
            # The backup has its own export, even when the live library has no
            # mirror. Never silently replace edits made to the destination copy.
            meta = dict(catalogue_store.review_data(target, "SELECT key, value FROM meta"))
            if (catalogue_store._mirror_hash(sheet) != catalogue_store._seen_sha256(meta)
                    and catalogue_store._read_csv_raw(sheet)[1] != cards):
                raise BackupError(f"{sheet} has independent edits. Keep both copies and choose another folder.")
    except (OSError, sqlite3.Error, scanner_evidence.CaptureError) as error:
        raise BackupError(f"Cannot verify the previous backup. Keep both copies. {error}") from error
    there, current = _scans(cards), _scans(rows)
    if there and not any(_same_acquisition(there[key], current[key]) for key in there.keys() & current.keys()):
        raise BackupError(f"{target} is the backup of another library: none of its {len(there)} card(s) is in this "
                          "one. Choose another folder")
    here, last = _told(cards), None
    # (the last list but one is that of the cards when a backup was cut off between the two)
    for archived in sorted((target / "catalogues").glob("cards-*.csv"), reverse=True):
        with contextlib.suppress(OSError):
            listed = _told(catalogue_store._read_csv_raw(archived)[1])
            if listed == here:
                return
            last = listed if last is None else last
    if last is None:
        # A raw clone may share every acquisition ID and still hold a different edit or undo.
        known = _scans(_told(rows))
        history = catalogue_store.review_data(target, "SELECT 1 FROM activity WHERE kind != 'prices' LIMIT 1")
        if (any(known.get(key) != row for key, row in _scans(here).items())
                or history and not _goes_on_from(library, target)):
            raise BackupError(f"{target} has no dated backup confirming these changes. Keep both copies "
                              "and choose another folder.")
        _verify_media(target, cards, _originals(target))
    else:
        before, known = _scans(last), _scans(_told(rows))
        lost = {scan for scan, row in _scans(here).items() if before.pop(scan, None) != row and known.get(scan) != row}
        if _goes_on_from(library, target):   # all that the library may still lack are new scans: Activity has none
            lost -= known.keys()
        else:
            lost |= before.keys() & known.keys()
        if lost:
            cards = len({card_id for card_id, _ in lost})
            raise BackupError(f"{cards} card(s) were changed in {target} itself since the last backup, which would "
                              "be lost. Choose another folder, or move this one away first")


def _require_closed(target: Path) -> None:
    """Refuse while a program is at work in a database of the backup.

    SQLite keeps files beside a database while it is open. A program that was ended, or that only looked,
    leaves them behind: they are folded into the database here, which takes them away unless it is in use.
    (The app opens a database for each request alone: see ``_require_same_library`` for what it did there.)
    """
    for name in (catalogue_store.CATALOGUE_DB_FILE, pricedb.DB_FILE):
        db = target / name
        beside = [target / (name + suffix) for suffix in catalogue_store.DB_TRANSIENT_SUFFIXES]
        if db.is_file() and any(path.exists() for path in beside):
            with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(db)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if any(path.exists() for path in beside):
            raise BackupError(f"Close the destination library before replacing {name}")


def back_up(library: Path, destination: Path) -> tuple[int, int]:
    """Bring the backup of a library in ``destination`` up to date. Returns the files copied and the files in all."""
    library, destination = library.resolve(), destination.expanduser().resolve()
    has_guide = (library / pricedb.DB_FILE).is_file()
    if not catalogue_store.catalogue_exists(library) and not has_guide and not (library / FAILED_SCANS_DIR).is_dir():
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target.is_symlink() or target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    target.mkdir(parents=True, exist_ok=True)
    copied = total = 0
    with catalogue_lock(library), catalogue_lock(target), backup_publication.staging(target) as stage:
        csv = library / CATALOGUE_FILE
        try:
            recover_import(library)
            catalogue_store.refresh_mirror(library)
        except scanner_evidence.CaptureError as error:
            raise BackupError(str(error)) from error
        expected = catalogue_store.read_catalogue(csv)
        has_catalogue = catalogue_store.catalogue_exists(library)
        if not has_catalogue and not has_guide:
            # A jam on the first pass can leave the only copy of the pages in the
            # recovery queue. Never manufacture a catalogue in the source library.
            if not any(load.parent == SET_ASIDE or
                       (library / load).is_dir() and any(scanner_evidence.page_inventory(library / load))
                       for load in _saved_loads(library)):
                raise BackupError(f"{library} has no catalogue or saved pages: there is nothing to back up")
        elif has_catalogue and catalogue_store.csv_mirror() and not csv.exists():
            catalogue_store.export_csv(library)
        _require_closed(target)
        _require_same_library(library, target, expected[1])
        originals = _originals(library)
        _verify_media(library, expected[1], originals)
        packages = _backup_packages(library, target)
        copied += packages.copied
        total += sum(len(stamp[-1]) for stamp in packages.source.values())
        changes = []
        sources = sorted(library.rglob("*"))
        for source in sources:
            relative = source.relative_to(library)
            if _package_path(relative):
                if relative.parts[2] not in packages.source:
                    raise BackupError("The recovery packages changed. Keep both copies and try the backup again.")
                continue
            if (not source.is_file() or relative.parts[0] in (*SKIPPED_FOLDERS, FAILED_SCANS_DIR, *RECOVERY_FILES)
                    or (relative.is_relative_to(SET_ASIDE) and len(relative.parts) > 3
                        and len(relative.parts[2]) == 32)
                    or any(part.startswith((".transfer-", ".receipt-")) for part in relative.parts)
                    or source.name.endswith((".tmp", ".swap", *catalogue_store.DB_TRANSIENT_SUFFIXES))
                    or source.name == LOCK_FILE
                    or relative in (Path(CATALOGUE_FILE), Path(catalogue_store.CATALOGUE_DB_FILE),
                                    Path(pricedb.DB_FILE))):
                continue
            copy = target / relative
            if source.is_symlink() or copy.is_symlink() or copy.resolve() != copy:
                raise BackupError(f"Cannot back up {relative} through a link.")
            try:
                changed = not _same(source, copy)
                if changed:
                    staged = stage / "copies" / relative
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, staged)
                    if not _same(source, staged):
                        raise BackupError(f"Could not verify the backup of {relative}. Keep the original files.")
            except FileNotFoundError:
                if source.exists():
                    raise
                continue   # removed just now: the pages of a scan that is in the library since
            total += 1
            if changed:
                changes.append((staged, copy))
                copied += 1

        # The CSV is generated from the frozen database, even when a stale mirror exists.
        db = stage / catalogue_store.CATALOGUE_DB_FILE
        if has_catalogue:
            catalogue_store.backup_database(library / db.name, db)
        else:
            catalogue_store.write_catalogue(stage / CATALOGUE_FILE, [], [], sync_csv=False)
        _verify(db)
        try:
            if recovery_reservations.records(stage, settled=True) != packages.current:
                raise BackupError("The backup is missing a recovery receipt. Keep both copies.")
        except scanner_evidence.CaptureError as error:
            raise BackupError(str(error)) from error
        snapshot = catalogue_store.export_csv(stage)
        if (catalogue_store.read_catalogue(snapshot) != expected
                or _told(catalogue_store._read_csv_raw(snapshot)[1]) != _told(expected[1])):
            raise BackupError("Restored catalogue differs from the live catalogue")
        price = stage / pricedb.DB_FILE
        if (library / price.name).is_file():
            pricedb.backup_database(library / price.name, price)
            _verify(price)
            mark = _reference_stamp(library, stage, standalone=not expected[1])
            if not mark:
                raise BackupError("Cannot verify the reference database before the first scan.")
            with contextlib.closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("INSERT OR REPLACE INTO meta VALUES ('reference_backup', ?)", (mark,))
        _require_closed(target)
        archive = target / "catalogues"
        if archive.is_symlink():
            raise BackupError("Cannot save backup history through a link")
        archive.mkdir(exist_ok=True)
        stamp = f"{datetime.datetime.now():%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:8]}"
        dated = stage / f"cards-{stamp}.csv"
        _copy_receipt(snapshot, dated)
        early, late = [], []

        def schedule(source, dest):
            early.append((source, dest))

        added, count = _recovery_snapshot(library, target, stage, archive / f"recovery-{stamp}", schedule)
        early.extend(changes)
        copied += added
        total += count
        for item in (price, snapshot):
            if item.exists():
                total += 1
                changed = not _same(item, target / item.name)
                copied += int(changed)
                if changed or item == snapshot:
                    late.append((item, target / item.name))
        late.append((dated, archive / dated.name))
        with backup_publication.publish(target, db, early, late):
            # The destination still has its previous catalogue. Bind its new
            # immutable files to the source snapshot before installing the DB.
            _verify_media(target, expected[1], originals, pins=packages.current)
            packages.verify(library, target)
            try:
                for folder in (library, target):
                    recovery_reservations.check_outcomes(folder, packages.current)
            except scanner_evidence.CaptureError as error:
                raise BackupError(str(error)) from error
    return copied, total


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Copy a card library to another folder")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--to", type=Path, required=True, help="Folder that the backup goes into")
    args = parser.parse_args(argv)
    try:
        copied, total = back_up(args.library, args.to)
    except (BackupError, OSError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from error
    print(f"{copied} of {total} file(s) copied to {args.to / args.library.resolve().name}")


if __name__ == "__main__":
    main()
