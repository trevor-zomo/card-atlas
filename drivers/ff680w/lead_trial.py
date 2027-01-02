"""Local single-card FF-680W start-position experiment. The default action reads saved files only."""

import argparse
import ctypes
import datetime
import fcntl
import json
import math
import os
import re
import signal
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path

from PIL import Image

from card_grading import (
    calibration,
    capture,
    card_driver,
    card_replies,
    epson_trial,
    sane_client,
    scanner_guard,
)

PLUGIN = Path(__file__).with_name("_epsonds_lead_trial_v1.so")
DETAIL = card_driver.Options(detail=True)
MODE = "overscan-end"
PROFILE = "600-" + MODE
ZERO = (0, 0)
SHIFT = epson_trial.EARLY_CODES
LEGACY_SHIFT = (40, 40)  # Previously tested direction, valid for recovery only.
# Private results from lead-trial.h identify the last write attempted.
VERIFIED, NO_WRITE, FRONT_UNCONFIRMED, BACK_UNCONFIRMED, NOT_READY = range(5)
WINDOW = epson_trial.WINDOW
TARGET_ROWS = math.ceil(600 * capture.EXTRACT_SURROUND_MM / 25.4)
INTERRUPTS = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
RECONNECT_DELAYS = (2, 5)
REFERENCE_FIELDS = ("session", "inspection_id", "device", "profile", "dpi", "area_mm",
                    "edge", "feed", "card_count", "crop_margin_mm")


class _ReservationError(RuntimeError):
    """The Wi-Fi reservation failed before a handle was available."""


def _positions(report: dict, scanner_id: str) -> tuple[int, int]:
    """A new IP owner, partial report or different alignment is never a restore target."""
    if (not re.fullmatch("[0-9a-f]{16}", scanner_id or "") or report.get("scanner_id") != scanner_id
            or report.get("model") != "FF-680W"):
        raise RuntimeError("Could not verify this FF-680W against the saved inspection")
    if report.get("warning"):
        raise RuntimeError(f"FF-680W position inspection failed. {report['warning']}")
    positions = report["positions"]
    if any(positions[key]["status"] != "reported" for key in ("front", "back", "origin")):
        raise RuntimeError("Incomplete FF-680W position readings")
    if (any(positions[key]["range"] != [-118, 118] for key in ("front", "back"))
            or positions["origin"]["range"] != [-50, 50] or positions["origin"]["current"] != 0):
        raise RuntimeError("Unexpected top adjustment range or lateral origin")
    pair = positions["front"]["current"], positions["back"]["current"]
    if any(type(value) is not int or value not in (0, SHIFT[0], LEGACY_SHIFT[0]) for value in pair):
        raise RuntimeError("An unrelated top adjustment is present. Leave it unchanged.")
    return pair


def _same_window(driver: dict) -> bool:
    return (card_driver.confirmed(driver, MODE, "default", 600, 1, require_readback=True, options=DETAIL)
            and driver["verified_window_px"] == WINDOW
            and all(p.get("width") == WINDOW[2] and p.get("jpeg_lines") == WINDOW[3]
                    and p.get("jpeg_table_match") == 100 for p in driver["pages"]))


