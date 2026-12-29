"""Recoverable publication of a load's working images and original pages.

All source paths here are private staged copies. The acquisition archive, the
user's folder and any previously published file stay untouched. The catalogue
lock serializes reconciliation, file publication and the SQLite commit.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from card_grading import catalogue, scanner_evidence
from card_grading.scanner_evidence import CaptureError

_ORIGINAL = re.compile(r"originals/([A-Za-z0-9][A-Za-z0-9_.-]*)/\1-\d{4,}_source_[12]\.(?:jpg|png|bmp|tif|webp)")
_FRAGMENT = re.compile(r"failed_scans/[A-Za-z0-9][A-Za-z0-9_.-]*-\d{4,}_(?:front|back)(?:_[a-f0-9]{32})?"
                       r"\.(?:jpe?g|png|tiff?|bmp|webp)")
_MEDIA = ("front_file", "back_file", "front_original", "back_original", "front_fragment", "back_fragment")
_FIELDS = ("card_id", "position", "batch", "scanned_at", "load_id", *_MEDIA, "source_digest", "manifest_sha256",
           "folder_originals", "capture_source", "scan_pairing", "protection", "rescan_target", "rescan_stamp",
           "rescan_code", "rescan_step", "rescan_sites", "second_look",
           *(side + "_" + kind + "_sha256" for side in ("front", "back")
             for kind in ("input", "crop", "fragment", "backing")))
_CONFLICT = "The interrupted import changed. Keep both copies and check the library."
_CHANGED = "This import committed, but its cards or settings changed. Check the library before retrying."


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _bindings(rows: list[dict]) -> str:
    return _digest([[str(row.get(field, "") or "") for field in _FIELDS] for row in rows])


def _card_bindings(rows: list[dict]) -> dict[str, str]:
    return {row["card_id"]: _bindings([row]) for row in rows}


def finalize_bindings(record: dict, rows: list[dict]) -> None:
    """Bind this load's receipt to protection discovered only after its files became visible."""
    from card_grading import protection

    added = [row for row in rows if row.get("load_id") == record["load_id"]]
    final = _bindings(added)
    if final == record["bindings"]:
        return
    # mark_repeats may have placed a hold on a previously unmarked card.
    # No other capture change can replace the evidence reserved before publication.
    staged = [row | {"protection": ""} if row.get("protection") == protection.REUSED else row for row in added]
    if _bindings(staged) != record["bindings"] or _card_bindings(staged) != record["cards"]:
        raise CaptureError(_CONFLICT)
    record.update(bindings=final, cards=_card_bindings(added))


def check_upload(library: Path, upload: dict, rows: list[dict]) -> None:
    """A receipt survives an intentional deletion. Never confirm a missing image on a live card."""
    proof = catalogue.review_data(library, "SELECT load_id, files FROM upload_media WHERE upload_id=?",
                                  (upload["id"],))
    if not proof:
        return
    load_id, encoded = proof[0]
    proof = json.loads(encoded)
    files = proof["files"]
    ids = set(upload.get("card_ids", []))
    for row in rows:
        if row["card_id"] not in ids:
            continue
        media = [row[k] for k in _MEDIA if row.get(k)]
        if (row.get("load_id") != load_id or not media or _bindings([row]) != proof["cards"].get(row["card_id"])
                or any(path not in files or not scanner_evidence.matches(_target(library, path), files[path])
                       for path in media)):
            raise CaptureError("The saved images no longer match the upload. Keep the originals and check the library.")


def _identity(path: Path) -> list[int]:
    info = path.lstat()
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)]


