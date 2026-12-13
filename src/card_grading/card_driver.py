"""Private FF-680W calibration driver. Receive one duplex pair before SANE's page padding."""

from __future__ import annotations

import ctypes
import io
import json
import time
from pathlib import Path

from PIL import Image

PLUGIN = Path(__file__).with_name("_epsonds_card_v1.so")
MODES = ("native", "overscan")
# A 110 × 100 mm scan at 600 dpi is about 2600 × 2362 pixels. Leave room for overscan.
MAX_EDGE = 4096
MAX_BYTES = 64 * 1024 * 1024


class _Chunk(ctypes.Structure):
    """Matches struct card_chunk in the pinned backend patch."""

    _fields_ = [("data", ctypes.c_void_p)] + [
        (name, ctypes.c_int) for name in ("size", "back", "jpeg", "dummy", "width", "height")
    ]


def prepare(lib, handle, mode: str, settings: dict) -> dict:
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
    return {"backend": "epsonds-card-v1", "mode": mode, "overscan_advertised": bool(supported),
            "overscan_requested": overscan, "settings": settings, "pages": [None, None]}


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
    while None in pages:
        block = _Chunk()
        rc = lib.sane_epsonds_card_read_v1(handle, ctypes.byref(block))
        now = time.monotonic()
        if rc not in (SANE_STATUS_GOOD, SANE_STATUS_EOF):
            raise RuntimeError(f"FF-680W image transfer failed. {_strstatus(lib, rc)}")
        if now - started > 90:
            raise RuntimeError("Timed out waiting for both faces of the test card")
        if rc == SANE_STATUS_GOOD and block.size == 0 and block.dummy < 0:
            # An empty IMG reply has no pixels or row metadata. Its side flag may
            # still refer to the face that just finished while the other is pending.
            continue
        side = block.back
        if side not in (0, 1) or pages[side] is not None:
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
        name = f"page_{side + 1:04d}"
        if block.jpeg:
            (folder / f"{name}.jpg").write_bytes(data)
        image.save(folder / f"{name}.tif", compression="raw", dpi=(dpi, dpi))
        pages[side] = {
            "transfer": "JPEG" if block.jpeg else "RGB", "bytes": len(data), "width": block.width,
            "expected_lines": block.height, "received_lines": image.height,
            "start_ms": round(1000 * (started - requested), 1),
            "first_bytes_ms": round(1000 * (first[side] - requested), 1),
            "received_ms": round(1000 * (now - requested), 1),
        }
        data.clear()
        (folder / "sane.json").write_text(json.dumps(report, indent=2))
