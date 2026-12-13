#!/usr/bin/env python3
"""Recover candidate certificate numbers from original slab headers for a private audit.

Requires Pillow and zxing-cpp (tested with 3.2.2). Pass the training manifest.
Use --side crops to check for codes in finished inputs and --side landscape to
test each landscape face independently. Output is JSONL on stdout. Never merge
these numbers into training features or overwrite source metadata. Review disagreements,
multiple reads and any duplicates before changing the dataset.
"""

from __future__ import annotations

import argparse
import io
import json
import multiprocessing
import re
from pathlib import Path

import numpy as np
import zxingcpp
from build_v2_multisource_dataset import trim_uniform_margin
from PIL import Image, ImageChops, ImageStat

SOURCES = {"rea": "external/rea", "hs": "external/huggins_and_scott", "fc": "fanatics_collect"}
CERT = re.compile(r"(?:https?://(?:www\.)?psacard\.com/cert/)?([0-9]{7,10})(?:/psa)?/?", re.I)


def tasks(manifest, side):
    with manifest.open() as rows:
        if side == "crops":
            for row in map(json.loads, rows):
                yield row["id"], {k: manifest.parent / row["paths"][k] for k in ("front", "back")}
            return
        wanted = {}
        for row in map(json.loads, rows):
            if row["source"] not in SOURCES:
                continue
            paths = {k: manifest.parent / row["paths"][k] for k in ("front", "back")}
            if side == "landscape":
                with Image.open(paths["front"]) as im:
                    if im.width <= im.height:
                        continue
            wanted[row["id"]] = paths
    for source, folder in SOURCES.items():
        if not any(cid.startswith(source + "_") for cid in wanted):
            continue
        base = manifest.parent.parent / folder
        with (base / "manifest.jsonl").open() as rows:
            for row in map(json.loads, rows):
                cid = row["id"] if source != "fc" else "fc_" + row["id"]
                if cid not in wanted:
                    continue
                if side == "landscape":
                    paths = {k: base / (row[k]["path"] if source == "fc" else row["paths"][k]) for k in wanted[cid]}
                    yield cid, paths, wanted[cid]
                else:
                    path = row[side]["path"] if source == "fc" else row["paths"][side]
                    yield cid, base / path


def decode(image, rotate):
    for code in zxingcpp.read_barcodes(
        image, formats=(zxingcpp.ITF, zxingcpp.Code128, zxingcpp.QRCode), try_rotate=rotate, try_invert=False
    ):
        match = CERT.fullmatch(code.text)
        if match and int(match[1]) > 0:
            yield str(code.format), match[1]
        elif code.format == zxingcpp.QRCode:
            yield str(code.format), "-"


def read_crops(task):
    cid, paths = task
    result = {"id": cid, "codes": {}}
    for side, path in paths.items():
        try:
            with Image.open(path) as im:
                im.draft("L", im.size)
                found = list(decode(im.convert("L"), rotate=True))
                if found:
                    result["codes"][side] = found
        except (OSError, ValueError, RuntimeError) as exc:
            result["error"] = str(exc)
    return json.dumps(result)


def read_header(task):
    cid, path = task
    result = {"id": cid, "codes": []}
    try:
        with Image.open(path) as raw:
            w, h = raw.size
            divisor = 2 if max(w, h) > 3300 else 1
            raw.draft("L", (w // divisor, h // divisor))
            gray = raw.convert("L")
        if w > h:
            gray = gray.transpose(Image.Transpose.ROTATE_90)
        width, height = gray.size
        depth = round(height * 0.27)
        strips = [gray.crop((0, 0, width, depth))]
        if w > h:
            strips.append(gray.crop((0, height - depth, width, height)).transpose(Image.Transpose.ROTATE_180))
        result["codes"] = sorted({c for strip in strips for _, c in decode(strip, rotate=False) if c != "-"})
    except (OSError, ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
    return json.dumps(result)


def check_orientation(original, saved, trim_bottom):
    """Test the two v5 crop windows against the saved face when a header can be located."""
    with Image.open(original) as im:
        gray = Image.fromarray(trim_uniform_margin(np.asarray(im.convert("RGB")))).convert("L")
    with Image.open(saved) as im:
        target = im.convert("L").resize((48, 36))
        size = im.size
    w, h = gray.size
    if w < h:
        return {}

    def numbers(image):
        return sorted({c.lstrip("0") for _, c in decode(image, rotate=True) if c != "-"})

    depth = round(w * 0.23)
    codes = [numbers(gray.crop((x, 0, x + depth, h))) for x in (0, w - depth)]
    result = {"codes": codes}
    if bool(codes[0]) == bool(codes[1]):
        return result
    side = int(bool(codes[1]))

    def proposal(label_on_right):
        x0, x1 = (0.065, 0.75) if label_on_right else (0.25, 0.935)
        card = gray.crop((int(w * x0), int(h * 0.095), int(w * x1), int(h * 0.905)))
        return card.crop((0, 0, card.width, int(card.height * 0.95))) if trim_bottom else card

    def difference(position):
        diff = ImageChops.difference(proposal(position).resize(target.size), target)
        return round(ImageStat.Stat(diff).mean[0], 2)

    intended, other = difference(side), difference(1 - side)
    result.update(side=side, mad=[intended, other])
    # Only propose a change when the saved image closely matches the wrong window.
    # Re-encode in grayscale for a second barcode check, without publishing any crops.
    if other < 3 and intended > other + 5:
        buf = io.BytesIO()
        proposal(side).resize(size, Image.Resampling.LANCZOS).save(buf, "JPEG", quality=92)
        buf.seek(0)
        with Image.open(buf) as proposed:
            result["new_codes"] = numbers(proposed)
    return result


def read_landscape(task):
    cid, raw, saved = task
    result = {"id": cid}
    try:
        for side in ("front", "back"):
            result[side] = check_orientation(raw[side], saved[side], cid.startswith("hs_") and side == "front")
    except (OSError, ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
    return json.dumps(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--side", choices=("front", "back", "crops", "landscape"), default="front")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    with multiprocessing.Pool(args.workers) as pool:
        worker = {"crops": read_crops, "landscape": read_landscape}.get(args.side, read_header)
        for line in pool.imap(worker, tasks(args.manifest, args.side), chunksize=12):
            print(line)


if __name__ == "__main__":
    main()
