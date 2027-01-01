"""Prepare and validate portable library snapshots. The receiver needs only Python's standard library."""
from __future__ import annotations

import argparse
import contextlib
import csv
import ctypes
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
from pathlib import Path

MANIFEST = ".library-snapshot.json"
IGNORED = {MANIFEST, "cards.csv.lock", ".DS_Store"}
DATABASES = ("cards.db", "prices.db")


def fingerprint(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(data)
    return value.hexdigest()


def contents(path):
    """The fingerprint of a database by its rows. A newer app changes the file when it opens it, and no row."""
    value = hashlib.sha256()
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?immutable=1&mode=ro", uri=True)) as conn:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                value.update(ascii((table, row)).encode())
    return value.hexdigest()


def settle(root):
    """Take in the -wal and -shm files that a stopped app left behind. They stay while another program has them open."""
    for path in filter(Path.is_file, map(root.joinpath, DATABASES)):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def revision(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("A library snapshot may not contain symlinks")
        if path.is_file() and path.name not in IGNORED:
            if path.name.endswith(("-wal", "-shm", "-journal")):
                raise ValueError(f"Active SQLite files at {path}. Close the library before switching.")
            database = path.parent == root and path.name in DATABASES
            result[str(path.relative_to(root))] = contents(path) if database else fingerprint(path)
    return result


def verify(root):
    """Inspect the staged copy without making sidecar files or modifying the source DB."""
    files = json.loads((root / MANIFEST).read_text())
    if not files or files != revision(root):
        raise ValueError("Snapshot file inventory or checksums changed")
    with (root / "cards.csv").open(newline="", encoding="utf-8-sig") as stream:
        sheet = csv.DictReader(stream)
        columns, rows = sheet.fieldnames or [], list(sheet)
    for name in ("cards.db", "prices.db"):
        path = root / name
        if name == "prices.db" and not path.exists():
            continue
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?immutable=1&mode=ro", uri=True)) as conn:
            if (conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                    or conn.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError(f"Failed to restore {name}")
            if name == "cards.db":
                # Untouched cards may predate later columns. Only a field present in the saved
                # schema can default to blank. The receiving NAS has no CardAtlas installation.
                schema, = conn.execute("SELECT value FROM meta WHERE key='columns_json'").fetchone()
                fields = json.loads(schema)
                defaults = dict.fromkeys(fields, "")
                saved = [defaults | json.loads(r[0]) for r in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
                if fields != columns or saved != rows:
                    raise ValueError("Catalogue backup and CSV disagree")
    for row in rows:
        for side in ("front_file", "back_file"):
            if row.get(side) and row[side] not in files:
                raise ValueError(f"Missing {side} for {row['card_id']}")
    return files


def prepare(library, destination):
    from card_grading import pricedb, specimens
    from card_grading.app_settings import read_catalogue
    from card_grading.backup import back_up

    target = destination / library.name
    if target.exists():
        raise FileExistsError(target)
    back_up(library, destination)
    # Initialize specimen IDs and any pending first imports before recording the manifest.
    # Keep legacy mirror timestamps reproducible across transfers rounded to whole seconds.
    for path in target.glob("*.csv"):
        os.utime(path, (int(path.stat().st_mtime),) * 2)
    specimens.registry(target, read_catalogue(target)[1])
    for other in ("sync_guide", "sync_checklist"):   # each list by itself, as the app takes them in
        try:
            pricedb.ensure_synced(target, **{other: False})
        except pricedb.PriceDbError as error:   # the app leaves such a file alone as well, and keeps the prices it has
            print(f"Note: {str(error).replace(str(target), str(library))}")
    settle(target)
    (target / MANIFEST).write_text(json.dumps(revision(target), sort_keys=True))
    verify(target)


def exchange(a, b):
    """Use Linux renameat2 for a single atomic switch of directories on the NAS filesystem."""
    syscall = ctypes.CDLL(None, use_errno=True).renameat2
    if syscall(-100, os.fsencode(a), -100, os.fsencode(b), 2) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def promote(staged, target, stop, start):
    incoming = verify(staged)
    if target.is_symlink() or staged.is_symlink() or staged.parent != target.parent:
        raise ValueError("The snapshot and live library must be separate directories on the same volume")
    if not target.exists():
        target.mkdir()
    try:
        stop()
        settle(target)
        current = revision(target)
        baseline = target / MANIFEST
        if current and current != incoming and (
            not baseline.is_file() or current != json.loads(baseline.read_text())
        ):
            raise ValueError("NAS library has independent edits. Preserve and reconcile both copies before syncing.")
        exchange(staged, target)
        try:
            start()
        except BaseException:
            # The old library still exists at the staging name. Restore its binding on failure.
            stop()
            exchange(staged, target)
            raise
    except BaseException:
        start()
        raise


def deploy(staged, target, container):
    def compose(*args):
        subprocess.run(["pct", "exec", str(container), "--", "docker", "compose",
                        "--project-directory", "/opt/card-grading", *args], check=True)

    def cancel(*_):
        raise InterruptedError("Library switch cancelled")

    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, cancel)
    promote(staged, target, lambda: compose("stop"),
            lambda: compose("up", "-d", "--force-recreate", "--wait", "--wait-timeout", "120"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "activate"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--ct", type=int, default=107)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.source, args.destination)
    else:
        deploy(args.source, args.destination, args.ct)
