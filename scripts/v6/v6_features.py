"""Extract compatible 23-feature rows plus validity, individual wear and appearance diagnostics."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import multiprocessing as mp
import os
import time
from pathlib import Path

import cv2 as cv
import extract_card_cv_features as features
import numpy as np
from PIL import Image

cv.setNumThreads(1)
TOTAL = {"rea": 62909, "hs": 7018, "cc": 3617, "fc": 80630}
VERSION = "v6.1"


def appearance(rgb):
    # These are observable appearance cues. Dust, foil, lighting and printed artwork confound
    # any individual scan, so none is assigned a defect class or used as a training target.
    small = cv.resize(rgb, (320, 448) if rgb.shape[0] >= rgb.shape[1] else (448, 320), interpolation=cv.INTER_AREA)
    lab = cv.cvtColor(small, cv.COLOR_RGB2Lab).astype(np.int16)
    luma = lab[:, :, 0].astype(np.uint8)
    margin = np.zeros(luma.shape, np.uint8)
    margin[5:-5, 5:-5] = 1
    margin[15:-15, 15:-15] = 0
    mask = (margin > 0) & (luma > 158) & (np.abs(lab[:, :, 1] - 128) < 20) & (np.abs(lab[:, :, 2] - 128) < 35)
    light = float(np.mean(mask[margin > 0]))
    yellow = float(np.median(lab[:, :, 2][mask]) - 128) if light > 0.28 else None
    median = cv.medianBlur(luma, 5)
    # Isolated light or dark marks against locally smooth stock.
    kernel = np.ones((5, 5), np.uint8)
    flat = cv.morphologyEx(median, cv.MORPH_GRADIENT, kernel) < 13
    flat[:10] = flat[-10:] = False
    flat[:, :10] = flat[:, -10:] = False
    dots = cv.absdiff(luma, median) > 43
    density = float((dots & flat).sum() / flat.sum()) if flat.mean() > 0.025 else None
    return {
        "print_defect_proxy": {"isolated_mark_fraction": density, "valid": density is not None},
        "discoloration_proxy": {"light_margin_lab_b": yellow, "valid": yellow is not None},
        "lighting": {"luma_mean": float(luma.mean()), "luma_sd": float(luma.std()), "valid": True},
        "border_hint": "light"
        if light > 0.60
        else "dark"
        if np.mean(luma[margin > 0] < 75) > 0.65
        else "mixed_or_borderless",
    }


def condition(front, corners):
    rgb = np.asarray(front)
    gray = features._luma(rgb)
    h, w = gray.shape
    d = max(3, round(min(h, w) * 0.018))
    columns = gray[h // 10 : h - h // 10].T
    rows = gray[:, w // 10 : w - w // 10]
    wear = {}
    for side, strip in zip(("left", "right", "top", "bottom"), (columns, columns[::-1], rows, rows[::-1]), strict=True):
        wear[side] = features._edge_wear(strip[:d])
    tips = {}
    for key, img in corners.items():
        patch = features._luma(np.asarray(img))
        white, sharp = features._corner_metrics(patch[:: 1 if key[0] == "t" else -1, :: 1 if key[1] == "l" else -1])
        tips[key] = {"whitening": white, "sharpness": sharp}
    return {"edge_wear": wear, "corner_wear": tips, "edge_valid": True, "corners_valid": True, **appearance(rgb)}


def extract(task):
    root, row = task
    views = {}
    for k, path in row["paths"].items():
        data = (root / path).read_bytes()
        if hashlib.sha256(data).hexdigest() != row["image_hashes"][k]:
            raise ValueError("image checksum " + path)
        with Image.open(io.BytesIO(data)) as im:
            if k in ("front", "back"):
                assert list(im.size) == row["scans"][k]["saved_size"]
            elif im.size != (320, 320):
                raise ValueError("corner dimensions " + path)
            views[k] = im.convert("RGB")
    front, back = views.pop("front"), views.pop("back")
    cv_data = features.extract_features(front, back, views, already_cropped=True)
    if len(cv_data) != 23 or not all(math.isfinite(x) for x in cv_data.values()):
        raise ValueError(row["id"])
    valid = dict.fromkeys(cv_data, True)
    centering = {}
    for k in ("front", "back"):
        ok = cv_data[k + "_centering_conf"] >= features.CENTERING_MIN_CONFIDENCE
        for name in ("lr_ratio", "tb_ratio", "max_offcenter"):
            valid[k + "_" + name] = ok
        valid["psa_centering_cap_" + k] = ok
        centering[k] = {
            "valid": ok,
            "confidence": cv_data[k + "_centering_conf"],
            "worst_ratio": cv_data[k + "_max_offcenter"] if ok else None,
        }
    return {
        **{k: row[k] for k in ("id", "source", "sport", "grade")},
        "features": cv_data,
        "feature_validity": valid,
        "centering": centering,
        "feature_extraction_version": VERSION,
        "condition": condition(front, views),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--follow", action="store_true")
    args = p.parse_args()
    base = args.work / "parts"
    total = sum((n + 255) // 256 for n in TOTAL.values())
    start = time.monotonic()
    with mp.Pool(args.workers) as pool:
        while True:
            pending = []
            ready = 0
            for f in sorted((base / "render").glob("*/*.jsonl")):
                dest = base / "features" / f.parent.name / f.name
                if not dest.exists():
                    pending.append((f, dest))
                else:
                    ready += 1
            if not pending:
                if ready == total or not args.follow:
                    return
                time.sleep(3)
                continue
            for f, dest in pending:
                with f.open() as fh:
                    tasks = [(args.work / "rendered", r) for r in map(json.loads, fh) if not r["reason"]]
                results = pool.map(extract, tasks, chunksize=2)
                dest.parent.mkdir(exist_ok=True, parents=True)
                tmp = dest.with_suffix(".new")
                with tmp.open("w") as out:
                    for r in results:
                        print(json.dumps(r, sort_keys=True, separators=(",", ":"), allow_nan=False), file=out)
                os.replace(tmp, dest)
                ready += 1
                print(ready, total, f.parent.name, f.name, len(results), round(time.monotonic() - start, 2), flush=True)


if __name__ == "__main__":
    main()
