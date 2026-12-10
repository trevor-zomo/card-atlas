"""Copy a card library to another folder, such as an external disk or a folder that syncs to the cloud.

USAGE:
    card-grading-backup --library ./my_cards --to /Volumes/Backup

The library goes to ``<to>/<name of the library>``. Only the files that are new or have changed
are copied, so running it again after a scan is quick. Nothing is ever removed from the backup,
and every run also keeps the catalogue as it is now under a name with the date and time
(``catalogues/cards-20260101-120000.csv``): the catalogue is the one file that is written over.
"""

from __future__ import annotations

import argparse
import datetime
import shutil
from pathlib import Path

from card_grading import catalogue as catalogue_store
from card_grading import pricedb
from card_grading.capture import CATALOGUE_FILE, LOCK_FILE, catalogue_lock

# what is not worth a place in the backup: it is made again from the rest
SKIPPED_FOLDERS = ("training_data",)
MTIME_ALLOWANCE_SECONDS = 2


class BackupError(Exception):
    """The backup could not be made; the message says why."""


def back_up(library: Path, destination: Path) -> tuple[int, int]:
    """Bring the backup of a library in ``destination`` up to date. Returns the files copied and the files in all."""
    library, destination = library.resolve(), destination.expanduser().resolve()
    if not (library / CATALOGUE_FILE).is_file() and not (library / catalogue_store.CATALOGUE_DB_FILE).is_file():
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    copied = total = 0
    for source in sorted(library.rglob("*")):
        relative = source.relative_to(library)
        if (not source.is_file() or relative.parts[0] in SKIPPED_FOLDERS
                or source.name.endswith((".tmp", ".swap", *pricedb.DB_TRANSIENT_SUFFIXES,
                                         *catalogue_store.DB_TRANSIENT_SUFFIXES))
                or source.name == LOCK_FILE
                or relative in (Path(CATALOGUE_FILE), Path(catalogue_store.CATALOGUE_DB_FILE), Path(pricedb.DB_FILE))):
            continue
        total += 1
        copy = target / relative
        if copy.is_file():
            ours, theirs = source.stat(), copy.stat()
            # exFAT and Mac OS Extended disks keep times to two seconds or one: without the allowance
            # every file would look newer than its copy and be copied again on every run
            if ours.st_size == theirs.st_size and ours.st_mtime <= theirs.st_mtime + MTIME_ALLOWANCE_SECONDS:
                continue
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy)
        copied += 1

    # Copy the catalogue (and SQLite price DB, if present) under the lock for consistency
    with catalogue_lock(library):
        db = library / pricedb.DB_FILE
        if db.is_file():
            total += 1
            db_copy = target / pricedb.DB_FILE
            db_needed = True
            if db_copy.is_file():
                ours, theirs = db.stat(), db_copy.stat()
                wal = library / (pricedb.DB_FILE + "-wal")
                latest = max(ours.st_mtime, wal.stat().st_mtime) if wal.is_file() else ours.st_mtime
                if ours.st_size == theirs.st_size and latest <= theirs.st_mtime + MTIME_ALLOWANCE_SECONDS:
                    db_needed = False
            if db_needed:
                pricedb.backup_database(db, db_copy)
                copied += 1
        cat_db = library / catalogue_store.CATALOGUE_DB_FILE
        if cat_db.is_file():
            cat_db_copy = target / catalogue_store.CATALOGUE_DB_FILE
            cat_db_needed = True
            if cat_db_copy.is_file():
                ours, theirs = cat_db.stat(), cat_db_copy.stat()
                wal = library / (catalogue_store.CATALOGUE_DB_FILE + "-wal")
                latest = max(ours.st_mtime, wal.stat().st_mtime) if wal.is_file() else ours.st_mtime
                if ours.st_size == theirs.st_size and latest <= theirs.st_mtime + MTIME_ALLOWANCE_SECONDS:
                    cat_db_needed = False
            if cat_db_needed:
                catalogue_store.backup_database(cat_db, cat_db_copy)
        catalogue = library / CATALOGUE_FILE
        if not catalogue.is_file() and cat_db.is_file():
            catalogue_store.export_csv(library)
        total += 1
        copy = target / CATALOGUE_FILE
        copy_needed = True
        if copy.is_file():
            ours, theirs = catalogue.stat(), copy.stat()
            if ours.st_size == theirs.st_size and ours.st_mtime <= theirs.st_mtime + MTIME_ALLOWANCE_SECONDS:
                copy_needed = False
        if copy_needed:
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(catalogue, copy)
            copied += 1
        kept = target / "catalogues" / f"cards-{datetime.datetime.now():%Y%m%d-%H%M%S}.csv"
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(catalogue, kept)
    return copied, total


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Copy a card library to another folder")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--to", type=Path, required=True, help="Folder that the backup goes into")
    args = parser.parse_args(argv)
    try:
        copied, total = back_up(args.library, args.to)
    except BackupError as error:
        raise SystemExit(str(error)) from error
    print(f"{copied} of {total} file(s) copied to {args.to / args.library.resolve().name}")


if __name__ == "__main__":
    main()
