"""Prefetch canonical raw transaction data for the archived Arweave photos."""

import argparse
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import fetch_cc
from v6_sources import SIDES, read
from v7_catalog import CAT, WORK


def copy(item):
    cid, side, url = item
    basename = cid + "_" + side + ".jpg"
    path = WORK / "cc_originals" / basename
    if path.exists():
        return "existing"
    result = fetch_cc.download((cid, side, url.replace("arweave.net/", "arweave.net/raw/")))
    alternate = fetch_cc.CACHE / basename
    if alternate.exists():
        try:
            os.link(alternate, path)
        except FileExistsError:
            pass
        alternate.unlink()
    return result[2]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--reverse", action="store_true")
    args = p.parse_args()
    fetch_cc.CACHE = WORK / ("arweave_reverse" if args.reverse else "arweave")
    fetch_cc.CACHE.mkdir(exist_ok=True)
    catalog = {r["id"]: r for r in read(CAT)}
    jobs = []
    for r in read(WORK / "new_catalog.jsonl"):
        i = r["source_record_id"]
        for v in SIDES:
            link = catalog[i][v + "Image"]
            if re.fullmatch(r"https://arweave\.net/[A-Za-z0-9_-]{43}", link):
                jobs.append((i, v, link))
    if args.reverse:
        jobs.reverse()
    with ThreadPoolExecutor(6 if args.reverse else 8) as pool:
        count = Counter()
        for k, res in enumerate(pool.map(copy, jobs), 1):
            count.update([res])
            if k % 100 == 0 or k == len(jobs):
                print(k, len(jobs), count.most_common(3), flush=True)