class ImportSession:
    """Pin the destination and acknowledge an unnamed import only when its caller has handled the result."""

    def __init__(self, library: Path, channel: str, folder: Path | None = None, *, activity: bool = False):
        library.mkdir(parents=True, exist_ok=True)
        self.library = library
        self.activity = activity
        self.owner = _identity(library.resolve())
        self.folder = folder
        self.source = _identity(folder.resolve()) if folder else None
        self.channel = channel
        self.uploaded: dict[Path, str] = {}
        self.inventory: tuple[Path, ...] = ()
        self.folder_inputs: dict = {}
        latest = catalogue.review_data(library, "SELECT COALESCE(MAX(seq), 0) FROM import_acks")
        self.started = latest[0][0] if latest else 0
        self.scope = self.choice = self.load_id = ""

    def save_upload(self, path: Path, data: bytes) -> None:
        """Preserve the exact bytes accepted from the client, including any metadata after the image."""
        checksum = hashlib.sha256(data).hexdigest()
        if path.write_bytes(data) != len(data) or not scanner_evidence.matches(path, checksum):
            raise CaptureError("Could not verify the uploaded page. Keep the originals and try again.")
        self.uploaded[path] = checksum

    def check(self) -> None:
        if _identity(self.library.resolve()) != self.owner:
            raise CaptureError("The library changed during import. Check the original library before retrying.")
        if self.folder and _identity(self.folder.resolve()) != self.source:
            raise CaptureError("The source folder changed during import. Check the original files.")

    def bind(self, inputs: list, settings: list) -> None:
        source = (str(self.folder.resolve()), self.source) if self.folder else None
        inventory = inputs
        if self.inventory:
            # Changing "fronts only" on an interrupted FastFoto folder can
            # exclude some files from the pairs, but it is still the same folder.
            selected = dict(inputs)
            inventory = [(path.name, selected.get(str(path.resolve())) or scanner_evidence.digest(path))
                         for path in self.inventory]
        # Only hashes of the source and choices go into the database. A copied
        # folder or a photo upload cannot consume a folder's unacknowledged load.
        self.scope = "retry:" + _digest([self.channel, source, inventory])
        self.choice = _digest([settings, inputs])
        if self.folder and self.channel == "folder":
            self.folder_inputs = {"directory": _digest(self.source), "hashes": sorted({sha for _, sha in inventory})}

    def bind_numbered(self, load: scanner_evidence.Load) -> None:
        """An unconfirmed folder can gain more scanner pages while the previous result is in flight."""
        if self.channel != "folder" or not self.folder or load.source_manifest:
            return
        pages = [(name, load.record["files"][name]) for name in load.record["pages"]]
        self.bind(pages, [load.key])
        self._check_overlap()  # Before adding an archive. Check again under the publication lock.

    def _check_overlap(self) -> None:
        if not self.folder_inputs:
            return
        pending = catalogue.review_data(self.library, "SELECT slot,record FROM import_publications "
                                       "WHERE slot LIKE 'retry:%' OR slot='committed'")
        current = set(self.folder_inputs["hashes"])
        try:
            for slot, raw in pending:
                saved = json.loads(raw)
                earlier = saved.get("folder_inputs") or {}
                if (saved.get("scope", slot) != self.scope
                        and earlier.get("directory") == self.folder_inputs["directory"]
                        and not current.isdisjoint(earlier["hashes"])):
                    raise CaptureError("This folder changed after an interrupted import. Some of these pages were "
                                       "already added. Check import history and import only the new files separately.")
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise CaptureError(_CONFLICT) from error

    def replay(self, rows: list[dict]) -> bool:
        if not self.scope:
            return False
        self._check_overlap()
        saved = catalogue.review_data(self.library, "SELECT record FROM import_publications WHERE slot=?",
                                      (self.scope,))
        if not saved:
            if self.inventory and self.folder_inputs:
                scanner_evidence.check_saved_pages(self.library, set(self.folder_inputs["hashes"]))
            # Another window may have acknowledged the very same operation while
            # this one was cropping or waiting at review. Never add both.
            if catalogue.review_data(self.library, "SELECT 1 FROM import_acks WHERE scope=? AND seq>?",
                                     (self.scope, self.started)):
                raise CaptureError("Another import just added these files. Check the saved cards before retrying.")
            return False
        try:
            record = json.loads(saved[0][0])
            added = [r for r in rows if r.get("load_id") == record["load_id"]]
            files = record["files"]
            if (not added or self.choice != record["choice"] or _bindings(added) != record["bindings"]
                    or {r[k] for r in added for k in _MEDIA if r.get(k)} != files.keys()
                    or any(not scanner_evidence.matches(_target(self.library, rel), sha)
                           for rel, sha in files.items())):
                raise CaptureError(_CHANGED)
            self.load_id = record["load_id"]
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise CaptureError(_CONFLICT) from error
        return True

    def acknowledge(self) -> None:
        """Under the library lock. A late response cannot erase a newer load's receipt."""
        self.check()
        if not self.scope or not self.load_id:
            return

        def ack(db):
            saved = db.execute("SELECT record FROM import_publications WHERE slot=?", (self.scope,)).fetchone()
            if saved and json.loads(saved[0])["load_id"] == self.load_id:
                db.execute("DELETE FROM import_publications WHERE slot=?", (self.scope,))
                db.execute("INSERT OR REPLACE INTO import_acks (scope, load_id) VALUES (?, ?)",
                           (self.scope, self.load_id))

        catalogue.commit_review(self.library, ack)


def _stage_path(target: Path, key: str, index: int) -> Path:
    return target.with_name(f".import-{key}-{index}.tmp")


def _target(library: Path, relative: str) -> Path:
    if not any(pattern.fullmatch(relative) for pattern in (scanner_evidence.MEDIA_PATH, _ORIGINAL, _FRAGMENT)):
        raise CaptureError(_CONFLICT)
    path = library / relative
    if path.is_symlink() or path.resolve() != library.resolve() / relative:
        raise CaptureError(_CONFLICT)
    return path


