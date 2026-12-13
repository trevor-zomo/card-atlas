"""Generate one shuffled, weighted sequence of row indices for the v6 training manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from itertools import accumulate
from pathlib import Path


def epoch(rows, number, seed=6226):
    """Systematic sampling keeps draws per record and per known design bounded."""
    rng = random.Random(f"psa-v6:{seed}:{number}")
    if not rows or any(r["split"] != "train" or not 0 < r["sample_weight"] <= 12 for r in rows):
        raise ValueError("requires weighted training rows only")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("non-unique training records")
    # Keep each design contiguous along the sampling axis. Re-randomize
    # design order, within-design order, offset and draw order every epoch.
    order = list(range(len(rows)))
    rng.shuffle(order)

    def block(i):
        key = rows[i]["card_design_id"] or rows[i]["id"]
        return hashlib.sha256(f"{seed}/{number}/{key}".encode()).digest()

    order.sort(key=block)
    mass = list(accumulate(rows[i]["sample_weight"] for i in order))
    step = mass[-1] / len(rows)
    start = rng.random()
    idx = 0
    draws = []
    for j in range(len(rows)):
        point = (start + j) * step
        while mass[idx] <= point and idx < len(rows) - 1:
            idx += 1
        draws.append(order[idx])
    rng.shuffle(draws)
    for i in draws:
        yield {"train_index": i, "id": rows[i]["id"]}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", type=Path)
    p.add_argument("--epoch", type=int, required=True)
    p.add_argument("--seed", type=int, default=6226)
    a = p.parse_args()
    with a.manifest.open() as f:
        for row in epoch(list(map(json.loads, f)), a.epoch, a.seed):
            print(json.dumps(row, separators=(",", ":"), sort_keys=True))