def reference(library: Path, session: str = "", *, run: str = "") -> tuple[dict, str]:
    history = calibration.history(library, session, include_references=True)
    for report in reversed(history["runs"]):
        if run and report["id"] != run:
            continue
        if (report["profile"] == PROFILE and report.get("usable") and report.get("card_count") == 1
                and report.get("feed") == "short" and report["edge"] == "A" and not report.get("flipped")
                and report.get("dpi") == 600 and report.get("area_mm") == [110, 100]
                and report.get("crop_margin_mm") == capture.EXTRACT_SURROUND_MM
                and len(report["pages"]) == 2 and all(calibration._distinct(p) for p in report["pages"])
                and _same_window(report.get("driver", {}))):
            break
    else:
        raise RuntimeError("First save a one-card, short-edge A, 600 dpi JPEG 100 Overscan + paper end pass")
    device = report["device"]
    if not card_driver.selected_device(device) or not device.startswith("epsonds:net:"):
        raise RuntimeError("The reference must use an explicitly selected Wi-Fi FF-680W")
    inspection = report.get("inspection_id", "")
    if not calibration.ID.fullmatch(inspection):
        raise RuntimeError("No hardware inspection linked to the reference")
    path = calibration._root(library) / "hardware" / (inspection + ".json")
    if path.resolve() != path:
        raise RuntimeError("Invalid hardware inspection path")
    saved = json.loads(path.read_text())
    identity = saved["scanner_id"]
    if saved["id"] != inspection or saved["device"] != device or _positions(saved, identity) != ZERO:
        raise RuntimeError("The reference needs the scanner's original zero positions")
    return report, identity


@contextmanager
def _connection(device: str, scanner_id: str):
    """Refresh the serial and CAPA on every reservation, including recovery."""
    if not card_driver.selected_device(device) or not device.startswith("epsonds:net:"):
        raise RuntimeError("A specific Epson Wi-Fi device is required")
    lib = sane_client._load_libsane(str(PLUGIN))
    lib.sane_epsonds_trial_move_v2.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.sane_epsonds_trial_control_v1.argtypes = [ctypes.c_void_p]
    handle = ctypes.c_void_p()
    if lib.sane_init(ctypes.byref(ctypes.c_int()), None):
        raise RuntimeError("Could not initialize the standalone trial driver")
    try:
        code = lib.sane_open(device.removeprefix("epsonds:").encode(), ctypes.byref(handle))
        if code:
            error = _ReservationError if code in (sane_client.SANE_STATUS_DEVICE_BUSY,
                                                  sane_client.SANE_STATUS_IO_ERROR) else RuntimeError
            raise error(f"Could not reserve the FF-680W. {sane_client._strstatus(lib, code)}")
        try:
            report = card_driver.inspect_device(lib, handle)
            yield lib, handle, _positions(report, scanner_id), report
        finally:
            lib.sane_close(handle)
    finally:
        lib.sane_exit()


@contextmanager
def _recovery_connection(device: str, scanner_id: str):
    """Retry only a failed reservation. A write, inspection or feed is never inside the retry."""
    with ExitStack() as stack:
        for delay in RECONNECT_DELAYS:
            try:
                connection = stack.enter_context(_connection(device, scanner_id))
                break
            except _ReservationError:
                time.sleep(delay)
        else:
            connection = stack.enter_context(_connection(device, scanner_id))
        yield connection


def _capture(lib, handle, folder: Path, replies=None):
    if lib.sane_epsonds_trial_control_v1(handle):
        raise RuntimeError("Could not return to control mode on the verified scanner")
    options = sane_client._read_options(lib, handle)
    for name, value in (("source", "ADF Duplex"), ("mode", "Color"), ("resolution", 600),
                        ("tl-x", 0), ("tl-y", 0), ("br-x", 110), ("br-y", 100),
                        ("adf-crp", False), ("adf-skew", False)):
        options = sane_client._set_option(lib, handle, options, name, value, required=not name.startswith("adf-"))
    settings = sane_client._calibration_settings(lib, handle, options)
    if settings.get("resolution") != 600 or settings.get("adf-crp") or settings.get("adf-skew"):
        raise RuntimeError("Unconfirmed resolution or scanner edits")
    receipt = card_driver.prepare(lib, handle, MODE, settings, options=DETAIL)
    sane_client._verify_profile(lib, handle, options, "ADF Duplex", "Color", 600)
    requested = time.monotonic()
    if replies:
        replies.started = requested
    code = lib.sane_start(handle)
    started = time.monotonic()
    if replies:
        replies.collect(sane_client._strstatus(lib, code) if code else "")
    try:
        card_driver.record_window(lib, handle, receipt, code == 0)
        if code:
            raise RuntimeError(f"FF-680W scan stopped. {sane_client._strstatus(lib, code)}")
        # Read on after a damaged image. The double feed or jam that spoiled it is reported later.
        card_driver.receive_load(lib, handle, folder, 600, receipt, requested, started, 1, replies=replies)
    finally:
        if not code:
            lib.sane_cancel(handle)
    return round(time.monotonic() - requested, 2)


