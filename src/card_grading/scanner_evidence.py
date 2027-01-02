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
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops

from card_grading import card_driver, card_replies, card_tone, scans, strict_jpeg
from card_grading.scanner_guard import CaptureError

ARCHIVES = Path("originals/loads")
PAGE = re.compile(r"page_(\d+)\.(tiff?|jpe?g)", re.IGNORECASE)
DIAGNOSTIC = re.compile(r"(?:crop_\d+\.jpg|(?:saved|raw)_\d+\.png)")
ACQUISITION = "acquisition.json"
SPOOL_ORIGIN = ".spool.json"
FAILED_META_FILE = ".failed_scans_meta.json"
RECEIPTS = (ACQUISITION, SPOOL_ORIGIN, "request.json", "sane.json", "transfer.json", "report.json", "restored.json",
            "report-before-fix.json", card_replies.FILE)
CAPTURE_FIELDS = ("dpi", "single_sided", "turned_sides", "pilot_cards")
RESCAN_FIELDS = ("second_look", "rescan_target", "rescan_stamp", "rescan_code", "rescan_step", "rescan_sites")
MEDIA_PATH = re.compile(r"images/([A-Za-z0-9][A-Za-z0-9_.-]*)/\1-\d{4,}_(front|back)\.jpg")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
        return value.hexdigest()


def _map_files(operation, items, *, minimum=8, workers=4):
    """Run independent I/O in bounded batches. Keep input order and close workers before cleanup."""
    workers = min(workers, os.cpu_count() or 1)
    if len(items) < minimum or workers == 1:
        return list(map(operation, items))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(operation, items))


