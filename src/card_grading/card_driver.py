"""Private FF-680W driver for read-only inspection and bounded duplex calibration."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from functools import cache, lru_cache
from pathlib import Path

from PIL import Image, ImageStat, JpegImagePlugin

from card_grading import card_report, strict_jpeg

PLUGIN = Path(__file__).with_name("_epsonds_card_v1.so")
# Low three bits of sane_epsonds_card_flags_v1. OVTN is its own option,
# independent of OVSN. PEDT is only tested together with ordinary overscan.
OVSN, OVTN, PEDT = 1, 2, 4
MODE_FLAGS = {"native": 0, "overscan": OVSN, "software-overscan": OVTN, "overscan-end": OVSN | PEDT}
MODES = tuple(MODE_FLAGS)
EXTRA_MODES = ("software-overscan", "overscan-end")
SPEEDS = {"fast": 1, "slow": 2}
# These are capability bits in the private ABI, not ordered sensitivity values.
DOUBLE_FEED = {"default": 0, "low": 128, "high": 256, "very-low": 512}
# Standard is the document curve that SANE loads into the scanner. See card_tone.
TONES = ("standard", "linear")
FORMATS = {"JPEG": 1024, "RAW": 2048}
CALIBRATION_COUNTS = (1, 10)
PILOT_COUNTS = (1, 3, 4, 5, 10)
PILOT_WINDOW = (1251, 0, 2592, 2362)
# A 110 × 100 mm scan at 600 dpi is about 2600 × 2362 pixels. Leave room for overscan.
MAX_EDGE = 4096
MAX_BYTES = 64 * 1024 * 1024
MAX_CHUNK = 4 * 1024 * 1024
JPEG_BLOCK_SLACK = 15
# Levels between the darkest and brightest pixel of a 0.5 mm square at 600 dpi. Fill has none before
# the JPEG, and at most 2 in a scan at quality 100. In real backing the flattest square had at least 4
# on 30 saved faces at quality 100, and at least 3 on 44 of 45 at quality 90.
MIN_GRAIN = 3


@dataclass(frozen=True)
class Options:
    """Independent, per-pass requests. Empty options preserve existing passes."""

    detail: bool = False
    double_feed: str = "default"
    tone: str = "standard"

    def __post_init__(self):
        if (type(self.detail) is not bool or not isinstance(self.double_feed, str)
                or self.double_feed not in DOUBLE_FEED or self.tone not in TONES):
            raise ValueError("Choose a supported JPEG quality, double-feed setting and tone")

    def __bool__(self):
        return self.detail or self.double_feed != "default" or self.tone != "standard"

    def fields(self) -> dict:
        if not self:
            return {}
        fields = asdict(self)
        if self.tone == "standard":  # The same receipt as before this setting existed.
            del fields["tone"]
        return {"capture_options": fields}

    @classmethod
    def from_request(cls, request: dict) -> Options:
        fields = request.get("capture_options", {})
        if not isinstance(fields, dict) or set(fields) - {"detail", "double_feed", "tone"}:
            raise ValueError("Invalid FF-680W capture options")
        return cls(**fields)


DEFAULT_OPTIONS = Options()


@lru_cache(maxsize=4)
def _pilot_exports(path: Path, stamp: tuple) -> bool:
    """Inspect the installed binary without loading it or initializing a driver in the web process."""
    try:
        output = subprocess.run(["nm", "-g", str(path)], capture_output=True, timeout=4, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    exports = set(re.findall(rb"\bT\s+_?(sane_epsonds_\w+)", output))
    required = {b"sane_epsonds_card_" + suffix for suffix in (
        b"read_v2", b"pilot_v1", b"applied_v1", b"prepare_v2", b"window_v1", b"options_v1", b"formats_v1",
        b"flags_v1")}
    return required <= exports and not any(name.startswith(b"sane_epsonds_trial_") for name in exports)


def pilot_available() -> bool:
    """An old or trial binary must not advertise the ordinary duplex pilot."""
    from card_grading.scanner_evidence import file_stamp

    stamp = file_stamp(PLUGIN)
    return bool(stamp and _pilot_exports(PLUGIN, stamp) and stamp == file_stamp(PLUGIN))


def selected_device(device: object) -> bool:
    """Private calls must name an endpoint. Never let SANE pick a default device."""
    return isinstance(device, str) and re.fullmatch(r"epsonds:(?:libusb|net):\S+", device) is not None


def _modes(flags: int) -> list[str]:
    return [mode for mode, required in MODE_FLAGS.items() if flags & required == required]


def supported_modes(check: dict) -> list[str]:
    """Keep unmeasured capabilities unavailable in older hardware reports."""
    return _modes(sum(bit for bit, key in ((OVSN, "overscan"), (OVTN, "crop_overscan"), (PEDT, "paper_end"))
                      if check.get(key) is True))


def _valid_window(window: object, dpi: int) -> bool:
    """The centered 110 × 100 mm request, with epsonds' eight-pixel width alignment."""
    return (isinstance(window, list) and len(window) == 4 and all(type(n) is int for n in window)
            and window[0] >= 0 and window[1:] == [0, round(110 * dpi / 25.4) & ~7, round(100 * dpi / 25.4)])


