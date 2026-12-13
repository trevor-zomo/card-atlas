"""Check both certificate reads and match front artwork identity to text on the original holder."""

from __future__ import annotations

import argparse
import multiprocessing as mp
import re
import time
import unicodedata
from collections import Counter

import cv2 as cv
import numpy as np
from card_ladder_index import extract_card_num, extract_subject_tokens
from v6_grade import TEMPLATES, printed
from v6_sources import ARCHIVES, DATA, WORK, cache, read, save

IGNORE = set(
    """psa ex vg nm good mint rookies rookie baseball basketball topps bowman goudey fleer leaf hockey
football card cards trading tobacco soccer white border grade graded back front black red blue green
high number upper deck silver gold prism prizm refractor series edition common original authentic auto
chrome heritage highlights team only highest pop sale centered scarce rookie sport sports rare one hof
no with the and collection print very classic gray variation stars vintage finest panini autograph""".split()
)
QUAL = re.compile(r"(?:^|[ (])(?:OC|MK|ST|PD|OF|MC|Q)\s*\)?\s*$|(?:^|\s)(?:\d[.,]5|AUTHENTIC|ALTERED)\s*$", re.I)
API = None
REF = None


def tokens(s):
    normalized = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return set(re.findall(r"[a-z]{3,}", normalized.replace("'", ""))) - IGNORE


def identity(row, text):
    title = row["item_name"]
    actual = extract_card_num(text)
    expected = extract_card_num(title)

    def clean(v):
        return re.sub(r"[^A-Z0-9]", "", v.upper()).lstrip("0")

    observed = clean(actual)
    given = clean(expected)
    if observed and given and observed != given:
        return "card_number_disagrees"
    if QUAL.search(text):
        return "possible_qualifier"
    # OCR identity is checked on name tokens or an explicit printed card number and year.
    shared = tokens(text) & tokens(title)
    hints = extract_subject_tokens(title)
    if shared & hints or (given and observed == given and str(row["year"]) in text and row["year"]):
        return None
    if len(shared) >= 2:
        return None
    return "subject_not_confirmed"


def verify(r):
    global API, REF
    if r["reason"]:
        return r
    im = cv.imread(str(cache(r["id"])))
    if im is None:
        raise RuntimeError("missing preview " + r["id"])
    if REF is None:
        REF = np.load(TEMPLATES)
    result = printed(im[:, :660], REF)
    if not result or result["similarity"] < 0.59 or result["margin"] < 0.045:
        return dict(r, reason="ambiguous_grade_glyph")
    r["label_read"] = result
    if result["grade"] != r["grade"]:
        return dict(r, reason="printed_grade_disagrees")
    if r["psa_cert"] != result["serial"]:
        return dict(r, reason="serial_text_disagrees")
    if not r["scans"]["back"]["codes"]:
        return dict(r, reason="unverified_back_certificate")
    if API is None:
        import tesserocr

        API = tesserocr.PyTessBaseAPI(path=str(WORK / "scripts"), psm=6)
    x, y, w, h = result["bounds"]
    crop = cv.cvtColor(im[y + 3 : y + int(h * 0.748), x + 3 : x + w - 3], cv.COLOR_BGR2GRAY)
    API.SetImageBytes(crop.tobytes(), crop.shape[1], crop.shape[0], 1, crop.shape[1])
    r["printed_title"] = API.GetUTF8Text().strip()
    r["reason"] = identity(r, r["printed_title"])
    return r


def follow(src, stage, previous, worker, workers, wait):
    dest = WORK / "parts" / stage / src
    dest.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    total = sum(1 for _ in read(DATA / ARCHIVES[src] / "manifest.jsonl"))
    counts = Counter()
    with mp.Pool(workers) as pool:
        for j in range(0, total, 256):
            file = dest / f"{j // 256:05d}.jsonl"
            if file.exists():
                continue
            source = WORK / "parts" / previous / src / file.name
            while not source.exists():
                if not wait:
                    raise FileNotFoundError(source)
                time.sleep(1)
            rows = list(read(source))
            if len(rows) != min(256, total - j):
                raise ValueError(str(source))
            results = pool.map(worker, rows, chunksize=2)
            save(file, results)
            counts.update(r.get("reason") or "ok" for r in results)
            print(stage, src, j + len(rows), total, round(time.monotonic() - start, 1), dict(counts), flush=True)


def run(stage, previous, worker):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", choices=ARCHIVES)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--wait", action="store_true")
    args = parser.parse_args()
    for src in args.sources:
        follow(src, stage, previous, worker, args.workers, args.wait)


if __name__ == "__main__":
    run("checked", "inventory", verify)
