"""Direct SANE C-API client (`libsane`) and Epson ENPC Wi-Fi scanner discovery.

Used as a fallback on platforms where the ``scanimage`` CLI binary cannot open
local-network TCP connections to Wi-Fi scanners (e.g. macOS Local Network
policies on unbundled Homebrew binaries) while Python's own process can talk to
``libsane`` directly. Running this module via ``python -m card_grading.sane_client``
keeps ``SANE_CONFIG_DIR`` and SANE's process-global state isolated per call.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import ctypes.util
import json
import os
import signal
import socket
import stat
import sys
import time
from pathlib import Path

from PIL import Image

from card_grading import card_driver, card_replies, scanner_guard
from card_grading.scan_arguments import ScanSetting

ENPC_PORT = 3289
ENPC_QUERY = b"EPSONQ\x03\x00\x00\x01\x00\x00\x00\x00"
EPSON_SCAN_TCP_PORT = 1865

SANE_STATUS_GOOD = 0
SANE_STATUS_CANCELLED = 2
SANE_STATUS_DEVICE_BUSY = 3
SANE_STATUS_INVAL = 4
SANE_STATUS_EOF = 5
SANE_STATUS_JAMMED = 6
SANE_STATUS_NO_DOCS = 7
SANE_STATUS_IO_ERROR = 9

SANE_TYPE_BOOL = 0
SANE_TYPE_INT = 1
SANE_TYPE_FIXED = 2
SANE_TYPE_STRING = 3

SANE_CAP_SOFT_SELECT = 1 << 0
SANE_CAP_SOFT_DETECT = 1 << 2
SANE_CAP_INACTIVE = 1 << 5

SANE_INFO_INEXACT = 1 << 0
SANE_INFO_RELOAD_OPTIONS = 1 << 1

SANE_ACTION_GET_VALUE = 0
SANE_ACTION_SET_VALUE = 1

SANE_FRAME_GRAY = 0
SANE_FRAME_RGB = 1

SANE_FIXED_SCALE = 1 << 16

LIBSANE_CANDIDATES = (
    "/opt/homebrew/lib/libsane.1.dylib",
    "/usr/local/lib/libsane.1.dylib",
    "libsane.1.dylib",
    "libsane.so.1",
)


class _SaneDevice(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("vendor", ctypes.c_char_p),
        ("model", ctypes.c_char_p),
        ("type", ctypes.c_char_p),
    ]


class _SaneOptionDescriptor(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("title", ctypes.c_char_p),
        ("desc", ctypes.c_char_p),
        ("type", ctypes.c_int),
        ("unit", ctypes.c_int),
        ("size", ctypes.c_int),
        ("cap", ctypes.c_int),
        ("constraint_type", ctypes.c_int),
        ("constraint", ctypes.c_void_p),
    ]


class _SaneParameters(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_int),
        ("last_frame", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("pixels_per_line", ctypes.c_int),
        ("lines", ctypes.c_int),
        ("depth", ctypes.c_int),
    ]


def find_libsane() -> str | None:
    """Return a loadable path/name for ``libsane``, or ``None`` if unavailable."""
    for candidate in LIBSANE_CANDIDATES:
        if "/" in candidate:
            if Path(candidate).is_file():
                return candidate
        else:
            try:
                ctypes.CDLL(candidate)
                return candidate
            except OSError:
                continue
    found = ctypes.util.find_library("sane")
    return found or None


def _load_libsane(path: str | None = None) -> ctypes.CDLL:
    path = path or find_libsane()
    if not path:
        raise RuntimeError("libsane shared library was not found")
    lib = ctypes.CDLL(path)
    lib.sane_init.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_void_p]
    lib.sane_init.restype = ctypes.c_int
    lib.sane_exit.argtypes = []
    lib.sane_exit.restype = None
    lib.sane_get_devices.argtypes = [
        ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(_SaneDevice))),
        ctypes.c_int,
    ]
    lib.sane_get_devices.restype = ctypes.c_int
    lib.sane_open.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.sane_open.restype = ctypes.c_int
    lib.sane_close.argtypes = [ctypes.c_void_p]
    lib.sane_close.restype = None
    lib.sane_cancel.argtypes = [ctypes.c_void_p]
    lib.sane_cancel.restype = None
    lib.sane_get_option_descriptor.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sane_get_option_descriptor.restype = ctypes.POINTER(_SaneOptionDescriptor)
    lib.sane_control_option.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.sane_control_option.restype = ctypes.c_int
    lib.sane_get_parameters.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SaneParameters)]
    lib.sane_get_parameters.restype = ctypes.c_int
    lib.sane_start.argtypes = [ctypes.c_void_p]
    lib.sane_start.restype = ctypes.c_int
    lib.sane_read.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.sane_read.restype = ctypes.c_int
    lib.sane_strstatus.argtypes = [ctypes.c_int]
    lib.sane_strstatus.restype = ctypes.c_char_p
    return lib


_STOP = ("Stop. Check for missing or damaged cards. Compare count and order with any saved originals. "
         "Do not reload. No automatic retry. Each pass needs fresh confirmation.")


def scan_failure(detail: str) -> str:
    """Keep the original diagnosis when the worker and importer report the same interruption."""
    return detail if _STOP in detail else f"{detail.rstrip('.')}. {_STOP}"


def _strstatus(lib: ctypes.CDLL, code: int) -> str:
    raw = lib.sane_strstatus(code)
    status = raw.decode("utf-8", errors="replace") if raw else f"status {code}"
    return scan_failure(status) if code == SANE_STATUS_JAMMED else status


def discover_epson_wifi_ips(timeout: float = 1.5) -> list[str]:
    """Broadcast an Epson ENPC discovery query on UDP 3289 and return responder IPs."""
    found: list[str] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(min(timeout, 0.2))
        sock.sendto(ENPC_QUERY, ("255.255.255.255", ENPC_PORT))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                break
            if data.startswith(b"EPSON") and addr and addr[0] not in found:
                found.append(addr[0])
    except OSError:
        return found
    finally:
        sock.close()
    return found


def filter_reachable_tcp(hosts: list[str], port: int = EPSON_SCAN_TCP_PORT, timeout: float = 0.35) -> list[str]:
    """Keep only hosts answering on ``port`` within ``timeout`` seconds (prevents long SANE connects)."""
    if not hosts:
        return []

    def is_open(host: str) -> str | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            return host if sock.connect_ex((host, port)) == 0 else None
        except OSError:
            return None
        finally:
            sock.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
        return [host for host in pool.map(is_open, hosts) if host]


def _read_options(lib: ctypes.CDLL, handle: ctypes.c_void_p) -> dict[str, tuple[int, _SaneOptionDescriptor]]:
    count = ctypes.c_int(0)
    if lib.sane_control_option(handle, 0, SANE_ACTION_GET_VALUE, ctypes.byref(count), None) != SANE_STATUS_GOOD:
        return {}
    options: dict[str, tuple[int, _SaneOptionDescriptor]] = {}
    for index in range(1, count.value):
        desc_ptr = lib.sane_get_option_descriptor(handle, index)
        if not desc_ptr or not desc_ptr.contents.name:
            continue
        name = desc_ptr.contents.name.decode("utf-8", errors="replace")
        options[name] = (index, desc_ptr.contents)
    return options


def _set_option(lib: ctypes.CDLL, handle: ctypes.c_void_p,
                options: dict[str, tuple[int, _SaneOptionDescriptor]],
                name: str, value: object, *, required: bool = True) -> dict[str, tuple[int, _SaneOptionDescriptor]]:
    entry = options.get(name)
    if entry is None:
        if required:
            raise RuntimeError(f"Scanner does not support option --{name}")
        return options
    index, desc = entry
    if (desc.cap & SANE_CAP_INACTIVE) or not (desc.cap & SANE_CAP_SOFT_SELECT):
        if required:
            raise RuntimeError(f"Scanner option --{name} is not settable")
        return options
    info = ctypes.c_int(0)
    if desc.type == SANE_TYPE_BOOL:
        if isinstance(value, str):
            truthy = value.strip().lower() in ("1", "true", "yes", "on")
        else:
            truthy = bool(value)
        buf = ctypes.c_int(1 if truthy else 0)
        rc = lib.sane_control_option(handle, index, SANE_ACTION_SET_VALUE, ctypes.byref(buf), ctypes.byref(info))
    elif desc.type == SANE_TYPE_INT:
        buf = ctypes.c_int(int(value))
        rc = lib.sane_control_option(handle, index, SANE_ACTION_SET_VALUE, ctypes.byref(buf), ctypes.byref(info))
    elif desc.type == SANE_TYPE_FIXED:
        buf = ctypes.c_int(int(round(float(value) * SANE_FIXED_SCALE)))
        rc = lib.sane_control_option(handle, index, SANE_ACTION_SET_VALUE, ctypes.byref(buf), ctypes.byref(info))
    elif desc.type == SANE_TYPE_STRING:
        encoded = str(value).encode("utf-8")
        buf = ctypes.create_string_buffer(encoded, max(desc.size, len(encoded) + 1))
        rc = lib.sane_control_option(handle, index, SANE_ACTION_SET_VALUE, buf, ctypes.byref(info))
    else:
        if required:
            raise RuntimeError(f"Cannot confirm scanner option --{name}")
        return options
    if rc != SANE_STATUS_GOOD:
        raise RuntimeError(f"Failed setting --{name}={value!r}: {_strstatus(lib, rc)}")
    if name in ("source", "mode", "resolution") and (
            info.value & SANE_INFO_INEXACT or desc.type == SANE_TYPE_STRING and buf.value != encoded):
        raise RuntimeError(f"The scanner changed --{name}. No feed started.")
    if info.value & SANE_INFO_RELOAD_OPTIONS:
        return _read_options(lib, handle)
    return options


def _verify_profile(lib, handle, options, source: str, mode: str, resolution: int) -> None:
    """Later settings can reload earlier ones. Two simplex pages would consume two cards."""
    for name, expected in (("source", source), ("mode", mode), ("resolution", resolution)):
        error = f"Cannot verify --{name}={expected}. No feed started."
        if name not in options:
            raise RuntimeError(error)
        index, desc = options[name]
        if desc.cap & SANE_CAP_INACTIVE or not desc.cap & SANE_CAP_SOFT_DETECT:
            raise RuntimeError(error)
        if isinstance(expected, str):
            if desc.type != SANE_TYPE_STRING or not len(expected) < desc.size <= 4096:
                raise RuntimeError(error)
            buf = ctypes.create_string_buffer(desc.size)
            rc = lib.sane_control_option(handle, index, SANE_ACTION_GET_VALUE, buf, None)
            matches = buf.value == expected.encode()
        else:
            if desc.type not in (SANE_TYPE_INT, SANE_TYPE_FIXED) or desc.size != ctypes.sizeof(ctypes.c_int):
                raise RuntimeError(error)
            value = ctypes.c_int()
            rc = lib.sane_control_option(handle, index, SANE_ACTION_GET_VALUE, ctypes.byref(value), None)
            matches = value.value == expected * (SANE_FIXED_SCALE if desc.type == SANE_TYPE_FIXED else 1)
        if rc != SANE_STATUS_GOOD or not matches:
            raise RuntimeError(error)


def _calibration_settings(lib, handle, options: dict) -> dict:
    """Read the driver's effective scalar values where supported, before starting the feeder."""
    settings = {}
    for name in ("resolution", "tl-x", "tl-y", "br-x", "br-y", "adf-crp", "adf-skew"):
        if name not in options:
            continue
        index, desc = options[name]
        if desc.cap & SANE_CAP_INACTIVE or not desc.cap & SANE_CAP_SOFT_DETECT:
            continue
        value = ctypes.c_int()
        if desc.type not in (SANE_TYPE_BOOL, SANE_TYPE_INT, SANE_TYPE_FIXED) or desc.size != ctypes.sizeof(value):
            continue
        rc = lib.sane_control_option(handle, index, SANE_ACTION_GET_VALUE, ctypes.byref(value), None)
        if rc == SANE_STATUS_GOOD:
            settings[name] = value.value / SANE_FIXED_SCALE if desc.type == SANE_TYPE_FIXED else value.value
    return settings


