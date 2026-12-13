#!/usr/bin/env python3
"""Read the six training views, emitting one ordered JSON record per manifest row to stdout.

Run from the dataset directory. The checksum mode allows verification of an additional
replica without decoding again. No dataset files are written. Thumbnails in the full
scan are small grayscale fingerprints for comparing the two faces of possible repeats.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import multiprocessing
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

VIEWS = ("front", "back", "tl", "tr", "bl", "br")


def inspect_card(work):
    row, checksum_only = work
    record = {"id": row["id"], "sha256": {}, "errors": {}}
    front = None
    for key in VIEWS:
        try:
            path = Path(row["paths"][key])
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("expected a dataset-relative path")
            data = path.read_bytes()
            record["sha256"][key] = hashlib.sha256(data).hexdigest()
            if checksum_only:
                continue
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                gray = image.convert("L")
                thumb = gray.resize((24, 24), Image.Resampling.BOX)
                info = {"size": image.size, "sd": round(ImageStat.Stat(thumb).stddev[0], 2)}
                record[key] = info
                if key in ("front", "back"):
                    info["thumb"] = base64.b64encode(thumb.tobytes()).decode()
                elif front is not None:
                    # Native loupes are taken before JPEG encoding and full-face resizing.
                    # Compare at low resolution to tolerate rounding and compression.
                    w, h = front.size
                    side = max(1, round(min(w, h) * 0.22))
                    x = 0 if key[1] == "l" else w - side
                    y = 0 if key[0] == "t" else h - side
                    patch = front.crop((x, y, x + side, y + side)).resize(thumb.size, Image.Resampling.BOX)
                    info["mad"] = round(ImageStat.Stat(ImageChops.difference(patch, thumb)).mean[0], 2)
                if key == "front":
                    front = gray
        except (OSError, KeyError, ValueError, TypeError, Image.DecompressionBombError) as exc:
            record["errors"][key] = str(exc)
    return json.dumps(record, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--checksum-only", action="store_true")
    args = parser.parse_args()
    with Path("manifest.jsonl").open() as rows, multiprocessing.Pool(args.workers) as pool:
        tasks = ((json.loads(line), args.checksum_only) for line in rows if line.strip())
        for result in pool.imap(inspect_card, tasks, chunksize=32):
            print(result)


if __name__ == "__main__":
    main()