def _applied_matches(report: dict, speed: str, detection: str) -> bool:
    """Compare active RESA with the per-pass request, preserving unknown device defaults."""
    speeds = ("unreported", *SPEEDS) if speed == "default" else (speed,)
    levels = ("unreported", "off") if detection == "default" else (detection,)
    return report.get("applied_speed") in speeds and report.get("applied_double_feed") in levels


def confirmed(report: dict, mode: str, speed: str, dpi: int, count: int, *, require_readback: bool,
              options: Options = DEFAULT_OPTIONS) -> bool:
    """Match the receipt against the requested pass, including both faces of every card."""
    if (not isinstance(report, dict) or report.get("backend") != "epsonds-card-v1"
            or report.get("mode") != mode or report.get("speed", "default") != speed
            or report.get("overscan_requested") is not (mode != "native")
            or report.get("capture_options") != options.fields().get("capture_options")):
        return False
    if report.get("pilot_cards") and (dpi != 600 or report.get("verified_window_px") != list(PILOT_WINDOW)):
        return False
    if options and (report.get("verified_dpi") != dpi or report.get("verified_color_bits") != 24):
        return False
    if options.tone == "linear":
        from card_grading import card_tone

        if not card_tone.valid(report):
            return False
    # Older saved passes predate the reader marker. Never promote an explicitly
    # labelled legacy control to a newly verified pass.
    native_control = (mode == "native" and not options and speed == "default"
                      and not require_readback and not report.get("pilot_cards"))
    readers = ("v1", "v2") if native_control else ("v2",)
    if "img_reader" in report and report["img_reader"] not in readers:
        return False
    explicit = speed != "default" or options.double_feed != "default"
    if ("applied_speed" in report or "applied_double_feed" in report or explicit and "img_reader" in report):
        if not _applied_matches(report, speed, options.double_feed):
            return False
    # Archived OVSN passes only recorded the request. They remain measurable.
    if require_readback or mode in EXTRA_MODES or options or ("img_reader" in report and speed != "default"):
        advertised = report.get("advertised_modes")
        if not (isinstance(advertised, list) and mode in advertised
                and _valid_window(report.get("verified_window_px"), dpi)):
            return False
    elif mode == "overscan" and report.get("overscan_advertised") is not True:
        return False
    pages = report.get("pages")
    return (isinstance(pages, list) and len(pages) == 2 * count
            and all(isinstance(p, dict) and (not options.detail or p.get("transfer") == "JPEG")
                    and all(type(p.get(key)) is int and p[key] > 0
                    for key in ("expected_lines", "received_lines")) for p in pages))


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


def _formats(lib, handle) -> dict:
    """Read the normal CAPA cache before inspection switches to maintenance mode."""
    query = getattr(lib, "sane_epsonds_card_formats_v1", None)
    if query is None:
        return {}
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    query.restype = ctypes.c_int
    limits = (ctypes.c_int * 2)()
    flags = query(handle, limits)
    if flags < 0:
        raise RuntimeError("Could not verify the FF-680W")
    return {"formats": [name for name, bit in FORMATS.items() if flags & bit],
            "jpeg_range": list(limits) if 1 <= limits[0] <= limits[1] <= 100 and flags & FORMATS["JPEG"] else None,
            "double_feed": [name for name, bit in DOUBLE_FEED.items() if flags & bit]}