def _frame_to_image(params: _SaneParameters, raw: bytes) -> Image.Image | None:
    width = params.pixels_per_line
    bpl = params.bytes_per_line
    if width <= 0 or bpl <= 0 or not raw:
        return None
    height, remainder = divmod(len(raw), bpl)
    if remainder or (params.lines > 0 and params.lines != height) or not height:
        raise RuntimeError(f"Unexpected SANE page length ({len(raw)} bytes, {params.lines} rows of {bpl} expected). "
                           "Check the saved transfer before pairing.")
    buf = raw
    if params.format == SANE_FRAME_RGB:
        if params.depth == 8:
            return Image.frombytes("RGB", (width, height), buf, "raw", "RGB", bpl, 1)
        if params.depth == 16:
            # Downsample 16-bit RGB rows to 8-bit RGB cleanly
            trimmed = bytearray()
            row_bytes = width * 6
            for row in range(height):
                start = row * bpl
                trimmed.extend(buf[start : start + row_bytes : 2])
            return Image.frombytes("RGB", (width, height), bytes(trimmed))
    elif params.format == SANE_FRAME_GRAY:
        if params.depth == 8:
            return Image.frombytes("L", (width, height), buf, "raw", "L", bpl, 1)
        if params.depth == 1:
            return Image.frombytes("1", (width, height), buf, "raw", "1", bpl, 1)
    raise RuntimeError(f"Unsupported SANE frame format={params.format}, depth={params.depth}")


