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
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path

from card_grading import catalogue as catalogue_store
from card_grading import pricedb, prices, scanner_evidence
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


@contextlib.contextmanager
def _recovery_snapshot(library: Path, target: Path, stage: Path, history: Path):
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
        if (target / name).is_file() and ((stage / name).exists() or (name == FAILED_META_FILE and retired)):
            history.mkdir(parents=True, exist_ok=True)
            _copy_receipt(target / name, history / name)

    with contextlib.ExitStack() as undo:
        def move(source: Path, dest: Path) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, dest)
            undo.callback(os.replace, dest, source)

        # Old pages leave first. Install the matching settings before exposing any new pages.
        for load in retired:
            move(target / load, history / load)
        for name in RECOVERY_FILES:
            old, new = target / name, stage / name
            if old.is_file() and name not in sources:
                move(old, history / name)
            elif old.is_file() and new.exists():
                os.replace(new, old)
                undo.callback(os.replace, history / name, old)
            elif new.exists():
                move(new, old)
        for load in staged:
            move(stage / load, target / load)
        yield copied, total
        undo.pop_all()


def _verify(db: Path) -> None:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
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


def _verify_media(library: Path, rows: list[dict], originals: dict) -> None:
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


def _require_same_library(library: Path, target: Path, rows: list[dict]) -> None:
    """Refuse to overwrite another library, a changed backup or a recoverable saved load."""
    try:
        _require_saved_evidence(library, target)
        if not catalogue_store.catalogue_exists(target):
            return
        catalogue_store.refresh_mirror(target)
        cards = catalogue_store.read_catalogue(target / CATALOGUE_FILE)[1]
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
    if last is not None:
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
    if not catalogue_store.catalogue_exists(library) and not (library / FAILED_SCANS_DIR).is_dir():
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target.is_symlink() or target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    target.mkdir(parents=True, exist_ok=True)
    copied = total = 0
    with catalogue_lock(library), catalogue_lock(target), tempfile.TemporaryDirectory(dir=target) as temp:
        stage = Path(temp)
        csv = library / CATALOGUE_FILE
        try:
            recover_import(library)
            catalogue_store.refresh_mirror(library)
        except scanner_evidence.CaptureError as error:
            raise BackupError(str(error)) from error
        expected = catalogue_store.read_catalogue(csv)
        has_catalogue = catalogue_store.catalogue_exists(library)
        if not has_catalogue:
            # A jam on the first pass can leave the only copy of the pages in the
            # recovery queue. Never manufacture a catalogue in the source library.
            if not any(load.parent == SET_ASIDE or
                       (library / load).is_dir() and any(scanner_evidence.page_inventory(library / load))
                       for load in _saved_loads(library)):
                raise BackupError(f"{library} has no catalogue or saved pages: there is nothing to back up")
        elif not csv.exists():
            catalogue_store.export_csv(library)
        _require_closed(target)
        _require_same_library(library, target, expected[1])
        originals = _originals(library)
        _verify_media(library, expected[1], originals)
        sources = sorted(library.rglob("*"))
        for source in sources:
            relative = source.relative_to(library)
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
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, stage / "copy")
                    if not _same(source, stage / "copy"):
                        raise BackupError(f"Could not verify the backup of {relative}. Keep the original files.")
            except FileNotFoundError:
                if source.exists():
                    raise
                continue   # removed just now: the pages of a scan that is in the library since
            total += 1
            if changed:
                os.replace(stage / "copy", copy)
                copied += 1

        # The CSV is generated from the frozen database, even when a stale mirror exists.
        db = stage / catalogue_store.CATALOGUE_DB_FILE
        if has_catalogue:
            catalogue_store.backup_database(library / db.name, db)
        else:
            catalogue_store.write_catalogue(stage / CATALOGUE_FILE, [], [], sync_csv=False)
        _verify(db)
        snapshot = catalogue_store.export_csv(stage)
        if (catalogue_store.read_catalogue(snapshot) != expected
                or _told(catalogue_store._read_csv_raw(snapshot)[1]) != _told(expected[1])):
            raise BackupError("Restored catalogue differs from the live catalogue")
        price = stage / pricedb.DB_FILE
        if (library / price.name).is_file():
            pricedb.backup_database(library / price.name, price)
            _verify(price)
        _require_closed(target)
        archive = target / "catalogues"
        if archive.is_symlink():
            raise BackupError("Cannot save backup history through a link")
        archive.mkdir(exist_ok=True)
        stamp = f"{datetime.datetime.now():%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:8]}"
        _copy_receipt(snapshot, archive / f"cards-{stamp}.csv")
        with _recovery_snapshot(library, target, stage, archive / f"recovery-{stamp}") as (added, count):
            _verify_media(target, expected[1], originals)
            copied += added
            total += count
            for item in (price, snapshot):
                if item.exists():
                    total += 1
                    copied += int(not _same(item, target / item.name))
                    os.replace(item, target / item.name)
            # The catalogue counts as one logical file including its CSV mirror.
            os.replace(db, target / db.name)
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
