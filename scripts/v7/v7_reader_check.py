"""Read real images with both project trainers in the offline training environment."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import torch
import train_convnext_ordinal_grader as conv
import train_multiview_ordinal_grader as multiview
from v7.v7_batches import TrainingBatches


def run(root):
    torch.set_num_threads(1)
    report = json.loads((root / "distribution.json").read_text())
    with (root / "visual_review_sample.csv").open() as f:
        sample = {r["id"] for r in csv.DictReader(f)}
    sizes = dict(full=(512, 384), corner=(256, 256))
    verified = Counter()
    count = 0
    paired = 0
    for part in ("train", "val", "calibration", "test"):
        a = conv.SixViewPsaDataset(root, root / (part + ".jsonl"))
        b = multiview.MultiViewPsaDataset(root, a.records, sizes=sizes)
        if len(a) != len(b) or len(a) != report["splits"][part]["count"]:
            raise ValueError(part)
        if part == "train":
            lines = multiview.read_jsonl(root / "same_card_pairs_train.jsonl")
            pairs, clusters = multiview.load_pair_index(lines, a.records)
            allowed = set(pairs)
            count = len(pairs)
            if count != len(lines) or count != report["pair_count"]:
                raise ValueError("pair index")
            schedule = [r["train_index"] for r in multiview.read_jsonl(root / "epoch_000.jsonl")]
            rows = [i for batch in TrainingBatches(a.records, 8) for i in batch]
            if rows != schedule:
                raise ValueError("basic schedule order")
            batches = []
            for rank in range(2):
                batches.extend(TrainingBatches(a.records, 8, 2, rank, pairs=pairs))
            if Counter(i for batch in batches for i in batch) != Counter(schedule):
                raise ValueError("distributed multiplicity")
            for batch in batches:
                grades = [a.records[i]["grade"] for i in batch]
                for lo, hi in multiview.find_batch_pairs(batch, grades, clusters, allowed):
                    if (batch[lo], batch[hi]) not in allowed:
                        raise ValueError("unapproved pair")
                    paired += 1
            if not paired:
                raise ValueError("no eligible batch pairs")
            for dataset in (a, b):
                batch = next(iter(torch.utils.data.DataLoader(dataset, batch_sampler=TrainingBatches(a.records, 4))))
                if batch["id"] != [a.records[i]["id"] for i in schedule[:4]]:
                    raise ValueError("DataLoader schedule mismatch")
        for j, r in enumerate(a.records):
            if r["id"] not in sample:
                continue
            x, y = a[j], b[j]
            if not (x["id"] == y["id"] == r["id"] and x["grade"].item() == y["grade"].item() == r["grade"]):
                raise ValueError("reader disagreement")
            torch.testing.assert_close(torch.stack((x["front"], x["back"])), y["full"], rtol=1e-5, atol=1e-5)
            torch.testing.assert_close(x["corners"], y["corners"], rtol=1e-5, atol=1e-5)
            if not torch.isfinite(y["full"]).all() or not torch.isfinite(y["corners"]).all():
                raise ValueError("non-finite tensor")
            verified[part] += 1
    if sum(verified.values()) != len(sample) or len(sample) != 64 or len(verified) != 4:
        raise ValueError("sample coverage")
    print(
        json.dumps(
            dict(
                matching_six_view_tensors=len(sample),
                by_split=verified,
                pairs=count,
                first_epoch_in_batch_comparisons=paired,
                torch=torch.__version__,
            )
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("package", type=Path)
    run(p.parse_args().package)
