"""Compare Apple image kernels with real CardAtlas outputs. Offline, disposable and macOS only."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT))

from scripts import benchmark_scans  # noqa: E402

from card_grading import capture, centering, condition, rgb, scans  # noqa: E402

OPERATIONS = ("grade_bgr", "surface_gray", "backing_distance", "corner_fields", "dark_border")


def _normalizations() -> np.ndarray:
    # Precompute one value per possible channel sample. The reference path
    # calculates the same quantities from the full frame, independently.
    value = np.arange(256, dtype=np.float32)
    blue = np.arange(-255, 256, dtype=np.float32)
    low, high = condition.DARK_CARD
    warm = 2 * condition.BACKING_BLUE
    return np.concatenate((
        np.clip((value - low) / (high - low), 0, 1), np.clip((warm + blue) / warm, 0, 1),
        np.clip(1 - value / (2 * condition.COLOUR_MIN), 0, 1),
        [condition.FILL_DARK, condition.COLOUR_MIN, high, condition.BACKING_BLUE, 2 * condition.TOLERANCE],
    ), dtype=np.float32)


class Pixels:
    def __init__(self, directory: Path):
        library = directory / "pixels.dylib"
        subprocess.run(["xcrun", "clang++", "-std=c++17", "-O3", "-fobjc-arc", "-dynamiclib",
                        "-framework", "Foundation", "-framework", "Metal", "-framework", "Accelerate",
                        ROOT / "apple/scripts/BenchmarkPixels.mm", "-o", library], check=True)
        self.api = ctypes.CDLL(str(library))
        self.api.prepareMetal.restype = ctypes.c_char_p
        ptr, size, uint = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint
        self.api.metalPixels.argtypes = [uint, uint, ptr, ptr, ptr]
        self.api.acceleratePixels.argtypes = [uint, size, size, ptr, ptr]
        start = perf_counter()
        name = self.api.prepareMetal()
        if not name:
            raise RuntimeError("Metal initialization failed. Check device availability and SDK diagnostics.")
        self.metal_ms = round((perf_counter() - start) * 1000, 3)
        self.device = name.decode()
        self.table = _normalizations()
        if self.table.nbytes != 1028 * 4:
            raise ValueError("Invalid normalization table")

    def run(self, backend: str, op: int, values: np.ndarray, colour=None):
        data = np.ascontiguousarray(values)
        h, w, channels = data.shape
        if data.dtype != np.uint8 or channels != 3 or not 0 < h*w <= (2**32-1)//12:
            raise ValueError("Expected packed RGB8 input")
        if op >= 3:
            out = np.empty((3 if op == 3 else 2, h, w), np.float32)
        else:
            out = np.empty(data.shape if op == 0 else (h, w), np.uint8)
        if backend == "vImage":
            status = self.api.acceleratePixels(op, w, h, data.ctypes.data, out.ctypes.data)
        else:
            table = self.table
            if op == 2:
                levels = np.arange(256, dtype=np.int16)[:, None]
                table = np.abs(levels - colour).astype(np.uint8).reshape(256, 3)
            elif op == 4:
                table = self.table.copy()
                ramp = np.arange(256, dtype=np.float32)
                table[767:1023] = np.clip((2 * condition.COLOUR_MIN - ramp) / condition.COLOUR_MIN, 0, 1)
                table[1023] = colour
            status = self.api.metalPixels(op, w*h, data.ctypes.data, table.ctypes.data, out.ctypes.data)
        if status:
            raise RuntimeError(f"{backend} {OPERATIONS[op]} failed ({status})")
        if op == 4:
            return out[0], out[1], out[0]
        return tuple(out) if op == 3 else out


def _reference(op, data, colour):
    if op == 0:
        return cv2.cvtColor(data, cv2.COLOR_RGB2BGR)
    if op == 1:
        return cv2.cvtColor(data, cv2.COLOR_RGB2GRAY)
    if op == 2:
        return scans.background_distance(data, colour)
    if op == 4:
        return condition._dark_ink_fields(centering.BorderAnalysis(data), colour)
    return condition._colour_fields(centering.BorderAnalysis(data))


def _fingerprint(output) -> bytes:
    digest = hashlib.sha256()
    for plane in output if isinstance(output, tuple) else (output,):
        digest.update(repr((plane.dtype.str, plane.shape)).encode())
        digest.update(np.ascontiguousarray(plane))
    return digest.digest()


def kernels(native: Pixels, pages: list[Path], repeats: int) -> dict:
    results = {}
    for op, name in enumerate(OPERATIONS):
        engines = ["reference", "Metal", *(["vImage"] if op < 2 else [])]
        samples = {key: [] for key in engines}
        mismatches = dict.fromkeys(engines, 0)
        for path in pages:
            with Image.open(path) as image:
                pixels = rgb.pixels(image)
            backing = capture._backing(pixels) if op == 2 else None
            colour = backing.colour if backing else np.array([200.5, 210.0, 215.5])
            if op == 4:
                colour = 60.0
            expected = _fingerprint(_reference(op, pixels, colour))
            for engine in engines:
                times = []
                for _ in range(repeats):
                    start = perf_counter()
                    result = (_reference(op, pixels, colour) if engine == "reference"
                              else native.run(engine, op, pixels, colour))
                    times.append(1000 * (perf_counter() - start))
                    mismatches[engine] += _fingerprint(result) != expected
                    del result
                samples[engine].append(median(times))
        results[name] = {"median_ms_per_page": {k: round(median(v), 3) for k, v in samples.items()},
                         "mismatches": mismatches, "checks_per_backend": len(pages)*repeats}
        print(name, results[name], file=sys.stderr, flush=True)
    return results


def replay(native: Pixels, folder: Path, repeats: int, results: dict) -> dict:
    # Substitute only exact kernels, in this process only. Compare real crops,
    # measurements and both renderers, including the source receipts.
    reference = benchmark_scans.benchmark(folder, repeats)
    selected = []
    for i in (2, 3, 4):
        op = results[OPERATIONS[i]]
        times = op["median_ms_per_page"]
        if not op["mismatches"]["Metal"] and times["Metal"] < times["reference"]:
            selected.append(i)
    counts = dict.fromkeys(OPERATIONS, 0)
    distance, fields = scans.background_distance, condition._colour_fields
    dark = condition._dark_ink_fields

    def metal_distance(data, colour):
        if 2 not in selected or data.dtype != np.uint8:
            return distance(data, colour)
        counts[OPERATIONS[2]] += 1
        return native.run("Metal", 2, data, colour)

    def metal_fields(face):
        if 3 not in selected or face.pixels.dtype != np.uint8:
            return fields(face)
        counts[OPERATIONS[3]] += 1
        return native.run("Metal", 3, face.pixels)

    def metal_dark(face, floor):
        if 4 not in selected or face.pixels.dtype != np.uint8:
            return dark(face, floor)
        counts[OPERATIONS[4]] += 1
        return native.run("Metal", 4, face.pixels, floor)

    with (patch.object(scans, "background_distance", metal_distance),
          patch.object(condition, "_colour_fields", metal_fields),
          patch.object(condition, "_dark_ink_fields", metal_dark)):
        candidate = benchmark_scans.benchmark(folder, repeats)
    timings = {"reference": reference.pop("milliseconds"), "Metal": candidate.pop("milliseconds")}
    return {"calls": counts, "milliseconds": timings, "equal": reference == candidate, "reference": reference}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="private folder of consecutive page_0001.tif duplex scans")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if sys.platform != "darwin" or args.repeats < 1:
        parser.error("Use macOS with Metal and a positive repeat count")
    pages, _ = benchmark_scans._pages(args.folder)
    with tempfile.TemporaryDirectory(prefix="cardatlas-apple-") as temporary:
        native = Pixels(Path(temporary))
        results = kernels(native, pages, args.repeats)
        batch = replay(native, args.folder, args.repeats, results)
        print(json.dumps({"device": native.device, "startup_ms": native.metal_ms, "kernels": results,
                          "replay": batch}, indent=2))
    if not batch["equal"] or any(any(op["mismatches"].values()) for op in results.values()):
        raise SystemExit("At least one output differed. Keep the reference implementation.")


if __name__ == "__main__":
    main()
