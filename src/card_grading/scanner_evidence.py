"""Keep whole scanner transfers distinct from crops, previews and catalogue edits.

An archive is a snapshot of *one* acquisition. Its manifest records what was
received. A digest detects later edits, it cannot establish the provenance of
a file brought in from outside CardAtlas.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops

from card_grading import card_driver, scans

ARCHIVES = Path("originals/loads")
PAGE = re.compile(r"page_(\d+)\.(tiff?|jpe?g)", re.IGNORECASE)
DIAGNOSTIC = re.compile(r"(?:crop_\d+\.jpg|(?:saved|raw)_\d+\.png)")
RECEIPTS = ("request.json", "sane.json", "transfer.json", "report.json")


class CaptureError(Exception):
    """The scan or import could not be carried out."""


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
        return value.hexdigest()


def file_stamp(path: Path) -> tuple:
    """Identity of the current regular file. Never follow a link at the file name."""
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except (OSError, ValueError):
        pass
    return ()


# A one-card transfer can have eleven distinct files. Leave room for well
# over a thousand separate loads plus edits without cycling the cache on every poll.
@lru_cache(maxsize=32768)
def _digest_at(path: Path, stamp: tuple) -> str:
    # Reading every full-resolution TIFF on every UI poll would swamp the feeder.
    # Never retain file contents or bless a file which changed while being read.
    value = digest(path)
    return value if stamp == file_stamp(path) else ""


def matches(path: Path, expected: str) -> bool:
    try:
        stamp = file_stamp(path)
        return bool(expected and stamp and _digest_at(path, stamp) == expected and stamp == file_stamp(path))
    except (OSError, ValueError):
        return False


def intact_crop(library: Path, row: dict, side: str) -> bool:
    """Bind the displayed and graded JPEG to the transfer or its last deliberate edit."""
    expected = row.get(side + "_crop_sha256")
    relative = row.get(side + "_file")
    if not expected and not row.get("source_digest"):
        return True  # Older, ordinary library photos predate the scanner archive.
    if not relative:
        return not (expected or row.get(side + "_original") or row.get(side + "_backing"))
    try:
        root = library.resolve()
        path = root / relative
        return (not Path(relative).is_absolute() and path.is_relative_to(root / "images")
                and path.resolve() == path and matches(path, expected))
    except (OSError, RuntimeError, ValueError):
        return False


def require_crop(library: Path, row: dict, side: str) -> None:
    if not intact_crop(library, row, side):
        raise CaptureError(f"The saved {side} crop changed or is missing. Restore it before editing the scan.")


def record_crop(library: Path, row: dict, side: str) -> None:
    """Only called after an intentional write, never as a repair for failed validation."""
    if row.get("source_digest") or row.get(side + "_crop_sha256"):
        row[side + "_crop_sha256"] = digest(library / row[side + "_file"])


def atomic_json(path: Path, data: dict) -> None:
    """Replace only a complete, flushed receipt. Never expose a half-written one."""
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".receipt-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, sort_keys=True, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def read_object(path: Path) -> dict:
    try:
        if not path.is_symlink() and path.is_file():
            value = json.loads(path.read_text())
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    raise CaptureError(f"Cannot verify {path.name}. Keep the saved files together and check the original receipt.")


def _request_path(library: Path, key: str) -> Path:
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,128}", key):
        raise CaptureError("Confirm this load again with a new request ID. Nothing was started.")
    directory = library / ".scan_requests"
    if directory.resolve() != library.resolve() / directory.name:
        raise CaptureError("Cannot write request receipts outside this library.")
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def reserve_request(library: Path, key: str, settings: dict) -> Path:
    """Consume a human confirmation exactly once, even if the server dies during device discovery."""
    receipt = _request_path(library, key)
    try:
        with receipt.open("x") as stream:
            json.dump(settings, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise CaptureError("This scan was already requested. Check Jobs and saved pages first.") from error
    return receipt


def claim_feed(library: Path, key: str, batch: str, device: str | None, reservation: Path | None) -> None:
    """Direct and server callers share the same one-use receipt. A retry imports saved pages only."""
    if reservation is None:
        reservation = reserve_request(library, key, {"kind": "scan", "batch": batch, "device": device})
    if reservation != _request_path(library, key):
        raise CaptureError("This confirmation belongs to a different load. No feed started.")
    details = read_object(reservation)
    if (details.get("kind") not in ("scan", "ff680w") or details.get("batch", "").strip() != batch
            or (details.get("device") and details["device"] != device)):
        raise CaptureError("This scanner or box changed after confirmation. No feed started.")
    try:
        with reservation.with_suffix(".started").open("x") as stream:
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise CaptureError("This scan was already requested. Check Jobs and saved pages first.") from error


def page_count(folder: Path) -> int:
    """A partial stream, Epson JPEG and decoded TIFF share a single page number."""
    pages = set()
    for path in folder.iterdir():
        if not path.is_file() or path.name == ".scanning":
            continue
        name = path.name.lower().lstrip(".")
        if match := re.fullmatch(r"page_(\d+)(?:\.(?:jpe?g|tiff?|raw))?(?:\.part|\.tmp)?", name):
            pages.add(int(match[1]))
        elif name.startswith("page_") or (path.suffix.lower() in (*scans.SCAN_SUFFIXES, ".raw", ".part")
                                        and not DIAGNOSTIC.fullmatch(path.name)):
            pages.add(path.name)
    return len(pages)


@dataclass(frozen=True)
class Load:
    key: str
    pages: tuple[Path, ...]
    dpi: int | None
    private: bool
    verified_transfer: bool
    source: Path
    record: dict
    external: bool
    replay: bool

    def supports_margins(self) -> bool:
        """Require original JPEGs, matching decoded pages, sensor geometry and density readback."""
        return self.verified_transfer and self.dpi in (300, 600)

    def protected_import(self, library: Path, requested: bool) -> bool:
        """A review can be interrupted after an operator declares a holder.

        Store the declaration outside the immutable scanner manifest. Bind it to the page
        bytes, so an unmarked retry or a moved copy cannot silently resume grading.
        """
        fingerprint = self.record["source_digest"]
        parent = library / ".scan_requests/protected"
        if parent.resolve() != library.resolve() / ".scan_requests/protected":
            raise CaptureError("Cannot verify protection records outside the library.")
        path = parent / f"{fingerprint}.json"
        expected = {"source_digest": fingerprint, "protected": True}
        if path.exists() or path.is_symlink():
            if read_object(path) != expected:
                raise CaptureError("Check the protection record for these pages before importing them.")
            return True
        if requested:
            parent.mkdir(parents=True, exist_ok=True)
            atomic_json(path, expected)
        return requested

    def verify(self) -> None:
        """A review may have paused for minutes. Verify both copies again before publication."""
        archive = self.pages[0].parent
        if read_object(archive / "manifest.json") != self.record:
            raise CaptureError("The scanner manifest changed during review. Keep both copies.")
        _verify_files(self.source, archive, self.record, strict=not self.external)

    def already_added(self, library: Path, rows: list[dict]) -> bool:
        """The same bytes can arrive from a moved saved folder. Never combine two fresh acquisitions."""
        existing = [row for row in rows if row.get("load_id") == self.key]
        if any(r.get("source_digest") and r["source_digest"] != self.record["source_digest"] for r in existing):
            raise CaptureError("An earlier load has this ID but different pages. Keep both transfers for review.")
        if not existing and self.replay:
            existing = [row for row in rows if row.get("source_digest") == self.record["source_digest"]]
            if len({r.get("load_id") for r in existing}) > 1:
                raise CaptureError("These files match several acquisitions. Keep the saved pages and check the loads.")
        if not existing:
            return False
        if len(existing) != self.record["cards"]:
            raise CaptureError("Part of this transfer is in the library. Reconcile the saved load first.")
        root = library.resolve()
        for row in existing:
            for side in ("front", "back"):
                if not row.get(side + "_original"):
                    continue
                path = root / (row.get(side + "_file") or "")
                if path.resolve() != path or not path.is_relative_to(root / "images") or not path.is_file():
                    raise CaptureError("A saved crop is missing. Keep the original transfer and repair the card.")
                try:
                    with Image.open(path) as image:
                        image.load()
                except (OSError, ValueError, Image.DecompressionBombError) as error:
                    raise CaptureError("A saved crop is unreadable. Keep the original transfer for repair.") from error
                require_crop(library, row, side)
        return True


def _verify_files(folder: Path, archive: Path, record: dict, *, strict: bool) -> None:
    files = record.get("files")
    if (not isinstance(files, dict) or not files or folder.is_symlink() or archive.is_symlink()
            or any(Path(name).name != name or name in (".", "..") for name in files)):
        raise CaptureError("Invalid transfer manifest. Keep the original pages for review.")
    if strict:
        _check_contents(folder, set(files) | {".scanning"})
    if {p.name for p in archive.iterdir()} != set(files) | {"manifest.json"}:
        raise CaptureError("The archived scanner files changed during review. Keep both copies.")
    # Discarding a saved folder requires an independent intact archive.
    if _pages(folder)[0] != record["pages"]:
        raise CaptureError("The page sequence changed during review. Keep all originals.")
    for name, checksum in files.items():
        for root in (folder, archive):
            path = root / name
            if not path.is_file() or path.is_symlink() or digest(path) != checksum:
                raise CaptureError(f"{name} changed during review. Keep both copies and reconcile the load.")


def _check_contents(folder: Path, allowed: set[str]) -> None:
    if any(p.name not in allowed or not p.is_file() or p.is_symlink() for p in folder.iterdir()):
        raise CaptureError("Unexpected files in the saved scan. Check for incomplete or additional pages.")


def verify_before_removal(folder: Path, library: Path, key: str) -> None:
    archive = library / ARCHIVES / key
    if archive.resolve() != library.resolve() / ARCHIVES / key:
        raise CaptureError("The original archive was moved. Keep the saved scan.")
    record = read_object(archive / "manifest.json")
    if record.get("load_id") != key:
        raise CaptureError("Unexpected scanner archive. Keep the saved scan.")
    _verify_files(folder, archive, record, strict=True)


def original_intact(path: Path, key: str) -> bool:
    """Resolve an archived face only if its manifest still covers those exact bytes."""
    try:
        record = read_object(path.parent / "manifest.json")
        return (record.get("load_id") == key and isinstance(record.get("files"), dict)
                and record["files"].get(path.name) == digest(path))
    except (CaptureError, OSError):
        return False


def storage_ready(library: Path, batch: str, pilot: int) -> None:
    """Reject a redirected or unwritable spool before a single card can move."""
    for rel in (Path("failed_scans"), ARCHIVES, Path("images") / batch, Path(".scan_requests/loads")):
        path = library / rel
        if path.resolve() != library.resolve() / rel:
            raise CaptureError(f"Cannot store {rel} outside the library. No feed started.")
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".preflight-"):
            pass
    # Space for the scanner spool, its verified copy and lossless crop staging.
    if pilot and shutil.disk_usage(library).free < pilot * 192 * 1024 * 1024:
        raise CaptureError("Free space for both original sides and the working copies first. No feed started.")


def numbered(paths: list[Path]) -> bool:
    """Only claim the scanner's own interchange format, never arbitrary camera names."""
    return any(PAGE.fullmatch(path.name) for path in paths)


