"""Compare one feeder card across settings without importing it or changing normal scan defaults."""

from __future__ import annotations

import datetime
import json
import re
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import capture, card_driver, condition, duplicates, scanner_bands, scans

PROFILES = {"300-card": (300, capture.DEFAULT_SCAN_AREA_MM), "600-card": (600, capture.DEFAULT_SCAN_AREA_MM),
            "300-full": (300, None), "600-full": (600, None)}
CARD_MODES = {f"{dpi}-{mode}": mode for dpi in (300, 600) for mode in card_driver.MODES}
CARD_SPEEDS = {f"{key}-{speed}": speed for key in CARD_MODES for speed in card_driver.SPEEDS}
CARD_MODES.update({key: CARD_MODES[key.rsplit("-", 1)[0]] for key in CARD_SPEEDS})
PROFILES.update({key: (int(key.split("-")[0]), capture.DEFAULT_SCAN_AREA_MM) for key in CARD_MODES})
EDGES = ("A", "B")
ID = re.compile("[0-9a-f]{32}")
FILES = re.compile(r"(?:page_000[12]\.(?:tif|jpg)|crop_[12]\.jpg|(?:raw|saved)_[12]\.png|report\.json)")


def available(profile: str) -> bool:
    return profile in PROFILES and (profile not in CARD_MODES or card_driver.PLUGIN.is_file())


