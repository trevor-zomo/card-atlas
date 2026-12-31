"""Replay a saved duplex Epson run in disposable libraries. No scanner, server or model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from PIL import Image

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from card_grading import app_cards, capture, grader, rgb, scan_backing, scans  # noqa: E402


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _digest(records: Iterable) -> str:
    """Fingerprint the ordered results without retaining images or emitting individual card data."""
    digest = hashlib.sha256()
    for record in records:
        digest.update(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _pages(folder: Path) -> tuple[list[Path], int]:
    pages = sorted(folder.glob("page_*.tif"))
    if not pages or len(pages) % 2:
        raise ValueError("Expected complete duplex TIFF pairs starting at page_0001.tif")
    resolutions = set()
    for number, path in enumerate(pages, start=1):
        if path.name != f"page_{number:04d}.tif" or path.is_symlink() or not path.is_file():
            raise ValueError("Expected consecutive regular TIFFs starting at page_0001.tif")
        with Image.open(path) as image:
            dpi = scans.stated_dpi(image)
            if image.format != "TIFF" or image.n_frames != 1 or not dpi:
                raise ValueError(f"{path.name} must be a single-page TIFF with a valid resolution")
            resolutions.add(round(dpi))
    if len(resolutions) != 1:
        raise ValueError("All pages in one run must use the same resolution")
    return pages, resolutions.pop()


def _comparable(library: Path, row: dict, measured: dict) -> dict:
    """Verify the real receipts, then normalize the load ID and its dependent page checksums in a copy."""
    current = row | measured
    normalized = current | {"load_id": ""}
    for side in ("front", "back"):
        key = side + "_backing_sha256"
        if current.get(side + "_backing") or current.get(key):
            if not current.get(side + "_backing") or current.get(key) != scan_backing.page_checksum(current, side):
                raise ValueError("A backing receipt does not match the imported page")
            normalized[key] = scan_backing.page_checksum(normalized, side)
    receipt = measured.get(scan_backing.MEASURE_MEDIA)
    if not receipt or receipt != grader.measurement_key(library, current):
        raise ValueError("A measurement receipt does not match the imported pair")
    return measured | {scan_backing.MEASURE_MEDIA: grader.measurement_key(library, normalized)}


def _run(pages: list[Path], dpi: int, library: Path, *, serial=False) -> tuple[dict, dict]:
    start = perf_counter()
    rows = capture.import_cards(capture.pair_scans(pages), library, "replay", dpi=dpi)
    times = {"import": perf_counter() - start}
    if len(rows) * 2 != len(pages) or any(not (r["front_file"] and r["back_file"]) for r in rows):
        raise ValueError("Import did not produce a full pair for every card")
    keys = ("status", "note", "miscut", capture.SIZE_COLUMN, "capture_checks")
    crops = (([row.get(key, "") for key in keys],
              _file_hash(library / row["front_file"]), _file_hash(library / row["back_file"])) for row in rows)
    hashes = {"crops": _digest(crops)}

    start = perf_counter()
    workers = 1 if serial else app_cards.measurement_workers(library, rows)
    measurements = list(rgb.ordered_cards(rows, lambda row: app_cards.measured_row(library, row), workers))
    times["assess"] = perf_counter() - start
    if not all(measurements):
        raise ValueError("An imported scan could not be measured")
    hashes["assess"] = _digest(_comparable(library, r, m) for r, m in zip(rows, measurements, strict=True))

    # The benchmark measures in memory. Apply the same eligibility test to
    # those results that the queue applies after measurements have been saved.
    pairs = [(library / r["front_file"], library / r["back_file"])
             for r, measured in zip(rows, measurements, strict=True) if grader.batch_eligible(r | measured)]
    for renderer in ("standard", "v7"):
        elapsed = 0.0
        fingerprints = []
        for front, back in pairs:
            start = perf_counter()
            payload = grader.prepare_grade_images(front, back, release_views=renderer == "v7")
            elapsed += perf_counter() - start
            fingerprints.append(_digest([payload]))
            del payload
        hashes[renderer] = _digest(fingerprints)
        times[renderer] = elapsed
    return {"pairs": len(rows), "prepared_pairs": len(pairs), "sha256": hashes}, times


def benchmark(folder: Path, repeats: int = 3, *, serial=False) -> dict:
    if repeats < 1:
        raise ValueError("Choose at least one repeat")
    pages, dpi = _pages(folder)
    source = _digest(_file_hash(path) for path in pages)
    reference, samples = None, []
    for _ in range(repeats):
        with TemporaryDirectory(prefix="cardatlas_replay_") as temporary:
            result, times = _run(pages, dpi, Path(temporary), serial=serial)
        if reference is not None and result != reference:
            raise ValueError("The same pages produced different results across repeats")
        reference = result
        samples.append(times)
    if _pages(folder) != (pages, dpi) or source != _digest(_file_hash(path) for path in pages):
        raise ValueError("The source pages changed during the benchmark")
    milliseconds = {key: round(1000 * median(run[key] for run in samples), 3) for key in samples[0]}
    return {**reference, "source_sha256": source, "dpi": dpi, "repeats": repeats, "milliseconds": milliseconds}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="saved Epson run starting at page_0001.tif")
    parser.add_argument("--repeats", type=int, default=3, help="fresh temporary libraries per run (default 3)")
    parser.add_argument("--serial", action="store_true", help="measure one card at a time as a parity check")
    args = parser.parse_args()
    try:
        print(json.dumps(benchmark(args.folder, args.repeats, serial=args.serial), indent=2))
    except (OSError, ValueError, Image.DecompressionBombError, capture.CaptureError, grader.GraderError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
