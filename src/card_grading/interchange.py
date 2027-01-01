"""Exchange spreadsheets with a SQLite library without maintaining a live mirror."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import tempfile
from pathlib import Path

from card_grading import capture, catalogue, import_publication, pricedb


def export(library: Path, destination: Path) -> None:
    """Publish a new private folder only after the exports have finished."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a new export folder. {destination} already exists.")
    if not library.is_dir():
        raise FileNotFoundError(f"No library at {library}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with capture.catalogue_lock(library), tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        import_publication.recover_import(library)
        columns, rows = catalogue.read_catalogue(library / catalogue.CATALOGUE_FILE)
        staged = Path(folder) / "lists"
        staged.mkdir(mode=0o700)
        catalogue._write_csv_atomic(staged / catalogue.CATALOGUE_FILE, columns or ["card_id"], rows)
        for name, fields, entries in pricedb.local_lists(library):
            with (staged / name).open("x", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(entries)
        staged.rename(destination)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    history = commands.add_parser("history", help="Read scans, measurements, identifications and grades as JSON")
    history.add_argument("card_id")
    export_lists = commands.add_parser("export", help="Write cards and local set lists to a new folder")
    export_lists.add_argument("folder", type=Path)
    cards = commands.add_parser("import-cards", help="Merge by card_id and keep unlisted cards")
    cards.add_argument("file", type=Path)
    sets = commands.add_parser("import-sets", help="Replace both local lists from a complete export")
    sets.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "history":
            print(json.dumps(catalogue.scan_history(args.library, args.card_id), ensure_ascii=False, indent=2))
        elif args.action == "export":
            export(args.library, args.folder)
            print(f"Exported spreadsheets to {args.folder}")
        elif args.action == "import-cards":
            count = catalogue.import_csv(args.library, args.file)
            print(f"Imported {count} card rows")
        else:
            pricedb.import_lists(args.library, args.folder)
            print("Imported the local checklist and price guide")
    except (OSError, sqlite3.Error, pricedb.PriceDbError, capture.CaptureError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