def _finish(library: Path, record: dict, committed: bool) -> None:
    if record.get("source_digest"):
        journal = scanner_evidence.intent_path(library, record["load_id"]).with_suffix(".media.json")
        if journal.exists():
            if journal.is_symlink() or scanner_evidence.read_object(journal) != {
                    "source_digest": record["source_digest"], "files": record["files"]}:
                raise CaptureError(_CONFLICT)
            journal.unlink()

    def clear(db):
        slot = "committed" if committed else "pending"
        saved = db.execute("SELECT record FROM import_publications WHERE slot=?", (slot,)).fetchone()
        current = json.loads(saved[0]) if saved else {}
        if current.get("key") != record["key"]:
            raise CaptureError(_CONFLICT)
        db.execute("DELETE FROM import_publications WHERE slot=?", (slot,))
        if committed and record.get("scope"):
            replay = {name: record[name] for name in ("load_id", "choice", "files")}
            replay["bindings"] = current["bindings"]  # Finalized inside the catalogue transaction.
            if record.get("folder_inputs"):
                replay["folder_inputs"] = record["folder_inputs"]
            db.execute("INSERT INTO import_publications VALUES (?, ?)", (record["scope"], json.dumps(replay)))

    catalogue.commit_review(library, clear)


def _references(library: Path) -> set[str]:
    # Check both stores before a rollback. An external editor may preserve
    # the length and mtime of the CSV, or refer to a file through a path alias.
    snapshot = catalogue.review_data(library, "SELECT data_json FROM cards")
    rows = [json.loads(raw) for raw, in snapshot]
    path = library / catalogue.CATALOGUE_FILE
    if path.exists():
        rows.extend(catalogue._read_csv_raw(path)[1])
    return {str((library / r[k]).resolve()).casefold() for r in rows for k in _MEDIA if r.get(k)}


def recover_import(library: Path) -> None:
    """Called under the library lock before an import, on app startup and before backup."""
    saved = catalogue.review_data(library, "SELECT slot,record FROM import_publications "
                                           "WHERE slot IN ('pending','committed')")
    if not saved:
        return
    if len(saved) != 1:
        raise CaptureError(_CONFLICT)
    state, raw = saved[0]
    try:
        record = json.loads(raw)
        key, files, stamps = record["key"], record["files"], record["stamps"]
        if (not re.fullmatch("[a-f0-9]{32}", key) or not isinstance(files, dict) or not isinstance(stamps, dict)
                or stamps.keys() != files.keys() or not record["load_id"]
                or not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in files.values())):
            raise CaptureError(_CONFLICT)
    except (ValueError, KeyError, TypeError) as error:
        raise CaptureError(_CONFLICT) from error

    if "recovery" in record:
        from card_grading import recovery_reservations

        item = recovery_reservations.records(library).get(record["load_id"])
        if not item or item.digest != record["recovery"] or bool(item.published) != (state == "committed"):
            raise CaptureError(_CONFLICT)
        recovery_reservations.check_outcome(library, item.load_id, item)
    if state == "committed":
        # A failure after the SQLite commit can never authorize media cleanup.
        catalogue.recover_mirror(library, record)
        _finish(library, record, True)
        return
    live = _references(library)
    remove, partials = [], []
    for index, (relative, checksum) in enumerate(files.items()):
        path = _target(library, relative)
        for candidate in (path, _stage_path(path, key, index)):
            if candidate.is_symlink() or str(candidate.resolve()).casefold() in live:
                raise CaptureError(_CONFLICT)
            if candidate.exists():
                stamp = scanner_evidence.file_stamp(candidate)
                if not stamp or _identity(candidate) != stamps[relative]:
                    raise CaptureError(_CONFLICT)
                if not scanner_evidence.matches(candidate, checksum):
                    # A process may die mid-copy. Only a *private*, correctly
                    # identified short staging file, never a final, can be set aside.
                    expected = record.get("copy_sizes", {}).get(relative)
                    if candidate == path or path.exists() or type(expected) is not int or stamp[2] >= expected:
                        raise CaptureError(_CONFLICT)
                    partials.append((candidate, stamp))
                    continue
                remove.append((candidate, stamp))
    for path, stamp in partials:
        keep = library / ".interrupted_imports"
        if keep.is_symlink() or keep.resolve() != library.resolve() / keep.name:
            raise CaptureError(_CONFLICT)
        keep.mkdir(exist_ok=True)
        saved = keep / (path.stem.removeprefix(".import-") + ".partial")
        if scanner_evidence.file_stamp(path) != stamp or saved.is_symlink():
            raise CaptureError(_CONFLICT)
        if not saved.exists():
            os.link(path, saved)
        if not path.samefile(saved):
            raise CaptureError(_CONFLICT)
        path.unlink()
    # An interrupted link may leave both names pointing to one inode. Removing
    # one name then changes ctime, but not the identity, size or mtime of the other.
    for path, stamp in remove:
        if scanner_evidence.file_stamp(path)[:4] != stamp[:4]:
            raise CaptureError(_CONFLICT)
        path.unlink()
    catalogue.refresh_mirror(library)
    _finish(library, record, False)


