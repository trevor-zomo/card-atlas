"""Measure each retained face for duplicate screening, print matching and capture reporting."""

from __future__ import annotations

import argparse
import base64
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2 as cv
import numpy as np
from v6_sources import read, save

cv.setNumThreads(1)


def signature(folder, r):
    result = dict(id=r["id"], thumbs={}, chroma={}, quality={}, image_hashes=r["image_hashes"])
    for k in ("front", "back"):
        data = (folder / r["paths"][k]).read_bytes()
        if hashlib.sha256(data).hexdigest() != r["image_hashes"][k]:
            raise ValueError("stale photo")
        face = cv.imdecode(np.frombuffer(data, np.uint8), cv.IMREAD_REDUCED_COLOR_8)
        if face.shape[0] < face.shape[1]:
            face = cv.rotate(face, cv.ROTATE_90_COUNTERCLOCKWISE)
        small = cv.resize(face, (20, 28), interpolation=cv.INTER_AREA)
        lab = cv.cvtColor(small, cv.COLOR_BGR2LAB)[1:-1, 1:-1, 1:]
        result["chroma"][k] = base64.b64encode(lab.tobytes()).decode()
        gray = cv.cvtColor(face, cv.COLOR_BGR2GRAY)
        thumb = cv.resize(gray, (32, 32), interpolation=cv.INTER_AREA)
        result["thumbs"][k] = base64.b64encode(thumb.tobytes()).decode()
        fixed = cv.resize(gray, (112, 156), interpolation=cv.INTER_AREA)
        # This discontinuity measure is a proxy, affected by content and resizing.
        block = []
        for plane in (fixed, fixed.T):
            diff = np.abs(np.diff(plane.astype(np.int16), axis=1))
            block.append(float(diff[:, 7::8].mean() - diff.mean()))
        result["quality"][k] = {
            "luma": round(float(fixed.mean()), 3),
            "contrast": round(float(fixed.std()), 3),
            "laplacian_variance": round(float(cv.Laplacian(fixed, cv.CV_32F).var()), 3),
            "block_boundary_delta": round(sum(block) / 2, 4),
            "jpeg_bytes": len(data),
        }
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("work", type=Path)
    p.add_argument("--parent", type=Path)
    p.add_argument("--count", type=int)
    args = p.parse_args()
    with ThreadPoolExecutor(10) as pool:
        if args.parent:
            rs = read(args.parent / "manifest.jsonl")
            out = args.work / "original_signatures.jsonl"
            save(out, pool.map(lambda r: signature(args.parent, r), rs))
            print("originals", out)
            return
        while True:
            files = sorted((args.work / "processed").glob("*/*.jsonl"))
            if len(files) > args.count:
                raise ValueError("too many result shards")
            for f in files:
                dest = args.work / "signatures" / f.parent.name / f.name
                if dest.exists():
                    continue
                save(
                    dest,
                    pool.map(lambda r: signature(args.work / "rendered", r), (r for r in read(f) if not r["reason"])),
                )
            if len(files) == args.count:
                return
            time.sleep(4)


if __name__ == "__main__":
    main()