def _pages(folder: Path) -> tuple[list[str], list[str]]:
    tif, jpg = {}, {}
    for path in folder.iterdir():
        name = path.name
        if name.lower().endswith((".part", ".raw")):
            raise CaptureError("Incomplete scanner data. Keep the saved transfer for review.")
        if name.startswith("."):
            continue
        if match := PAGE.fullmatch(name):
            number = int(match[1])
            group = tif if match[2].lower().startswith("t") else jpg
            if number in group or not path.is_file() or path.is_symlink():
                raise CaptureError(f"Invalid or duplicate scanner page {name}. Check the saved load before pairing.")
            group[number] = name
        elif name.lower().startswith("page_") or (path.suffix.lower() in scans.SCAN_SUFFIXES
                                          and not DIAGNOSTIC.fullmatch(name)):
            raise CaptureError(f"Unexpected or incomplete scanner file {name}. Check the saved pages before pairing.")
    if not tif or sorted(tif) != list(range(1, len(tif) + 1)):
        raise CaptureError("Missing or incomplete scanner page. Keep the originals in order starting at page_0001.tif.")
    if jpg and jpg.keys() != tif.keys():
        raise CaptureError("The original JPEGs and TIFFs do not cover the same pages. Check the saved transfer.")
    return [tif[n] for n in sorted(tif)], [jpg[n] for n in sorted(jpg)]


