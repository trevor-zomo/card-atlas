"""Deterministic eight-epoch training blocks with bounded card and design exposure."""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

SEED = 7227
PHASES = (0, 4, 2, 6, 1, 5, 3, 7)
MIN_WEIGHT = 0.125001


def rare(r):
    return 0 < r["year"] < 1950 and r["grade"] >= 9 or r["year"] >= 1990 and r["grade"] <= 3


def set_group(r):
    if not r.get("set_name") or not r.get("year"):
        return r["id"]
    return f"{r['year']}|{r['sport']}|{r['set_name'].lower()}"


def groups(items):
    _, inv, ct = np.unique(list(items), return_inverse=True, return_counts=True)
    return inv.ravel(), ct


def weights(rows):
    if not rows or any(r["split"] != "train" for r in rows):
        raise ValueError("training rows required")
    n = len(rows)
    grade = np.array([r["grade"] for r in rows])
    cap = np.array([6.0 if rare(r) else 4.0 for r in rows])
    design = groups(r["card_design_id"] or r["id"] for r in rows)
    sets = groups(set_group(r) for r in rows)
    subject = groups(r["subject"] or r["id"] for r in rows)
    age = groups(f"{r['grade']}|{r['era']}" for r in rows)
    joint = groups(f"{r['grade']}|{r['era']}|{r['source']}" for r in rows)
    # Square-root tempering favors rarer cells without assigning their full
    # statistical mass to the few available physical copies.
    w = np.maximum(1, design[1][design[0]] / 8) ** -0.35 * age[1][age[0]] ** -0.22 * joint[1][joint[0]] ** -0.17
    w *= np.where(cap == 6, 2.0, 1.0)
    if not np.all(np.isfinite(w)):
        raise ValueError("invalid sample weights")

    def which(x):
        return 0 if x <= 3 else 1 if x <= 6 else 2 if x <= 8 else 3

    cell, _ = groups(f"{r['era']}|{which(r['grade'])}" for r in rows)
    source, _ = groups(f"{i}|{r['source']}" for r, i in zip(rows, cell, strict=True))
    ns = np.bincount(source)
    by_source = np.zeros(len(ns), dtype=int)
    by_source[source] = cell
    nc = np.bincount(cell)
    # Don't collapse the contribution of a scarce stratum when alternative
    # photography sources are missing. Report those acquisition gaps explicitly.
    targetable = (nc[by_source] >= 100) & (ns <= 0.95 * nc[by_source])
    limits = [(*design, 32 - 1e-5), (*sets, n * 0.048), (*subject, n * 0.018)]
    for _, ct, limit in limits:
        if np.max(ct) * MIN_WEIGHT > limit:
            raise ValueError("insufficient variety for an eight-epoch block")
    # Redistribute infeasible portions of an equal-grade target, preserving
    # the card ceilings and maintaining a full train-sized epoch.
    target = np.bincount(grade, minlength=11).astype(float)
    target = (target > 0) * n / np.count_nonzero(target)
    w *= n / w.sum()
    # Iteratively cap oversubscribed grade cells. Spare mass flows to all
    # grades with headroom. Protect one appearance across eight epochs.
    for _ in range(240):
        actual = np.bincount(grade, weights=w, minlength=11)
        w *= target[grade] / actual[grade]
        w = np.clip(w, MIN_WEIGHT, cap)
        mass = np.bincount(source, weights=w)
        limit = 0.684 * np.bincount(cell, weights=w)[by_source]
        factor = np.where(targetable, np.minimum(1.0, limit / mass), 1.0)
        w = np.maximum(MIN_WEIGHT, w * factor[source])
        for ix, ct, maximum in limits:
            free = w - MIN_WEIGHT
            budget = maximum - ct * MIN_WEIGHT
            w = MIN_WEIGHT + free * np.minimum(1.0, budget / np.maximum(1.0e-12, np.bincount(ix, weights=free)))[ix]
        totals = np.bincount(grade, weights=w, minlength=11)
        if np.max(np.abs(totals - target)) < 1.0e-6:
            break
        if _ in (24, 49, 74, 99, 124, 149, 174, 199):
            target = np.minimum(target, totals)
            slack = np.maximum(totals - target * 0.98, 0.0)
            available = (np.bincount(grade, weights=cap - w, minlength=11) > n * 0.01) * slack
            if available.sum() == 0:
                raise ValueError("impossible sampler constraints")
            target += (n - target.sum()) * available / available.sum()
    if abs(w.sum() - n) > 0.0001:
        raise ValueError(f"unallocated sampling mass {n - w.sum()}")
    return [round(float(x), 10) for x in w]


def draw(rows, number, seed=SEED):
    if not rows or number < 0 or any(r["split"] != "train" for r in rows):
        raise ValueError("invalid training epoch")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("duplicate record")
    w = np.array([r["sample_weight"] for r in rows])
    if not np.isfinite(w).all() or w.min() < 0.125 or w.max() > 6 or abs(w.sum() - len(rows)) > 0.001:
        raise ValueError("invalid normalized training weights")
    block, phase = divmod(number, 8)
    rng = random.Random(f"v7/{seed}/{block}")
    groupset = defaultdict(list)
    for i, r in enumerate(rows):
        groupset[r["card_design_id"] or r["id"]].append(i)
    ids = sorted(groupset)
    rng.shuffle(ids)
    indices = []
    for key in ids:
        rng.shuffle(groupset[key])
        indices.extend(groupset[key])
    order = np.array(indices)
    mass = np.cumsum(w[order])
    offset = (rng.random() + PHASES[phase] / 8) % 1.0
    points = (np.arange(len(rows)) + offset) * mass[-1] / len(rows)
    draws = order[np.searchsorted(mass, points, side="right")].tolist()
    random.Random(f"shuffle/{seed}/{number}").shuffle(draws)
    return draws


def epoch(rows, number, seed=SEED):
    for i in draw(rows, number, seed):
        yield dict(train_index=i, id=rows[i]["id"])


def stats(rows, draws):
    selected = [rows[i] for i in draws]
    return dict(
        draws=len(draws),
        unique=len(set(draws)),
        max_card=max(Counter(draws).values()),
        max_design=max(Counter(r["card_design_id"] or r["id"] for r in selected).values()),
        max_set=max(Counter(map(set_group, selected)).values()),
        max_player=max(Counter(r["subject"] or r["id"] for r in selected).values()),
        grades=Counter(r["grade"] for r in selected),
        sources=Counter(r["source"] for r in selected),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("--epoch", type=int, required=True)
    p.add_argument("--seed", type=int, default=SEED)
    args = p.parse_args()
    with args.manifest.open() as f:
        for entry in epoch(list(map(json.loads, f)), args.epoch, args.seed):
            print(json.dumps(entry, separators=(",", ":"), sort_keys=True))
