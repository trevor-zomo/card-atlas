"""Decode, verify and remeasure every successfully re-extracted six-view example."""

from __future__ import annotations

import argparse
import time
from multiprocessing import Pool
from pathlib import Path

from v6_remeasure import compute
from v6_sources import read, save


def shards(work):
    for name in ("archive", "fc"):
        total = sum(1 for _ in read(work / "refine" / (name + ".jsonl")))
        for n in range(0, total, 128):
            yield Path(name) / f"{n // 128:05d}.jsonl", min(128, total - n)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--follow", action="store_true")
    a = p.parse_args()
    files = list(shards(a.work))
    with Pool(a.workers) as pool:
        while True:
            count = 0
            for rel, n in files:
                source = a.work / "refine" / rel
                dest = a.work / "refine_features" / rel
                if dest.exists():
                    count += 1
                    continue
                if not source.exists() and a.follow:
                    continue
                rows = list(read(source))
                if len(rows) != n:
                    raise ValueError(rel)
                jobs = [(a.work / "refined", r) for r in rows if not r["reason"]]
                save(dest, pool.map(compute, jobs, chunksize=2))
                count += 1
                print(count, len(files), rel, len(jobs), flush=True)
            if count == len(files):
                return
            time.sleep(2)


if __name__ == "__main__":
    main()
