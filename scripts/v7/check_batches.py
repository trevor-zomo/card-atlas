"""Replay the actual training comparisons. Requires only the training manifests."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import combinations
from pathlib import Path

from v7.v7_batches import TrainingBatches
from v7.v7_sampler import draw


def replay(root: Path, epochs=8):
    def read(name):
        with (root / name).open() as stream:
            return [json.loads(line) for line in stream]

    rows = read("train.jsonl")
    index = {row["id"]: i for i, row in enumerate(rows)}
    pairs = sorted((index[row["low_id"]], index[row["high_id"]]) for row in read("same_card_pairs_train.jsonl"))
    allowed = set(pairs)
    usage = Counter()
    participants = Counter()
    comparisons = []
    directions = Counter()
    for epoch in range(1, epochs + 1):
        plan = TrainingBatches(rows, 4, 2, 0, pairs=pairs, pair_ratio=0.25)
        plan.set_epoch(epoch)
        batches = plan.global_batches()
        if Counter(i for batch in batches for i in batch) != Counter(draw(rows, epoch - 1)):
            raise ValueError("Pair packing changed the training draws")
        counts = Counter()
        for batch in batches:
            if len(batch) != len(set(batch)):
                raise ValueError("Repeated card within a batch")
            for i, j in combinations(batch, 2):
                a, b = sorted((i, j), key=lambda k: rows[k]["grade"])
                if (a, b) in allowed:
                    x, y = rows[a], rows[b]
                    usage[a, b] += 1
                    participants.update((a, b))
                    counts[x["source"], y["source"], x["grade"], y["grade"]] += 1
        if not counts or any(counts[x, y, g, h] != counts[y, x, g, h] for x, y, g, h in counts):
            raise ValueError(f"Missing or imbalanced comparisons in epoch {epoch}")
        comparisons.append(sum(counts.values()))
        directions.update(counts)
    return dict(comparisons=comparisons, distinct_pairs=len(usage), max_pair_use=max(usage.values()),
                distinct_cards=len(participants), max_card_use=max(participants.values()),
                directions=[[*key, n] for key, n in sorted(directions.items())])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    print(json.dumps(replay(parser.parse_args().dataset), indent=2))
