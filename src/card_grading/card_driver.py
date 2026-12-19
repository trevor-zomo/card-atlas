"""Private FF-680W driver for read-only inspection and bounded duplex calibration."""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import re
import time
from pathlib import Path

from PIL import Image

PLUGIN = Path(__file__).with_name("_epsonds_card_v1.so")
MODES = ("native", "overscan")
SPEEDS = {"fast": 1, "slow": 2}
CALIBRATION_COUNTS = (1, 10)
# A 110 × 100 mm scan at 600 dpi is about 2600 × 2362 pixels. Leave room for overscan.
MAX_EDGE = 4096
MAX_BYTES = 64 * 1024 * 1024


def selected_device(device: object) -> bool:
    """Private calls must name an endpoint. Never let SANE pick a default device."""
    return isinstance(device, str) and re.fullmatch(r"epsonds:(?:libusb|net):\S+", device) is not None


class _Positions(ctypes.Structure):
    _fields_ = [(key, ctypes.c_char * 32) for key in ("front", "back", "origin")]


class _Inspection(ctypes.Structure):
    _fields_ = [(key, ctypes.c_int) for key in (
        "duplex", "overscan", "fast", "slow", "prefeed", "size_x", "size_y", "stage"
    )] + [("serial", ctypes.c_char * 64), ("ranges", _Positions), ("current", _Positions)]


_NUMBER = re.compile(rb"d(?:[0-9]{3}|-[0-9]{2})|i(?:[0-9]{7}|-[0-9]{6})|x[0-9A-Fa-f]{7}")


def _numbers(encoded: bytes, count: int) -> list[int]:
    """Only complete ESC/I-2 fields count. A missing reading must never become zero."""
    numbers = []
    for _ in range(count):
        token = _NUMBER.match(encoded)
        if not token:
            raise ValueError("Invalid scanner position")
        numbers.append(int(token[0][1:], 16 if encoded.startswith(b"x") else 10))
        encoded = encoded[token.end():]
    if encoded:
        raise ValueError("Unexpected scanner position data")
    return numbers


def _position(limits: bytes, value: bytes) -> dict:
    # Keep Epson's signed device codes. Neither time nor a distance unit can
    # be inferred from an integer alone. Report partial readings explicitly.
    result = {"range": None, "current": None, "status": "unreported"}
    try:
        if limits:
            low, high = _numbers(limits.removeprefix(b"RANG"), 2)
            if low > high:
                raise ValueError("Inverted range")
            result["range"] = [low, high]
        if value:
            current, = _numbers(value, 1)
            if limits and not low <= current <= high:
                raise ValueError("Reading outside reported range")
            result["current"] = current
    except ValueError:
        result["status"] = "invalid"
    else:
        if limits or value:
            result["status"] = "reported" if limits and value else "partial"
    return result


def inspect_device(lib, handle) -> dict:
    """Read only the selected device. A failed maintenance query leaves scan flags intact."""
    inspect = lib.sane_epsonds_card_inspect_v1
    inspect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Inspection)]
    inspect.restype = ctypes.c_int
    data = _Inspection()
    rc = inspect(handle, ctypes.byref(data))
    if data.stage == 0:
        raise RuntimeError("Could not verify the FF-680W or close its inspection session")
    problems = {1: "Scanner declined the maintenance connection.", 2: "Maintenance information unavailable.",
                3: "Could not read position ranges.", 4: "Could not read the current positions."}
    positions = {key: _position(getattr(data.ranges, key) if data.stage >= 4 else b"",
                                getattr(data.current, key) if data.stage == 5 else b"")
                 for key, _ in _Positions._fields_}
    return {
        "model": "FF-680W", "backend": "epsonds-card-v1",
        "scanner_id": hashlib.sha256(data.serial).hexdigest()[:16] if data.serial.strip() else None,
        "duplex": bool(data.duplex), "overscan": bool(data.overscan), "auto_prefeed": bool(data.prefeed),
        "overscan_size_mm": ([round(n * 0.254, 3) for n in (data.size_x, data.size_y)]
                             if min(data.size_x, data.size_y) >= 0 else None),
        "speeds": [name for name in SPEEDS if getattr(data, name)],
        "positions": positions, "position_units": "device codes",
        "warning": problems.get(data.stage, "Maintenance data unavailable.") if rc else "",
    }


class _Chunk(ctypes.Structure):
    """Matches struct card_chunk in the pinned backend patch."""

    _fields_ = [("data", ctypes.c_void_p)] + [
        (name, ctypes.c_int) for name in ("size", "back", "jpeg", "dummy", "width", "height")
    ]


