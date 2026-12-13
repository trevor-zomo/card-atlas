"""Retry only inconclusive reads, missing photos and paper geometry from the new inventory."""

import argparse
import multiprocessing as mp
import time
from collections import Counter

import v7_lines
import v7_stock
from v6_sources import read, save
from v7_prepare import WORK, verify
from v7_render import build
from v7_retry import recheck

BARCODE = {"ambiguous_grade_glyph", "unverified_front_certificate", "unverified_back_certificate"}
PAPER = {
    "nonparallel_paper",
    "weak_paper_transition",
    "unusual_paper_aspect",
    "weak_paper_line",
    "independent_dimensions_disagree",
    "paper_out_of_bounds",
}


def retry(r):
    if r["reason"] == "catalog_photo_unavailable":
        r = build(verify(dict(r, reason=None)))
    if r["reason"] in BARCODE and r.get("scans"):
        r = recheck(dict(r, recheck=r["reason"], reason=None))
    if not r["reason"]:
        return r
    if r["reason"] in PAPER:
        return v7_stock.recover(r) or v7_lines.recover(r)
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args()
    c = Counter()
    with mp.Pool(args.workers) as pool:
        for j in range(100):
            path = WORK / "processed/new_catalog" / f"{j:04}.jsonl"
            out = WORK / "processed/catalog_retry" / path.name
            if out.exists():
                continue
            while not path.is_file():
                time.sleep(3)
            failed = [r for r in read(path) if r["reason"]]
            results = [r for r in pool.map(retry, failed) if r]
            save(out, results)
            c.update(r.get("crop_method", "primary") for r in results)
            print(j + 1, sum(c.values()), dict(c), flush=True)


if __name__ == "__main__":
    main()