def _checked_tail(raw: Image.Image, end: int, info: dict, *, trial: bool) -> bool:
    """Reproduce the original, stricter crossing test only for recorded early-start trials."""
    if info.get("card_crosses_paper_end") is not True:
        return card_driver._backing_after_end(raw, end)
    from card_grading import epson_trial

    return (trial and info.get("initial_lines") == end
            and info.get("backing_checked_from") == end + epson_trial.ADVANCE_ROWS
            and epson_trial.crosses_paper_end(raw, end))


def _check_pair(page: Path, jpeg: Path, info: dict, dpi: int | None, *, pilot: bool, trial: bool = False,
                window: list[int] | None = None, detail: bool = False) -> None:
    """Epson may supply extra trailing rows beyond paper end. Match the actual retained prefix."""
    try:
        with jpeg.open("rb") as stream:
            card_driver.check_jpeg_stream(stream.read(card_driver.MAX_BYTES + 1))
        with Image.open(page) as saved, Image.open(jpeg) as raw:
            paper_end = info.get("expected_lines")
            if (raw.format != "JPEG" or saved.format != "TIFF" or saved.n_frames != 1
                    or raw.mode != "RGB" or saved.mode != "RGB"
                    or saved.width != raw.width or saved.height > raw.height
                    or (dpi and abs((scans.stated_dpi(saved) or 0) - dpi) > 1)
                    or (info and (info.get("transfer") != "JPEG" or info.get("width") != saved.width
                                  or info.get("received_lines") != saved.height
                                  or info.get("bytes") != jpeg.stat().st_size
                                  or info.get("jpeg_lines", raw.height) != raw.height))
                    or (paper_end is not None and (type(paper_end) is not int or not 0 < paper_end <= saved.height))
                    or (window and (saved.width != window[2] or saved.height > window[3]
                                    or raw.height > window[3] + card_driver.JPEG_BLOCK_SLACK))
                    or (pilot and (saved.width != 2592 or saved.height > 2362 or paper_end is None))
                    or ((detail or pilot) and (info.get("jpeg_table_match") != 100
                                                or raw.quantization != card_driver._jpeg_tables(100)))):
                raise CaptureError(f"{page.name} disagrees with the Epson image, DPI or transfer receipt.")
            if ImageChops.difference(raw.crop((0, 0, *saved.size)), saved).getbbox() is not None:
                raise CaptureError(f"{page.name} is not the original JPEG's decoded first rows. Check the pairing.")
            if (paper_end and paper_end < saved.height
                    and (not window or saved.size != tuple(window[2:]) or saved.size != raw.size
                         or not _checked_tail(raw, paper_end, info, trial=trial))):
                raise CaptureError(f"{page.name} includes rows beyond paper end without confirmed backing. "
                                   "Keep both originals for inspection.")
    except RuntimeError as error:
        raise CaptureError(f"Invalid Epson JPEG for {page.name}. {error}. Keep both originals for review.") from error
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise CaptureError(f"Unreadable scanner data for {page.name}. Keep both originals for review.") from error


