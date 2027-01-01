"""Restartable publication of one incremental backup, under the destination catalogue lock.

Only the final cards.db rename commits. Before the first move, record exactly which paths
can move, their contents and any previous files. A retry can then undo an interrupted
publication without consulting the (possibly changed or missing) source library.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from pathlib import Path

MARKER = ".transfer-backup.json"
_STAGE = ".transfer-stage-"
_MESSAGE = "Cannot verify an interrupted backup. Keep the original, backup and hidden transfer files for review."


class Conflict(OSError):
    """The on-disk evidence no longer identifies one safe recovery."""


def _require(condition) -> None:
    if not condition:
        raise Conflict(_MESSAGE)


def pending(target: Path) -> bool:
    try:
        (target / MARKER).lstat()
    except FileNotFoundError:
        return False
    return True


def _sync(folder: Path) -> None:
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _fingerprint(path: Path) -> str | None:
    """Pinned file bytes, or a whole saved spool including file names and empty directories."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    digest = hashlib.sha256()
    if stat.S_ISDIR(mode):
        for child in sorted(path.iterdir()):
            value = _fingerprint(child)
            _require(value)
            digest.update(os.fsencode(child.name) + b"\0" + value.encode())
        return "d" + digest.hexdigest()
    _require(stat.S_ISREG(mode))
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return "f" + digest.hexdigest()


def _local(target: Path, name: str) -> Path:
    path = Path(name)
    _require(name == str(path) and path.parts and ".." not in path.parts and not path.is_absolute())
    result = target / path
    _require(result.resolve() == result and not result.is_symlink())
    return result


@contextlib.contextmanager
def staging(target: Path):
    """An unresolved journal must outlive exceptions and temporary-directory finalizers."""
    _require(not pending(target))
    stage = target / (_STAGE + uuid.uuid4().hex)
    stage.mkdir(mode=0o700)
    try:
        yield stage
    finally:
        if not pending(target) and stage.exists():
            shutil.rmtree(stage)