def prepare(lib, handle, mode: str, settings: dict, speed: str = "default") -> dict:
    """Check the scanner's CAPA response before sane_start can feed a card."""
    if mode not in MODES or any(settings.get(k) != v for k, v in (
            ("tl-x", 0), ("tl-y", 0), ("br-x", 110), ("br-y", 100))):
        raise RuntimeError("The FF-680W did not confirm the card scan area. No feed started.")
    lib.sane_epsonds_card_prepare_v1.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sane_epsonds_card_prepare_v1.restype = ctypes.c_int
    lib.sane_epsonds_card_read_v1.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Chunk)]
    lib.sane_epsonds_card_read_v1.restype = ctypes.c_int
    overscan = mode == "overscan"
    supported = lib.sane_epsonds_card_prepare_v1(handle, overscan)
    if supported < 0:
        raise RuntimeError("The card driver needs an FF-680W in duplex color at 300 or 600 dpi with crop and skew off")
    if overscan and not supported:
        raise RuntimeError("This scanner does not advertise ADF overscan. No feed started. Choose Card native.")
    if speed != "default":
        set_speed = lib.sane_epsonds_card_speed_v1
        set_speed.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_speed.restype = ctypes.c_int
        if speed not in SPEEDS or set_speed(handle, SPEEDS[speed]):
            raise RuntimeError("This scanner does not advertise the selected feed speed. No feed started.")
    return {"backend": "epsonds-card-v1", "mode": mode, "overscan_advertised": bool(supported),
            "overscan_requested": overscan, "speed": speed, "settings": settings, "pages": []}


def _decode(data: bytearray, width: int, height: int, jpeg: bool, dummy: int) -> Image.Image:
    """Use the device's page-end dimensions. Never fill in missing lines."""
    if not (0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE):
        raise RuntimeError(f"Invalid FF-680W page size {width} × {height}")
    if not jpeg:
        stride = width * 3 + dummy
        if not 0 <= dummy <= 1024 or len(data) != stride * height:
            raise RuntimeError("Incomplete or inconsistent RGB data from the FF-680W")
        return Image.frombytes("RGB", (width, height), bytes(data), "raw", "RGB", stride, 1)
    if not data.startswith(b"\xff\xd8") or not data.rstrip(b"\0").endswith(b"\xff\xd9"):
        raise RuntimeError("Incomplete JPEG data from the FF-680W")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            # Some encoders finish the last block beyond the reported page end.
            if (image.mode != "RGB" or not width <= image.width <= min(MAX_EDGE, width + 15)
                    or not height <= image.height <= MAX_EDGE):
                raise RuntimeError("FF-680W JPEG and page-end dimensions disagree")
            return image.crop((0, 0, width, height))
    except (OSError, Image.DecompressionBombError) as error:
        raise RuntimeError("Unreadable FF-680W JPEG data") from error


def receive_pair(lib, handle, folder: Path, dpi: int, report: dict, requested: float, started: float) -> None:
    """Keep the device's side order even if chunks interleave or the back finishes first."""
    from card_grading.sane_client import SANE_STATUS_EOF, SANE_STATUS_GOOD, _strstatus

    buffers = [bytearray(), bytearray()]
    first = [None, None]
    padding = [0, 0]
    pages = report["pages"]
    offset = len(pages)
    pages.extend([None, None])
    deadline = time.monotonic() + 90
    while None in pages[offset:]:
        block = _Chunk()
        rc = lib.sane_epsonds_card_read_v1(handle, ctypes.byref(block))
        now = time.monotonic()
        if rc not in (SANE_STATUS_GOOD, SANE_STATUS_EOF):
            raise RuntimeError(f"FF-680W image transfer failed. {_strstatus(lib, rc)}")
        if now > deadline:
            raise RuntimeError("Timed out waiting for both faces of the test card")
        if rc == SANE_STATUS_GOOD and block.size == 0 and block.dummy < 0:
            # An empty IMG reply has no pixels or row metadata. Its side flag may
            # still refer to the face that just finished while the other is pending.
            continue
        side = block.back
        if side not in (0, 1) or pages[offset + side] is not None:
            raise RuntimeError("Unexpected page in the FF-680W duplex transfer")
        if block.dummy >= 0:
            padding[side] = block.dummy
        data = buffers[side]
        if block.size:
            if not block.data or not 0 < block.size <= 4 * 1024 * 1024 or len(data) + block.size > MAX_BYTES:
                raise RuntimeError("Invalid FF-680W transfer size")
            if not data:
                first[side] = now
            data.extend(ctypes.string_at(block.data, block.size))
        if rc != SANE_STATUS_EOF:
            continue
        image = _decode(data, block.width, block.height, bool(block.jpeg), padding[side])
        name = f"page_{offset + side + 1:04d}"
        if block.jpeg:
            (folder / f"{name}.jpg").write_bytes(data)
        image.save(folder / f"{name}.tif", compression="raw", dpi=(dpi, dpi))
        pages[offset + side] = {
            "transfer": "JPEG" if block.jpeg else "RGB", "bytes": len(data), "width": block.width,
            "expected_lines": block.height, "received_lines": image.height,
            "start_ms": round(1000 * (started - requested), 1),
            "first_bytes_ms": round(1000 * (first[side] - requested), 1),
            "received_ms": round(1000 * (now - requested), 1),
        }
        data.clear()
        (folder / "sane.json").write_text(json.dumps(report, indent=2))
