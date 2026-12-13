"""Use v7 training weights in PyTorch without replacement draws on top of the schedule."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict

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
        # Reserve cross-source comparisons in matched directions *after* sampling.
        # The two DINO trials run this same planner, including the zero-loss control.
        selected = []
        waiting = defaultdict(list)
        neighbours = defaultdict(set)
        for a, b in options:
            neighbours[a].add(b)
            neighbours[b].add(a)
            if not counts[a] or not counts[b] or len(selected) >= budget:
                continue
            x, y = self.records[a], self.records[b]
            lo, hi = x.get("source"), y.get("source")
            if lo != hi:
                if len(selected) + 2 > budget:
                    continue
                key = (lo, hi, x["grade"], y["grade"])
                reverse = waiting[hi, lo, x["grade"], y["grade"]]
                while reverse and not all(counts[i] for i in reverse[-1]):
                    reverse.pop()
                if not reverse:
                    waiting[key].append((a, b))
                    continue
                c, d = reverse.pop()
                counts[c] -= 1
                counts[d] -= 1
                selected.append((c, d))
            counts[a] -= 1
            counts[b] -= 1
            selected.append((a, b))

        # Additional eligible neighbours in one batch would enter the loss as well.
        # Refuse them when packing a second pair or a single into an occupied batch.
        def fits(item, batch):
            return item not in batch and neighbours.get(item, set()).isdisjoint(batch)

        for _ in range(12):
            pending = selected.copy()
            rng.shuffle(pending)
            batches = [[] for _ in sizes]
            order = list(range(n))
            for _ in range(max(sizes) // 2):
                rng.shuffle(order)
                for j in order:
                    if not pending:
                        break
                    if len(batches[j]) + 2 <= sizes[j] and all(fits(x, batches[j]) for x in pending[-1]):
                        batches[j].extend(pending.pop())
            if pending:
                continue
            singles = list(counts.elements())
            rng.shuffle(singles)
            for j in order:
                batch = batches[j]
                while len(batch) < sizes[j]:
                    # Draw from the tail, looking farther only for a collision.
                    pos = next((k for k in range(len(singles) - 1, -1, -1) if fits(singles[k], batch)), None)
                    if pos is None:
                        break
                    batch.append(singles.pop(pos))
                if len(batch) != sizes[j]:
                    break
                rng.shuffle(batch)
            if not singles and all(len(b) == k for b, k in zip(batches, sizes, strict=True)):
                return batches
        raise ValueError("Cannot pack the v7 draws without unintended comparisons or within-batch repeats")

    def __iter__(self):
        return iter(self.global_batches()[self.rank :: self.world])
