"""Independently verify a complete v6 package and optionally materialize it from a local render cache."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOURCES = {"rea": 62909, "hs": 7018, "fc": 80630, "cc": 3617}
SIDES = ("front", "back")
VIEWS = (*SIDES, "tl", "tr", "bl", "br")
SPLITS = ("train", "val", "calibration", "test")
FEATURES = set(
    """aspect_ratio_err back_centering_conf back_lr_ratio back_max_offcenter back_tb_ratio blur_laplacian_var
corner_sharp_mean corner_sharp_min corner_whiten_max corner_whiten_mean edge_wear_max edge_wear_mean exposure_clip_frac
front_centering_conf front_lr_ratio front_max_offcenter front_min_dim front_tb_ratio has_back psa_centering_cap_back
psa_centering_cap_front surface_crease_score surface_hf_noise""".split()
)


def check(ok, context):
    if not ok:
        raise ValueError(str(context))


def rows(path):
    with path.open(encoding="utf-8") as f:
        yield from csv.DictReader(f) if path.suffix == ".csv" else map(json.loads, f)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def validate_pair(p, records):
    a, b = records[p["low_id"]], records[p["high_id"]]
    check(a["split"] == b["split"] == "train", "non-training pair")
    for k in ("card_design_id", "subject", "card_number", "year", "sport", "variation", "set_name"):
        check(a[k] == b[k] and (a[k] or k == "variation"), (a["id"], b["id"], k))
    check(p["issue_key"] == a["card_design_id"], p)
    check(a["grade"] == p["grade_low"] and b["grade"] == p["grade_high"], p)
    check(a["source"] == p["source_low"] and b["source"] == p["source_high"], p)
    check(b["grade"] - a["grade"] == p["grade_delta"] in (1, 2), p)
    check(p["front_similarity"] >= 0.83 and p["back_similarity"] >= 0.72, p)


def validate_features(f, r):
    check(all(r[k] == f[k] for k in ("id", "source", "sport", "grade", "feature_extraction_version")), r["id"])
    v, mask = f["features"], f["feature_validity"]
    check(set(v) == set(mask) == FEATURES and all(map(math.isfinite, v.values())), f["id"])
    check(v["front_min_dim"] == min(r["saved_sizes"]["front"]) and v["has_back"] == 1, r["id"])
    for side in SIDES:
        m = f["centering"][side]
        ok = m["valid"]
        check(ok == (m["confidence"] >= 0.5) == (m["worst_ratio"] is not None), (r["id"], side))
        check(m["confidence"] == v[side + "_centering_conf"], r["id"])
        check(mask["psa_centering_cap_" + side] == ok, r["id"])
        for name, source in (("lr_ratio", "lr"), ("tb_ratio", "tb"), ("max_offcenter", "worst_ratio")):
            col = side + "_" + name
            check(mask[col] == ok and v[col] == (m[source] if ok else 0.5), (f["id"], col))
    check(set(f["condition"]["corner_wear"]) == set(VIEWS[2:]), f["id"])
    check(set(f["condition"]["edge_wear"]) == {"left", "right", "top", "bottom"}, f["id"])


def check_record(r, evidence, version="v6"):
    i, cert = r["id"], r["psa_cert"]
    check(re.fullmatch(r"[A-Za-z0-9_.-]+", i) and i.startswith(r["source"] + "_") and i == r["record_id"], i)
    check(type(r["grade"]) is int and 1 <= r["grade"] <= 10 and r["split"] in SPLITS, i)
    check(cert.isdigit() and not cert.startswith("0") and r["dataset_version"] == version, i)
    check(evidence["id"] == i and evidence["front_certificate"] == evidence["back_certificate"] == [cert], i)
    label = evidence["grade_read"]
    check(label["serial"] == cert and label["grade"] == r["grade"], i)
    check(label["similarity"] >= 0.59 and label["margin"] >= 0.045, i)
    check(set(r["paths"]) == set(r["image_hashes"]) == set(VIEWS), i)
    check(r["paths"] == r["processed_image_paths"] and r["already_cropped"], i)
    for side in SIDES:
        check(len(r["clip_scores"][side]) == 4 and max(r["clip_scores"][side]) < 70, (i, side, "holder clip"))
        w, h = r["original_image_sizes"][side]
        coords = r["crop_coordinates"][side]
        check(len(coords) == 4 and all(0 <= x < w and 0 <= y < h for x, y in coords), (i, side, "bounds"))
        check(0.54 <= r["crop_confidence"][side] <= 1.0 and min(r["card_dimensions"][side]) >= 320, i)
        check(max(r["saved_sizes"][side]) <= 1600 and min(r["saved_sizes"][side]) >= 320, i)
    if r["split"] == "train":
        check(0 < r["sample_weight"] and math.isfinite(r["sample_weight"]), i)
    else:
        check(r["sample_weight"] is None, i)
    if r["paired_eligible"]:
        check(
            r["split"] == "test"
            and r["historical_eligible"]
            and not {"v3_train", "v3_val"}.intersection(r["prior_splits"]),
            i,
        )
    if r["historical_eligible"]:
        check(not {"v5_train", "v5_val"}.intersection(r["prior_splits"]), i)


def validate(root, partial=False):
    report = json.loads((root / "distribution.json").read_text())
    check(not report["partial"] or partial, "cannot publish a partial dataset")
    index, images = {}, {}
    certs, copies, hashes = set(), set(), set()
    split_files = {s: iter(rows(root / (s + ".jsonl"))) for s in SPLITS}
    train_weights = iter(rows(root / "training_weights.jsonl"))
    cohorts = iter(rows(root / "test_cohorts.csv"))
    weight_sum = 0.0
    for r, ev in zip(rows(root / "manifest.jsonl"), rows(root / "label_evidence.jsonl"), strict=True):
        i, s = r["id"], r["split"]
        check_record(r, ev)
        check(next(split_files[s]) == r, (i, s, "split"))
        check(i not in index and r["psa_cert"] not in certs and r["physical_card_id"] not in copies, i)
        certs.add(r["psa_cert"])
        copies.add(r["physical_card_id"])
        index[i] = r
        if s == "train":
            check(next(train_weights) == {"id": i, "weight": r["sample_weight"]}, i)
            weight_sum += r["sample_weight"]
        if s == "test":
            c = next(cohorts)
            check(
                c["id"] == i and c["cohort"] == r["test_cohort"] and c["prior_splits"] == "|".join(r["prior_splits"]), i
            )
        else:
            check(r["test_cohort"] is None, i)
        for h in (*r["image_hashes"].values(), *r["original_image_hashes"].values()):
            check(re.fullmatch("[a-f0-9]{64}", h) and h not in hashes, (i, h))
            hashes.add(h)
        shard = hashlib.sha256(i.encode()).hexdigest()[:2]
        for k in VIEWS:
            path = r["paths"][k]
            check(path == f"cards/{shard}/{i}/{k}.jpg", i)
            images[path] = r["image_hashes"][k]
    check(all(next(it, None) is None for it in [*split_files.values(), train_weights, cohorts]), "extra split row")
    n = len(index)
    clean = [
        r["id"]
        for r in index.values()
        if r["split"] == "test" and not any(s.endswith(("_train", "_val")) for s in r["prior_splits"])
    ]
    check(
        clean == [r["id"] for r in rows(root / "test_no_prior_fit.csv")] and len(clean) == report["test_no_prior_fit"],
        "legacy holdout",
    )
    counts = Counter(r["split"] for r in index.values())
    for s, ratio in (("val", 0.075), ("calibration", 0.05), ("test", 0.075)):
        check(counts[s] == round(n * ratio), (s, counts[s]))
    check(abs(weight_sum - counts["train"]) < 0.001, "sampling mass")
    sampled = Counter()
    design_hits = Counter()
    train_rows = [r for r in index.values() if r["split"] == "train"]
    for draw in rows(root / "epoch_000.jsonl"):
        check(0 <= draw["train_index"] < len(train_rows), "draw outside training")
        r = train_rows[draw["train_index"]]
        check(r["id"] == draw["id"], "wrong training draw")
        sampled[r["id"]] += 1
        if r["card_design_id"]:
            design_hits[r["card_design_id"]] += 1
    check(sum(sampled.values()) == len(train_rows) and max(sampled.values()) <= 12, "epoch size or repeated record")
    check(max(design_hits.values(), default=0) <= 32, "over-represented design")
    check(all(abs(sampled[r["id"]] - r["sample_weight"]) < 1.00001 for r in train_rows), "bad sampling weights")
    check(n == report["records"] and len(images) == report["views"] == 6 * n, "master count")
    train = {
        (r["card_design_id"], r["subject"])
        for r in index.values()
        if r["split"] == "train" and r["design_corroborated"]
    }
    other = {r["design_family"] for r in index.values() if r["split"] != "test"}
    for r in index.values():
        if r["test_cohort"] == "unseen":
            check(r["design_corroborated"] and r["design_family"] not in other, r["id"])
        if r["test_cohort"] == "familiar":
            check(r["design_corroborated"] and (r["card_design_id"], r["subject"]) in train, r["id"])
    seen = set()
    for f in rows(root / "cv_features_v6.jsonl"):
        i = f["id"]
        check(i in index and i not in seen, i)
        validate_features(f, index[i])
        seen.add(i)
    check(seen == index.keys(), "feature coverage")
    pairs, use, designs, directions = set(), Counter(), Counter(), Counter()
    for p in rows(root / "same_card_pairs_train.jsonl"):
        validate_pair(p, index)
        pair = (p["low_id"], p["high_id"])
        check(pair not in pairs, pair)
        pairs.add(pair)
        use.update(pair)
        designs[p["issue_key"]] += 1
        directions[p["source_low"], p["source_high"]] += 1
    check(
        len(pairs) == report["pair_count"]
        and max(use.values(), default=0) <= 3
        and max(designs.values(), default=0) <= 20,
        "ranking counts",
    )
    check(all(directions[a, b] == directions[b, a] for a, b in directions), "pair direction bias")
    excluded = {}
    sources = Counter(r["source"] for r in index.values())
    for q in rows(root / "quarantine.jsonl"):
        i = q["id"]
        check(i not in excluded and i not in index and q["reason"], i)
        excluded[i] = q["reason"]
        sources[q["source"]] += 1
    check(
        report["exclusion_counts"] == Counter(excluded.values()) and len(excluded) == report["excluded"], "exclusions"
    )
    check(sum(sources.values()) == report["source_records"] and (partial or sources == SOURCES), sources)
    for name in ("copy_resolution", "v5_review_resolution"):
        ids = set()
        for a in rows(root / (name + ".csv")):
            i = a["id"]
            check(i not in ids and (i in index or i in excluded), i)
            check(
                a["reason"] == excluded.get(i, "")
                and a.get("split", a.get("v6_split")) == index.get(i, {}).get("split", ""),
                i,
            )
            ids.add(i)
        if name == "copy_resolution":
            check(ids == set(index) | set(excluded), name)
        elif not partial:
            check(len(ids) == 7101 and list(excluded.values()).count("verified_wrong_lot") == 5, name)
    for r in rows(root / "similarity_review.csv"):
        check(all(excluded[i] == "near_duplicate_needs_review" for i in (r["first"], r["second"])), r)
    for split in SPLITS:
        part = [r for r in index.values() if r["split"] == split]
        summary = report["splits"][split]
        check(len(part) == summary["count"], split)
        for k in ("grade", "era", "source", "orientation"):
            check(Counter(str(r[k]) for r in part) == summary[k], (split, k))
    print(
        json.dumps(
            dict(
                records=n,
                splits=counts,
                excluded=len(excluded),
                ranking=len(pairs),
                sources=sources,
                unique_certs=len(certs),
                unique_image_hashes=len(hashes),
                views=len(images),
            )
        ),
        flush=True,
    )
    return images


def verify_files(root, images, link_from=None, workers=10, seal=False, refined=None):
    def verify_card(names):
        parent = (root / names[0]).parent
        if link_from:
            parent.mkdir(parents=True, exist_ok=True)
        source = refined if refined and (refined / names[0]).is_file() else link_from
        for rel in names:
            path = root / rel
            if link_from and not path.exists():
                os.link(source / rel, path)
            check(not path.is_symlink() and digest(path) == images[rel], "wrong image " + rel)

    files = list(images)
    with ThreadPoolExecutor(workers) as pool:
        for j, _ in enumerate(pool.map(verify_card, (files[i : i + 6] for i in range(0, len(files), 6))), 1):
            if j % 10000 == 0:
                print("verified", j * 6, "images", flush=True)
    # Every file must be indexed. This also prevents a stale quarantine crop from being packaged.
    expected = dict(images)
    for path in sorted(root.iterdir()):
        if path.name in ("cards", "SHA256SUMS"):
            continue
        check(path.is_file() and not path.is_symlink() and not path.name.endswith(".part"), path)
        expected[path.name] = digest(path)
    seen = 0
    for base, dirs, items in os.walk(root / "cards"):
        check(not any((Path(base) / s).is_symlink() for s in dirs), base)
        for s in items:
            rel = str((Path(base) / s).relative_to(root))
            check(rel in images, rel)
            seen += 1
    check(seen == len(images), "image count")
    index = root / "SHA256SUMS"
    if seal:
        check(not index.exists(), "release already sealed")
        with index.open("x") as f:
            for name in sorted(expected):
                print(expected[name] + "  " + name, file=f)
    with index.open() as f:
        for name, line in zip(sorted(expected), f, strict=True):
            check(line == expected[name] + "  " + name + "\n", name)
    print(json.dumps(dict(files=len(expected), sha256sums=digest(index), images=seen)), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("package", type=Path)
    p.add_argument("--link-from", type=Path)
    p.add_argument("--refined", type=Path)
    p.add_argument("--metadata-only", action="store_true")
    p.add_argument("--allow-partial", action="store_true")
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--seal", action="store_true")
    a = p.parse_args()
    if a.metadata_only:
        check(not a.link_from and not a.seal, "metadata-only cannot link or seal")
    else:
        check(not a.allow_partial, "partial packages are for testing only")
    images = validate(a.package, a.allow_partial)
    if not a.metadata_only:
        verify_files(a.package, images, a.link_from, a.workers, a.seal, a.refined)


if __name__ == "__main__":
    main()