def inspect_device(lib, handle, replies=None) -> dict:
    """Read only the selected device. A failed maintenance query leaves scan flags intact.

    With the replies kept since the device was opened, the report also covers all they say.
    """
    features = _formats(lib, handle)
    flags = getattr(lib, "sane_epsonds_card_flags_v1", None)
    if flags is not None:
        flags.argtypes = [ctypes.c_void_p]
        flags.restype = ctypes.c_int
        available = flags(handle)
        if available < 0:
            raise RuntimeError("Could not verify the FF-680W")
        features.update(crop_overscan=bool(available & OVTN), paper_end=bool(available & PEDT))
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
    details = {}
    if replies is not None:
        replies.collect()
        details = card_report.read(replies.entries, data.serial.decode("latin-1"))
    return {
        "model": "FF-680W", "backend": "epsonds-card-v1", **features,
        "scanner_id": hashlib.sha256(data.serial).hexdigest()[:16] if data.serial.strip() else None,
        "duplex": bool(data.duplex), "overscan": bool(data.overscan), "auto_prefeed": bool(data.prefeed),
        "overscan_size_mm": ([round(n * 0.254, 3) for n in (data.size_x, data.size_y)]
                             if min(data.size_x, data.size_y) >= 0 else None),
        "speeds": [name for name in SPEEDS if getattr(data, name)],
        "positions": positions, "position_units": "device codes",
        "warning": problems.get(data.stage, "Maintenance data unavailable.") if rc else "", **details,
    }


class _Chunk(ctypes.Structure):
    """Matches struct card_chunk in the pinned backend patch."""

    _fields_ = [("data", ctypes.c_void_p)] + [
        (name, ctypes.c_int) for name in ("size", "back", "jpeg", "dummy", "width", "height")
    ]


def _image_reader(lib, *, native_control: bool):
    """Require per-reply evidence before a verified pass can reach sane_start."""
    reader = getattr(lib, "sane_epsonds_card_read_v2", None)
    if reader is not None:
        return reader, "v2"
    if native_control and hasattr(lib, "sane_epsonds_card_read_v1"):
        return lib.sane_epsonds_card_read_v1, "v1"
    raise RuntimeError("Rebuild the FF-680W card driver for verified duplex image headers. No feed started.")


def prepare(lib, handle, mode: str, settings: dict, speed: str = "default", options: Options = DEFAULT_OPTIONS) -> dict:
    """Check the scanner's CAPA response before sane_start can feed a card."""
    if mode not in MODES or any(settings.get(k) != v for k, v in (
            ("tl-x", 0), ("tl-y", 0), ("br-x", 110), ("br-y", 100))):
        raise RuntimeError("The FF-680W did not confirm the card scan area. No feed started.")
    # Older modules can request a speed but omit the active readback in Card native.
    if (speed != "default" or options.double_feed != "default") and not hasattr(lib, "sane_epsonds_card_applied_v1"):
        raise RuntimeError("Rebuild the FF-680W card driver to verify feeder controls. No feed started.")
    if options.tone == "linear" and not (hasattr(lib, "sane_epsonds_card_tone_v1")
                                         and hasattr(lib, "sane_epsonds_card_look_v1")):
        raise RuntimeError("Rebuild the FF-680W card driver for linear tone. No feed started.")
    native_control = mode == "native" and not options and speed == "default"
    reader, version = _image_reader(lib, native_control=native_control)
    configure = getattr(lib, "sane_epsonds_card_prepare_v2", None)
    if configure is None or not hasattr(lib, "sane_epsonds_card_window_v1"):
        if not native_control:
            raise RuntimeError("Rebuild the FF-680W card driver for verified settings. No feed started.")
        configure = lib.sane_epsonds_card_prepare_v1
    configure.argtypes = [ctypes.c_void_p, ctypes.c_int]
    configure.restype = ctypes.c_int
    reader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Chunk)]
    reader.restype = ctypes.c_int
    requested = MODE_FLAGS[mode]
    supported = configure(handle, requested)
    if supported < 0:
        raise RuntimeError("The card driver needs an FF-680W in duplex color at 300 or 600 dpi with crop and skew off")
    if supported & requested != requested:
        raise RuntimeError("This scanner does not advertise the selected overscan mode. No feed started.")
    if speed != "default":
        set_speed = lib.sane_epsonds_card_speed_v1
        set_speed.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_speed.restype = ctypes.c_int
        if speed not in SPEEDS or set_speed(handle, SPEEDS[speed]):
            raise RuntimeError("This scanner does not advertise the selected feed speed. No feed started.")
    formats = _formats(lib, handle)
    if options:
        if settings.get("resolution") not in (300, 600):
            raise RuntimeError("Could not verify the requested resolution. No feed started.")
        apply_options = getattr(lib, "sane_epsonds_card_options_v1", None)
        if not formats or apply_options is None:
            raise RuntimeError("Rebuild the FF-680W driver for capture options. No feed started.")
        if options.detail and (not formats["jpeg_range"] or formats["jpeg_range"][1] < 100):
            raise RuntimeError("This scanner did not advertise JPEG quality 100. No feed started.")
        if options.double_feed != "default" and options.double_feed not in formats["double_feed"]:
            raise RuntimeError("This scanner did not advertise that double-feed sensitivity. No feed started.")
        apply_options.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        apply_options.restype = ctypes.c_int
        if apply_options(handle, options.detail, DOUBLE_FEED[options.double_feed]):
            raise RuntimeError("The capture options are unavailable for this transfer format. No feed started.")
        if options.tone == "linear":
            straighten = lib.sane_epsonds_card_tone_v1
            straighten.argtypes = [ctypes.c_void_p, ctypes.c_int]
            straighten.restype = ctypes.c_int
            if straighten(handle, 1):
                raise RuntimeError("Linear tone is unavailable for this scanner. No feed started.")
    return {"backend": "epsonds-card-v1", "img_reader": version, "mode": mode, "advertised_modes": _modes(supported),
            **formats, **options.fields(),
            "overscan_advertised": bool(supported & OVSN),  # The original OVSN flag for earlier clients.
            "overscan_requested": bool(requested), "speed": speed, "settings": settings, "pages": []}