def _clearance(rgb: np.ndarray, backing: np.ndarray, dpi: int, *, depth: int | None = None) -> dict | None:
    """Scan from row zero to the first sustained change from feeder backing in each column.

    Ignore the outermost 2% at each end (rounded tips). A low percentile catches a slant
    that would disappear in the median. Black fill from straightening is never counted as backing.
    """
    width = rgb.shape[1]
    trim = max(1, round(width * 0.02))
    strip = rgb[:depth if depth is not None else round(dpi * 0.6), trim:-trim]
    step = max(2, round(0.25 * dpi / 25.4))
    if len(strip) < step or not strip.shape[1]:
        return None
    # A full-width 600 dpi scan can have over 1,500 columns of backing on each side.
    contrast = np.empty(strip.shape[:2], dtype=bool)
    for start in range(0, len(strip), 128):
        block = strip[start:start + 128].astype(np.int16)
        contrast[start:start + 128] = np.abs(block - backing).max(axis=2) > capture.BACKING_MIN_CONTRAST
    # Start a run only where the next quarter millimetre is different from the backing.
    runs = np.lib.stride_tricks.sliding_window_view(contrast, step, axis=0).all(axis=-1)
    valid = runs.any(axis=0)
    if valid.mean() < 0.90:
        return None
    gaps = runs.argmax(axis=0)
    ends = max(1, len(gaps) // 8)
    if not valid[:ends].any() or not valid[-ends:].any():
        return None
    left = np.median(gaps[:ends][valid[:ends]])
    right = np.median(gaps[-ends:][valid[-ends:]])
    pixels = float(np.percentile(gaps[valid], 5))
    return {"mm": round(pixels * 25.4 / dpi, 3), "px": round(pixels, 1),
            "left_mm": round(float(left) * 25.4 / dpi, 3), "right_mm": round(float(right) * 25.4 / dpi, 3),
            "contact_pct": round(float((gaps[valid] == 0).mean()) * 100, 1),
            "clear": pixels >= condition.MIN_SURROUND_PIXELS}


def _margins(head, backing, padding, rect, dpi, page_height, leading) -> dict:
    """Measure the incoming page in feed orientation. White filler is not extra backing."""
    x, y, width, height = rect
    stop = int(np.flatnonzero(~padding)[-1]) + 1
    across = head[max(0, y):min(stop, y + height)].swapaxes(0, 1)

    def measure(view, expected):
        # Search just past the fitted card. An absent edge should not resolve to interior artwork.
        result = _clearance(view, backing, dpi, depth=max(0, expected) + round(0.15 * dpi))
        return result["mm"] if result else None

    # If our 100 mm working image ends before the actual data, the trailing margin is unknown.
    trailing = None
    if stop == page_height or stop < len(head):
        trailing = measure(head[:stop, x:x + width][::-1], stop - y - height)
    return {"leading": leading, "trailing": trailing, "left": measure(across, x),
            "right": measure(across[::-1], head.shape[1] - x - width)}


def _strip(rgb: np.ndarray, end: str, dpi: int, path: Path) -> None:
    """A magnified portion of the first rows, in the original feeding direction."""
    inset, span = round(rgb.shape[1] * 0.025), round(18 * dpi / 25.4)
    start = inset if end == "left" else rgb.shape[1] - inset - span
    Image.fromarray(rgb[:round(4 * dpi / 25.4), start:start + span]).save(path)


def _page(source: Path, number: int, dpi: int) -> tuple[dict, float | None]:
    """Keep the raw TIFF untouched. Reproduce the ordinary card extraction and saved JPEG."""
    folder = source.parent
    with Image.open(source) as page:
        result = {"number": number, "pixels": list(page.size), "status": "unknown"}
        stated = scans.stated_dpi(page)
        if stated and abs(stated - dpi) > 1:
            return result | {"detail": "The page resolution differs from the selected setting."}, None
        if capture._is_one_card(*page.size, dpi):
            return result | {"detail": "The driver returned a card-sized page. Check automatic cropping."}, None
        page.info["dpi"] = (dpi, dpi)
        # A sideways card fits in the first 100 mm. The rest of a full page is often white padding.
        head = np.asarray(page.crop((0, 0, page.width, min(page.height, round(100 * dpi / 25.4)))).convert("RGB"))
        found = capture._backing(head)
        if found is None or found[1][0] or found[0].min() < capture.FEEDER_BACKING_MIN:
            return result | {"detail": "No reliable feeder backing at the page start."}, None
        backing = found[0]
        mask = capture.feeder_card_mask(head)
        rects, _ = scans.find_cards(head, dpi, size_tolerance=capture.CARD_SIZE_TOLERANCE, mask=mask)
        if len(rects) != 1:
            return result | {"detail": "Could not isolate one card against the backing."}, None
        rect = cv2.boundingRect(cv2.boxPoints(rects[0]))
        x, y, width, height = rect
        if width <= height or x < 1 or x + width >= page.width or y > dpi * 0.5:
            return result | {"detail": "Centre one card and feed a long edge first."}, None
        raw = head[:, x:x + width]
        gap = _clearance(raw, backing, dpi)
        if not gap:
            return result | {"detail": "Could not distinguish the leading border from the backing."}, None
        end = "left" if gap["left_mm"] <= gap["right_mm"] else "right"
        result.update(raw=gap, end=end, margins_mm=_margins(head, backing, found[1], rect, dpi, page.height, gap["mm"]))
        # Keep the incoming page axes and origin. The JPEG crop rotates the card,
        # discards the origin and can add a compression halo of its own.
        if gap["clear"]:
            margin = round(.9 * dpi / 25.4)
            left, top = max(0, x - margin), max(0, y - margin)
            stop = int(np.flatnonzero(~found[1])[-1]) + 1
            region = head[top:min(stop, y + height + margin), left:x + width + margin]
            raw_bands = scanner_bands.measure(Image.fromarray(region), dpi, False, page_origin=(left, top))
            result["bands"] = raw_bands["edges"]
        _strip(raw, end, dpi, folder / f"raw_{number}.png")
        del raw, head, mask
        card, note = capture.isolate_card(page)
    if note and note != capture.NOTE_CUT_OFF:
        return result | {"detail": note}, None
    path = folder / f"crop_{number}.jpg"
    card.save(path, quality=95, dpi=(dpi, dpi))
    result.update(flagged=note == capture.NOTE_CUT_OFF, size=capture.size_of(card, dpi))
    with Image.open(path) as jpeg:
        result["fingerprint"] = duplicates.fingerprint(jpeg)
        result["rotated"] = duplicates.fingerprint(jpeg.transpose(Image.Transpose.ROTATE_180))
        # extract_card turns a landscape card clockwise. Undo that turn for the comparison only.
        saved = np.asarray(jpeg.transpose(Image.Transpose.ROTATE_90))
        result["saved"] = _clearance(saved, backing, dpi)
        _strip(saved, end, dpi, folder / f"saved_{number}.png")
    if result["flagged"] or gap["px"] == 0:
        result.update(status="contact", detail="The card touches the first row of the incoming page.")
    elif not gap["clear"]:
        result.update(status="thin", detail="Too little backing in the incoming page.")
    elif result["saved"] is None:
        result.update(detail="The saved edge could not be distinguished from the backing.")
    elif not result["saved"]["clear"]:
        result.update(status="crop", detail="Backing was visible before cropping but is too narrow afterward.")
    else:
        result.update(status="clear", detail="Backing is visible before and after cropping.")
    return result, capture.picture_score(card)


def analyse_pair(folder: Path, dpi: int) -> list[dict]:
    """Measure faces separately, then apply the same pair-level exclusion used by condition grading."""
    measured = [_page(folder / f"page_{n:04d}.tif", n, dpi) for n in (1, 2)]
    pages = [p for p, _ in measured]
    first, second = (score for _, score in measured)
    if first is None or second is None:
        for p in pages:
            p.pop("bands", None)
        return pages
    back_first = capture.backs_first([second - first])[0]
    cut = any(p["flagged"] for p in pages)
    for p in pages:
        side = "back" if (p["number"] == 1) == back_first else "front"
        if side != "front":
            p.pop("bands", None)
        with Image.open(folder / f"crop_{p['number']}.jpg") as card:
            view = condition.inspect_boundary(card, dpi, side, cut)
        p.update(side=side, corners=view["corners_seen"], excluded_edge=view["cut_edge"],
                 reasons={key: tip["reason"] for key, tip in view["corners"].items() if tip["reason"]})
    return pages


def _orientation_issue(reference: dict | None, edge: str, pages: list[dict]) -> str:
    """Check the printed image in physical page order. A/B must be a turn, never a face swap."""
    anchor = reference["pages"] if reference else pages
    for page in sorted(anchor, key=lambda p: p["side"] != "front"):
        original, turned = page["fingerprint"], page["rotated"]
        if not original or not turned or (int(original, 16) ^ int(turned, 16)).bit_count() <= duplicates.MAX_DISTANCE:
            continue
        if reference is None:
            return ""
        expected, other = (original, turned) if reference["edge"] == edge else (turned, original)
        current = pages[page["number"] - 1]["fingerprint"]
        if current:
            correct = (int(expected, 16) ^ int(current, 16)).bit_count()
            opposite = (int(other, 16) ^ int(current, 16)).bit_count()
            if correct < opposite and correct <= duplicates.MAX_DISTANCE:
                return ""
            if opposite < correct and opposite <= duplicates.MAX_DISTANCE:
                return f"The other edge appears to have gone in first. Turn the card 180° and repeat edge {edge}."
        return "The artwork differs from the first pass. Use the same card and keep the same face up."
    return "Cannot tell the two directions apart. Use a card with a distinctive picture."


def _root(library: Path) -> Path:
    root = library.resolve() / "calibration"
    if root.is_symlink():
        raise ValueError("Calibration folder cannot be a link")
    return root


def inspect_hardware(library: Path, device: str) -> dict:
    """Save each read separately, even when only the normal capabilities were available."""
    folder = _root(library) / "hardware"
    if folder.is_symlink():
        raise ValueError("Hardware folder cannot be a link")
    report = capture.inspect_scanner(device)
    report.update(id=uuid.uuid4().hex, device=device,
                  checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / (report["id"] + ".tmp")
    pending.write_text(json.dumps(report, indent=2, allow_nan=False))
    pending.replace(pending.with_suffix(".json"))
    return report


def _inspections(library: Path) -> dict:
    """The last check per connection and first complete start readings per physical scanner."""
    folder = _root(library) / "hardware"
    reports = []
    if folder.is_symlink():
        return {}
    for path in folder.glob("*.json"):
        if not ID.fullmatch(path.stem) or path.is_symlink():
            continue
        try:
            r = json.loads(path.read_text())
            if (r["id"] == path.stem and r["model"] == "FF-680W" and isinstance(r["device"], str)
                    and isinstance(r["checked_at"], str) and isinstance(r["speeds"], list)
                    and all(isinstance(s, str) and s in card_driver.SPEEDS for s in r["speeds"])
                    and isinstance(r["overscan"], bool)
                    and isinstance(r["scanner_id"], (str, type(None)))
                    and all(isinstance(r["positions"][key], dict) for key in ("front", "back", "origin"))):
                reports.append(r)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    latest, baseline = {}, {}
    for report in sorted(reports, key=lambda r: r["checked_at"]):
        latest[report["device"]] = report
        # An address can be reused. Link separate reads only by the serial digest.
        if report["scanner_id"] and all(report["positions"][s].get("status") == "reported" for s in ("front", "back")):
            baseline.setdefault(report["scanner_id"], report)
    return {device: {"latest": r, "baseline": baseline.get(r["scanner_id"])} for device, r in latest.items()}


def artifact(library: Path, session: str, run: str, name: str) -> Path | None:
    """Only files produced by a finished pass may be downloaded."""
    if not (ID.fullmatch(session) and ID.fullmatch(run) and FILES.fullmatch(name)):
        return None
    path = _root(library) / session / run / name
    if path.resolve() != path or not path.is_file() or not (path.parent / "report.json").is_file():
        return None
    return path


def _band_checks(a: dict, b: dict) -> list[dict]:
    """After a verified half turn, distinguish a page-relative band from a card-relative one.

    Require a measured clear opposite edge in both passes. A symmetric rim, a
    missing edge and a poor RGB match are all inconclusive. Compare only the
    same physical page side and setting. A page edge alone is not a sensor ID.
    """
    first, second = (next((p for p in run["pages"] if p.get("side") == "front"), None) for run in (a, b))
    if (not first or not second or first["number"] != second["number"]
            or first["pixels"][0] != second["pixels"][0]):
        return []
    one, two = first.get("bands", {}), second.get("bands", {})
    checks = []
    for i, edge in enumerate(scanner_bands.EDGES):
        other = scanner_bands.EDGES[(i + 2) % 4]
        if not one.get(edge, {}).get("width"):
            continue
        check = {"edge": edge, "result": "inconclusive"}
        checks.append(check)
        if one.get(other, {}).get("width") != 0 or edge not in two or other not in two:
            continue
        if not two[other]["width"] and scanner_bands.compatible(one[edge], two[edge]):
            axis = 0 if edge in ("left", "right") else 1
            offset = two[edge]["page_xy"][axis] - one[edge]["page_xy"][axis]
            check.update(result="page", offset_px=round(offset, 2))
        elif not two[edge]["width"] and scanner_bands.compatible(one[edge], two[other]):
            check.update(result="card")
    return checks


def _comparison(runs: list[dict]) -> dict:
    """Compare matched directions on the same card. A repeat supersedes the previous result for its slot."""
    latest = {(r["profile"], r["edge"]): r for r in runs}
    pairs = []
    for profile in PROFILES:
        both = [latest.get((profile, edge)) for edge in EDGES]
        if not all(r and r["usable"] for r in both):
            continue
        pages = [p for r in both for p in r["pages"]]
        pairs.append({"profile": profile, "clear": sum(p["status"] == "clear" for p in pages),
                      "corners": sum(p["corners"] for p in pages),
                      "worst_corners": min(p["corners"] for p in pages)})
        checks = _band_checks(*both)
        if checks:
            pairs[-1]["band_checks"] = checks
    # Do not reward a change that leaves a face without enough backing. Keep ties visible.
    scores = {p["profile"]: (p["worst_corners"], p["corners"]) for p in pairs
              if p["clear"] == 4 and p["worst_corners"] > 0}
    leaders = [key for key in scores if scores[key] == max(scores.values())] if len(pairs) >= 2 else []
    return {"pairs": pairs, "leaders": leaders}


def history(library: Path, session: str = "") -> dict:
    """Reopen the most recently used test card, or a selected earlier one."""
    reports = []
    for path in _root(library).glob("*/*/report.json"):
        if not artifact(library, path.parent.parent.name, path.parent.name, path.name):
            continue
        try:
            report = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (isinstance(report, dict) and report.get("session") == path.parent.parent.name
                and report.get("id") == path.parent.name and report.get("profile") in PROFILES
                and report.get("edge") in EDGES):
            reports.append(report)
    reports.sort(key=lambda r: r["captured"])
    sessions = {}
    for r in reports:
        sessions.setdefault(r["session"], {"id": r["session"], "device": r["device"], "started": r["captured"]})
    session = session or (reports[-1]["session"] if reports else "new")
    if session != "new" and session not in sessions:
        raise ValueError("Unknown calibration session")
    runs = [r for r in reports if r["session"] == session]
    # Keep saved passes inspectable if this library is reopened on a machine without the plugin.
    show_card = card_driver.PLUGIN.is_file() or any(r["profile"] in CARD_MODES for r in runs)
    checks = _inspections(library)
    speeds = {speed for check in checks.values() for speed in check["latest"]["speeds"] if speed in card_driver.SPEEDS}
    speeds.update(CARD_SPEEDS[r["profile"]] for r in runs if r["profile"] in CARD_SPEEDS)
    return {"session": session, "sessions": list(reversed(sessions.values())), "runs": runs,
            "card_driver": card_driver.PLUGIN.is_file(), "inspections": checks,
            "profiles": [{"id": k, "dpi": dpi, "area_mm": area, "card_mode": CARD_MODES.get(k),
                          "speed": CARD_SPEEDS.get(k, "default")}
                         for k, (dpi, area) in PROFILES.items() if (show_card or k not in CARD_MODES)
                         and (k not in CARD_SPEEDS or CARD_SPEEDS[k] in speeds)],
            "comparison": _comparison(runs)}


def scan_pass(library: Path, session: str, profile: str, edge: str, device: str,
              *, on_process=None, stop_event=None, on_measure=None) -> dict:
    """Record one physical feed. A partial capture stays on disk but cannot enter a comparison."""
    if not available(profile):
        raise ValueError("This calibration setting is unavailable on this computer")
    dpi, area = PROFILES[profile]
    mode = CARD_MODES.get(profile)
    speed = CARD_SPEEDS.get(profile, "default")
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    if session != "new" and not ID.fullmatch(session):
        raise ValueError("Invalid calibration session")
    if edge not in EDGES:
        raise ValueError("Choose feed edge A or B")
    check = _inspections(library).get(device, {}).get("latest") if mode else None
    if speed != "default" and (not check or speed not in check["speeds"]):
        raise capture.CaptureError("Check this scanner for available feed speeds before testing that speed")
    if mode == "overscan" and check and not check["overscan"]:
        raise capture.CaptureError("This scanner did not advertise overscan. Check the scanner or choose Card native.")
    reference = None
    if session == "new":
        session = uuid.uuid4().hex
    else:
        previous = history(library, session)["runs"]
        if not previous or previous[-1]["device"] != device:
            raise capture.CaptureError("Use the same scanner for this card or start a new calibration")
        reference = next((r for r in previous if r["usable"]), None)
    run = uuid.uuid4().hex
    folder = _root(library) / session / run
    folder.mkdir(parents=True)
    report = {"session": session, "id": run, "captured": datetime.datetime.now().astimezone().isoformat(),
              "device": device, "profile": profile, "dpi": dpi, "area_mm": area, "edge": edge,
              "crop_margin_mm": capture.EXTRACT_SURROUND_MM, "driver_crop_requested": False}
    if check:
        report["inspection_id"] = check["id"]
    (folder / "request.json").write_text(json.dumps(report, indent=2))
    start = time.monotonic()
    pages = capture.scan_pages(folder, resolution=dpi, device=device, duplex=True, driver_crop=False,
                               scan_area_mm=area, calibration=True, card_mode=mode, card_speed=speed,
                               on_process=on_process, stop_event=stop_event)
    report["scan_seconds"] = round(time.monotonic() - start, 2)
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    if len(pages) != 2 or any(not (folder / f"page_{n:04d}.tif").is_file() for n in (1, 2)):
        raise capture.CaptureError("Expected both sides of one card. Partial scans were kept. Reload one card.")
    if on_measure:
        on_measure()
    if (folder / "sane.json").is_file():
        report["driver"] = json.loads((folder / "sane.json").read_text())
    if mode:
        driver = report.get("driver", {})
        if (driver.get("backend") != "epsonds-card-v1" or driver.get("mode") != mode
                or driver.get("speed", "default") != speed
                or driver.get("overscan_requested") is not (mode == "overscan")
                or (mode == "overscan" and not driver.get("overscan_advertised"))
                or len(driver.get("pages", [])) != 2 or not all(driver["pages"])):
            raise capture.CaptureError("The private driver did not confirm both pages and the requested setting")
    faces = analyse_pair(folder, dpi)
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    widths = [p["pixels"][0] * 25.4 / dpi for p in faces]
    area_ok = (all(abs(width - area[0]) < 3 for width in widths) if area else
               all(width > capture.DEFAULT_SCAN_AREA_MM[0] + 3 for width in widths))
    if mode == "overscan":
        # The driver verified the requested window. The response may include more columns.
        area_ok = all(width > area[0] - 3 for width in widths)
    issues = []
    if not area_ok:
        issues.append("The page width does not confirm the requested scan area.")
    if any(p["status"] == "unknown" for p in faces):
        issues.append("One or both faces could not be measured reliably.")
    elif issue := _orientation_issue(reference, edge, faces):
        issues.append(issue)
    if any(p["expected_lines"] > p["received_lines"] for p in report.get("driver", {}).get("pages", [])):
        issues.append("The driver returned fewer rows than it announced.")
    report.update(pages=faces, usable=not issues, issues=issues)
    pending = folder / "report.tmp"
    pending.write_text(json.dumps(report, indent=2, allow_nan=False))
    pending.replace(folder / "report.json")
    return report
