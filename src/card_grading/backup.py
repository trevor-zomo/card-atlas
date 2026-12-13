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
import contextlib
import datetime
import os
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path

from card_grading import catalogue as catalogue_store
from card_grading import pricedb
from card_grading.capture import CATALOGUE_FILE, LOCK_FILE, catalogue_lock

# what is not worth a place in the backup: it is made again from the rest
SKIPPED_FOLDERS = ("training_data",)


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


def _verify(db: Path) -> None:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise BackupError(f"Snapshot verification failed for {db.name}")


def back_up(library: Path, destination: Path) -> tuple[int, int]:
    """Bring the backup of a library in ``destination`` up to date. Returns the files copied and the files in all."""
    library, destination = library.resolve(), destination.expanduser().resolve()
    if not catalogue_store.catalogue_exists(library):
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    target.mkdir(parents=True, exist_ok=True)
    copied = total = 0
    with catalogue_lock(library), catalogue_lock(target), tempfile.TemporaryDirectory(dir=target) as temp:
        stage = Path(temp)
        csv = library / CATALOGUE_FILE
        expected = catalogue_store.read_catalogue(csv)
        if not csv.exists():
            catalogue_store.export_csv(library)
        for source in sorted(library.rglob("*")):
            relative = source.relative_to(library)
            if (not source.is_file() or relative.parts[0] in SKIPPED_FOLDERS
                    or source.name.endswith((".tmp", ".swap", *catalogue_store.DB_TRANSIENT_SUFFIXES))
                    or source.name == LOCK_FILE
                    or relative in (Path(CATALOGUE_FILE), Path(catalogue_store.CATALOGUE_DB_FILE),
                                    Path(pricedb.DB_FILE))):
                continue
            total += 1
            copy = target / relative
            if _same(source, copy):
                continue
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, stage / "copy")
            os.replace(stage / "copy", copy)
            copied += 1

        # The CSV is generated from the frozen database, even when a stale mirror exists.
        db = stage / catalogue_store.CATALOGUE_DB_FILE
        catalogue_store.backup_database(library / db.name, db)
        _verify(db)
        snapshot = catalogue_store.export_csv(stage)
        if catalogue_store.read_catalogue(snapshot) != expected or catalogue_store._read_csv_raw(snapshot) != expected:
            raise BackupError("Restored catalogue differs from the live catalogue")
        price = stage / pricedb.DB_FILE
        if (library / price.name).is_file():
            pricedb.backup_database(library / price.name, price)
            _verify(price)
        for item in (db, price):
            if item.exists() and any((target / (item.name + ext)).exists()
                                     for ext in catalogue_store.DB_TRANSIENT_SUFFIXES):
                raise BackupError(f"Close the destination library before replacing {item.name}")
        archive = target / "catalogues"
        archive.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        shutil.copy2(snapshot, archive / f"cards-{stamp}-{uuid.uuid4().hex[:8]}.csv")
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
    except BackupError as error:
        raise SystemExit(str(error)) from error
    print(f"{copied} of {total} file(s) copied to {args.to / args.library.resolve().name}")


if __name__ == "__main__":
    main()