def arm_pilot(lib, handle) -> None:
    """Verify local JPEG support and arm the exact wire window before sane_start."""
    guard = getattr(lib, "sane_epsonds_card_pilot_v1", None)
    if guard is None:
        raise RuntimeError("Rebuild the FF-680W driver for the exact pilot window. No feed started.")
    try:
        strict_jpeg.decoder()
    except strict_jpeg.Unavailable as error:
        raise RuntimeError(f"{error} No feed started.") from error
    guard.argtypes = [ctypes.c_void_p]
    guard.restype = ctypes.c_int
    if guard(handle):
        raise RuntimeError("Could not enable the FF-680W pilot window check. No feed started.")


def record_window(lib, handle, report: dict, started: bool) -> None:
    """Read the result cached by the backend before TRDT. Never issue another scanner command."""
    window = getattr(lib, "sane_epsonds_card_window_v1", None)
    if window is None:  # An older backend can still run the native control pass.
        return
    window.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    window.restype = ctypes.c_int
    area = (ctypes.c_int * 4)()
    result = window(handle, area)
    if result == -3:
        raise RuntimeError("The FF-680W did not prepare the exact centered 600 dpi pilot window. No feed started.")
    if result == -1:
        raise RuntimeError("sane_start: The Epson did not accept the scan settings. No feed started.")
    if result == -2:
        if report.get("capture_options"):
            raise RuntimeError("sane_start: The Epson did not confirm the feed, area, color, tone, dpi or image format "
                               "and quality. No feed started.")
        raise RuntimeError("sane_start: The Epson did not confirm the feeder mode and scan area. "
                           "No feed started. Check the scanner or choose Card native.")
    if started and (report["overscan_requested"] or report.get("capture_options")
                    or report.get("speed", "default") != "default"):
        if result != 1:
            raise RuntimeError("The FF-680W did not return a verified scan area")
        if report.get("pilot_cards") and tuple(area) != PILOT_WINDOW:
            raise RuntimeError("Unexpected FF-680W pilot window. Stop and reconcile the load.")
        report["verified_window_px"] = list(area)
        applied = getattr(lib, "sane_epsonds_card_applied_v1", None)
        if applied is not None:
            applied.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            applied.restype = ctypes.c_int
            values = (ctypes.c_int * 2)()
            if applied(handle, values):
                raise RuntimeError("No active feeder readback. Stop and reconcile the load.")
            speeds = {0: "unreported", 1: "fast", 2: "slow"}
            detection = {bit: name for name, bit in DOUBLE_FEED.items() if bit}
            report["applied_speed"] = speeds.get(values[0])
            report["applied_double_feed"] = {-1: "unreported", 0: "off", **detection}.get(values[1])
            if not _applied_matches(report, report["speed"], Options.from_request(report).double_feed):
                raise RuntimeError("Conflicting active feeder settings. Stop and reconcile the load.")
        if report.get("capture_options"):
            report.update(verified_dpi=report["settings"]["resolution"], verified_color_bits=24)
            if report["capture_options"].get("tone") == "linear":
                from card_grading import card_tone

                report.update(card_tone.read_look(lib, handle))


