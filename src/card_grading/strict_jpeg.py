"""Reject libjpeg warnings before a scanner can certify damaged JPEG pixels."""

from __future__ import annotations

import ctypes as ct
import io
import shutil
import subprocess
import sys
from collections.abc import Callable
from functools import cache
from pathlib import Path

from PIL import Image

_HOMEBREW = ("/opt/homebrew", "/usr/local")
Decoder = Callable[[bytes, tuple[int, int]], bool]


class Unavailable(RuntimeError):
    """A receipt requiring strict validation cannot be verified on this machine."""


def _native(name: str) -> Decoder:
    """TurboJPEG 3 public ABI. Keep one decompressor per image, including on errors."""
    lib = ct.CDLL(name)
    handle, integer = ct.c_void_p, ct.c_int
    header = [handle, ct.c_char_p, ct.c_size_t]
    lib.tj3Init.argtypes, lib.tj3Init.restype = [integer], handle
    lib.tj3Destroy.argtypes, lib.tj3Destroy.restype = [handle], None
    lib.tj3Set.argtypes = [handle, integer, integer]
    lib.tj3Get.argtypes = [handle, integer]
    lib.tj3DecompressHeader.argtypes = header
    lib.tj3Decompress8.argtypes = [*header, ct.c_void_p, integer, integer]
    # Stable values from turbojpeg.h. Every other return type above is int.
    decompress, stop_on_warning, width, height, rgb = 1, 0, 5, 6, 0

    def decode(data: bytes, size: tuple[int, int]) -> bool:
        job = lib.tj3Init(decompress)
        if not job:
            raise Unavailable("Could not initialize the strict JPEG decoder.")
        try:
            if lib.tj3Set(job, stop_on_warning, 1):
                raise Unavailable("The JPEG decoder cannot stop on warnings.")
            if (lib.tj3DecompressHeader(job, data, len(data))
                    or (lib.tj3Get(job, width), lib.tj3Get(job, height)) != size):
                return False
            pixels = ct.create_string_buffer(size[0] * size[1] * 3)
            return lib.tj3Decompress8(job, data, len(data), pixels, 0, rgb) == 0
        finally:
            lib.tj3Destroy(job)

    return decode


def _command(path: str) -> Decoder:
    """Read the exact in-memory transfer through stdin, without publishing another file."""
    def decode(data: bytes, size: tuple[int, int]) -> bool:
        try:
            result = subprocess.run([path, "-strict"], input=data, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=15, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable("Could not run djpeg -strict. Check the libjpeg-turbo installation.") from error
        return result.returncode == 0

    return decode


_OPENCV_PROBE = """
import sys
import cv2
import numpy as np
data = np.frombuffer(sys.stdin.buffer.read(), dtype=np.uint8)
pixels = cv2.imdecode(data, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
if pixels is None or pixels.shape != (int(sys.argv[2]), int(sys.argv[1]), 3):
    sys.exit(1)
"""


def _opencv(data: bytes, size: tuple[int, int]) -> bool:
    """Isolate the codec's process-wide warning stream from other cards and the app.

    A successful imdecode alone accepts truncated data. Use this path only
    on builds that demonstrably report corruption and require silence on
    *both* output streams for the entire decode.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _OPENCV_PROBE, str(size[0]), str(size[1])],
            input=data, capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable("Could not verify the JPEG in an isolated decoder.") from error
    return result.returncode == 0 and not result.stderr and not result.stdout


@cache
def decoder() -> Decoder:
    """Probe a good image and an incomplete entropy stream before the first feed."""
    stream = io.BytesIO()
    Image.new("RGB", (64, 64)).save(stream, "JPEG", quality=100)
    good = stream.getvalue()
    incomplete = good[:-24] + good[-2:]  # preserve the EOI marker
    roots = [path for prefix in _HOMEBREW for path in (f"{prefix}/opt/jpeg-turbo", prefix)]
    libraries = [f"{root}/lib/libturbojpeg.dylib" for root in roots]
    libraries.extend(["libturbojpeg.0.dylib", "libturbojpeg.so.0"])
    commands = [f"{root}/bin/djpeg" for root in roots]
    commands.append(shutil.which("djpeg"))
    for load, paths in ((_native, libraries), (_command, commands)):
        for path in paths:
            if not path or (path.startswith("/") and not Path(path).is_file()):
                continue
            try:
                check = load(path)
                if check(good, (64, 64)) and not check(incomplete, (64, 64)):
                    return check
            except (AttributeError, OSError, Unavailable):
                continue
    try:
        if _opencv(good, (64, 64)) and not _opencv(incomplete, (64, 64)):
            return _opencv
    except Unavailable:
        pass
    raise Unavailable("Strict JPEG validation is unavailable. Install jpeg-turbo on macOS or "
                      "libjpeg-turbo-progs on Debian/Ubuntu, then try again.")


def _stuffed(data: bytes) -> bytes | None:
    """The FF-680W does not put the required 00 behind a last data byte of FF.

    A decoder then reads that byte as fill before the end marker and misses up
    to eight bits. Put the 00 back. All other bytes stay as they were sent.
    """
    body = data.rstrip(b"\0")
    return body[:-2] + b"\0" + body[-2:] if body.endswith(b"\xff\xff\xd9") else None


def _shortened(data: bytes, rows: int) -> tuple[bytes, int] | None:
    """The same image with a header that announces only the block rows that hold these rows.

    The FF-680W can announce its whole scan window and still end the data with the card.
    """
    pos = 2
    while pos + 10 <= len(data) and data[pos] == 0xFF:
        if data[pos + 1] == 0xFF:
            pos += 1
            continue
        if data[pos + 1] in (0xC0, 0xC1):
            sampling = data[pos + 11:pos + 10 + 3 * data[pos + 9]:3]
            block = 8 * max((factor & 15 for factor in sampling), default=0)
            if not block or rows < 1:
                return None
            height = -(-rows // block) * block
            return data[:pos + 5] + height.to_bytes(2, "big") + data[pos + 7:], height
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def verify(data: bytes | bytearray, size: tuple[int, int], *, required: bool, rows: int | None = None) -> bool:
    """Whether the scanner sent the whole frame (True) or exactly the ``rows`` that are kept (False).

    Anything less and any damage raises. Both of the scanner's own endings have one exact form, so a
    lost transfer block still leaves too little or too much data. No decoder finds every loss of a
    few bytes. The caller checks framing and bounds. Never retry a damaged image with another decoder.
    """
    try:
        check = decoder()
    except Unavailable:
        if required:
            raise
        return True
    sent = bytes(data)
    frames = [sent] if (stuffed := _stuffed(sent)) is None else [sent, stuffed]
    if any(check(frame, size) for frame in frames):
        return True
    for frame in frames if rows is not None else ():
        short = _shortened(frame, rows)
        if short and short[1] < size[1] and check(short[0], (size[0], short[1])):
            return False
    raise RuntimeError("Incomplete or corrupt FF-680W JPEG data. Keep the original transfer for review.")
