"""One Epson transport per user across CardAtlas servers and the command-line worker.

The owning thread can reenter for discovery, capture and checks. A child that
outlives the parent holds the same open file description until it too exits.
The small receipt only records that a pass was attempted, never card data.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import struct
import sys
import threading
import uuid
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None


class CaptureError(Exception):
    """The scan or import could not be carried out."""


_owner = threading.local()
FD_ENV = "CARDATLAS_SCANNER_FD"
_UNAVAILABLE = "Cannot verify the scanner lock. No feed started. Check Jobs and saved pages first."


def path() -> Path:
    return Path.home() / ".cardatlas-scanner.lock"


def _read(fd: int) -> str:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise CaptureError(_UNAVAILABLE)
    raw = os.pread(fd, 64, 0)
    if raw and not re.fullmatch(b"Card(?:Atlas|Trial) [0-9a-f]{32}\n", raw):
        raise CaptureError(_UNAVAILABLE)
    return raw.decode().strip()


def _busy(fd: int) -> bool:
    if sys.platform == "darwin":
        # Darwin reports flock conflicts to F_GETLK. Query the lock without
        # taking a shared lease that could reject a worker's only attempt.
        # struct flock in sys/fcntl.h: start, length, pid, type, whence.
        layout = struct.Struct("qqihh")
        query = layout.pack(0, 0, 0, fcntl.F_RDLCK, os.SEEK_SET)
        return layout.unpack(fcntl.fcntl(fd, fcntl.F_GETLK, query))[3] != fcntl.F_UNLCK
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def last_pass() -> str:
    """No file is created by a poll. A new lock has the same state as no previous pass."""
    if fcntl is None:
        return "unavailable"
    try:
        fd = os.open(path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # A review opened during another server's pass must not still
            # authorise a load when that process (or its surviving child) exits.
            if _busy(fd):
                return "busy"
            mark = _read(fd)
            if sys.platform == "darwin" and _busy(fd):
                return "busy"
            return "unavailable" if mark.startswith("CardTrial ") else mark
        finally:
            os.close(fd)
    except FileNotFoundError:
        return ""
    except (CaptureError, RuntimeError, OSError):
        return "unavailable"


def _open(inherit: bool) -> tuple[int, bool]:
    try:
        key = os.environ.get(FD_ENV) if inherit else None
        if key is not None:
            fd = int(key)
            if fd < 3 or not os.path.samestat(os.fstat(fd), path().lstat()):
                raise CaptureError(_UNAVAILABLE)
            return fd, True
        return os.open(path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), False
    except (OSError, OverflowError, ValueError, RuntimeError) as error:
        raise CaptureError(_UNAVAILABLE) from error


@contextlib.contextmanager
def session(*, inherit: bool = False, recovery: Path | None = None):
    """Try once. A job must never queue up to feed after another job has finished."""
    if getattr(_owner, "pid", None) == os.getpid():
        yield _owner.fd
        return
    if fcntl is None:
        raise CaptureError("This system cannot lock the scanner. Use saved files instead.")
    fd, inherited = _open(inherit)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mark = _read(fd)
            if inherited and not mark:
                raise CaptureError(_UNAVAILABLE)
            if mark.startswith("CardTrial ") and (recovery is None or not _matches_trial(recovery, mark)):
                raise CaptureError("A scanner adjustment is pending recovery in the original library. "
                                   "Stop feeding until restoration is verified.")
        except BlockingIOError as error:
            raise CaptureError("The scanner is busy. Check the active job before confirming another load.") from error
        except OSError as error:
            raise CaptureError(_UNAVAILABLE) from error
        _owner.pid, _owner.fd = os.getpid(), fd
        _owner.mark = mark if inherited or mark.startswith("CardTrial ") else None
        _owner.launched = False
        try:
            yield fd
        finally:
            del _owner.pid, _owner.fd, _owner.mark, _owner.launched
    finally:
        if not inherited:
            os.close(fd)


def _store(mark: str) -> None:
    fd = _owner.fd
    if not os.path.samestat(os.fstat(fd), path().lstat()):
        raise CaptureError(_UNAVAILABLE)
    data = (mark + "\n").encode()
    if os.pwrite(fd, data, 0) != len(data):
        raise CaptureError(_UNAVAILABLE)
    os.fsync(fd)
    _owner.mark = mark


def _trial_mark(pending: Path, receipt: Path | None = None) -> str:
    # A crash can occur between the verified journal rename and the lock update.
    # Bind this hold to the exact journal, never to a different, older recovery.
    source = receipt or pending
    if source.resolve() != source.absolute() or not source.is_file():
        raise CaptureError(_UNAVAILABLE)
    return "CardTrial " + hashlib.sha256(os.fsencode(pending.resolve()) + b"\0" + source.read_bytes()).hexdigest()[:32]


def _matches_trial(pending: Path, mark: str) -> bool:
    if pending.exists() or pending.is_symlink():
        return _trial_mark(pending) == mark
    for name in ("restored.json", "untouched.json"):
        for archived in pending.parent.glob(f"*/{name}"):
            if (re.fullmatch("[a-f0-9]{32}", archived.parent.name) and archived.resolve() == archived.absolute()
                    and archived.is_file() and _trial_mark(pending, archived) == mark):
                return True
    return False


def trial_pending(pending: Path) -> None:
    """Persist the recovery hold in this account before the experimental adjustment."""
    begin_pass()
    mark = _trial_mark(pending)
    if _owner.mark.startswith("CardTrial ") and _owner.mark != mark:
        raise CaptureError(_UNAVAILABLE)
    _store(mark)


def trial_finished(pending: Path) -> None:
    """Called only after the trial helper verifies restoration or proves no change occurred."""
    begin_pass()
    if pending.exists() or pending.is_symlink() or not _matches_trial(pending, _owner.mark):
        raise CaptureError(_UNAVAILABLE)
    _store(f"CardAtlas {uuid.uuid4().hex}")


def completed_trial(pending: Path) -> bool:
    """True only under the matching recovery lease after a verified journal rename."""
    return (getattr(_owner, "pid", None) == os.getpid() and bool(_owner.mark)
            and _owner.mark.startswith("CardTrial ") and not pending.exists() and _matches_trial(pending, _owner.mark))


def begin_pass(expected: str | None = None) -> None:
    """Compare and advance the previous pass under the interlock, before any device operation."""
    if getattr(_owner, "pid", None) != os.getpid():
        raise CaptureError(_UNAVAILABLE)
    fd = _owner.fd
    try:
        saved = _read(fd)
        if not os.path.samestat(os.fstat(fd), path().lstat()):
            raise CaptureError(_UNAVAILABLE)
        if _owner.mark is not None:
            if saved != _owner.mark:
                raise CaptureError(_UNAVAILABLE)
            return
        if expected is not None and saved != expected:
            raise CaptureError("Another scanner job started. Check the tray and saved pages before confirming again.")
        _store(f"CardAtlas {uuid.uuid4().hex}")
    except OSError as error:
        raise CaptureError(_UNAVAILABLE) from error


def claim_launch() -> None:
    """A pass may inspect the scanner before capture, but it may only start it once."""
    begin_pass()
    if _owner.launched or _owner.mark.startswith("CardTrial "):
        raise CaptureError("This pass was already attempted. Check the stack and saved pages.")
    _owner.launched = True