def _cmd_list() -> int:
    lib = _load_libsane()
    version = ctypes.c_int(0)
    rc = lib.sane_init(ctypes.byref(version), None)
    if rc != SANE_STATUS_GOOD:
        print(f"sane_init failed: {_strstatus(lib, rc)}", file=sys.stderr)
        return rc
    try:
        devices = ctypes.POINTER(ctypes.POINTER(_SaneDevice))()
        rc = lib.sane_get_devices(ctypes.byref(devices), 0)
        if rc != SANE_STATUS_GOOD:
            print(f"sane_get_devices failed: {_strstatus(lib, rc)}", file=sys.stderr)
            return rc
        i = 0
        while devices and devices[i]:
            dev = devices[i].contents
            name = dev.name.decode("utf-8", errors="replace") if dev.name else ""
            vendor = dev.vendor.decode("utf-8", errors="replace") if dev.vendor else ""
            model = dev.model.decode("utf-8", errors="replace") if dev.model else ""
            desc = f"{vendor} {model}".strip()
            if name:
                print(f"{name}\t{desc}" if desc else name)
            i += 1
        return 0
    finally:
        lib.sane_exit()


def _parse_extra_option(raw: str) -> tuple[str, object]:
    text = raw.strip()
    if text.startswith("--"):
        text = text[2:]
    elif text.startswith("-"):
        text = text[1:]
    if "=" in text:
        name, val = text.split("=", 1)
        return name.strip(), val.strip()
    return text, True