@cache
def _jpeg_tables(quality: int) -> dict:
    """Reference luminance/chrominance tables, independent of scanned pixels."""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "JPEG", quality=quality)
    with Image.open(buf) as ref:
        return ref.quantization


def textured_rows(image: Image.Image) -> bool:
    """Reject flat padding and repeated rows, including at the join with the original page."""
    width = image.width
    if not width or not image.height:
        return False
    pixels = image.convert("L").tobytes()
    rows = {pixels[i:i + width] for i in range(0, len(pixels), width)}
    return len(rows) == image.height and all(max(row) - min(row) >= 4 for row in rows)


def _suspect_join(image: Image.Image, end: int) -> bool:
    """Veto flat or repeated parts of a standard 600 dpi tail, even when other columns have texture.

    Check for a strip copied from either side of the paper-end join. Texture alone
    never establishes authenticity. Unsupported formats retain the ordinary checks.
    """
    if image.size != (2592, 2362) or image.mode != "RGB":
        return False
    import cv2
    import numpy as np

    block, rows = 12, JPEG_BLOCK_SLACK + 1  # 0.5 mm footprint and one complete JPEG block
    if not rows <= end <= image.height - rows:
        return True
    pixels = np.asarray(image.crop((0, end - rows, *image.size)).convert("L"))
    tail = pixels[rows:]
    width = image.width - block + 1
    ranges = cv2.morphologyEx(tail, cv2.MORPH_GRADIENT, np.ones((block, block), np.uint8), anchor=(0, 0))
    if cv2.minMaxLoc(ranges[:len(tail) - block + 1, :width])[0] < MIN_GRAIN:
        return True
    # Compare the luminance within every complete 12-column interval. A mirrored
    # or lightly re-encoded duplicate may differ by a fraction of a grey level.
    for start in (0, rows):
        source = pixels[start:start + rows]
        for y in range(start + rows, len(pixels) - rows + 1):
            target = pixels[y:y + rows]
            for candidate in (target, target[::-1]):
                col = cv2.reduce(cv2.absdiff(source, candidate), 0, cv2.REDUCE_AVG, dtype=cv2.CV_32F)
                if cv2.minMaxLoc(cv2.blur(col, (block, 1), anchor=(0, 0))[:, :width])[0] < 0.5:
                    return True
            mirrored = np.zeros((1, width), np.float32)
            for i in range(block):
                j = block - i - 1
                delta = cv2.absdiff(source[:, i:i + width], target[:, j:j + width])
                mirrored += cv2.reduce(delta, 0, cv2.REDUCE_AVG, dtype=cv2.CV_32F)
            if cv2.minMaxLoc(mirrored)[0] < 0.5 * block:
                return True
    return False


def clear_from(image: Image.Image, end: int) -> int | None:
    """First row past Epson's paper end with only textured feeder backing behind it, if any.

    Usually the marker itself. The card's shadow, a hair or dust can reach past it. Those rows are
    as real as the backing behind them, so allow darker pixels in the first half of the tail.
    Reject fill, a repeated strip or another sheet, leaving the complete JPEG for manual review.

    Compare with the two side rails *before* the marker. The extra rows cannot
    establish their own reference colour.
    """
    import numpy as np

    width = image.width
    if width < 50 or image.height - end <= JPEG_BLOCK_SLACK or end < image.height // 2:
        return None
    strip = width // 50
    rails = np.array([ImageStat.Stat(image.crop((x, 0, x + strip, end))).median for x in (0, width - strip)])
    if (rails.min() < 100 or rails.max() >= 240 or np.ptp(rails, axis=0).max() > 8
            or np.ptp(rails, axis=1).max() > 28):
        return None
    # Use the feeder cropper's 35-level contrast limit against both sides.
    # A saturated patch may be the start of white padding, even on a light bed.
    tail = np.asarray(image.crop((0, end, width, image.height)))
    if (tail > np.minimum(rails.min(axis=0) + 35, 249)).any():
        return None
    dark = np.flatnonzero((tail < rails.max(axis=0) - 35).any(axis=(1, 2)))
    start = end + int(dark[-1]) + 1 if len(dark) else end
    if start - end > len(tail) // 2:
        return None
    # A flat or repeated last JPEG block can have the right colour. Require
    # variation across each row and distinct rows, including at the join.
    if not textured_rows(image.crop((0, end - 1, width, image.height))):
        return None
    return None if any(_suspect_join(image, row) for row in {end, start}) else start