def _stage(library: Path, source: Path, temp: Path, relative: str, record: dict) -> None:
    """Publish only whole files. A cross-volume copy is private until checked."""
    try:
        os.link(source, temp)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        def create(path, flags):
            # Cross-volume copies cannot inherit the original's private inode.
            mode = os.fstat(src.fileno()).st_mode & 0o600 if _ORIGINAL.fullmatch(relative) else 0o666
            return os.open(path, flags, mode)

        with source.open("rb") as src, open(temp, "xb", opener=create) as dst:
            opened = os.fstat(dst.fileno())
            identity = _identity(temp)
            if identity[:2] != [opened.st_dev, opened.st_ino]:
                raise CaptureError(_CONFLICT) from error
            try:
                record["stamps"][relative] = identity
                sizes = record.setdefault("copy_sizes", {})
                sizes[relative] = os.fstat(src.fileno()).st_size
                catalogue.staged_import(library, record["stamps"], sizes)
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
                if _identity(temp) != identity or not scanner_evidence.matches(temp, record["files"][relative]):
                    raise CaptureError("Could not verify a saved image. Keep the original files and try again.")
            except BaseException:
                if temp.exists() and _identity(temp) == identity:
                    temp.unlink()
                raise


@contextlib.contextmanager
def publishing(library: Path, transfer: scanner_evidence.Load | None, session: ImportSession):
    """The hidden file and the final name have the same pre-recorded identity.
    An exclusive link never replaces a file that appeared after the name check.
    """
    session.check()
    recover_import(library)
    catalogue.refresh_mirror(library)
    moves: dict[str, Path] = {}
    files: dict[str, str] = {}
    record = {}
    stamps = {}
    reserved = False

    def publish(source: Path, target: Path, expected: str):
        relative = target.relative_to(library).as_posix()
        if relative in moves or _target(library, relative).exists() or not scanner_evidence.file_stamp(source):
            raise CaptureError("An image already exists or is outside this library. Check the saved load.")
        files[relative] = expected
        moves[relative] = source

    def flush(rows: list[dict]):
        nonlocal reserved
        session.check()
        key = uuid.uuid4().hex
        load_id = rows[0]["load_id"]
        record.update(key=key, files=files, load_id=load_id, choice=session.choice, scope=session.scope,
                      activity=session.activity, folder_inputs=session.folder_inputs,
                      source_digest=transfer.record["source_digest"] if transfer else "", bindings=_bindings(rows),
                      stamps={rel: _identity(src) for rel, src in moves.items()},
                      cards=_card_bindings(rows),
                      added=[{k: row[k] for k in ("card_id", "batch", "scanned_at", "load_id")} for row in rows])
        if session.channel == "recovery":
            record["recovery"] = rows[0]["manifest_sha256"]
        catalogue.begin_import(library, record)
        reserved = True
        if transfer:
            journal = scanner_evidence.publication(library, transfer)
            scanner_evidence.atomic_json(journal, {"source_digest": record["source_digest"], "files": files})
        for index, (relative, source) in enumerate(moves.items()):
            target = _target(library, relative)
            temp = _stage_path(target, key, index)
            _stage(library, source, temp, relative, record)
            if (_identity(temp) != record["stamps"][relative] or not scanner_evidence.file_stamp(temp)):
                raise CaptureError(_CONFLICT)
            os.link(temp, target)
            if _identity(temp) != record["stamps"][relative]:
                raise CaptureError(_CONFLICT)
            temp.unlink()
            stamp = scanner_evidence.file_stamp(target)
            if not stamp or _identity(target) != record["stamps"][relative]:
                raise CaptureError(_CONFLICT)
            stamps[relative] = stamp
        session.load_id = load_id

    def verify():
        session.check()

        def intact(relative):
            target = _target(library, relative)
            return (stamps[relative] == scanner_evidence.file_stamp(target)
                    and scanner_evidence.matches(target, files[relative]))

        if not all(scanner_evidence._map_files(intact, list(moves))):
            raise CaptureError("Could not verify the saved images. Keep all files and check the library.")

    try:
        yield publish, flush, verify
        if reserved:
            _finish(library, record, True)
    except BaseException:
        # If the commit succeeded but an export failed, the next launch can
        # repair the mirror and acknowledge the original load. Do not roll back.
        if reserved:
            with contextlib.suppress(Exception):
                session.check()
                if catalogue.review_data(library, "SELECT 1 FROM import_publications WHERE slot='pending'"):
                    recover_import(library)
        raise