def file_stamp(path: Path) -> tuple:
    """Identity of the current regular file. Never follow a link at the file name."""
    try:
        info = os.lstat(path)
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
    if row.get("recovery_position"):
        # Check the old association before any edit can refresh a crop hash.
        from card_grading import scan_backing
        if not scan_backing.intact_reading(row, side):
            return False
    expected = row.get(side + "_crop_sha256")
    relative = row.get(side + "_file")
    if not expected and not row.get("source_digest") and not row.get("folder_originals"):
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
    if row.get("source_digest") or row.get("folder_originals") or row.get(side + "_crop_sha256"):
        row[side + "_crop_sha256"] = digest(library / row[side + "_file"])
        if row.get("recovery_position") and row.get(side + "_backing"):
            from card_grading import scan_backing
            row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)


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
    def unique_fields(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate field")
        return fields

    try:
        if not path.is_symlink() and path.is_file():
            value = json.loads(path.read_text(), object_pairs_hook=unique_fields)
            if isinstance(value, dict):
                json.dumps(value, allow_nan=False)
                return value
    except (OSError, ValueError, RecursionError):
        pass
    raise CaptureError(f"Cannot verify {path.name}. Keep the saved files together and check the original receipt.")


def _request_path(library: Path, key: str) -> Path:
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,128}", key):
        raise CaptureError("Confirm this load again with a new request ID. Nothing was started.")
    directory = library / ".scan_requests"
    if directory.resolve() != library.resolve() / directory.name:
        raise CaptureError("Cannot write request receipts outside this library.")
    return directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def reserve_request(library: Path, key: str, settings: dict) -> Path:
    """Consume a human confirmation exactly once, even if the server dies during device discovery."""
    receipt = _request_path(library, key)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    try:
        with receipt.open("x") as stream:
            json.dump(settings, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise CaptureError("This scan was already requested. Check Jobs and saved pages first.") from error
    return receipt


def claim_feed(library: Path, key: str, batch: str, device: str | None, reservation: Path | None,
               *, pilot: bool) -> None:
    """Direct and server callers share the same one-use receipt. A retry imports saved pages only."""
    kind = "ff680w" if pilot else "scan"
    if reservation is None:
        reservation = reserve_request(library, key, {"kind": kind, "batch": batch, "device": device,
                                                     "loose_confirmed": True})
    if reservation != _request_path(library, key):
        raise CaptureError("This confirmation belongs to a different load. No feed started.")
    details = read_object(reservation)
    if (details.get("kind") != kind or not isinstance(details.get("batch"), str) or details["batch"].strip() != batch
            or (details.get("device") and details["device"] != device)):
        raise CaptureError("This scanner or box changed after confirmation. No feed started.")
    try:
        with reservation.with_suffix(".started").open("x") as stream:
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise CaptureError("This scan was already requested. Check Jobs and saved pages first.") from error


def intent_path(library: Path, key: str) -> Path:
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise CaptureError("Invalid acquisition ID. Keep the saved pages and check the original receipt.")
    parent = library / ".scan_requests/loads"
    if parent.resolve() != library.resolve() / ".scan_requests/loads":
        raise CaptureError("Cannot use scan receipts outside this library.")
    return parent / f"{key}.json"


def pilot_request(meta: dict) -> dict:
    """What the operator requested. This is never evidence of what the scanner delivered."""
    return {"model": "FF-680W", "profile": "600-overscan-end", "dpi": 600, "card_count": meta["pilot_cards"],
            "pilot_cards": meta["pilot_cards"], "readback_required": True, "flipped": meta["turned_sides"] == ["back"],
            **card_driver.Options(detail=True).fields()}


def _settings_digest(settings: dict) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _portable(meta: dict) -> dict:
    # The spool can identify a pass but cannot specify a rescan target or a path in the library.
    fields = {k: meta[k] for k in ("load_id", "batch", "request_id", *CAPTURE_FIELDS) if k in meta}
    return {"version": 1, **fields, "intent_sha256": _settings_digest(meta)}


def same_settings(first: object, second: object) -> bool:
    """JSON numbers and booleans must not be interchangeable in receipts."""
    return json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def _bind_request(library: Path, meta: dict) -> str:
    """The app reserves before discovery. Direct confirmed CLI passes arrive here without a reservation."""
    request = _request_path(library, meta["request_id"])
    pilot = meta.get("pilot_cards", 0)
    expected = {"kind": "ff680w" if pilot else "scan", "batch": meta["batch"], "resolution": meta["dpi"],
                "single_sided": meta["single_sided"], "pilot_cards": pilot, "loose_confirmed": True,
                "flip": meta["turned_sides"] == ["back"], "flipped": meta["turned_sides"] == ["back"],
                "rescan_target": meta.get("rescan_target"), "rescan_step": meta.get("rescan_step")}
    if pilot:
        expected.update(card_count=pilot, full_area=False)
    if not request.exists():
        bound = expected | {"load_id": meta["load_id"]}
        reserve_request(library, meta["request_id"], bound)
        return _settings_digest(bound)
    reserved = read_object(request)
    if "load_id" in reserved:
        raise CaptureError("This scan was already requested. Retry its saved pages instead.")
    # The app trims the batch and accepts a decimal resolution string on its ordinary scan path.
    normalized = reserved.copy()
    if isinstance(normalized.get("batch"), str):
        normalized["batch"] = normalized["batch"].strip()
    if (not pilot and isinstance(normalized.get("resolution"), str)
            and normalized["resolution"].strip() == str(meta["dpi"])):
        normalized["resolution"] = meta["dpi"]
    # Reservations may contain only the discovery inputs. Any field already present must agree.
    if (normalized.get("kind") != expected["kind"]
            or "card_count" in normalized and (type(normalized["card_count"]) is not int
                                                or normalized["card_count"] < 1)
            or any(k in normalized and not same_settings(normalized[k], v) for k, v in expected.items())):
        raise CaptureError("The original confirmation and saved scan settings disagree. Keep the pages for review.")
    bound = reserved | {"load_id": meta["load_id"]}
    atomic_json(request, bound)
    return _settings_digest(bound)


def start_acquisition(library: Path, folder: Path, meta: dict) -> dict:
    """Bind one unique acquisition to a confirmed pass, under the catalogue lock and before feeding."""
    intent = intent_path(library, meta["load_id"])
    if intent.exists() or intent.is_symlink():
        raise CaptureError("This acquisition already exists. Check the saved pages.")
    if "request_id" in meta:
        meta = meta | {"request_sha256": _bind_request(library, meta)}
    # Bind the portable receipt to a second file in this particular spool before feeding.
    # Its random value survives a rename or a backup on a different volume.
    token = {"token": os.urandom(16).hex()}
    atomic_json(intent, meta | {"received": None, "spool_origin": _settings_digest(token)})
    atomic_json(folder / SPOOL_ORIGIN, token)
    atomic_json(folder / ACQUISITION, _portable(meta))
    return meta


def record_transfer(library: Path, folder: Path, meta: dict, pages: list[Path] | None) -> None:
    """Keep the actual page count and bytes even when a jam or a failed archive interrupts a pass."""
    intent = intent_path(library, meta["load_id"])
    sources = [p for p in folder.iterdir() if (PAGE.fullmatch(p.name) or p.name in RECEIPTS)
               and not p.is_symlink() and p.is_file()]
    files = dict(zip((p.name for p in sources), _map_files(digest, sources), strict=True))
    count, incomplete, unassigned = page_inventory(folder)
    observed = {"files": files, "page_count": count,
                "pages": [p.name for p in pages] if pages is not None else None}
    # Removing a fragment later cannot turn a failed channel assignment into a valid duplex pair.
    if incomplete or unassigned:
        observed.update(incomplete=incomplete, unassigned=unassigned)
    # A complete receipt covers the token in its ordinary file inventory.
    origin = _settings_digest(read_object(folder / SPOOL_ORIGIN))
    if not same_settings(read_object(intent), meta | {"received": None, "spool_origin": origin}):
        raise CaptureError("The acquisition settings changed during the scan. Keep the saved pages.")
    atomic_json(intent, meta | {"received": observed})


def acquisition_settings(library: Path, folder: Path, *, manifest: dict | None = None) -> dict:
    """Only a matching independent receipt in this library can restore the identity and private intent."""
    marker = folder / ACQUISITION
    if not marker.exists() and not marker.is_symlink():
        if (folder / SPOOL_ORIGIN).exists() or (folder / SPOOL_ORIGIN).is_symlink():
            raise CaptureError("The saved feeder pass lost its acquisition receipt. Keep the original files together.")
        return {}
    receipt = read_object(marker)
    key = receipt.get("load_id")
    intent = intent_path(library, key)
    if (type(receipt.get("version")) is not int or receipt["version"] != 1
            or set(receipt) - {"version", "load_id", "intent_sha256", "batch", "request_id", *CAPTURE_FIELDS}
            or not isinstance(receipt.get("intent_sha256"), str)
            or not re.fullmatch("[a-f0-9]{64}", receipt["intent_sha256"])
            or not isinstance(receipt.get("batch"), str) or type(receipt.get("single_sided")) is not bool
            or receipt.get("turned_sides") not in (["front"], ["back"])
            or type(receipt.get("dpi")) is not int or not 1 <= receipt["dpi"] <= 600
            or ("pilot_cards" in receipt and (type(receipt["pilot_cards"]) is not int
                                              or receipt["pilot_cards"] not in card_driver.PILOT_COUNTS
                                              or receipt["dpi"] != 600 or receipt["single_sided"]))):
        raise CaptureError("Unknown or invalid acquisition settings. Keep the saved pages for review.")
    if not intent.exists() and not intent.is_symlink():
        # A complete archive can be imported into a different library as ordinary numbered files.
        # archive() checks the manifest and preserves only capture facts in that case.
        if ((folder / "manifest.json").is_file() and not (library / ARCHIVES / key).exists()
                and folder.resolve().parent != library.resolve() / "failed_scans"):
            return {}
        raise CaptureError("No matching acquisition receipt in this library. Keep the saved pages with their library.")
    meta = read_object(intent)
    if "received" not in meta:
        raise CaptureError("Incomplete acquisition receipt. Keep the saved pages with their library.")
    received = meta.pop("received")
    if received is None and "spool_origin" in meta:
        if meta.pop("spool_origin") != _settings_digest(read_object(folder / SPOOL_ORIGIN)):
            raise CaptureError("The saved scan and acquisition receipt belong to different loads. Keep both copies.")
    elif received is None and ((folder / SPOOL_ORIGIN).exists() or (folder / SPOOL_ORIGIN).is_symlink()):
        raise CaptureError("The saved scan lost its independent receipt. Keep the original files together.")
    if (meta.get("load_id") != key or not same_settings(receipt, _portable(meta))
            or not isinstance(meta.get("spool"), str) or Path(meta["spool"]).name != meta["spool"]
            or not re.fullmatch(re.escape(meta["batch"]) + r"-\d{8}-\d{6}-\d{6}", meta["spool"])
            or set(meta) - {"load_id", "batch", "spool", "request_id", "request_sha256",
                            *CAPTURE_FIELDS, *RESCAN_FIELDS}):
        raise CaptureError("The acquisition and original scan settings disagree. Keep both copies for review.")
    # Backup may omit an obsolete folder-name index after a rename. An existing entry must still agree.
    index = library / FAILED_META_FILE
    if index.exists() or index.is_symlink():
        stored = read_object(index)
        names = {meta["spool"]}
        if folder.resolve().parent == library.resolve() / "failed_scans":
            names.add(folder.name)
        if any(name in stored and not same_settings(stored[name], meta) for name in names):
            raise CaptureError("The saved scan settings and acquisition disagree. Keep the pages for review.")
    if "request_id" in meta:
        request = read_object(_request_path(library, meta["request_id"]))
        if request.get("load_id") != key or _settings_digest(request) != meta.get("request_sha256"):
            raise CaptureError("The original scan confirmation changed. Keep the saved pages for review.")
        if (manifest is not None and "card_count" in request
                and request["card_count"] * (1 if meta["single_sided"] else 2) != len(manifest["pages"])):
            raise CaptureError("The confirmed count and saved pages disagree. Check both sides before pairing.")
    if manifest is not None and received is not None:
        if isinstance(received, dict) and ("incomplete" in received or "unassigned" in received):
            raise CaptureError("The original transfer had incomplete pages or unassigned fragments. "
                               "Keep the saved bytes and reconcile the load.")
        if (not isinstance(received, dict) or set(received) != {"page_count", "files", "pages"}
                or received.get("files") != manifest["files"] or type(received.get("page_count")) is not int
                or received["pages"] is not None and received["pages"] != manifest["pages"]
                or received.get("page_count") != len(manifest["pages"])):
            raise CaptureError("The saved pages, count or receipts changed after acquisition. Keep both copies.")
    elif manifest is not None:
        _check_interrupted_spools(library, folder, meta, manifest)
    return meta


def _check_interrupted_spools(library: Path, folder: Path, meta: dict, manifest: dict) -> None:
    """A process can die before recording the transfer. A copy must agree with every surviving spool."""
    original = library / "failed_scans" / meta["spool"]
    if original.resolve() != library.resolve() / "failed_scans" / original.name:
        raise CaptureError("The original spool was redirected. Keep the saved pages.")
    if SPOOL_ORIGIN not in manifest["files"] and not original.is_dir():
        # An older interrupted pass has no token or page inventory. A renamed marker
        # alone cannot establish ownership without the original spool or a verified archive.
        archive = library / ARCHIVES / meta["load_id"]
        if archive.resolve() != library.resolve() / ARCHIVES / meta["load_id"]:
            raise CaptureError("The original archive was redirected. Keep the saved pages.")
        archived = read_object(archive / "manifest.json")
        if (archived.get("load_id") != meta["load_id"] or not same_settings(archived.get("settings"), meta)
                or archived.get("files") != manifest["files"] or archived.get("pages") != manifest["pages"]
                or any(not matches(archive / name, sha) for name, sha in manifest["files"].items())):
            raise CaptureError("Cannot confirm the original interrupted load. Keep the saved pages together.")
    if not original.parent.exists():
        return
    source = folder.resolve()
    for saved in original.parent.iterdir():
        if saved != original:
            if saved.name.startswith(".") or saved.is_symlink() or not saved.is_dir():
                continue
            try:
                marker = read_object(saved / ACQUISITION)
            except CaptureError:
                continue  # An unrelated legacy or damaged load cannot establish this acquisition's identity.
            if marker.get("load_id") != meta["load_id"]:
                continue
        if saved.resolve() == source:
            continue
        allowed = set(manifest["files"]) | {".scanning"}
        copied = saved / "manifest.json"
        if copied.exists() and same_settings(read_object(copied), manifest):
            allowed.add("manifest.json")
        _check_contents(saved, allowed)
        if any(not matches(saved / name, checksum) for name, checksum in manifest["files"].items()):
            raise CaptureError("The copy differs from the interrupted transfer. Keep both copies for review.")
        _check_contents(saved, allowed)


@lru_cache(maxsize=2048)
def readable_tiff(path: Path, stamp: tuple) -> bool:
    """A jam can leave a valid header and a truncated last strip under the final name."""
    try:
        with Image.open(path) as image:
            if image.format != "TIFF" or image.n_frames != 1:
                return False
            image.load()
        return file_stamp(path) == stamp
    except (OSError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError):
        return False


def _inventory(folder: Path, *, expected: int = 0, stopped: bool = False) -> tuple[int, int, int, int]:
    """Count assigned pages, incomplete assigned pages, unidentified fragments and known gaps.

    A JPEG, TIFF and partial stream can be one side. A fragment with no reliable
    channel label is diagnostic evidence and cannot establish another page.
    """
    pages, numbered, complete, partial = set(), set(), set(), set()
    unassigned = 0
    for path in folder.iterdir():
        if not path.is_file() or path.name == ".scanning":
            continue
        name = path.name.lower().lstrip(".")
        if match := re.fullmatch(r"page_(\d+)(?:\.(?:jpe?g|tiff?|raw))?(?:\.part|\.tmp)?", name):
            page = int(match[1])
            pages.add(page)
            numbered.add(page)
            if name.endswith((".tif", ".tiff")):
                if stopped and (not (stamp := file_stamp(path)) or not readable_tiff(path, stamp)):
                    partial.add(page)
                else:
                    complete.add(page)
            if name.endswith((".part", ".tmp")):
                partial.add(page)
        elif name.endswith((".part", ".tmp", ".raw")):
            unassigned += 1
        elif name.startswith("page_") or (path.suffix.lower() in scans.SCAN_SUFFIXES
                                        and not DIAGNOSTIC.fullmatch(path.name)):
            pages.add(path.name)
    # Missing page numbers have no assigned bytes. A last front by itself
    # is recoverable unless a receipt establishes that more pages were due.
    positive = numbered - {0}
    missing = max(expected, max(positive, default=0)) - len(positive)
    return len(pages), len((numbered - complete) | partial), unassigned, missing


def page_inventory(folder: Path) -> tuple[int, int, int]:
    """Keep active transfer polling independent of image decoding."""
    return _inventory(folder)[:3]


def saved_inventory(library: Path, folder: Path, meta: dict) -> tuple[int, int, int, int]:
    """Only a known count or a gap in numbering can establish an entirely absent page."""
    expected = 2 * meta.get("pilot_cards", 0)
    if key := meta.get("request_id"):
        try:
            count = read_object(_request_path(library, key)).get("card_count")
        except CaptureError:
            count = None
        if type(count) is int:
            expected = max(expected, count * (1 if meta.get("single_sided") else 2))
    if key := meta.get("load_id"):
        try:
            received = read_object(intent_path(library, key)).get("received")
        except CaptureError:
            received = None
        if isinstance(received, dict):
            if type(count := received.get("page_count")) is int:
                expected = max(expected, count)
            if isinstance(pages := received.get("pages"), list):
                expected = max(expected, len(pages))
    return _inventory(folder, expected=expected, stopped=True)


def saved_revision(library: Path, folder: Path, meta: dict, *, original_name: str = "") -> str:
    """Bind a saved-load decision to the listed files and the original capture settings.

    The count alone cannot detect a second page_01, an ordinal zero, a missing
    JPEG or the replacement of a complete pair by another pair of the same size.
    Hashes are cached only for unchanged regular files. Import still verifies
    the bytes that made it into the archive and checks them again on retirement.
    """
    tifs, jpgs = _pages(folder)
    # App reservations can specify only pilot_cards. A stopped prefix must
    # never acquire a queue action, even when its last pair is complete.
    # Previously retained receipts still need their original digest to restore.
    if "pilot_cards" in meta and folder.resolve().parent == library.resolve() / "failed_scans":
        count = meta["pilot_cards"]
        if (type(count) is not int or count not in card_driver.PILOT_COUNTS
                or len(tifs) != 2 * count or len(jpgs) != len(tifs)):
            raise CaptureError("The pilot needs every original duplex page. Keep this load for review.")
    names = set(tifs + jpgs + _receipts(folder))
    _check_contents(folder, names | {".scanning"})
    hashes = {}
    for name in sorted(names):
        path = folder / name
        stamp = file_stamp(path)
        if not stamp or not (value := _digest_at(path, stamp)) or stamp != file_stamp(path):
            raise CaptureError("The saved pages changed. Check the load again.")
        hashes[name] = value
    if ACQUISITION in names:
        receipt = acquisition_settings(library, folder, manifest={"files": hashes, "pages": tifs})
        if not same_settings(meta, receipt):
            raise CaptureError("The saved settings changed. Check the original receipt.")
    _check_contents(folder, names | {".scanning"})
    return saved_selection(original_name or folder.name, meta, hashes)


def saved_selection(name: str, meta: dict, hashes: dict) -> str:
    return _settings_digest({"folder": name, "settings": meta, "files": hashes})


def page_count(folder: Path) -> int:
    return page_inventory(folder)[0]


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
    library: Path
    source_manifest: dict | None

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
        if not same_settings(read_object(archive / "manifest.json"), self.record):
            raise CaptureError("The scanner manifest changed during review. Keep both copies.")
        _verify_files(self.source, archive, self.record, strict=not self.external,
                      source_manifest=self.source_manifest)
        _verify_acquisition(self.library, self.source, self.record)

    def matching_rows(self, rows: list[dict]) -> list[dict]:
        """The same bytes can arrive from a moved saved folder. Never combine two fresh acquisitions."""
        _check_recovery_owner(self.library, self.key, self.record["files"], self.replay or self.external)
        existing = [row for row in rows if row.get("load_id") == self.key]
        if any(r.get("source_digest") and r["source_digest"] != self.record["source_digest"] for r in existing):
            raise CaptureError("An earlier load has this ID but different pages. Keep both transfers for review.")
        if not existing and self.replay:
            hashes = {sha for name, sha in self.record["files"].items() if PAGE.fullmatch(name)}
            if not self.external:
                _check_unmarked_spool(self.library, self.source, hashes, rows)
            existing = _replayed_rows(rows, self.record["source_digest"])
            # A manifest from elsewhere cannot establish ownership of a local saved load.
            if not existing and self.external:
                check_saved_pages(self.library, hashes)
        return existing

    def already_added(self, library: Path, rows: list[dict]) -> bool:
        existing = self.matching_rows(rows)
        if not existing:
            return False
        if len(existing) != self.record["cards"]:
            raise CaptureError("Part of this transfer is in the library. Reconcile the saved load first.")
        _check_published_media(library, self.record, existing, decode=True)
        return True


def _check_unmarked_spool(library: Path, folder: Path, hashes: set[str], rows: list[dict]) -> None:
    """A missing marker cannot convert an unfinished acquisition into an unrelated legacy retry."""
    receipts = library / ".scan_requests/loads"
    if receipts.resolve() != library.resolve() / ".scan_requests/loads":
        raise CaptureError("Check the original acquisition receipts in this library.")
    published = {row.get("load_id") for row in rows}
    for path in receipts.glob("*.json"):
        if len(path.stem) != 32 or path.stem in published:
            continue
        try:
            meta = read_object(path)
        except CaptureError:
            continue
        if meta.get("load_id") != path.stem or not isinstance(meta.get("spool"), str):
            continue
        received = meta.get("received")
        files = received.get("files") if isinstance(received, dict) else None
        if (meta["spool"] == folder.name or isinstance(files, dict)
                and any(isinstance(sha, str) and sha in hashes for sha in files.values())):
            raise CaptureError("The saved feeder pass lost its acquisition receipt. Keep the original files together.")


def check_saved_pages(library: Path, checksums: set[str]) -> None:
    """Separate pages cannot replace the acquisition settings or bypass an interrupted transfer."""
    from card_grading import recovery_reservations

    recovery_reservations.check_pages(library, checksums)
    base = library / "failed_scans"
    if base.is_symlink():
        raise CaptureError("Check the saved scan folder before importing separate pages.")
    if not base.is_dir():
        return
    for spool in base.iterdir():
        if spool.name.startswith(".") or spool.is_symlink() or not spool.is_dir():
            continue
        try:
            key = read_object(spool / ACQUISITION).get("load_id")
            received = read_object(intent_path(library, key)).get("received")
        except CaptureError:
            received = None
        files = received.get("files") if isinstance(received, dict) else None
        shared = (isinstance(files, dict) and all(isinstance(sha, str) for sha in files.values())
                  and not checksums.isdisjoint(files.values()))
        if not shared:
            # A damaged or replaced receipt may no longer describe the pages still in the queue.
            shared = any((path.suffix.lower() in scans.SCAN_SUFFIXES or path.suffix == ".part")
                         and (stamp := file_stamp(path))
                         and _digest_at(path, stamp) in checksums for path in spool.iterdir())
        if shared:
            raise CaptureError("These pages match a saved feeder pass. Keep its receipt and retry the "
                               "original saved scan before importing separate pages.")


def _replayed_rows(rows: list[dict], fingerprint: str) -> list[dict]:
    existing = [row for row in rows if row.get("source_digest") == fingerprint]
    if len({r.get("load_id") for r in existing}) > 1:
        raise CaptureError("These files match several acquisitions. Keep the saved pages and check the loads.")
    return existing


def _same_inventory(folder: Path, record: dict, manifest: dict | None) -> bool:
    """An external folder may contain notes, but every scanner file must belong to this snapshot."""
    tifs, jpgs = _pages(folder)
    receipts = _receipts(folder)
    copied = folder / "manifest.json"
    if copied.exists() or copied.is_symlink():
        if manifest is None or not same_settings(read_object(copied), manifest):
            return False
    elif manifest is not None:
        return False
    return tifs == record["pages"] and set(tifs + jpgs + receipts) == set(record["files"])


def _verify_files(folder: Path, archive: Path, record: dict, *, strict: bool,
                  source_manifest: dict | None = None) -> None:
    files = record.get("files")
    if (not isinstance(files, dict) or not files or folder.is_symlink() or archive.is_symlink()
            or any(Path(name).name != name or name in (".", "..") for name in files)):
        raise CaptureError("Invalid transfer manifest. Keep the original pages for review.")
    manifest_stamps = [file_stamp(root / "manifest.json") for root in (folder, archive)]
    if strict:
        allowed = set(files) | {".scanning"}
        copied = folder / "manifest.json"
        if copied.exists() and same_settings(read_object(copied), record):
            allowed.add("manifest.json")
            source_manifest = record
        _check_contents(folder, allowed)
    if {p.name for p in archive.iterdir()} != set(files) | {"manifest.json"}:
        raise CaptureError("The archived scanner files changed during review. Keep both copies.")
    # Discarding a saved folder requires an independent intact archive.
    if not _same_inventory(folder, record, source_manifest):
        raise CaptureError("The pages, scanner receipts or manifest changed during review. Keep all originals.")

    def verify(path):
        stamp = file_stamp(path)
        if not stamp or digest(path) != files[path.name]:
            raise CaptureError(f"{path.name} changed during review. Keep both copies and reconcile the load.")
        return stamp

    paths = [root / name for name in files for root in (folder, archive)]
    for path, stamp in zip(paths, _map_files(verify, paths), strict=True):
        if stamp != file_stamp(path):
            raise CaptureError(f"{path.name} changed during review. Keep both copies and reconcile the load.")
    # A later block or receipt can arrive while earlier pages are being checked. Never delete
    # the spool on the strength of a once-valid inventory.
    if (manifest_stamps != [file_stamp(root / "manifest.json") for root in (folder, archive)]
            or not same_settings(read_object(archive / "manifest.json"), record)
            or {p.name for p in archive.iterdir()} != set(files) | {"manifest.json"}
            or not _same_inventory(folder, record, source_manifest)):
        raise CaptureError("The pages, scanner receipts or manifest changed during review. Keep both copies.")
    if strict:
        _check_contents(folder, allowed)


def _check_contents(folder: Path, allowed: set[str]) -> None:
    if any(p.name not in allowed or not p.is_file() or p.is_symlink() for p in folder.iterdir()):
        raise CaptureError("Unexpected files in the saved scan. Check for incomplete or additional pages.")


def _verify_acquisition(library: Path, folder: Path, record: dict) -> None:
    settings = record.get("settings")
    if not isinstance(settings, dict):
        raise CaptureError("Missing scanner settings. Keep both copies for review.")
    if ACQUISITION in record["files"]:
        meta = acquisition_settings(library, folder, manifest=record)
        if (meta or settings.get("load_id")) and not same_settings(meta, settings):
            raise CaptureError("The original acquisition receipt changed. Keep both copies for review.")
    elif "load_id" in settings:
        raise CaptureError("Missing acquisition receipt. Keep the original pages for review.")
    elif any(k in settings for k in RESCAN_FIELDS):
        # Legacy rescans have no portable marker. Keep checking their original local receipt until retirement.
        if not same_settings(read_object(intent_path(library, record["load_id"])), settings):
            raise CaptureError("The original rescan settings changed. Keep both copies for review.")


def verify_before_removal(folder: Path, library: Path, key: str) -> dict:
    archive = library / ARCHIVES / key
    if archive.resolve() != library.resolve() / ARCHIVES / key:
        raise CaptureError("The original archive was moved. Keep the saved scan.")
    record = read_object(archive / "manifest.json")
    settings = record.get("settings")
    if (record.get("load_id") != key or type(record.get("version")) is not int or record["version"] != 1
            or not isinstance(settings, dict) or not isinstance(record.get("pages"), list)
            or type(record.get("cards")) is not int or not isinstance(record.get("source_digest"), str)
            or record["cards"] != (len(record["pages"]) if settings.get("single_sided")
                                    else (len(record["pages"]) + 1) // 2)):
        raise CaptureError("Unexpected scanner archive. Keep the saved scan.")
    _verify_files(folder, archive, record, strict=True)
    _verify_acquisition(library, folder, record)
    if ACQUISITION not in record["files"] and not intent_path(library, key).exists():
        # Only unconfirmed legacy folders may replay another load. They have no acquisition
        # confirmation for the caller to check, but an archive alone never proves publication.
        from card_grading import catalogue

        rows = catalogue.read_catalogue(library / "cards.csv")[1]
        journal = intent_path(library, key).with_suffix(".media.json")
        if journal.exists() or journal.is_symlink() or any(row.get("load_id") == key for row in rows):
            confirm_publication(library, record, rows)
        else:
            _check_unmarked_spool(library, folder, {record["files"][name] for name in record["pages"]}, rows)
            _check_published_media(library, record, _replayed_rows(rows, record["source_digest"]))
    return record


def original_intact(path: Path, key: str) -> bool:
    """Resolve an archived face only if its manifest still covers those exact bytes."""
    try:
        record = read_object(path.parent / "manifest.json")
        return (record.get("load_id") == key and isinstance(record.get("files"), dict)
                and matches(path, record["files"].get(path.name)))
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


def _receipts(folder: Path) -> list[str]:
    names = [name for name in RECEIPTS if (folder / name).exists() or (folder / name).is_symlink()]
    # Standalone transfer receipts may have unrelated thumbnails. A measured pass
    # instead needs its original inspection images for replay, including on reopen.
    if ("report.json" in names or "request.json" in names
            or ("sane.json" in names and "transfer.json" not in names and ACQUISITION not in names)):
        for path in folder.iterdir():
            label = path.name.lower().lstrip(".")
            if (path.name.startswith(".receipt-") or label in ("pending.json", "sane.json.original")
                    or (path.name.startswith(".") and label.startswith("page_"))):
                raise CaptureError("Incomplete calibration receipt. Keep the folder for diagnostic review.")
            if DIAGNOSTIC.fullmatch(path.name):
                names.append(path.name)
    return names


def _pages(folder: Path) -> tuple[list[str], list[str]]:
    tif, jpg = {}, {}
    for path in folder.iterdir():
        name = path.name
        if name.lower().endswith((".part", ".raw", ".tmp")):
            raise CaptureError("Incomplete scanner data. Keep the saved transfer for review.")
        # A diagnostic replay may retain the initial receipt and shorter TIFFs.
        # Neither version is an extra feed. Even a lone prior receipt precludes
        # accepting the directory as an ordinary receipt-free duplex transfer.
        label = name.lower().lstrip(".")
        if (label == "sane.json.original"
                or label.endswith(".original") and PAGE.fullmatch(label.removesuffix(".original"))):
            raise CaptureError("This folder includes earlier scanner files. Keep every version together "
                               "and check the calibration history. This pass cannot be imported as a new load.")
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
    """Repeat the check that kept the extra rows. The recorded start of clean backing must still hold.

    Reproduce the original, stricter crossing test only for recorded early-start trials.
    """
    if info.get("card_crosses_paper_end") is not True:
        clear = card_driver.clear_from(raw, end)
        return clear is not None and info.get("backing_checked_from", end) == clear
    from card_grading import epson_trial

    return (trial and info.get("initial_lines") == end
            and info.get("backing_checked_from") == end + epson_trial.ADVANCE_ROWS
            and epson_trial.crosses_paper_end(raw, end))


def _check_pair(page: Path, jpeg: Path, info: dict, dpi: int | None, *, pilot: bool, trial: bool = False,
                window: list[int] | None = None, detail: bool = False, look: card_tone.Look | None = None) -> None:
    """Epson may supply extra trailing rows beyond paper end. Match the actual retained prefix."""
    try:
        with jpeg.open("rb") as stream:
            data = stream.read(card_driver.MAX_BYTES + 1)
        card_driver.check_jpeg_stream(data)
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
            if pilot or (window and detail):
                strict_jpeg.verify(data, raw.size, required=pilot, rows=saved.height)
            shown = look.apply(raw) if look else raw
            if ImageChops.difference(shown.crop((0, 0, *saved.size)), saved).getbbox() is not None:
                raise CaptureError(f"{page.name} is not the original JPEG's decoded first rows. Check the pairing.")
            # A pilot never uses a start-position trial or a repaired TIFF. Check this
            # even for a prefix, where no retained tail would trigger the pixel check.
            tail = bool(paper_end and paper_end < saved.height)
            if pilot and (info.get("card_crosses_paper_end", False) is not False
                          or any(k in info for k in ("initial_lines", "initial_tiff_sha256"))
                          or ("backing_checked_from" in info and not tail)):
                raise CaptureError(f"{page.name} has a trial receipt on an ordinary pilot. Keep both originals.")
            if tail and (not window or saved.size != tuple(window[2:]) or saved.size != raw.size
                         or not _checked_tail(shown, paper_end, info, trial=trial)):
                raise CaptureError(f"{page.name} includes rows beyond paper end without confirmed backing. "
                                   "Keep both originals for inspection.")
    except strict_jpeg.Unavailable as error:
        raise CaptureError(f"Cannot verify {page.name}. {error} Keep both originals for review.") from error
    except RuntimeError as error:
        raise CaptureError(f"Invalid Epson JPEG for {page.name}. {error}") from error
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
    if pilot and driver.get("verified_window_px") != list(card_driver.PILOT_WINDOW):
        raise CaptureError("The FF-680W pilot requires the exact centered 600 dpi window. Keep both originals.")
    if pilot:
        # Legacy receipts can omit CAPA fields. A recorded contradiction cannot certify JPEG 100 or OVSN.
        formats, limits = driver.get("formats"), driver.get("jpeg_range")
        trial_flags = ("extended_window", "compact_window", "compact_batch")
        if (driver.get("overscan_advertised", True) is not True
                or any("trial_top_codes" in item or any(item.get(flag, False) is not False for flag in trial_flags)
                       for item in (driver, request, report))
                or "formats" in driver and (not isinstance(formats, list) or "JPEG" not in formats)
                or "jpeg_range" in driver and not (
                    isinstance(limits, list) and len(limits) == 2 and all(type(n) is int for n in limits)
                    and 1 <= limits[0] <= limits[1] == 100)):
            raise CaptureError("The scanner capabilities disagree with the fixed FF-680W pilot profile.")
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


def _check_restoration(folder: Path, request: dict, report: dict) -> None:
    """Only the documented, restored full-width trials can supply an offline pair."""
    from card_grading import calibration, capture, epson_trial

    # calibration_files.intact checks all three typed code pairs, IDs, device and
    # reference in the legacy receipts. Do not extend that exception to other profiles.
    restored = read_object(folder / "restored.json")
    driver = report.get("driver", {})
    if ({"evidence_version", "evidence"} & report.keys() or "trial_top_codes" not in request
            or not all(isinstance(request.get(k), str) and calibration.ID.fullmatch(request[k])
                       for k in ("inspection_id", "reference"))
            or request["reference"] == request["id"] or not re.fullmatch("[0-9a-f]{16}", restored.get("scanner_id", ""))
            or restored.get("original") != [0, 0]
            or restored.get("trial") not in (list(epson_trial.EARLY_CODES), [40, 40])
            or request["profile"] != "600-overscan-end" or request["card_count"] != 1
            or request["feed"] != "short" or request["edge"] != "A" or request["flipped"] is not False
            or request.get("area_mm") != [110, 100] or request.get("crop_margin_mm") != capture.EXTRACT_SURROUND_MM
            or request.get("readback_required") is not True or request.get("driver_crop_requested") is not False
            or card_driver.Options.from_request(request) != card_driver.Options(detail=True)
            or driver.get("verified_window_px") != epson_trial.WINDOW
            or any(p.get("jpeg_lines") != epson_trial.WINDOW[3] for p in driver.get("pages", []))):
        raise CaptureError("Cannot verify restoration and original trial settings. Keep this pass for review.")
    # The history reader permits a diagnostic preview. Import requires the
    # strict decoder used by _check_pair for both JPEG 100 streams.
    try:
        strict_jpeg.decoder()
    except strict_jpeg.Unavailable as error:
        raise CaptureError(f"Cannot verify the original trial JPEGs. {error}") from error


def _standalone_pass(folder: Path, request: dict, report: dict, hashes: dict) -> bool:
    """Check the original one-card operator export. It has no calibration session or run ID.

    Never apply this contract to a session with a missing or edited identifier.
    The light is an operator observation, never evidence of a particular motor speed.
    """
    from card_grading import capture

    options = card_driver.Options(detail=True).fields()["capture_options"]
    expected = {"model": "FF-680W", "profile": "600-overscan-end", "dpi": 600, "card_count": 1,
                "feed": "short", "flipped": False, "readback_required": True, "driver_crop_requested": False,
                "crop_margin_mm": capture.EXTRACT_SURROUND_MM, "capture_options": options,
                "operator_slow_light": True, "slow_light_source": "operator confirmation only"}
    if (not {"request.json", "report.json", "sane.json", "transfer.json"} <= hashes.keys()
            or request.keys() != expected.keys() | {"captured", "edge", "area_mm", "before"}
            or report.keys() != request.keys() | {"driver", "scan_seconds", "issues", "usable",
                                                   "pages", "summary", "channels"}
            or any(not same_settings(request[k], value) for k, value in expected.items())
            or request["area_mm"] != [110, 100] or not isinstance(request["captured"], str) or not request["captured"]):
        return False
    before = request["before"]
    driver = report["driver"]
    if (not isinstance(before, dict) or before.get("same_scanner") is not True
            or before.get("model") != request["model"]
            or not same_settings(before.get("positions"), {"front": 0, "back": 0, "origin": 0})
            or not isinstance(driver, dict) or driver.get("verified_window_px") != list(card_driver.PILOT_WINDOW)
            or not isinstance(driver.get("pages"), list) or len(driver["pages"]) != 2
            or any(key in driver for key in ("trial_top_codes", "restored_top_codes"))
            or any(driver.get(k, False) is not False for k in ("compact_window", "extended_window", "compact_batch"))):
        return False
    transfer = read_object(folder / "transfer.json")
    files = transfer.get("files")
    if (not isinstance(files, dict) or not same_settings(report["scan_seconds"], transfer.get("scan_seconds"))
            or type(report["scan_seconds"]) not in (int, float) or report["scan_seconds"] <= 0):
        return False
    for number, page in enumerate(driver["pages"], 1):
        for extension, rows in (("jpg", "jpeg_lines"), ("tif", "received_lines")):
            entry = files.get(f"page_{number:04d}.{extension}")
            if (not isinstance(page, dict) or not isinstance(entry, dict)
                    or not same_settings(entry.get("pixels"), [page.get("width"), page.get(rows)])):
                return False
    return True


def _check_calibration(folder: Path, request: dict, report: dict, hashes: dict, count: int, meta: dict) -> None:
    """A calibration is importable only if its original pair and saved measurements still agree."""
    trial = "restored.json" in hashes or any(
        "trial_top_codes" in data or "restored_top_codes" in data for data in (request, report))
    if not (trial or {"session", "edge", "evidence_version"} & request.keys()
            or {"session", "edge", "pages", "summary", "evidence_version"} & report.keys()
            or any(DIAGNOSTIC.fullmatch(name) for name in hashes)):
        return
    from card_grading import calibration, calibration_files

    issues = report.get("issues", [])
    edge = report.get("edge")
    reason = "Incomplete or inconsistent calibration. Keep the originals and check both faces before importing."
    required = {"session", "id", "profile", "card_count", "dpi", "edge", "device", "captured", "feed", "flipped"}
    session = (required <= request.keys() <= report.keys()
               and all(isinstance(report[k], str) and report[k] for k in ("device", "captured"))
               and all(isinstance(report[k], str) and calibration.ID.fullmatch(report[k]) for k in ("session", "id")))
    standalone = not session and not trial and _standalone_pass(folder, request, report, hashes)
    if (meta.get("single_sided") or not (session or standalone)
            or edge not in calibration.EDGES or report["profile"] not in calibration.PROFILES
            or report["dpi"] != calibration.PROFILES[report["profile"]][0]
            or not calibration.valid_setup(report["card_count"], report.get("feed"), report.get("flipped"))
            or calibration._receipts(report, report.get("session"), report.get("id")) is None
            or report.get("usable") is not (not issues) or count != len(report["pages"])
            or not isinstance(report.get("summary"), dict)):
        raise CaptureError(reason)
    if trial:
        _check_restoration(folder, request, report)
    if issues and not any(
            issues == [f"The other edge went in first at position {i}. Turn it 180° and repeat edge {edge}."]
            for i in range(1, count // 2 + 1)):
        raise CaptureError(reason)
    pages = report["pages"]
    order = [page.get("side") for page in pages[:2]]
    if (order not in (["front", "back"], ["back", "front"])
            or any(p.get("pair_issue") or p.get("feed") != report["feed"] or p.get("side") != order[i % 2]
                   or p.get("status") not in ("clear", "thin", "contact", "crop")
                   for i, p in enumerate(pages))):
        raise CaptureError(reason)
    positions = [p.get("card", i // 2 + 1) for i, p in enumerate(pages)]
    if (any(type(n) is not int for n in positions) or positions[::2] != positions[1::2]
            or sorted(positions[::2]) != list(range(1, count // 2 + 1))):
        raise CaptureError(reason)
    coverage = []
    if not calibration_files.intact(folder, report, coverage_issues=coverage):
        raise CaptureError("The original files and saved inspection could not be verified together. "
                           "Keep the entire folder and review both faces and the inspection report in Calibration.")
    if coverage:
        raise CaptureError(coverage[0])
    summary = calibration._summary(pages)
    recorded = report["summary"]
    if standalone:
        from card_grading import capture, feeder_diagnostics

        if (not same_settings(report.get("channels"), feeder_diagnostics.channels(pages, capture.EXTRACT_SURROUND_MM))
                or not same_settings(recorded, summary)):
            raise CaptureError(reason)
    if (not {"sides", "corners", "clear"} <= recorded.keys()
            or any(not same_settings(recorded[k], summary[k]) for k in recorded.keys() & summary.keys())):
        raise CaptureError(reason)


def _validate(folder: Path, tifs: list[str], jpgs: list[str], hashes: dict,
              meta: dict) -> tuple[int | None, bool, bool]:
    """Validate a private transfer against every available receipt before using a single page."""
    def get(name: str) -> dict:
        return read_object(folder / name) if name in hashes else {}

    report, request, driver = get("report.json"), get("request.json"), get("sane.json")
    if ("driver" in report and not same_settings(report["driver"], driver)) or any(
            key in report and not same_settings(report[key], value) for key, value in request.items()):
        raise CaptureError("The calibration report, scanner request and driver receipt disagree. "
                           "Keep the complete original transfer together and check the pairing.")
    pilot = meta.get("pilot_cards", 0) or request.get("pilot_cards", 0) or driver.get("pilot_cards", 0)
    if pilot and (type(pilot) is not int or pilot not in card_driver.PILOT_COUNTS
                  or any(type(k.get("pilot_cards", pilot)) is not int or k.get("pilot_cards", pilot) != pilot
                         for k in (meta, request, driver))):
        expected = f"Expected {2 * pilot} pages. " if type(pilot) is int else ""
        raise CaptureError(expected + "The pilot receipts disagree. Check the load.")
    if ACQUISITION in hashes:
        if pilot and ("pilot_cards" not in meta or not same_settings(request, pilot_request(meta))):
            raise CaptureError("Pilot request disagrees with acquisition settings. Check count and orientation.")
        if not pilot and ("request.json" in hashes or driver.get("backend") == "epsonds-card-v1"):
            raise CaptureError("Unexpected pilot or calibration settings for this acquisition.")
    if pilot and "flipped" in request:
        if type(request["flipped"]) is not bool:
            raise CaptureError("Invalid pilot orientation. Check the saved request.")
        turned = ["back"] if request["flipped"] else ["front"]
        if meta.setdefault("turned_sides", turned) != turned:
            raise CaptureError("The pilot orientation disagrees with the saved request.")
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
    _check_calibration(folder, request, report, hashes, count, meta)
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
    if "trial_top_codes" in report and not verified:
        raise CaptureError("The trial lacks verified scanner settings. Keep this pass for review.")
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
        if "page" in info and (type(info["page"]) is not int or info["page"] != i + 1):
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
                        detail=private and card_driver.Options.from_request(driver).detail,
                        look=card_tone.used(driver) if private else None)
        elif info.get("transfer") == "JPEG":
            raise CaptureError(f"Missing the original JPEG for {name}.")
    return dpi, private, verified


def _check_recovery_owner(library: Path, key: str, files: dict, replay: bool) -> None:
    """A fresh feeder transfer gets its own key. Copied pages have no such authority."""
    from card_grading import recovery_archive, recovery_reservations

    root = library / recovery_archive.RECOVERIES / key
    if root.exists() or root.is_symlink():
        raise CaptureError("This stopped load has recovery evidence. Check its positions in Saved scans.")
    if replay:
        recovery_reservations.check_pages(library, {v for n, v in files.items() if PAGE.fullmatch(n)})


def archive(folder: Path, library: Path, meta: dict, key: str = "", *, retry: bool = False,
            catalogue_rows: Callable[[], list[dict]] | None = None,
            selection: str = "",
            on_snapshot: Callable[[Load], None] | None = None) -> Load:
    """Freeze originals before cropping or preview. A retry reuses only a byte-identical snapshot."""
    tifs, jpgs = _pages(folder)
    receipts = _receipts(folder)
    names = tifs + jpgs + receipts
    if any((folder / name).is_symlink() or not (folder / name).is_file() for name in names):
        raise CaptureError("The scanner folder must contain regular files.")
    if ACQUISITION in receipts:
        bound = acquisition_settings(library, folder)
        if bound:
            if (key and bound["load_id"] != key) or (meta and not same_settings(meta, bound)):
                raise CaptureError("This acquisition has different settings. Keep the original receipt and pages.")
            key, meta, retry = bound["load_id"], bound, False
    elif meta.get("load_id"):
        raise CaptureError("Missing acquisition receipt. Check the saved pages and original scan settings.")
    manifest = (folder / "manifest.json").exists() or (folder / "manifest.json").is_symlink()
    external = not key or manifest
    replay = not key or retry
    if manifest:
        original = read_object(folder / "manifest.json")
        if (not isinstance(original.get("files"), dict) or set(original["files"]) != set(names)
                or any(digest(folder / name) != original["files"][name] for name in names)):
            raise CaptureError("The source archive changed. Check its original manifest before importing.")
        settings = original.get("settings")
        if (type(original.get("version")) is not int or original["version"] != 1 or original.get("pages") != tifs
                or not isinstance(settings, dict) or type(original.get("cards")) is not int
                or not isinstance(original.get("load_id"), str) or not re.fullmatch("[a-f0-9]{32}", original["load_id"])
                or any(type(settings.get(k, False)) is not bool for k in ("protected", "single_sided", "photo"))
                or settings.get("turned_sides", []) not in ([], ["front"], ["back"])
                or original.get("cards") != (len(tifs) if settings.get("single_sided") else (len(tifs) + 1) // 2)
                or (meta.get("single_sided") and not settings.get("single_sided"))):
            raise CaptureError("The archived page settings disagree. Check the original load and its side order.")
        if settings.get("load_id"):
            if (settings["load_id"] != original["load_id"] or ACQUISITION not in receipts
                    or not same_settings(_portable(settings), read_object(folder / ACQUISITION))):
                raise CaptureError("The acquisition receipt disagrees with the original manifest.")
        elif ACQUISITION in receipts:
            # Reopening a copy previously imported into another library. Its local archive has
            # a content key and neutral capture facts only. It cannot authorize a new association.
            receipt = read_object(folder / ACQUISITION)
            if (set(settings) - {*CAPTURE_FIELDS, "protected", "photo"}
                    or any(not same_settings(settings.get(k), receipt.get(k)) for k in CAPTURE_FIELDS)):
                raise CaptureError("The archived capture settings and portable receipt disagree.")
        if key and (original["load_id"] != key or not same_settings(settings, meta)):
            raise CaptureError("The supplied manifest and saved acquisition disagree. Check the original load.")
        if (folder.resolve().parent == library.resolve() / ARCHIVES
                and folder.name == original.get("load_id") and re.fullmatch("[a-f0-9]{32}", folder.name)):
            # An archive opened from this very library already has a unique acquisition ID.
            # Reusing a content-based ID here could select a different, moved copy of the same files.
            key = folder.name
            meta = settings | meta
        # Preserve capture facts but never carry a target, previous library ID or authorization across libraries.
        meta = {k: settings[k] for k in (*CAPTURE_FIELDS, "protected", "photo") if k in settings} | meta
    if not external:
        _check_contents(folder, set(names) | {".scanning"})
    base = library / ARCHIVES
    if base.resolve() != library.resolve() / ARCHIVES:
        raise CaptureError("Cannot store scanner evidence outside the library.")
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".transfer-", dir=base) as staging:
        temp = Path(staging)

        def copy_checked(name):
            origin, saved = folder / name, temp / name
            before = file_stamp(origin)
            if not before:
                raise CaptureError(f"{name} changed during transfer. Check the original pages.")
            shutil.copyfile(origin, saved)
            checksum = digest(saved)
            if digest(origin) != checksum or file_stamp(origin) != before:
                raise CaptureError(f"{name} changed during transfer. Check the original pages.")
            return checksum

        hashes = dict(zip(names, _map_files(copy_checked, names), strict=True))
        try:
            dpi, private, verified = _validate(temp, tifs, jpgs, hashes, meta)
        except (TypeError, ValueError, KeyError, OverflowError) as error:
            raise CaptureError("Unreadable scanner receipt. Check the saved transfer.") from error
        # Reimporting the same numbered transfer from another folder is a replay.
        if selection and saved_selection(folder.name, meta, hashes) != selection:
            raise CaptureError("The selected pages changed before import. Check the saved load.")
        # Ordinary feeder loads get their own durable key, including identical test inputs.
        fingerprint = hashlib.sha256("".join(hashes[n] for n in tifs).encode()).hexdigest()
        if manifest and (original.get("source_digest") != fingerprint or original.get("files") != hashes
                         or not same_settings(original.get("dpi"), dpi)):
            raise CaptureError("The source archive changed. Check the original transfer digest and DPI.")
        if not key:
            key = fingerprint[:32]
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise CaptureError("Invalid scanner load name.")
        _check_recovery_owner(library, key, hashes, replay or external)
        target = base / key
        record = {"version": 1, "load_id": key, "files": hashes, "pages": tifs, "settings": meta, "dpi": dpi,
                  "source_digest": fingerprint,
                  "cards": len(tifs) if meta.get("single_sided") else (len(tifs) + 1) // 2}
        if external and not _same_inventory(folder, record, original if manifest else None):
            raise CaptureError("The scanner files changed during transfer. Keep all originals.")
        _verify_acquisition(library, folder, record)
        load = Load(key, tuple(target / n for n in tifs), dpi, private, verified,
                    folder, record, external, replay, library, original if manifest else None)
        if replay and catalogue_rows is not None:
            # Avoid committing a redundant archive of an ambiguous external copy. The catalogue
            # can still change during review, so publication repeats this check under the lock.
            load.matching_rows(catalogue_rows())
            if on_snapshot:
                on_snapshot(load)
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
        if (target.is_symlink() or not same_settings(read_object(target / "manifest.json"), record)
                or any((target / n).is_symlink() or not (target / n).is_file()
                       or digest(target / n) != hashes[n] for n in names)):
            raise CaptureError("The saved transfer changed. Keep both copies and check them before retrying.")
    return load


def publication(library: Path, transfer: Load) -> Path:
    path = intent_path(library, transfer.key).with_suffix(".media.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _check_published_media(library: Path, manifest: dict, added: list[dict], *, decode: bool = False) -> None:
    """Require a one-to-one match, allowing rotations and exchanged faces within a load."""
    if not added or len(added) != manifest["cards"] or len({r.get("card_id") for r in added}) != len(added):
        raise CaptureError("This acquisition has not been added in full. Keep the saved pages.")
    key = added[0].get("load_id") or ""
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise CaptureError("The catalogue has no valid archive for this load. Keep the saved pages.")
    root = library.resolve() / ARCHIVES / key
    stamp = added[0].get("manifest_sha256")
    if root.resolve() != root or not matches(root / "manifest.json", stamp):
        raise CaptureError("The catalogue and saved manifest disagree. Keep the original pages.")
    if key != manifest["load_id"]:
        # A moved copy can have the same TIFF bytes but a different key and page names.
        # Check the original archive actually referenced by the catalogue as well.
        linked = read_object(root / "manifest.json")
        if (linked.get("load_id") != key or linked.get("source_digest") != manifest["source_digest"]
                or linked.get("cards") != len(added) or not isinstance(linked.get("files"), dict)
                or not isinstance(linked.get("pages"), list) or not _same_inventory(root, linked, linked)
                or any(not matches(root / name, checksum) for name, checksum in linked["files"].items())):
            raise CaptureError("The previously imported transfer changed. Keep both copies for review.")
        manifest = linked

    remaining = {(ARCHIVES / key / name).as_posix(): manifest["files"][name] for name in manifest["pages"]}
    for row in added:
        if (row.get("load_id") != key or row.get("source_digest") != manifest["source_digest"]
                or row.get("manifest_sha256") != stamp or not (row.get("front_original") or row.get("back_original"))):
            raise CaptureError("The catalogue does not account for this transfer. Keep the saved pages.")
        for side in ("front", "back"):
            original = row.get(side + "_original")
            relative = row.get(side + "_file")
            expected = row.get(side + "_input_sha256")
            if not (original or relative or expected or row.get(side + "_crop_sha256")):
                continue
            if not expected or remaining.pop(original, None) != expected:
                raise CaptureError("A saved page was replaced, reused or lost. Keep the transfer and check the cards.")
            if (not relative or not MEDIA_PATH.fullmatch(relative)
                    or relative != f"images/{row.get('batch')}/{row.get('card_id')}_{side}.jpg"):
                raise CaptureError("A saved crop is missing or misplaced. Keep the original transfer for repair.")
            require_crop(library, row, side)
            if decode:
                try:
                    with Image.open(library / relative) as image:
                        image.load()
                except (OSError, ValueError, Image.DecompressionBombError) as error:
                    raise CaptureError("A saved crop is unreadable. Keep the original transfer for repair.") from error
    if remaining:
        raise CaptureError("The catalogue is missing pages from this transfer. Keep the saved pages.")


def confirm_publication(library: Path, manifest: dict, rows: list[dict]) -> None:
    """Under the catalogue lock, acknowledge an interrupted commit only when all its media is live."""
    key = manifest["load_id"]
    added = [row for row in rows if row.get("load_id") == key]
    _check_published_media(library, manifest, added)
    journal = intent_path(library, key).with_suffix(".media.json")
    if not journal.exists() and not journal.is_symlink():
        return
    record = read_object(journal)
    files = record.get("files")
    live = {r[k] for r in added for k in ("front_file", "back_file") if r.get(k)}
    if (record.get("source_digest") != manifest["source_digest"] or not isinstance(files, dict)
            or set(files) != live):
        raise CaptureError("This transfer has a conflicting recovery receipt. Keep the saved pages.")
    for relative, checksum in files.items():
        path = library / relative
        if (not MEDIA_PATH.fullmatch(relative)
                or path.resolve() != library.resolve() / relative or not path.is_file() or digest(path) != checksum):
            raise CaptureError("A committed image changed after interruption. Keep the saved pages for review.")
    journal.unlink()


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
    live = {str((library / r[key]).resolve()).casefold() for r in rows
            for key in ("front_file", "back_file", "front_original", "back_original", "front_fragment", "back_fragment")
            if r.get(key)}
    removable = []
    for relative, checksum in files.items():
        path = library / relative
        if (not MEDIA_PATH.fullmatch(relative)
                or path.resolve() != library.resolve() / relative or str(path.resolve()).casefold() in live
                or path.is_symlink() or (path.exists() and digest(path) != checksum)):
            raise CaptureError("A working image changed after interruption. Keep both copies and check the library.")
        removable.append(path)
    for path in removable:
        path.unlink(missing_ok=True)
    journal.unlink()


def recovered_page(relative: Path, key: str) -> bool:
    """Opaque stopped-pilot evidence must never become an ordinary archive or removal receipt."""
    if relative.suffix != ".evidence":
        return False
    from card_grading.recovery_archive import RECOVERIES
    return (bool(re.fullmatch("[0-9a-f]{32}", key)) and relative.parent == RECOVERIES / key
            and bool(re.fullmatch(r"page_[0-9]{4}\.tif\.evidence", relative.name)))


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


@lru_cache(maxsize=8192)
def requires_backing(path: Path, stamp: tuple, *, copies_only: bool = False) -> bool:
    """Deleting a clearance reading and its checksum cannot turn a scanner page into an ordinary photo."""
    from card_grading import scan_backing

    if not stamp or path.resolve() != path:
        return True
    try:
        with Image.open(path) as page:
            return bool(scans.conflicting_dpi(page) or scan_backing.window(page.size)
                        or scan_backing.window(page.size[::-1])
                        or scan_backing.export_hold(page, scans.stated_dpi(page), copies_only=copies_only)
                        or stamp != file_stamp(path))
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError):
        return True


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
        from card_grading import protection, scan_backing
        for face in ("front", "back"):
            name = Path(row.get(face + "_original") or "").name
            expected = row.get(face + "_input_sha256")
            if name in names and (not expected or files.get(name) != expected):
                return False
            if (name in names and row.get(face + "_file") and not row.get(face + "_backing")
                    and row.get("capture_source") != "photo" and not protection.held(row)
                    and requires_backing(root / name, file_stamp(root / name))):
                return False
        numbers = {int(PAGE.fullmatch(name)[1]) for name in names}
        related = {n for n in files if n in RECEIPTS or DIAGNOSTIC.fullmatch(n) or
                   ((match := PAGE.fullmatch(n)) and int(match[1]) in numbers)}
        if not names <= related:
            return False
        if any(row.get(side + "_backing") for side in ("front", "back")):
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
    except (CaptureError, OSError, RuntimeError, TypeError, ValueError, Image.DecompressionBombError):
        return False