def _backing_after_end(image: Image.Image, end: int) -> bool:
    """Whether every row past this one is clean backing. A shadow is not enough."""
    return clear_from(image, end) == end


def check_jpeg_stream(data: bytes | bytearray) -> None:
    """Require one bounded JPEG stream, allowing only NUL padding after its true end.

    Pillow can decode the first image of a joined transfer. Walk the framing
    separately, skipping length-delimited metadata (including thumbnails) and
    byte-stuffed entropy. The decoder still checks the image itself.
    """
    if len(data) > MAX_BYTES:
        raise RuntimeError("Invalid FF-680W JPEG transfer size")
    if not data.startswith(b"\xff\xd8"):
        raise RuntimeError("Incomplete JPEG data from the FF-680W")
    pos = 2
    in_scan = saw_scan = False
    while pos < len(data):
        if in_scan:
            pos = data.find(b"\xff", pos)
            if pos < 0:
                break
        if data[pos] != 0xFF:
            break
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos == len(data):
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD8:
            raise RuntimeError("A second FF-680W JPEG started before the first image ended")
        if marker == 0xD9:
            if not saw_scan:
                break
            if data.count(0, pos) != len(data) - pos:
                raise RuntimeError("Unexpected data after the end of the FF-680W JPEG")
            return
        if marker == 0x01:  # Standalone TEM marker.
            continue
        if marker == 0 or 0xD0 <= marker <= 0xD7:
            if in_scan:
                continue  # Stuffed FF byte or a restart marker.
            break
        if pos + 2 > len(data):
            break
        size = (data[pos] << 8) | data[pos + 1]
        if size < 2 or pos + size > len(data):
            break
        pos += size
        in_scan = marker == 0xDA  # SOS, including subsequent progressive scans.
        saw_scan |= in_scan
    raise RuntimeError("Incomplete JPEG data or malformed markers from the FF-680W")


def _decode(data: bytearray, width: int, height: int, jpeg: bool, dummy: int,
            *, measurements: dict | None = None, paper_window: tuple[int, int] | None = None,
            pilot: bool = False, look=None) -> Image.Image:
    """Use page end unless a verified paper-end scan also returned backing within the requested window."""
    if not (0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE):
        raise RuntimeError(f"Invalid FF-680W page size {width} × {height}")
    if not jpeg:
        stride = width * 3 + dummy
        if not 0 <= dummy <= 1024 or len(data) != stride * height:
            raise RuntimeError("Incomplete or inconsistent RGB data from the FF-680W")
        image = Image.frombytes("RGB", (width, height), bytes(data), "raw", "RGB", stride, 1)
        return look.apply(image) if look else image
    check_jpeg_stream(data)
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            # Some encoders finish the last block beyond the reported page end.
            if (image.mode != "RGB" or not width <= image.width <= min(MAX_EDGE, width + JPEG_BLOCK_SLACK)
                    or not height <= image.height <= MAX_EDGE):
                raise RuntimeError("FF-680W JPEG and page-end dimensions disagree")
            whole = strict_jpeg.verify(data, image.size, required=pilot, rows=height)
            if measurements is not None:
                measurements["jpeg_lines"] = image.height
                # JPEG has no quality field. Record exact table matches only, never
                # infer quality from file size or from what the driver requested.
                measurements["jpeg_table_match"] = next(
                    (q for q in (90, 100) if image.quantization == _jpeg_tables(q)), None)
                measurements["jpeg_sampling"] = {0: "4:4:4", 1: "4:2:2", 2: "4:2:0"}.get(
                    JpegImagePlugin.get_sampling(image))
            if look:  # The backing checks below know the usual look.
                image = look.apply(image)
            # A decoder fills rows that were never sent with even grey. They are not backing.
            if whole and image.size == paper_window and image.width == width and height < image.height:
                clear = clear_from(image, height)
                if clear is not None:
                    if measurements is not None and clear > height:
                        measurements["backing_checked_from"] = clear
                    height = image.height
            return image.crop((0, 0, width, height))
    except (OSError, Image.DecompressionBombError) as error:
        raise RuntimeError("Unreadable FF-680W JPEG data") from error