def _journal(path: Path, data: dict):
    """Commit the recovery information to disk before allowing a parameter write."""
    with path.open("x") as stream:
        json.dump(data, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def restore(pending: Path, *, confirmed: bool = False):
    """Read again before restoring. A lost reply is not evidence that a change failed."""
    data = json.loads(pending.read_text())
    if (data.get("original") != list(ZERO) or data.get("trial") not in (list(SHIFT), list(LEGACY_SHIFT))
            or not calibration.ID.fullmatch(data["id"])):
        raise RuntimeError("Unexpected recovery record")
    shift = data["trial"][0]
    folder = pending.parent / data["id"]
    if folder.is_symlink() or not folder.is_dir():
        raise RuntimeError("Unexpected recovery folder")
    if confirmed is not True:
        raise RuntimeError("Confirm this restoration separately before contacting the scanner.")
    # A second Ctrl+C must not interrupt a restore already in progress. Recovery
    # uses only fresh readings and never replays a failed write to a channel.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, INTERRUPTS)
    try:
        # Give the feeder a moment to release its Wi-Fi reservation after the last image.
        if (folder / "page_0002.jpg").exists():
            time.sleep(1)
        # At most two write sessions, followed by an independent verification.
        last = None
        for _attempt in range(3):
            with _recovery_connection(data["device"], data["scanner_id"]) as (lib, handle, current, _):
                if current == ZERO:
                    break
                if any(value not in (0, shift) for value in current):
                    raise RuntimeError("Start positions do not match this recovery record")
                if last is not None and (last, current) != (FRONT_UNCONFIRMED, (0, shift)):
                    raise RuntimeError("Could not verify restoration of both original start positions")
                # A lost acknowledgement on TOPF can leave just TOPB to restore.
                last = lib.sane_epsonds_trial_move_v2(handle, True, shift)
        else:
            raise RuntimeError("Could not verify restoration of both original start positions")
        pending.replace(folder / "restored.json")
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def _run(root: Path, pending: Path, baseline: dict, scanner_id: str) -> dict:
    device = baseline["device"]
    run = uuid.uuid4().hex
    folder = root / run
    folder.mkdir(mode=0o700)
    report = {k: baseline[k] for k in REFERENCE_FIELDS}
    report.update(id=run, captured=datetime.datetime.now().astimezone().isoformat(), flipped=False,
                  driver_crop_requested=False, readback_required=True, reference=baseline["id"],
                  trial_top_codes=list(SHIFT), **DETAIL.fields())
    (folder / "request.json").write_text(json.dumps(report, indent=2))
    armed = False
    replies = failure = None
    try:
        with _connection(device, scanner_id) as (lib, handle, current, check):
            if current != ZERO:
                raise RuntimeError("A start adjustment is already active. No trial was started.")
            if (not check["duplex"] or MODE not in card_driver.supported_modes(check)
                    or not check.get("jpeg_range") or check["jpeg_range"][1] != 100):
                raise RuntimeError("Missing duplex, overscan, paper end or JPEG 100 support")
            _journal(pending, {"id": run, "reference": baseline["id"], "device": device, "scanner_id": scanner_id,
                               "original": list(current), "trial": list(SHIFT)})
            scanner_guard.trial_pending(pending)
            armed = True
            outcome = lib.sane_epsonds_trial_move_v2(handle, False, SHIFT[0])
            if outcome in (NO_WRITE, NOT_READY):
                # A concurrent adjustment observed at the last check is not ours to undo.
                armed = False
                pending.replace(folder / "untouched.json")
                scanner_guard.trial_finished(pending)
                if outcome == NOT_READY:
                    raise RuntimeError("Live feeder status did not confirm readiness. No adjustment or scan started.")
                raise RuntimeError("The final position check failed before any adjustment. No scan started.")
            if outcome != VERIFIED:
                raise RuntimeError("Epson did not confirm both temporary adjustments. No scan started.")
        with _connection(device, scanner_id) as (lib, handle, current, _):
            if current != SHIFT:
                raise RuntimeError("Start positions did not persist across connections. No scan started.")
            replies = card_replies.Replies(lib)
            report["scan_seconds"] = _capture(lib, handle, folder, replies)
    except RuntimeError as error:
        failure = error
        raise
    finally:
        if replies:
            replies.collect()  # The connection has closed. This adds its last answers.
        try:
            if armed:
                restore(pending, confirmed=True)
                scanner_guard.trial_finished(pending)
        finally:
            # A diagnostic write must never delay cancellation or restoration.
            if replies:
                replies.keep(folder, failure)
    return report


def _margins(report: dict) -> list[dict]:
    return [{"channel": p["number"], "card_side": p.get("side"), "tight_mm": p.get("tight_mm"),
             "leading_rows": (p.get("raw") or {}).get("tight_px"), "saved_mm": p.get("saved_mm"),
             "skew_deg": p.get("skew_deg"), "status": p["status"], "corners": p.get("corners")}
            for p in report["pages"]]


def _textured_start(path: Path) -> bool:
    """A duplicated or flat strip matching the backing colour cannot prove an earlier optical start."""
    with Image.open(path) as page:
        return card_driver.textured_rows(page.crop((0, 0, page.width, TARGET_ROWS + 1)))


def _review(folder: Path, stage: Path, report: dict, baseline: dict, driver: dict) -> dict:
    """Export the original frames for inspection without changing a scored result."""
    dest = folder / "frame-review"
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"Review output already exists. Left unchanged: {dest}")
    frames = stage / "frames"
    frames.mkdir()
    manual = epson_trial.review_frames(folder, frames, report["trial_top_codes"], driver)
    faces = calibration.analyse_pair(frames, 600)
    match = calibration._match(baseline["pages"], faces)
    if (not match or match[1] not in ([False, False], [True, True])
            or not all(calibration._distinct(p) for p in faces)
            or calibration._match(baseline["pages"], faces[::-1])):
        raise ValueError("Both faces must identify the same card and feed direction")
    if not all(p["status"] == "clear" and p.get("corners") == 4 and p.get("size") == "standard"
               and p["feed"] == "short" and p["raw"]["tight_px"] >= TARGET_ROWS
               and _textured_start(frames / f"page_{p['number']:04d}.tif") for p in faces):
        raise ValueError("Full frames did not confirm clear edges and eight corners")

    # Only the two TIFFs belong in an import folder. Publish together after
    # measuring both, never by linking to the original scanner files.
    export = stage / "export"
    pages = export / "pages"
    pages.mkdir(parents=True)
    for n in (1, 2):
        source = frames / f"page_{n:04d}.tif"
        source.rename(pages / source.name)
    summary = {"review_only": True, "trial": folder.name, "reference": baseline["id"],
               "requested_edge": report["edge"], "observed_edge": "B" if match[1][0] else "A",
               "original_tiff_rows": [p["received_lines"] for p in driver["pages"]],
               "paper_end_rows": [p["expected_lines"] for p in driver["pages"]],
               "full_frame_rows": WINDOW[3], "manual_channels": manual,
               "target_rows": TARGET_ROWS, "captured": _margins({"pages": faces}),
               "notice": "Inspect both full frames before import. The official calibration verdict is unchanged."}
    (export / "review.json").write_text(json.dumps(summary, indent=2, allow_nan=False))
    export.rename(dest)
    return {**summary, "folder": str(dest / "pages")}


