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

from card_grading.capture import CATALOGUE_FILE

# what is not worth a place in the backup: it is made again from the rest
SKIPPED_FOLDERS = ("training_data",)


class BackupError(Exception):
    """The backup could not be made; the message says why."""


def back_up(library: Path, destination: Path) -> tuple[int, int]:
    """Bring the backup of a library in ``destination`` up to date. Returns the files copied and the files in all."""
    library, destination = library.resolve(), destination.expanduser().resolve()
    if not (library / CATALOGUE_FILE).is_file():
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    copied = total = 0
    for source in sorted(library.rglob("*")):
        relative = source.relative_to(library)
        if not source.is_file() or relative.parts[0] in SKIPPED_FOLDERS or source.name.endswith(".tmp"):
            continue
        total += 1
        copy = target / relative
        if copy.is_file():
            ours, theirs = source.stat(), copy.stat()
            if ours.st_size == theirs.st_size and ours.st_mtime <= theirs.st_mtime:
                continue
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy)
        copied += 1

    kept = target / "catalogues" / f"cards-{datetime.datetime.now():%Y%m%d-%H%M%S}.csv"
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(library / CATALOGUE_FILE, kept)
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