def _chunk_bytes(block: _Chunk) -> bytes:
    if not block.data or not 0 < block.size <= MAX_CHUNK:
        raise RuntimeError("Invalid FF-680W transfer size")
    return ctypes.string_at(block.data, block.size)


def _keep_unassigned(folder: Path, block: _Chunk) -> None:
    """Keep a rejected, length-checked block separate from both originals."""
    if block.size:
        chunk = _chunk_bytes(block)
        with (folder / "unassigned.part").open("xb") as stream:
            stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())


def receive_load(lib, handle, folder: Path, dpi: int, report: dict, requested: float, started: float, cards: int,
                 *, replies=None, stopped=lambda: False) -> None:
    """Read one transfer. A calibration stack goes on after a damaged image, as Epson's own driver does.

    The scanner can report a jam or a double feed after the image that it spoiled,
    and a stack must not stop halfway. A pilot load stops at once. It can only be
    recovered if nothing was saved after the unfinished pair (see recovery_source).
    """
    from card_grading import card_tone

    look = card_tone.used(report)
    damaged = None if report.get("pilot_cards") else []
    then, cause = "The scanner reported no fault and sent the rest of the load.", None
    try:
        for _ in range(cards):
            if stopped():
                then = "The scan was stopped."
                break
            receive_pair(lib, handle, folder, dpi, report, requested, started,
                         damaged=damaged, replies=replies, look=look)
    except (RuntimeError, OSError) as error:
        if not damaged:
            raise
        then, cause = f"The load then ended early. {error}", error
    if damaged:
        first, more = damaged[0], len(damaged) - 1
        others = {0: "", 1: " One more image was damaged."}.get(more, f" {more} more images were damaged.")
        advice = "Keep the stack in order and check the saved files."
        then = then.removesuffix(advice).rstrip()
        raise RuntimeError(f"{first['error']} at {first['where']}.{others} {then} {advice}") from cause