def _normal_card_driver(*, pilot: bool = False):
    """Recheck the loaded module before initialization, even for direct helper calls."""
    lib = _load_libsane(str(card_driver.PLUGIN))
    if any(hasattr(lib, name) for name in ("sane_epsonds_trial_move_v1", "sane_epsonds_trial_move_v2",
                                          "sane_epsonds_trial_control_v1")):
        raise RuntimeError("Use the normal FF-680W driver. No feed started.")
    if pilot and not callable(getattr(lib, "sane_epsonds_card_applied_v1", None)):
        raise RuntimeError("Rebuild the FF-680W driver for active feeder readback. No feed started.")
    return lib


def _cmd_inspect(device: str) -> int:
    """Dedicated read-only path. Never reach sane_start, a default scanner or the stock backend."""
    if not card_driver.selected_device(device):
        print("Select an Epson USB or Wi-Fi scanner", file=sys.stderr)
        return 1
    try:
        lib = _normal_card_driver()
        if not hasattr(lib, "sane_epsonds_card_inspect_v1"):
            raise RuntimeError("Rebuild the card driver to enable hardware inspection")
        replies = None
        if hasattr(lib, "sane_epsonds_card_listen_v1"):  # An older build still reports features and positions.
            replies = card_replies.Replies(lib)
            lib.sane_epsonds_card_listen_v1()
        version, handle = ctypes.c_int(), ctypes.c_void_p()
        rc = lib.sane_init(ctypes.byref(version), None)
        if rc:
            raise RuntimeError(_strstatus(lib, rc))
        try:
            rc = lib.sane_open(device.removeprefix("epsonds:").encode(), ctypes.byref(handle))
            if rc:
                raise RuntimeError(f"Cannot open scanner. {_strstatus(lib, rc)}")
            try:
                report = card_driver.inspect_device(lib, handle, replies)
            finally:
                lib.sane_close(handle)
        finally:
            lib.sane_exit()
    except (OSError, RuntimeError, AttributeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


def _fresh_output(folder: Path, original: os.stat_result | None = None) -> os.stat_result:
    """Only the calling worker can have prepared receipts in an otherwise unused output folder."""
    inherited = scanner_guard.FD_ENV in os.environ  # validated by scanner_guard.session
    prepared = {".scanning", ".spool.json", "acquisition.json", "request.json"} if inherited else set()
    try:
        current = folder.lstat()
        if (stat.S_ISDIR(current.st_mode)
                and (original is None or os.path.samestat(original, current))
                and all(p.name in prepared and not p.is_symlink() and p.is_file() for p in folder.iterdir())):
            return current
    except OSError as error:
        raise scanner_guard.CaptureError(f"Cannot check the scan output folder. {error}. No feed started.") from error
    raise scanner_guard.CaptureError("Choose an empty output folder. Keep saved scans for review. No feed started.")


def _left_data(folder: Path) -> bool:
    """The importer discards a folder without pages or fragments. Anything else is kept for review."""
    from card_grading.scanner_evidence import page_inventory

    try:
        return any(page_inventory(folder))
    except OSError:
        return False


def _cmd_scan(args: argparse.Namespace) -> int:
    device = args.device
    if (not getattr(args, "confirm_loose", False) or not device.strip()
            or any(raw != "--depth=8" for raw in args.extra_option)):
        print("Confirm the loose load and selected scanner. Only --depth=8 is accepted as an extra.", file=sys.stderr)
        return 1
    if args.one_card and (args.calibration or args.source != "ADF Duplex" or args.extra_option):
        print("A targeted rescan requires one duplex card.", file=sys.stderr)
        return 1
    if args.calibration_cards is not None and (not args.calibration or args.pilot_cards):
        print("Use --calibration-cards only with --calibration and without --pilot-cards. No feed started.",
              file=sys.stderr)
        return 1
    if args.calibration_cards is None:
        args.calibration_cards = 1
    if args.pilot_cards:
        if (not args.calibration or args.card_driver != "overscan-end"
                or not args.card_detail or args.double_feed != "default" or args.card_speed != "default"
                or args.card_tone != "standard"
                or args.resolution != 600 or args.pilot_cards not in card_driver.PILOT_COUNTS):
            print("The pilot requires the fixed duplex FF-680W 600 dpi profile", file=sys.stderr)
            return 1
        args.calibration_cards = args.pilot_cards
    if args.calibration_cards != 1 and (not args.calibration or not card_driver.selected_device(device)):
        print("Stack calibration requires a selected Epson", file=sys.stderr)
        return 1
    if (args.batch_count is not None and
            (not (args.one_card or args.calibration) or args.batch_count != 2 * args.calibration_cards)):
        print("The duplex page limit disagrees with the confirmed load. No feed started.", file=sys.stderr)
        return 1
    if args.calibration and (args.source != "ADF Duplex" or args.mode != "Color"
                             or args.driver_crop or args.extra_option):
        print("Calibration needs an uncropped duplex color scan without extra options", file=sys.stderr)
        return 1
    card_options = card_driver.Options(args.card_detail, args.double_feed, args.card_tone)
    if (args.card_speed != "default" or card_options) and not args.card_driver:
        print("Feed and quality options require the private calibration driver", file=sys.stderr)
        return 1
    if args.card_driver:
        # Direct backend calls omit the SANE dispatcher prefix. Never open the default device.
        if (not args.calibration or not card_driver.selected_device(device)
                or args.source != "ADF Duplex" or args.mode != "Color" or args.driver_crop or args.extra_option
                or args.resolution not in (300, 600) or (args.width_mm, args.height_mm) != (110, 100)):
            print("The FF-680W card driver only supports the duplex card calibration presets", file=sys.stderr)
            return 1
    output_dir = Path(args.output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"Cannot prepare the scan output folder. {error}. No feed started.", file=sys.stderr)
        return 1
    original = _fresh_output(output_dir)
    if args.card_driver:
        device = device.removeprefix("epsonds:")
        try:
            lib = _normal_card_driver(pilot=bool(args.pilot_cards))
        except RuntimeError as error:
            print(error, file=sys.stderr)
            return 1
        except (OSError, AttributeError) as error:
            print(f"Rebuild the private FF-680W driver. {error}", file=sys.stderr)
            return 1
    else:
        lib = _load_libsane()
    version = ctypes.c_int(0)
    rc = lib.sane_init(ctypes.byref(version), None)
    if rc != SANE_STATUS_GOOD:
        print(f"sane_init: {_strstatus(lib, rc)}", file=sys.stderr)
        return rc

    handle = ctypes.c_void_p()
    stop_requested = False
    scanning_started = False
    replies = failure = None
    complete = False

    def handle_signal(_signum, _frame) -> None:
        nonlocal stop_requested
        stop_requested = True
        if handle.value:
            lib.sane_cancel(handle)

    prev_term = signal.signal(signal.SIGTERM, handle_signal)
    prev_int = signal.signal(signal.SIGINT, handle_signal)

    try:
        rc = lib.sane_open(device.encode("utf-8"), ctypes.byref(handle))
        if rc != SANE_STATUS_GOOD:
            print(f"open of device {args.device} failed: {_strstatus(lib, rc)}", file=sys.stderr)
            return rc

        options = _read_options(lib, handle)
        options = _set_option(lib, handle, options, "source", args.source, required=True)
        options = _set_option(lib, handle, options, "mode", args.mode, required=True)
        options = _set_option(lib, handle, options, "resolution", args.resolution, required=True)
        if args.width_mm is not None:
            options = _set_option(lib, handle, options, "tl-x", 0.0, required=False)
            options = _set_option(lib, handle, options, "br-x", args.width_mm, required=False)
        if args.height_mm is not None:
            options = _set_option(lib, handle, options, "tl-y", 0.0, required=False)
            options = _set_option(lib, handle, options, "br-y", args.height_mm, required=False)
        if args.driver_crop:
            options = _set_option(lib, handle, options, "adf-skew", True, required=False)
            options = _set_option(lib, handle, options, "adf-crp", True, required=False)
        for raw_opt in args.extra_option or ():
            opt_name, opt_val = _parse_extra_option(raw_opt)
            if opt_name:
                options = _set_option(lib, handle, options, opt_name, opt_val, required=False)

        if args.calibration:
            for option in ("adf-crp", "adf-skew"):
                options = _set_option(lib, handle, options, option, False, required=False)
            settings = _calibration_settings(lib, handle, options)
            # The pilot archive requires explicit zeroes. An unavailable GET cannot supply that evidence.
            if args.pilot_cards and any(settings.get(key) != 0 for key in ("adf-crp", "adf-skew")):
                raise RuntimeError("Could not verify that automatic crop and skew are off. No feed started.")
            if settings.get("adf-crp") or settings.get("adf-skew"):
                raise RuntimeError("Disable automatic cropping and skew correction for calibration")
            if settings.get("resolution", args.resolution) != args.resolution:
                raise RuntimeError("The scanner did not accept the requested resolution")
            diagnostics = {"settings": settings, "pages": []}
            if args.card_driver:
                diagnostics = card_driver.prepare(
                    lib, handle, args.card_driver, settings, args.card_speed, card_options)
                if args.pilot_cards:
                    card_driver.arm_pilot(lib, handle)
                    diagnostics["pilot_cards"] = args.pilot_cards
                replies = card_replies.Replies(lib)
        _verify_profile(lib, handle, options, args.source, args.mode, args.resolution)
        _fresh_output(output_dir, original)
        chunk_size = 65536
        read_buf = (ctypes.c_ubyte * chunk_size)()
        read_len = ctypes.c_int(0)
        page_num = 0

        while not stop_requested:
            requested = time.monotonic()
            if replies:
                replies.started = requested
            rc = lib.sane_start(handle)
            started = time.monotonic()
            if replies:
                replies.collect("" if rc == SANE_STATUS_GOOD else _strstatus(lib, rc))
            if rc in (SANE_STATUS_NO_DOCS, SANE_STATUS_EOF):
                if page_num == 0:
                    print(scan_failure(f"sane_start: {_strstatus(lib, rc)}"), file=sys.stderr)
                    return rc
                return 0
            if args.card_driver:
                scanning_started = rc == SANE_STATUS_GOOD
                if rc == SANE_STATUS_JAMMED:
                    raise RuntimeError(scan_failure("FF-680W reported a jam or double feed."))
                card_driver.record_window(lib, handle, diagnostics, scanning_started)
            if rc != SANE_STATUS_GOOD:
                print(f"sane_start (page {page_num + 1}): {_strstatus(lib, rc)}", file=sys.stderr)
                return rc
            scanning_started = True
            if args.card_driver:
                # One ESC/I-2 transfer contains the whole load. A second sane_start
                # would hand the next card to the stock decoder and lose its origin.
                card_driver.receive_load(lib, handle, output_dir, args.resolution, diagnostics, requested, started,
                                         args.calibration_cards, replies=replies, stopped=lambda: stop_requested)
                complete = not stop_requested
                return 0 if complete else SANE_STATUS_CANCELLED

            params = _SaneParameters()
            rc = lib.sane_get_parameters(handle, ctypes.byref(params))
            if rc != SANE_STATUS_GOOD:
                print(f"sane_get_parameters (page {page_num + 1}): {_strstatus(lib, rc)}", file=sys.stderr)
                return rc

            raw = bytearray()
            stream_path = output_dir / f"page_{page_num + 1:04d}.raw.part"
            first_data = None
            feeder_done = False
            while not stop_requested:
                read_len.value = 0
                rc = lib.sane_read(handle, read_buf, chunk_size, ctypes.byref(read_len))
                if read_len.value > 0:
                    if first_data is None:
                        first_data = time.monotonic()
                    block = bytes(read_buf[:read_len.value])
                    with stream_path.open("ab" if raw else "xb") as partial:
                        partial.write(block)
                    raw.extend(block)
                if rc == SANE_STATUS_EOF:
                    break
                if rc == SANE_STATUS_NO_DOCS:
                    feeder_done = True
                    break
                if rc != SANE_STATUS_GOOD:
                    print(
                        f"sane_read (page {page_num + 1}, {params.pixels_per_line}x{params.lines}, "
                        f"got {len(raw)} bytes): {_strstatus(lib, rc)}",
                        file=sys.stderr,
                    )
                    return rc

            if stop_requested:
                return SANE_STATUS_CANCELLED

            received = time.monotonic()
            image = _frame_to_image(params, bytes(raw))
            if image is None:
                if page_num == 0:
                    print(scan_failure("sane_read: Document feeder out of documents"), file=sys.stderr)
                    return SANE_STATUS_NO_DOCS
                return 0

            page_num += 1
            out_path = output_dir / f"page_{page_num:04d}.tif"
            # under another name until it is whole: a page that was cut short would spoil the rest of the load
            unfinished = out_path.with_suffix(".part")
            image.save(unfinished, format="TIFF", compression="raw", dpi=(args.resolution, args.resolution))
            os.replace(unfinished, out_path)
            stream_path.unlink(missing_ok=True)

            if args.calibration:
                # These are host API timings. They cannot locate the hardware's edge trigger.
                diagnostics["pages"].append({
                    "start_ms": round(1000 * (started - requested), 1),
                    "first_bytes_ms": round(1000 * (first_data - requested), 1),
                    "received_ms": round(1000 * (received - requested), 1),
                    "expected_lines": params.lines, "received_lines": len(raw) // params.bytes_per_line,
                })
                (output_dir / "sane.json").write_text(json.dumps(diagnostics, indent=2))
                if page_num == 2 * args.calibration_cards:
                    return 0
            if args.one_card and page_num == 2:
                return 0
            if feeder_done:
                return 0

        return SANE_STATUS_CANCELLED
    except (RuntimeError, AttributeError, OSError) as error:
        failure = error
        print(str(error), file=sys.stderr)
        return 1
    finally:
        if handle.value:
            if scanning_started:
                lib.sane_cancel(handle)
            lib.sane_close(handle)
        if replies:
            replies.collect()  # The answers to the cancel and the goodbye.
        lib.sane_exit()
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
        # Only now is the scanner free. A complete pilot load needs no log, and one without
        # pages must stay as empty as it is, or it would wait for a review of nothing.
        if replies and (not args.pilot_cards or not complete and _left_data(output_dir)):
            replies.keep(output_dir, failure)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Direct libsane helper for card_grading.", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    inspect_p = sub.add_parser("inspect", help="Read FF-680W capabilities without starting the feeder")
    inspect_p.add_argument("--device", required=True)
    scan_p = sub.add_parser("scan", allow_abbrev=False)
    scan_p.add_argument("--one-card", action="store_true", help="Stop after one duplex pair.")
    scan_p.add_argument("--batch-count", action=ScanSetting, type=int, help="Duplex page limit for a bounded pass.")
    scan_p.add_argument("--confirm-loose", action="store_true", required=True,
                        help="Confirm one pass of inexpensive, flat, undamaged loose cards on plain uncoated paper. "
                             "Never feed sleeves, top loaders, other covers, plastic, valuable or damaged cards "
                             "or unknown stock.")
    scan_p.add_argument("--device", action=ScanSetting, required=True)
    scan_p.add_argument("--output-dir", action=ScanSetting, required=True, help="Fresh folder for this pass.")
    scan_p.add_argument("--source", action=ScanSetting, default="ADF Duplex")
    scan_p.add_argument("--mode", action=ScanSetting, default="Color")
    scan_p.add_argument("--resolution", action=ScanSetting, type=int, default=300)
    scan_p.add_argument("--width-mm", action=ScanSetting, type=float, default=None)
    scan_p.add_argument("--height-mm", action=ScanSetting, type=float, default=None)
    scan_p.add_argument("--driver-crop", action="store_true")
    scan_p.add_argument("--calibration", action="store_true",
                        help="Read a bounded duplex test and record driver settings and host timings")
    scan_p.add_argument("--pilot-cards", action=ScanSetting, type=int, choices=card_driver.PILOT_COUNTS)
    scan_p.add_argument("--calibration-cards", action=ScanSetting, type=int, choices=card_driver.CALIBRATION_COUNTS,
                        help="Card limit for --calibration only (default 1).")
    scan_p.add_argument("--card-driver", action=ScanSetting, choices=card_driver.MODES,
                        help="Use the private FF-680W calibration backend")
    scan_p.add_argument("--card-speed", action=ScanSetting, choices=["default", *card_driver.SPEEDS], default="default")
    scan_p.add_argument("--card-detail", action="store_true", help="Require confirmed JPEG quality 100")
    scan_p.add_argument("--double-feed", action=ScanSetting, choices=card_driver.DOUBLE_FEED, default="default")
    scan_p.add_argument("--card-tone", action=ScanSetting, choices=card_driver.TONES, default="standard",
                        help="Linear keeps whites and blacks in the original. The usual look is applied afterwards")
    scan_p.add_argument("--extra-option", action=ScanSetting, nargs=1, default=[])
    args = parser.parse_args(argv)
    if args.command == "list":
        return _cmd_list()
    if args.command == "inspect":
        return _cmd_inspect(args.device)
    try:
        with scanner_guard.session(inherit=True):
            scanner_guard.claim_launch()
            return _cmd_scan(args)
    except scanner_guard.CaptureError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