def _plan(target: Path, stage: Path, changes: list[tuple[Path, Path]]):
    moves, retired, destinations = [], set(), set()
    for source, dest in changes:
        src, dst = (str(path.relative_to(target)) for path in (source, dest))
        _local(target, src)
        _local(target, dst)
        _require(dest not in destinations and not dest.is_relative_to(stage))
        destinations.add(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        new = _fingerprint(source)
        old = None if dest in retired else _fingerprint(dest)
        _require(new and (not old or old.startswith("f")))
        if not source.is_relative_to(stage):
            # A retired spool leaves the queue before a replacement can take its name.
            _require(old is None)
            retired.add(source)
        moves.append((src, dst, new, old))
    return moves


def _save(dest: Path, undo: Path, old: str) -> None:
    try:
        os.link(dest, undo)
    except OSError as error:
        if error.errno not in (errno.ENOTSUP, errno.ENOSYS, errno.EPERM, errno.EXDEV, errno.EMLINK):
            raise
        # Filesystems without links need another copy of replaced files only.
        shutil.copy2(dest, undo)
    _require(_fingerprint(undo) == old)


def _finish(target: Path, stage: Path) -> None:
    _sync(target)
    (target / MARKER).unlink()
    _sync(target)
    shutil.rmtree(stage)


@contextlib.contextmanager
def publish(target: Path, db: Path, early: list[tuple[Path, Path]], late: list[tuple[Path, Path]]):
    """Install media, verify the frozen snapshot, then publish mirrors and finally the database."""
    from card_grading import scanner_evidence

    stage = db.parent
    moves = _plan(target, stage, early + late)
    undo = stage / ".previous"
    undo.mkdir()
    manifest = stage / "publication.json"
    scanner_evidence.atomic_json(manifest, {
        "before": _fingerprint(target / db.name), "after": _fingerprint(db), "moves": moves,
        "scratch": [path.name for path in stage.iterdir() if path.is_file()],
    })
    _sync(stage)
    marker = {"version": 1, "stage": stage.name, "manifest": _fingerprint(manifest)}

    def install(i: int) -> None:
        src, dst, _, old = moves[i]
        source, dest = _local(target, src), _local(target, dst)
        if old:
            _save(dest, undo / str(i), old)
        else:
            _require(not dest.exists())
        os.replace(source, dest)

    try:
        scanner_evidence.atomic_json(target / MARKER, marker)
        _sync(target)
        for i in range(len(early)):
            install(i)
        yield
        for i in range(len(early), len(moves)):
            install(i)
        for folder in {path.parent for pair in early + late for path in pair} | {undo}:
            _sync(folder)
        os.replace(db, target / db.name)
    except BaseException:
        # A lost acknowledgement after the final rename is a committed backup.
        recover(target)
        raise
    _finish(target, stage)


def _check_stage(target: Path, stage: Path, plan: dict) -> None:
    """Do not clean up unrecorded files someone added while the backup was offline."""
    owned = {stage / "publication.json"}
    for name in plan["scratch"]:
        _require(name == Path(name).name)
        owned.add(stage / name)
    for i, (src, _, _, old) in enumerate(plan["moves"]):
        source = _local(target, src)
        if source.is_relative_to(stage):
            owned.add(source)
        if old:
            owned.add(stage / ".previous" / str(i))
    for path in stage.rglob("*"):
        _require(not path.is_symlink())
        if not path.is_dir():
            _require(path.is_file() and (path in owned or any(parent in owned for parent in path.parents)))


def _recovery_moves(target: Path, stage: Path, moves: list, committed: bool) -> list[tuple[Path, Path]]:
    """Simulate the entire reverse pass first. Never partly undo an ambiguous backup."""
    expected, retired, rollback = {}, set(), []
    for src, dst, new, old in moves:
        source, dest = _local(target, src), _local(target, dst)
        _require(not dest.is_relative_to(stage) and dst not in (MARKER, "cards.db"))
        _require(re.fullmatch("[df][0-9a-f]{64}", new) and (old is None or re.fullmatch("f[0-9a-f]{64}", old)))
        _require(source not in expected and (dest not in expected or dest in retired and expected[dest] is None))
        if not source.is_relative_to(stage):
            relative = dest.relative_to(target).parts
            _require(not old and relative[:1] == ("catalogues",) and relative[1].startswith("recovery-")
                     and relative[2:] == source.relative_to(target).parts)
            retired.add(source)
        expected[source] = None
        expected[dest] = new
    state = {path: _fingerprint(path) for path in expected}
    if committed:
        _require(state == expected)
        return []
    for i in reversed(range(len(moves))):
        src, dst, new, old = moves[i]
        source, dest = target / src, target / dst
        undo = _local(target, str(stage.relative_to(target) / ".previous" / str(i)))
        if state[source] == new:
            # Not yet installed, or moved back. The old spool can still be in its live slot.
            _require(state[dest] == old or dest in retired)
            continue
        _require(state[source] is None)
        if old and not undo.exists() and state[dest] == old:
            continue  # already restored before another interruption
        _require(state[dest] == new)
        if old:
            _require(_fingerprint(undo) == old)
            rollback.append((undo, dest))
        else:
            rollback.append((dest, source))
            state[source] = new
        state[dest] = old
    return rollback


def recover(target: Path) -> None:
    """Complete only this library's pending publication. Caller holds the outermost catalogue lock."""
    if not pending(target):
        return
    from card_grading import catalogue, pricedb

    try:
        marker = _local(target, MARKER)
        _require(marker.is_file())
        receipt = json.loads(marker.read_bytes())
        _require(receipt["version"] == 1 and re.fullmatch(_STAGE + "[a-f0-9]{32}", receipt["stage"]))
        stage = _local(target, receipt["stage"])
        manifest = _local(target, str(stage.relative_to(target) / "publication.json"))
        _require(manifest.is_file() and _fingerprint(manifest) == receipt["manifest"])
        plan = json.loads(manifest.read_bytes())
        _require(re.fullmatch("f[0-9a-f]{64}", plan["after"]) and plan["moves"])
        _check_stage(target, stage, plan)
        database = _local(target, catalogue.CATALOGUE_DB_FILE)
        for name in (database.name, pricedb.DB_FILE):
            for suffix in catalogue.DB_TRANSIENT_SUFFIXES:
                _require(not _local(target, name + suffix).exists())
        staged = _fingerprint(stage / database.name)
        committed = staged is None
        _require(committed or staged == plan["after"])
        _require(_fingerprint(database) == plan["after" if committed else "before"])
        rollback = _recovery_moves(target, stage, plan["moves"], committed)
        for source, dest in rollback:
            os.replace(source, dest)
        for folder in {path.parent for pair in rollback for path in pair}:
            _sync(folder)
        _finish(target, stage)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, LookupError) as error:
        raise Conflict(_MESSAGE) from error