def receive_pair(lib, handle, folder: Path, dpi: int, report: dict, requested: float, started: float, *,
                 damaged: list[dict] | None = None, replies=None, look=None) -> None:
    """Keep the device's side order even if chunks interleave or the back finishes first."""
    from card_grading.sane_client import (
        SANE_STATUS_EOF,
        SANE_STATUS_GOOD,
        SANE_STATUS_INVAL,
        SANE_STATUS_IO_ERROR,
        SANE_STATUS_JAMMED,
        _strstatus,
        scan_failure,
    )
    from card_grading.scanner_evidence import atomic_json, digest

    legacy_control = (report.get("img_reader") == "v1" and report.get("mode") == "native"
                      and report.get("speed", "default") == "default"
                      and not report.get("capture_options") and not report.get("pilot_cards"))
    reader, version = _image_reader(lib, native_control=legacy_control)
    buffers = [bytearray(), bytearray()]
    first = [None, None]
    padding = [None, None]
    pages = report["pages"]
    window = report.get("verified_window_px")
    paper_window = ((window[2], window[3]) if report.get("mode") == "overscan-end" and _valid_window(window, dpi)
                    else None)
    offset = len(pages)
    pages.extend([None, None])
    waiting = {0, 1}
    deadline = time.monotonic() + 90
    while waiting:
        block = _Chunk()
        rc = reader(handle, ctypes.byref(block))
        now = time.monotonic()
        if replies is not None:
            replies.collect("" if rc in (SANE_STATUS_GOOD, SANE_STATUS_EOF) else _strstatus(lib, rc))
        if rc == SANE_STATUS_JAMMED:
            raise RuntimeError(scan_failure(f"FF-680W image transfer failed at pair {offset // 2 + 1}. "
                                             "Possible jam or double feed. Any completed pages were kept."))
        if rc == SANE_STATUS_IO_ERROR and version == "v2" and block.back == -1:
            _keep_unassigned(folder, block)
            raise RuntimeError("FF-680W image transfer failed. Missing or conflicting duplex image headers. "
                               "Check the saved data and both faces before pairing.")
        if rc == SANE_STATUS_INVAL:  # The scanner had announced its last page.
            raise RuntimeError(f"FF-680W image transfer ended before pair {offset // 2 + 1} was complete.")
        if rc not in (SANE_STATUS_GOOD, SANE_STATUS_EOF):
            raise RuntimeError(f"FF-680W image transfer failed. {_strstatus(lib, rc)}")
        if rc == SANE_STATUS_GOOD and block.size == 0 and block.dummy < 0:
            # An empty IMG reply has no pixels or row metadata. Its side flag may
            # still refer to the face that just finished while the other is pending.
            if now > deadline:
                raise RuntimeError(f"Timed out waiting for both faces of pair {offset // 2 + 1}. "
                                   "Keep the stack in order and check the saved files.")
            continue
        side = block.back
        if side not in waiting:
            _keep_unassigned(folder, block)
            raise RuntimeError("Unexpected page in the FF-680W duplex transfer")
        if block.dummy >= 0:
            if padding[side] is not None and padding[side] != block.dummy:
                _keep_unassigned(folder, block)
                raise RuntimeError("Conflicting FF-680W row padding for the same face")
            padding[side] = block.dummy
        data = buffers[side]
        ordinal = offset + side + 1
        name = f"page_{ordinal:04d}"
        part = folder / f"{name}.part"
        where = f"pair {offset // 2 + 1}, channel {side + 1}"
        if block.size:
            if len(data) + block.size > MAX_BYTES:
                # Keep just the bounded overflow block outside both channels.
                # Never allocate a larger page or allow this run to pair it.
                _keep_unassigned(folder, block)
                raise RuntimeError(f"Invalid FF-680W transfer size at {where}. Check the saved files.")
            if not data:
                first[side] = now
            # Preserve accepted chunks even if the next read, JPEG decode, or TIFF write fails.
            chunk = _chunk_bytes(block)
            with part.open("ab" if data else "xb") as stream:
                stream.write(chunk)
                if rc == SANE_STATUS_EOF or now > deadline:
                    stream.flush()
                    os.fsync(stream.fileno())
            data.extend(chunk)
        if now > deadline:
            # A read can return real pixels after the deadline. Preserve them,
            # but never decode a late result or request the next page.
            raise RuntimeError(f"Timed out waiting for {where}. Keep the stack in order and check the saved files.")
        if rc != SANE_STATUS_EOF:
            continue
        waiting.remove(side)
        measurements = {}
        try:
            image = _decode(data, block.width, block.height, bool(block.jpeg), padding[side] or 0,
                            measurements=measurements, paper_window=paper_window, pilot=bool(report.get("pilot_cards")),
                            look=look)
        except RuntimeError as error:
            if damaged is None or not block.jpeg:
                raise RuntimeError(f"{error} at {where}. Keep the stack in order and check the saved files.") from error
            # Its bytes stay in the .part file. Never add a synthetic end marker.
            damaged.append({"page": ordinal, "where": where, "error": str(error), "bytes": len(data),
                            "sha256": hashlib.sha256(data).hexdigest(), "final_block_bytes": block.size,
                            "width": block.width, "expected_lines": block.height})
            report["damaged"] = damaged
            atomic_json(folder / "sane.json", report)
            data.clear()
            continue
        if not data:
            raise RuntimeError("The FF-680W returned an empty page")
        original = folder / (name + (".jpg" if block.jpeg else ".raw"))
        page = folder / f"{name}.tif"
        if original.exists() or page.exists():
            raise RuntimeError("The FF-680W output folder already contains this page")
        part.rename(original)
        pending = folder / f"{name}.tif.part"
        with pending.open("xb") as output:
            image.save(output, format="TIFF", compression="raw", dpi=(dpi, dpi))
            output.flush()
            os.fsync(output.fileno())
        pending.rename(page)
        pages[offset + side] = {
            **measurements, "page": ordinal, "side": "back" if side else "front",
            "sha256": hashlib.sha256(data).hexdigest(), "tiff_sha256": digest(page),
            "transfer": "JPEG" if block.jpeg else "RGB", "bytes": len(data), "width": block.width,
            "expected_lines": block.height, "received_lines": image.height,
            "start_ms": round(1000 * (started - requested), 1),
            "first_bytes_ms": round(1000 * (first[side] - requested), 1),
            "received_ms": round(1000 * (now - requested), 1),
        }
        data.clear()
        atomic_json(folder / "sane.json", report)