def _private_readback(driver: dict, request: dict, report: dict, dpi: int, count: int, *, pilot: bool) -> bool:
    """Require coherent scanner geometry before treating alternating pages as a verified pair.

    An old private transfer can lack the readback. Keep it inspectable, withhold its automatic
    pairing and margin credit. Contradictory evidence is a transfer error at any vintage.
    """
    settings = driver.get("settings", {})
    mode, speed = driver.get("mode"), driver.get("speed", "default")
    area = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": dpi, "adf-crp": 0, "adf-skew": 0}
    for name, expected in area.items():
        if name in settings and (type(settings[name]) not in (int, float) or settings[name] != expected):
            raise CaptureError("Scanner crop, deskew or scan area disagrees with the original card window.")
    if ((mode is not None and mode not in card_driver.MODES) or speed not in ("default", *card_driver.SPEEDS)
            or ("verified_window_px" in driver and not card_driver._valid_window(driver["verified_window_px"], dpi))
            or ("verified_color_bits" in driver and driver["verified_color_bits"] != 24)):
        raise CaptureError("The scanner mode, color or verified window is inconsistent.")
    profile = f"{dpi}-{mode}" + (f"-{speed}" if speed != "default" else "")
    for saved in (request, report):
        if (("profile" in saved and saved["profile"] != profile)
                or saved.get("area_mm", [110, 100]) != [110, 100]
                or saved.get("driver_crop_requested", False) is not False
                or saved.get("capture_options", driver.get("capture_options")) != driver.get("capture_options")):
            raise CaptureError("The saved scan profile disagrees with the Epson readback. Review both pages.")
    pages = driver["pages"]
    if mode == "overscan-end" and any(
            a.get("expected_lines") != b.get("expected_lines") for a, b in zip(pages[::2], pages[1::2], strict=True)):
        raise CaptureError("The front paper end disagrees with the back. Check both saved faces before pairing.")
    options = card_driver.Options(detail=True) if pilot else card_driver.Options.from_request(request or driver)
    confirmed = (mode in card_driver.MODES and card_driver.confirmed(
        driver, "overscan-end" if pilot else mode, "default" if pilot else speed, 600 if pilot else dpi,
        count // 2, require_readback=True, options=options))
    if (pilot or request.get("readback_required") or report.get("readback_required")
            or driver.get("capture_options")) and not confirmed:
        raise CaptureError("The scanner did not confirm the requested duplex settings. Keep the saved files.")
    return bool(confirmed and all(key in settings for key in area) and driver.get("verified_dpi") == dpi
                and driver.get("verified_color_bits") == 24)


def _validate(folder: Path, tifs: list[str], jpgs: list[str], hashes: dict,
              meta: dict) -> tuple[int | None, bool, bool]:
    """Validate a private transfer against every available receipt before using a single page."""
    def get(name: str) -> dict:
        return read_object(folder / name) if name in hashes else {}

    report, request, driver = get("report.json"), get("request.json"), get("sane.json")
    if ("driver" in report and report["driver"] != driver) or any(
            key in report and report[key] != value for key, value in request.items()):
        raise CaptureError("The calibration report, scanner request and driver receipt disagree. "
                           "Keep the complete original transfer together and check the pairing.")
    pilot = meta.get("pilot_cards", 0) or request.get("pilot_cards", 0) or driver.get("pilot_cards", 0)
    if pilot and (type(pilot) is not int or pilot not in card_driver.PILOT_COUNTS
                  or any(k.get("pilot_cards", pilot) != pilot for k in (meta, request, driver))):
        raise CaptureError(f"Expected {2 * pilot} pages. The pilot receipts disagree. Check the load.")
    issues = report.get("issues", [])
    # A reversed calibration direction can still be a valid duplex page. Never
    # treat it as proof that the operator actually used the requested edge.
    if (not isinstance(issues, list) or any(not isinstance(message, str)
                                          or not message.startswith("The other edge went in first at position ")
                                          for message in issues)
            or (not issues and report.get("usable") is False)):
        raise CaptureError("The calibration report flagged this pass. Keep it for diagnostics and check both faces "
                           "before importing any verified pairs.")
    count = len(tifs)
    for record in (report, request):
        if "card_count" in record and (type(record["card_count"]) is not int or record["card_count"] * 2 != count):
            raise CaptureError("The saved request and received page count disagree. Reconcile the load before pairing.")
    if pilot and count != 2 * pilot:
        raise CaptureError(f"Expected {2 * pilot} pages for {pilot} cards, received {count}. Stop and count the cards.")
    if not driver and ("sane.json" in hashes or request.get("readback_required") or pilot):
        raise CaptureError("Missing scanner readback. Keep this load for review.")
    settings = driver.get("settings", {})
    if not isinstance(settings, dict):
        raise CaptureError("Unreadable scanner settings.")
    dpi = meta.get("dpi") or request.get("dpi") or settings.get("resolution") or report.get("dpi")
    if dpi is not None and (type(dpi) is not int or dpi < 1 or any(
            value is not None and value != dpi for value in (
                driver.get("verified_dpi"), settings.get("resolution"), report.get("dpi"), request.get("dpi")))):
        raise CaptureError("Scanner resolution and the saved receipt disagree. Check the DPI.")
    pages = driver.get("pages", [])
    if driver and (not isinstance(pages, list) or len(pages) != count
                   or not all(isinstance(p, dict) and p for p in pages)):
        raise CaptureError("The scanner receipt is incomplete or has an unexpected page count.")
    private = driver.get("backend") == "epsonds-card-v1"
    if (request.get("readback_required") or report.get("readback_required")) and not private:
        raise CaptureError("Missing verified FF-680W scanner readback. Keep this transfer for review.")
    verified = False
    if private or pilot:
        if not dpi or count % 2 or meta.get("single_sided") or not jpgs:
            raise CaptureError("A private duplex transfer needs both original JPEGs and TIFFs for every card.")
        verified = _private_readback(driver, request, report, dpi, count, pilot=bool(pilot))
    if pilot and (not verified or driver.get("pilot_cards") != pilot or driver.get("img_reader") != "v2"):
        raise CaptureError("The Epson did not confirm an uncropped 600 dpi transfer.")
    if "transfer.json" in hashes:
        files = get("transfer.json").get("files")
        if (not isinstance(files, dict) or set(files) != set(tifs + jpgs)
                or any(not isinstance(item, dict) or item.get("sha256") != hashes[name]
                       for name, item in files.items())):
            raise CaptureError("A scanner file failed the saved transfer checksum. Recheck the original files.")
    stated_dpi = None
    for i, name in enumerate(tifs):
        info = pages[i] if pages else {}
        if not jpgs:
            try:
                with Image.open(folder / name) as image:
                    stated = scans.stated_dpi(image)
                    if image.format != "TIFF" or image.n_frames != 1:
                        raise CaptureError(f"Expected one TIFF frame in {name}. Check all sides before pairing.")
                    # A complete TIFF header does not guarantee that the last strip arrived.
                    image.load()
                    if stated and stated_dpi and abs(stated - stated_dpi) > 1:
                        raise CaptureError("The scanner pages disagree on resolution. Check both sides.")
                    stated_dpi = stated or stated_dpi
                    if dpi and stated and abs(stated - dpi) > 1:
                        raise CaptureError(f"The DPI in {name} differs from the saved scanner request.")
                    if info and info.get("received_lines") != image.height:
                        raise CaptureError(f"The height in {name} differs from the saved scanner receipt.")
            except (OSError, ValueError, Image.DecompressionBombError) as error:
                raise CaptureError(f"Cannot read scanner page {name}. Check the original transfer.") from error
        if "page" in info and info["page"] != i + 1:
            raise CaptureError("The page number disagrees with the scanner receipt.")
        if "side" in info and info["side"] != ("front" if i % 2 == 0 else "back"):
            raise CaptureError("The duplex side order disagrees with the scanner receipt.")
        if info.get("tiff_sha256", hashes[name]) != hashes[name]:
            raise CaptureError(f"Incorrect scanner checksum for {name}.")
        if jpgs:
            jpeg = jpgs[i]
            if (pilot and any(k not in info for k in ("page", "side", "sha256", "tiff_sha256"))
                    or info.get("sha256", hashes[jpeg]) != hashes[jpeg]):
                raise CaptureError(f"Incorrect scanner checksum for {jpeg}.")
            trial = False
            if info.get("card_crosses_paper_end"):
                from card_grading import epson_trial

                trial = (not pilot and private and dpi == epson_trial.DPI and count == 2
                         and driver.get("verified_window_px") == epson_trial.WINDOW
                         and report.get("trial_top_codes") == request.get("trial_top_codes")
                         == list(epson_trial.EARLY_CODES))
            _check_pair(folder / name, folder / jpeg, info, dpi, pilot=bool(pilot), trial=trial,
                        window=driver.get("verified_window_px") if private else None,
                        detail=private and card_driver.Options.from_request(driver).detail)
        elif info.get("transfer") == "JPEG":
            raise CaptureError(f"Missing the original JPEG for {name}.")
    return dpi, private, verified


def archive(folder: Path, library: Path, meta: dict, key: str = "", *, retry: bool = False) -> Load:
    """Freeze originals before cropping or preview. A retry reuses only a byte-identical snapshot."""
    tifs, jpgs = _pages(folder)
    receipts = [name for name in RECEIPTS if (folder / name).exists() or (folder / name).is_symlink()]
    names = tifs + jpgs + receipts
    external = not key
    if any((folder / name).is_symlink() or not (folder / name).is_file() for name in names):
        raise CaptureError("The scanner folder must contain regular files.")
    if (folder / "manifest.json").exists() or (folder / "manifest.json").is_symlink():
        original = read_object(folder / "manifest.json")
        if (not isinstance(original.get("files"), dict) or set(original["files"]) != set(names)
                or any(digest(folder / name) != original["files"][name] for name in names)):
            raise CaptureError("The source archive changed. Check its original manifest before importing.")
        settings = original.get("settings")
        if (original.get("version") != 1 or original.get("pages") != tifs or not isinstance(settings, dict)
                or any(type(settings.get(k, False)) is not bool for k in ("protected", "single_sided", "photo"))
                or settings.get("turned_sides", []) not in ([], ["front"], ["back"])
                or original.get("cards") != (len(tifs) if settings.get("single_sided") else (len(tifs) + 1) // 2)
                or (meta.get("single_sided") and not settings.get("single_sided"))):
            raise CaptureError("The archived page settings disagree. Check the original load and its side order.")
        if (folder.resolve().parent == library.resolve() / ARCHIVES
                and folder.name == original.get("load_id") and re.fullmatch("[a-f0-9]{32}", folder.name)):
            # An archive opened from this very library already has a unique acquisition ID.
            # Reusing a content-based ID here could select a different, moved copy of the same files.
            key = folder.name
            meta = settings | meta
        # Preserve capture facts but never carry a target, previous library ID or authorization across libraries.
        meta = {k: settings[k] for k in ("single_sided", "turned_sides", "dpi", "pilot_cards",
                                         "protected", "photo") if k in settings} | meta
    if not external:
        _check_contents(folder, set(names) | {".scanning"})
    base = library / ARCHIVES
    if base.resolve() != library.resolve() / ARCHIVES:
        raise CaptureError("Cannot store scanner evidence outside the library.")
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".transfer-", dir=base) as staging:
        temp = Path(staging)
        hashes = {}
        for name in names:
            origin, saved = folder / name, temp / name
            before = origin.stat()
            shutil.copyfile(origin, saved)
            hashes[name] = digest(saved)
            after = origin.stat()
            if ((before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns)
                    or digest(origin) != hashes[name]):
                raise CaptureError(f"{name} changed during transfer. Check the original pages.")
        try:
            dpi, private, verified = _validate(temp, tifs, jpgs, hashes, meta)
        except (TypeError, ValueError, KeyError, OverflowError) as error:
            raise CaptureError("Unreadable scanner receipt. Check the saved transfer.") from error
        # Reimporting the same numbered transfer from another folder is a replay.
        # Ordinary feeder loads get their own durable key, including identical test inputs.
        fingerprint = hashlib.sha256("".join(hashes[n] for n in tifs).encode()).hexdigest()
        if not key:
            key = fingerprint[:32]
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise CaptureError("Invalid scanner load name.")
        target = base / key
        record = {"version": 1, "load_id": key, "files": hashes, "pages": tifs, "settings": meta, "dpi": dpi,
                  "source_digest": fingerprint,
                  "cards": len(tifs) if meta.get("single_sided") else (len(tifs) + 1) // 2}
        load = Load(key, tuple(target / n for n in tifs), dpi, private, verified,
                    folder, record, external, external or retry)
        atomic_json(temp / "manifest.json", record)
        if target.is_symlink():
            raise CaptureError("Cannot overwrite a linked scanner archive.")
        if not target.exists():
            # Concurrent identical retries can finish staging together.
            try:
                temp.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
            else:
                return load
        if (target.is_symlink() or read_object(target / "manifest.json") != record
                or any((target / n).is_symlink() or not (target / n).is_file()
                       or digest(target / n) != hashes[n] for n in names)):
            raise CaptureError("The saved transfer changed. Keep both copies and check them before retrying.")
    return load


def publication(library: Path, transfer: Load) -> Path:
    parent = library / ".scan_requests/loads"
    if parent.resolve() != library.resolve() / ".scan_requests/loads":
        raise CaptureError("Cannot save the scan receipt outside the library.")
    parent.mkdir(parents=True, exist_ok=True)
    return parent / f"{transfer.key}.media.json"


def recover_publication(library: Path, transfer: Load, rows: list[dict]) -> None:
    """Reconcile a real process death between the first media rename and the catalogue commit.

    Caller holds the catalogue lock and has already excluded a committed load.
    Never sweep by filename or remove an altered or subsequently referenced file.
    """
    journal = publication(library, transfer)
    if not journal.exists():
        return
    record = read_object(journal)
    files = record.get("files")
    if record.get("source_digest") != transfer.record["source_digest"] or not isinstance(files, dict):
        raise CaptureError("This transfer has a conflicting recovery receipt. Check the saved pages.")
    live = {r.get(key) for r in rows for key in ("front_file", "back_file")}
    removable = []
    for relative, checksum in files.items():
        path = library / relative
        if (not re.fullmatch(r"images/([A-Za-z0-9][A-Za-z0-9_.-]*)/\1-\d{4,}_(front|back)\.jpg", relative)
                or path.resolve() != library.resolve() / relative or relative in live
                or path.is_symlink() or (path.exists() and digest(path) != checksum)):
            raise CaptureError("A working image changed after interruption. Keep both copies and check the library.")
        removable.append(path)
    for path in removable:
        path.unlink(missing_ok=True)
    journal.unlink()


def archived_page(relative: Path, key: str) -> bool:
    return (bool(re.fullmatch("[0-9a-f]{32}", key)) and relative.parent == ARCHIVES / key
            and bool(re.fullmatch(r"page_\d+\.tiff?", relative.name, re.IGNORECASE)))


def companion(tiff: Path, key: str) -> Path:
    """Resolve only the original JPEG for this page, without trusting a user-supplied path."""
    number = int(PAGE.fullmatch(tiff.name)[1])
    files = read_object(tiff.parent / "manifest.json").get("files", {})
    for name in files:
        if (match := PAGE.fullmatch(name)) and int(match[1]) == number and match[2].lower().startswith("j"):
            path = tiff.parent / name
            if path.is_file() and not path.is_symlink() and original_intact(path, key):
                return path
    raise CaptureError("The original Epson JPEG is missing. Keep the transfer for review.")


def intact_pages(library: Path, key: str, row: dict, names: set[str]) -> bool:
    """Recheck the original page hashes, including any corresponding Epson streams and receipts."""
    if not re.fullmatch("[a-f0-9]{32}", key):
        return False
    root = library.resolve() / ARCHIVES / key
    try:
        if root.resolve() != root or not matches(root / "manifest.json", row.get("manifest_sha256")):
            return False
        record = read_object(root / "manifest.json")
        files = record.get("files")
        if (not isinstance(files, dict) or record.get("load_id") != key
                or record.get("source_digest") != row["source_digest"]):
            return False
        for face in ("front", "back"):
            name = Path(row.get(face + "_original") or "").name
            expected = row.get(face + "_input_sha256")
            if name in names and (not expected or files.get(name) != expected):
                return False
        numbers = {int(PAGE.fullmatch(name)[1]) for name in names}
        related = {n for n in files if n in RECEIPTS or
                   ((match := PAGE.fullmatch(n)) and int(match[1]) in numbers)}
        if not names <= related:
            return False
        if any(row.get(side + "_backing") for side in ("front", "back")):
            from card_grading import scan_backing
            for side in ("front", "back"):
                if scan_backing.read(row, side).get("paired"):
                    original = Path(row.get(side + "_original") or "").name
                    if not original or original not in related or "sane.json" not in related:
                        return False
                    number = int(PAGE.fullmatch(original)[1])
                    if not any((m := PAGE.fullmatch(n)) and int(m[1]) == number and m[2].lower().startswith("j")
                               for n in related):
                        return False
        return all(matches(root / n, files[n]) for n in related)
    except (CaptureError, OSError, RuntimeError, TypeError, ValueError):
        return False
