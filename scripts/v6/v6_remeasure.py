"""Run the normal image and centering checks on additionally recovered views."""

import argparse
from multiprocessing import Pool
from pathlib import Path

from v6_features import extract
from v6_measure import task
from v6_sources import read, save


def compute(args):
    return dict(features=extract(args), measurement=task(args)["centering"], image_hashes=args[1]["image_hashes"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--workers", type=int, default=6)
    a = p.parse_args()
    rescue = a.work / "rescue"
    jobs = [(a.work / "rendered", r) for s in ("rea", "fc") for r in read(rescue / (s + ".jsonl")) if not r["reason"]]
    with Pool(a.workers) as pool:
        outputs = pool.map(compute, jobs, chunksize=3)
    save(rescue / "measurements.jsonl", outputs)
    print("verified extra views", len(outputs) * 6)


if __name__ == "__main__":
    main()
