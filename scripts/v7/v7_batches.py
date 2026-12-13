"""Use v7 training weights in PyTorch without replacement draws on top of the schedule."""

from __future__ import annotations

import math
import random
from collections import Counter

from .v7_sampler import draw


class TrainingBatches:
    """Shard one deterministic global schedule. Keep all draws, even with uneven final batches."""

    def __init__(self, records, batch_size, num_replicas=1, rank=0, pairs=(), pair_ratio=0.25):
        if not 0 <= rank < num_replicas or batch_size < 1 or not 0 <= pair_ratio <= 1:
            raise ValueError("invalid batch or sharding configuration")
        if any(r.get("dataset_version") != "v7" or r.get("split") != "train" for r in records):
            raise ValueError("v7 training records required")
        self.records = records
        self.world = num_replicas
        self.rank = rank
        self.steps = math.ceil(len(records) / (num_replicas * batch_size))
        if not self.steps or len(records) < self.steps * self.world:
            raise ValueError("too few examples to shard without padding")
        self.number = 0
        self.pairs = list(pairs)
        self.pair_ratio = pair_ratio
        for a, b in self.pairs:
            if not (0 <= a < len(records) and 0 <= b < len(records) and records[a]["grade"] < records[b]["grade"]):
                raise ValueError("invalid pair indices")

    def set_epoch(self, epoch):
        # Both project trainers count from 1. The persisted schedule starts at 000.
        if epoch < 1:
            raise ValueError("trainer epochs start at one")
        self.number = epoch - 1

    def __len__(self):
        return self.steps

    def global_batches(self):
        indices = draw(self.records, self.number)
        n = self.steps * self.world
        size, remainder = divmod(len(indices), n)
        sizes = [size + int(i < remainder) for i in range(n)]
        if not self.pairs or not self.pair_ratio:
            pos = 0
            batches = []
            for k in sizes:
                batches.append(indices[pos : pos + k])
                pos += k
            return batches
        rng = random.Random(f"v7/pairs/{self.number}")
        options = list(self.pairs)
        rng.shuffle(options)
        options.sort(key=lambda p: self.records[p[1]]["grade"] - self.records[p[0]]["grade"])
        budget = min(round(len(indices) * self.pair_ratio / 2), sum(k // 2 for k in sizes))
        counts = Counter(indices)
        selected = []
        for a, b in options:
            if len(selected) >= budget:
                break
            if counts[a] and counts[b]:
                counts[a] -= 1
                counts[b] -= 1
                selected.append((a, b))
        # Spread matches across ranks and batches. Never increase an item's multiplicity.
        rng.shuffle(selected)
        batches = [[] for _ in sizes]
        order = list(range(n))
        for _ in range(max(sizes) // 2):
            if not selected:
                break
            rng.shuffle(order)
            for j in order:
                if selected and len(batches[j]) + 2 <= sizes[j]:
                    batches[j].extend(selected.pop())
        singles = list(counts.elements())
        rng.shuffle(singles)
        for k, batch in zip(sizes, batches, strict=True):
            batch.extend(singles.pop() for _ in range(k - len(batch)))
            rng.shuffle(batch)
        if selected or singles:
            raise RuntimeError("unconsumed training draws")
        return batches

    def __iter__(self):
        return iter(self.global_batches()[self.rank :: self.world])
