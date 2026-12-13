"""Frozen v6 input inventory and raw slab screening. Run from the card-grading data root."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import multiprocessing as mp
import os
import re
import time
from collections import Counter
from pathlib import Path

import cv2 as cv
import numpy as np
from build_v2_multisource_dataset import (
    has_disqualifying_grade_text,
    has_disqualifying_text,
    infer_sport,
    make_cid,
    parse_whole_grade,
    parse_year,
)
from PIL import Image
from slab_crop import _label_end

WORK = Path("build/v6")
DATA = Path("datasets")
ARCHIVES = {"fc": "fanatics_collect", "rea": "external/rea", "hs": "external/huggins_and_scott", "cc": "all_sports_psa"}
SIDES = ("front", "back")
GRADE = re.compile(
    r"\bPSA\s+(?:(?:POOR|PR|GOOD|GD|VG[-/]?EX|VGEX|VG|EX[-/]?MT|EXMT|EX|"
    r"NM[-/]?MT|NMMT|NM|MINT|MT|GEM[\s-]?MINT|GEM[\s-]?MT|GEM)\s+)?"
    r"(10|[1-9])(?![.\d+]|s\b)",
    re.I,
)
EXCLUDE = re.compile(
    r"^\s*\(\d+\)|\b(?:collection|group(?:ing)?|cards|singles|set|lot|run)\s*\(\d+|"
    r"\b(?:trio|pair|both PSA|all PSA|each PSA|graded set|wax pack|rack pack|cello pack|uncut sheet|"
    r"unopened|tickets?|stubs?|complete set|lot of|group of|box of|wax box|packs?|non[- ]?sport|"
    r"psa/dna|reholder only|proof sheet|program|postcard lot|comic book|signed|ungraded)\b",
    re.I,
)
NUMBER = re.compile(r"(?:https?://(?:www\.)?psacard\.com/cert/)?([0-9]{7,10})(?:/psa)?/?", re.I)
cv.setNumThreads(1)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def read(path):
    with open(path, encoding="utf-8") as file:
        for line in file:
            yield json.loads(line)


def save(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".new")
    with tmp.open("w") as out:
        for row in rows:
            print(json.dumps(row, separators=(",", ":"), sort_keys=True), file=out)
    os.replace(tmp, path)


def cert(s):
    raw = str(s or "").strip()
    return raw.lstrip("0") if raw.isdecimal() else ""


def source_rows(src):
    with (WORK / "audit" / "verified_labels.csv").open() as f:
        wrong = {r["row_to_quarantine"] for r in csv.DictReader(f)}
    with (WORK / "audit" / "card_groups.csv").open() as f:
        flags = {r["id"]: r["flags"] for r in csv.DictReader(f) if r["flags"]}
    base = DATA / ARCHIVES[src]
    for r in read(base / "manifest.jsonl"):
        i = make_cid(src, r["id"])
        title = str(r.get("title") or r.get("item_name") or "").strip()
        grade = parse_whole_grade(r.get("grade"))
        reason = None
        if i in wrong:
            reason = "verified_wrong_lot"
        elif not grade:
            reason = "not_whole_grade"
        elif (
            r.get("autographed")
            or has_disqualifying_text(title)
            or has_disqualifying_grade_text(r.get("grade_text", ""))
        ):
            reason = "qualifier_or_signature"
        elif GRADE.findall(title) != [str(grade)]:
            reason = "unconfirmed_title_grade"
        elif EXCLUDE.search(title) or str(r.get("category", "")).lower().startswith("wax"):
            reason = "lot_or_noncard"
        elif any(
            s in flags.get(i, "")
            for s in ("ambiguous_cert", "grade_conflict_", "identical_sides", "possible_lot", "wax")
        ):
            reason = "unresolved_v5_conflict"
        paths = {}
        for k in SIDES:
            if src == "cc":
                paths[k] = str(WORK / "cc_originals" / f"{r['id']}_{k}.jpg")
            else:
                rel = (r.get(k) or {}).get("path") if src == "fc" else r.get("paths", {}).get(k)
                if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
                    reason = reason or "missing_raw_path"
                else:
                    paths[k] = str(base / rel)
        y = parse_year(r.get("year"), title)
        yield dict(
            id=i,
            source=src,
            source_record_id=r["id"],
            grade=grade,
            year=y,
            sport=infer_sport(r.get("category") or r.get("sport"), title, y),
            item_name=title,
            original_image_paths=paths,
            supplied=cert(r.get("psa_cert")),
            reason=reason,
        )


def detect_codes(gray):
    import zxingcpp

    return zxingcpp.read_barcodes(
        gray, formats=(zxingcpp.ITF, zxingcpp.Code128, zxingcpp.QRCode), try_rotate=True, try_invert=False
    )


def codes(gray):
    return {cert(m[1]) for c in detect_codes(gray) if (m := NUMBER.fullmatch(c.text)) and cert(m[1])}


def cache(i):
    return WORK / "previews" / i.split("_")[0] / digest(i)[:2] / (i + ".jpg")


def preview(path, previous):
    with Image.open(path) as im:
        if im.getexif().get(274, 1) != 1:
            raise ValueError("exif_review")
        w, h = im.size
        if min(w, h) < 320 or max(w, h) > 14500:
            raise ValueError("raw_dimensions")
        if min(w, h) / max(w, h) < 0.47:
            raise ValueError("raw_aspect")
        im.draft("RGB", (round(w * 1050 / max(w, h)), round(h * 1050 / max(w, h))))
        a = np.asarray(im.convert("RGB"))
    scale = 1100 / max(a.shape[:2])
    a = cv.resize(a, None, fx=scale, fy=scale, interpolation=cv.INTER_LINEAR)
    h, w = a.shape[:2]
    corners = a[[2, 2, -3, -3], [2, -3, 2, -3]].astype(np.float32)
    level = np.median(corners, axis=0)
    x, y, ww, hh = 0, 0, w, h
    if corners.std(axis=0).max() < 15 and (min(level) > 235 or max(level) < 15):
        x, y, ww, hh = cv.boundingRect(cv.bitwise_not(cv.inRange(a, level - 20, level + 20)))
        if ww < 0.4 * w or hh < 0.4 * h:
            raise ValueError("empty_frame")
        a = a[y : y + hh, x : x + ww]
    if not 0.515 <= min(ww, hh) / max(ww, hh) <= 0.675:
        raise ValueError("unsupported_holder")
    # Both ends are checked on landscape images, even when the other face is clear.
    k = 1 if ww > hh else 0
    a = np.ascontiguousarray(np.rot90(a, k))
    gray = cv.cvtColor(a, cv.COLOR_RGB2GRAY)
    top = codes(gray[:260])
    bottom = codes(gray[-260:]) if k or not top else set()
    if top and bottom:
        raise ValueError("multiple_headers")
    if not top and not bottom:
        end = _label_end(a)
        if end is None:
            end = 0 if k == 0 else None
        if end is None:
            raise ValueError("cannot_locate_header")
    else:
        end = 2 if bottom else 0
    if end:
        a = cv.rotate(a, cv.ROTATE_180)
    found = set(previous or []) | top | bottom
    if not found:
        with Image.open(path) as im:
            if max(im.size) > 3300:
                im.draft("L", (im.width // 2, im.height // 2))
            original = np.rot90(np.asarray(im.convert("L")), k + end)
            found = codes(np.ascontiguousarray(original[: round(len(original) * 0.255)]))
    return cv.resize(a, (660, 1100)), dict(
        turns=(k + end) % 4,
        frame=[x / w, y / h, (x + ww) / w, (y + hh) / h],
        codes=sorted(found),
        header_detected=bool(top or bottom),
        ratio=min(ww, hh) / max(ww, hh),
    )


def inspect(task):
    row, previous = task
    i = row["id"]
    if row["reason"]:
        return row
    found = {row["supplied"]} - {""}
    faces = []
    meta = {}
    try:
        for k in SIDES:
            rgb, info = preview(row["original_image_paths"][k], previous.get(k))
            found.update(info["codes"])
            meta[k] = info
            faces.append(rgb)
        row["scans"] = meta
        if len(found) != 1:
            raise ValueError("multiple_certificates" if found else "missing_certificate")
        if not meta["front"]["codes"]:
            raise ValueError("unverified_front_certificate")
        if meta["front"]["turns"] % 2 != meta["back"]["turns"] % 2:
            raise ValueError("inconsistent_holder_orientation")
        row["psa_cert"] = next(iter(found))
        dest = cache(i)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not cv.imwrite(str(dest), cv.cvtColor(np.hstack(faces), cv.COLOR_RGB2BGR), [cv.IMWRITE_JPEG_QUALITY, 93]):
            raise RuntimeError("preview_write")
    except ValueError as e:
        row["reason"] = str(e)
    except (OSError, cv.error) as e:
        row["reason"] = "raw_read_error"
        row["detail"] = str(e)[:125]
    return row


def run_chunks(name, src, rows, fn, workers, chunk=256):
    dest = WORK / "parts" / name / src
    dest.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    counts = Counter()
    with mp.Pool(workers) as pool:
        for j in range(0, len(rows), chunk):
            file = dest / f"{j // chunk:05d}.jsonl"
            if file.exists():
                continue
            results = pool.map(fn, rows[j : j + chunk], chunksize=2)
            save(file, results)
            counts.update(r.get("reason") or "ok" for r in results)
            print(src, j + len(results), len(rows), round(time.monotonic() - start, 1), dict(counts), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", choices=ARCHIVES)
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()
    previous = {}
    for k in SIDES:
        for r in read(WORK / "audit" / f"barcodes_{k}.jsonl"):
            previous.setdefault(r["id"], {})[k] = [cert(x) for x in r["codes"] if cert(x)]
    for src in args.sources:
        rows = sorted(source_rows(src), key=lambda r: digest(r["id"]))
        if len(rows) != len({r["id"] for r in rows}):
            raise ValueError("repeated ID in raw inventory")
        run_chunks("inventory", src, [(r, previous.get(r["id"], {})) for r in rows], inspect, args.workers)


if __name__ == "__main__":
    main()