def _analyse(folder: Path, report: dict, baseline: dict, scanner_id: str, *, review: bool = False) -> dict:
    """Finish a verified pass, including one restored later. No scanner access."""
    if any((folder / name).is_symlink() for name in ("restored.json", "sane.json", "report.json")):
        raise ValueError("Invalid trial record path")
    recovery = json.loads((folder / "restored.json").read_text())
    driver = json.loads((folder / "sane.json").read_text())
    codes = report["trial_top_codes"]
    if (report["id"] != folder.name or recovery["id"] != folder.name
            or any(report[key] != baseline[key] for key in REFERENCE_FIELDS)
            or recovery["device"] != baseline["device"]
            or recovery["scanner_id"] != scanner_id or recovery["original"] != list(ZERO)
            or codes not in (list(SHIFT), list(LEGACY_SHIFT)) or recovery["trial"] != codes
            or report["reference"] != baseline["id"] or recovery["reference"] != baseline["id"]
            or report["flipped"] is not False or report["driver_crop_requested"] is not False
            or report["readback_required"] is not True or card_driver.Options.from_request(report) != DETAIL
            or not _same_window(driver)):
        raise ValueError("Trial, reference, recovery record or transfer settings do not match")
    report["restored_top_codes"] = list(ZERO)
    # Stage all derived files first. Never use a partial or mismatched pair to overwrite a completed result.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        if review:
            return _review(folder, stage, report, baseline, driver)
        pages = epson_trial.stage_pages(folder, stage, codes, driver)
        result = calibration.analyse_run(stage, report, pages, [baseline])
        issues = result["issues"].copy()
        for p in result["pages"]:
            if p["status"] == "clear" and not _textured_start(stage / f"page_{p['number']:04d}.tif"):
                issues.append(f"Channel {p['number']} has flat or repeated leading rows.")
        summary = {"report": str(folder / "report.json"), "verified_top_codes": list(ZERO),
                   "trial_top_codes": codes, "target_rows": TARGET_ROWS,
                   "baseline": _margins(baseline), "captured": _margins(result),
                   "issues": issues, "all_edges_clear": not issues and result["usable"] and all(
                       p["status"] == "clear" and p.get("corners") == 4 for p in result["pages"])}
        if not result["usable"] and (folder / "report.json").exists():
            raise ValueError("Reanalysis could not confirm the original card. Previous analysis kept.")
        (stage / "comparison.json").write_text(json.dumps(summary, indent=2))
        epson_trial.publish(stage, folder)
        return summary


