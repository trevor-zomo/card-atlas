"""Rebuild image previews for rejected geometry and verify the new catalog on Spark."""

import argparse
import json
import multiprocessing as mp
import time
from collections import Counter
from pathlib import Path

import cv2 as cv
import numpy as np
import v6_sources as src
import v6_verify
from PIL import Image
from v6_sources import SIDES, read, save

WORK = Path("build/v7")
src.WORK = WORK


def refresh(r):
    faces = []
    for side in SIDES:
        info = r["scans"][side]
        with Image.open(r["original_image_paths"][side]) as im:
            w, h = im.size
            im.draft("RGB", (round(w * 1050 / max(w, h)), round(h * 1050 / max(w, h))))
            a = np.asarray(im.convert("RGB"))
        ratio = 1100 / max(a.shape[:2])
        a = cv.resize(a, None, fx=ratio, fy=ratio)
        h, w = a.shape[:2]
        u, v, x, y = [round(k * bound) for k, bound in zip(info["frame"], (w, h, w, h), strict=True)]
        faces.append(cv.resize(np.rot90(a[v:y, u:x], info["turns"]), (660, 1100)))
    path = src.cache(r["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv.imwrite(str(path), cv.cvtColor(np.hstack(faces), cv.COLOR_RGB2BGR), [cv.IMWRITE_JPEG_QUALITY, 93]):
        raise RuntimeError("preview write")
    return True


def verify(row):
    if not all(Path(p).is_file() for p in row["original_image_paths"].values()):
        return dict(row, reason="catalog_photo_unavailable")
    return v6_verify.verify(src.inspect((row, {})))


def run(name, workers):
    records = list(read(WORK / (name + ".jsonl")))
    with mp.Pool(workers) as pool:
        for j in range(0, len(records), 96):
            path = WORK / "verified" / name / f"{j // 96:04}.jsonl"
            if path.exists():
                continue
            batch = records[j : j + 96]
            if name == "recovery":
                pool.map(refresh, batch, chunksize=2)
                for r in batch:
                    r["reason"] = None
                    for info in r["scans"].values():
                        for key in ("clip_scores", "removed_outside_paper", "residual_clip_scores"):
                            info.pop(key, None)
            else:
                marker = WORK / "download" / path.name
                while not marker.exists():
                    time.sleep(2)
                if len(list(read(marker))) != 2 * len(batch):
                    raise ValueError(marker)
                batch = pool.map(verify, batch, chunksize=2)
            save(path, batch)
            print(name, j + len(batch), len(records), json.dumps(Counter(str(r["reason"]) for r in batch)), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", choices=("recovery", "new_catalog"))
    p.add_argument("--workers", type=int, default=11)
    args = p.parse_args()
    run(args.source, args.workers)