def _saved_trial(library: Path, folder: Path, *, review: bool = False) -> dict:
    if (folder.is_symlink()
            or (folder / "request.json").is_symlink() or not (folder / "restored.json").is_file()):
        raise ValueError("Choose a restored trial by its run ID")
    report = json.loads((folder / "request.json").read_text())
    baseline, scanner_id = reference(library, report["session"], run=report["reference"])
    previous = folder / "report.json"
    if previous.is_file() and not previous.is_symlink():
        saved = json.loads(previous.read_text())
        if "scan_seconds" in saved:
            report["scan_seconds"] = saved["scan_seconds"]
    return _analyse(folder, report, baseline, scanner_id, review=review)


def execute(library: Path, action: str, session: str = "", *, run: str = "",
            confirm_device_adjustment: int | None = None, confirm_loose: bool = False,
            confirm_restore: bool = False) -> dict:
    root = calibration._root(library) / "lead-trials"
    pending = root / "pending.json"
    if root.is_symlink() or pending.is_symlink() or (root / "trial.lock").is_symlink():
        raise RuntimeError("The trial directory and recovery record cannot be links")
    if action == "plan":
        baseline, _ = reference(library, session)
        return {"action": "offline", "reference": baseline["id"], "recovery_pending": pending.exists(),
                "trial_top_codes": list(SHIFT),
                "target_mm": capture.EXTRACT_SURROUND_MM, "target_rows": TARGET_ROWS, "baseline": _margins(baseline)}
    if action not in ("one-card-trial", "restore", "analyse", "review"):
        raise ValueError("Unknown FF-680W trial action")
    root.mkdir(mode=0o700, exist_ok=True)
    transport = (scanner_guard.session(recovery=pending if action == "restore" else None)
                 if action in ("one-card-trial", "restore") else nullcontext())
    with transport, (root / "trial.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "restore":
            if not pending.is_file():
                if confirm_restore is True and scanner_guard.completed_trial(pending):
                    scanner_guard.trial_finished(pending)
                    return {"action": "archived receipt confirmed", "device_contacted": False}
                raise RuntimeError("No pending recovery. Scanner left untouched.")
            if confirm_restore is True:
                scanner_guard.trial_pending(pending)
            restore(pending, confirmed=confirm_restore)
            scanner_guard.trial_finished(pending)
            return {"verified_top_codes": list(ZERO)}
        if pending.exists():
            raise RuntimeError("Restore the pending trial before another feed or analysis")
        if action in ("analyse", "review"):
            if not calibration.ID.fullmatch(run):
                raise ValueError("Choose a restored trial by its run ID")
            return _saved_trial(library, root / run, review=action == "review")
        if (type(confirm_device_adjustment) is not int or confirm_device_adjustment != SHIFT[0]
                or confirm_loose is not True):
            raise RuntimeError("Confirm this adjustment and the new loose-card load separately. No feed started.")
        baseline, scanner_id = reference(library, session)
        scanner_guard.claim_launch()
        try:
            report = _run(root, pending, baseline, scanner_id)
        finally:
            if pending.exists() or pending.is_symlink():
                scanner_guard.trial_pending(pending)
        return _analyse(root / report["id"], report, baseline, scanner_id)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--library", type=Path, required=True, help="Folder containing the calibration directory")
    parser.add_argument("--session", default="", help="Saved calibration session, defaults to the most recent")
    parser.add_argument("action", nargs="?", default="plan",
                        choices=("plan", "one-card-trial", "restore", "analyse", "review"))
    parser.add_argument("--run", default="", help="ID of a restored trial to analyse or review offline")
    parser.add_argument("--confirm-device-adjustment", type=int, choices=[SHIFT[0]],
                        help="Confirm the temporary top code for both channels and restore after one card")
    parser.add_argument("--confirm-loose", action="store_true",
                        help="Confirm one inexpensive, undamaged, flat, loose uncoated paper card is ready")
    parser.add_argument("--confirm-restore", action="store_true", help="Approve only the pending restoration")
    args = parser.parse_args(argv)
    if bool(args.run) != (args.action in ("analyse", "review")):
        parser.error("Only analyse and review require --run")
    if (args.confirm_device_adjustment is not None) != (args.action == "one-card-trial"):
        parser.error("Only one-card-trial requires --confirm-device-adjustment")
    if args.confirm_loose != (args.action == "one-card-trial"):
        parser.error("Only one-card-trial requires fresh --confirm-loose confirmation")
    if args.confirm_restore != (args.action == "restore"):
        parser.error("Only restore requires separate --confirm-restore approval")

    def interrupt(*_):
        raise KeyboardInterrupt

    for sig in INTERRUPTS:
        signal.signal(sig, interrupt)
    os.umask(0o077)
    try:
        print(json.dumps(execute(args.library, args.action, args.session, run=args.run,
                                 confirm_device_adjustment=args.confirm_device_adjustment,
                                 confirm_loose=args.confirm_loose, confirm_restore=args.confirm_restore), indent=2))
    except (KeyboardInterrupt, OSError, ValueError, KeyError, TypeError, RuntimeError,
            AttributeError, capture.CaptureError) as error:
        message = str(error) or "Trial interrupted"
        if (args.library / "calibration/lead-trials/pending.json").exists():
            message += "\nRestoration not confirmed. Stop scanning and use restore with the same library."
        raise SystemExit(message) from error


if __name__ == "__main__":
    main()
