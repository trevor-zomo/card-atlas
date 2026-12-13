"""Validate the complete v7 inventory, split locks, image hashes and eight training schedules."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

import v7_sampler as sampler
from v6_validate import SPLITS, VIEWS, check, check_record, digest, rows, validate_features, verify_files
from v7_match import edition, qualifies

INVENTORY = {"fc": 80630, "rea": 62909, "hs": 7018, "cc": 13155}
PARENT = "e6586b19e3b9c937036022432cc44ddd38aa67268b8d1842bd0c18bc7e063eb4"


def validate_pair(p, index):
    a, b = index[p["low_id"]], index[p["high_id"]]
    check(qualifies(a, b) and a["card_design_id"] == p["issue_key"], p)
    check((a["grade"], b["grade"]) == (p["grade_low"], p["grade_high"]), p)
    check((a["source"], b["source"]) == (p["source_low"], p["source_high"]), p)
    check(b["grade"] - a["grade"] == p["grade_delta"] in (1, 2), p)
    ad = bool(a["back_advertisement"])
    strict = ad or not (a["design_corroborated"] and b["design_corroborated"])
    check(p["match_rule"] == ("advertisement_and_artwork" if ad else "number_and_edition"), p)
    check(p["front_similarity"] >= (0.9 if strict else 0.83) and p["back_similarity"] >= (0.85 if strict else 0.72), p)
    check(0 <= p["front_chroma"] <= 18.14 and 0 <= p["back_chroma"] <= 16.17, p)


def pairs(root, index, report):
    blocked = {(r["low_id"], r["high_id"]) for r in rows(root / "pair_review_resolution.csv")}
    check(len(blocked) == 391, "incomplete pair exclusions")
    seen = set()
    cards, designs, direction, boundaries = Counter(), Counter(), Counter(), Counter()
    for p in rows(root / "same_card_pairs_train.jsonl"):
        validate_pair(p, index)
        edge = p["low_id"], p["high_id"]
        check(edge not in seen and edge not in blocked, edge)
        seen.add(edge)
        cards.update(edge)
        designs[p["issue_key"]] += 1
        direction[p["source_low"], p["source_high"], p["grade_low"], p["grade_high"]] += 1
        boundaries[f"{p['grade_low']}-{p['grade_high']}"] += 1
    check(all(direction[a, b, g, h] == direction[b, a, g, h] for a, b, g, h in direction), "source direction")
    check(
        len(seen) == report["pair_count"]
        and len(cards) == report["pair_cards"]
        and len(designs) == report["pair_designs"],
        "pair sizes",
    )
    check(
        max(cards.values()) <= 8 and max(designs.values()) <= 64 and boundaries == report["pair_boundaries"], "pair use"
    )
    check(sum(boundaries[f"{g}-{g + 1}"] for g in range(1, 10)) == report["adjacent_pairs"], "adjacent count")
    core = set()
    cards.clear()
    designs.clear()
    direction.clear()
    adjacent = 0
    for p in rows(root / "same_card_pairs_core_train.jsonl"):
        edge = p["low_id"], p["high_id"]
        validate_pair(p, index)
        check(edge in seen and edge not in core, edge)
        core.add(edge)
        cards.update(edge)
        designs[p["issue_key"]] += 1
        direction[p["source_low"], p["source_high"], p["grade_low"], p["grade_high"]] += 1
        adjacent += p["grade_delta"] == 1
    check(len(core) == report["core_pair_count"] and adjacent == report["core_adjacent_pairs"], "core count")
    check(max(cards.values()) <= 3 and max(designs.values()) <= 20, "core reuse")
    check(all(direction[a, b, g, h] == direction[b, a, g, h] for a, b, g, h in direction), "core pair bias")


def check_draws(train, draws):
    check(len(draws) == len(train) and all(0 <= i < len(train) for i in draws), "training indices")
    hits = Counter(draws)
    for i, r in enumerate(train):
        check(hits[i] <= (6 if sampler.rare(r) else 4) and abs(hits[i] - r["sample_weight"]) < 1.00001, r["id"])
    summary = sampler.stats(train, draws)
    check(
        summary["max_design"] <= 32
        and summary["max_set"] <= len(train) * 0.05
        and summary["max_player"] <= len(train) * 0.02,
        "concentration",
    )
    return summary


def schedules(root, train, report):
    total = set()
    for epoch in range(8):
        draws = []
        for row in rows(root / f"epoch_{epoch:03}.jsonl"):
            i = row["train_index"]
            check(type(i) is int and 0 <= i < len(train) and train[i]["id"] == row["id"], row)
            draws.append(i)
        stats = check_draws(train, draws)
        check(
            stats
            == {
                **report["sampling"]["epochs"][epoch],
                "grades": {int(k): v for k, v in report["sampling"]["epochs"][epoch]["grades"].items()},
            },
            "sampling summary",
        )
        check(draws == sampler.draw(train, epoch), "non-reproducible draw")
        total.update(draws)
    check(len(total) == report["sampling"]["block_unique"] == len(train), "incomplete epoch coverage")


def check_review(root, index):
    keys = {r["case_id"]: r["id"] for r in rows(root / "defect_review_keys.csv")}
    fields = {"corner", "edge", "surface", "structure", "centering", "print", "color", "capture"}
    check(len(keys) == len(set(keys.values())) == 5000, "duplicate case")
    grades = Counter()
    for q in rows(root / "defect_review_train.jsonl"):
        r = index[keys.pop(q["case_id"])]
        check(r["split"] == "train" and q["paths"] == r["paths"], r["id"])
        check(
            set(q) == {"paths", "case_id", "status", "reviewer", "labels"} and q["status"] == "pending",
            "unexpected labels",
        )
        check(q["labels"] == dict.fromkeys(fields) and q["reviewer"] is None, "unverified annotations")
        grades[r["grade"]] += 1
    check(not keys and grades == {g: 500 for g in range(1, 11)}, "incomplete annotation queue")
    for name, n in [("t206_resolution", 242), ("quarantine_leads_resolution", 102), ("gap_resolution", 687)]:
        check(sum(1 for _ in rows(root / f"{name}.csv")) == n, name)
    for q in rows(root / "gap_resolution.csv"):
        if q["decision"] == "filled":
            for i in q["matched_new_train_ids"].split("|"):
                r = index[i]
                check(r["origin"] != "v6" and r["split"] == "train" and r["grade"] == int(q["wanted_grade"]), i)
                check(qualifies(index[q["low_id"]], r) and qualifies(r, index[q["high_id"]]), i)


def parent_check(parent, index, excluded):
    check(digest(parent / "SHA256SUMS") == PARENT, "wrong parent")
    sha = next(
        line.split("  ")[0]
        for line in (parent / "SHA256SUMS").read_text().splitlines()
        if line.endswith("  manifest.jsonl")
    )
    check(digest(parent / "manifest.jsonl") == sha, "changed parent")
    prior = set()
    unseen = set()
    for old in rows(parent / "manifest.jsonl"):
        i = old["id"]
        prior.add(i)
        if i in excluded:
            check(excluded[i] == "v7_outside_sports_scope", i)
            continue
        r = index[i]
        check(r["origin"] == "v6" and r["v6_split"] == old["split"] == r["split"], i)
        check(r["v6_cohort"] == old["test_cohort"], i)
        for k in (
            "psa_cert",
            "physical_card_id",
            "grade",
            "image_hashes",
            "original_image_hashes",
            "prior_splits",
            "historical_eligible",
            "paired_eligible",
        ):
            check(old[k] == r[k], (i, k))
        if old["test_cohort"] == "unseen":
            unseen.add(old["design_family"])
            check(r["test_cohort"] == "unseen", i)
    for i, r in index.items():
        check((i in prior) == (r["origin"] == "v6"), i)
        if i not in prior:
            check(r["v6_split"] is None and (not r["prior_fit_overlap"] or r["split"] == "train"), i)
        if r["split"] != "test":
            check(r["design_family"] not in unseen, i)


def validate(root, parent, trial=False):
    report = json.loads((root / "distribution.json").read_text())
    check(not report["partial"] or trial, "incomplete package")
    check(report["dataset"] == "all_sports_psa_v7", "version")
    index, images = {}, {}
    certs, copies, hashes = set(), set(), set()
    parts = {s: rows(root / (s + ".jsonl")) for s in SPLITS}
    weights = rows(root / "training_weights.jsonl")
    cohorts = rows(root / "test_cohorts.csv")
    quality = rows(root / "image_quality.jsonl")
    for r, e in zip(rows(root / "manifest.jsonl"), rows(root / "label_evidence.jsonl"), strict=True):
        check_record(r, e, version="v7")
        i, s = r["id"], r["split"]
        check(i not in index and r["psa_cert"] not in certs and r["physical_card_id"] not in copies, i)
        check(r["prior_fit_overlap"] == any(t.endswith(("_train", "_val")) for t in r["prior_splits"]), i)
        check(edition(r, e["title_ocr"]) == (r["edition_terms"], r["back_advertisement"]), i)
        check(next(parts[s]) == r, (i, s))
        index[i] = r
        certs.add(r["psa_cert"])
        copies.add(r["physical_card_id"])
        if s == "train":
            check(next(weights) == dict(id=i, weight=r["sample_weight"]), i)
        if s == "test":
            c = next(cohorts)
            check(
                c["id"] == i and c["cohort"] == r["test_cohort"] and c["prior_splits"] == "|".join(r["prior_splits"]), i
            )
        else:
            check(r["test_cohort"] is None, i)
        q = next(quality)
        check(q["id"] == i and all(math.isfinite(x) for k in ("front", "back") for x in q[k].values()), i)
        for h in (*r["original_image_hashes"].values(), *r["image_hashes"].values()):
            check(re.fullmatch("[a-f0-9]{64}", h) and h not in hashes, (i, h))
            hashes.add(h)
        shard = hashlib.sha256(i.encode()).hexdigest()[:2]
        for k in VIEWS:
            path = r["paths"][k]
            check(path == f"cards/{shard}/{i}/{k}.jpg", path)
            images[path] = r["image_hashes"][k]
    check(all(next(it, None) is None for it in [*parts.values(), cohorts, weights, quality]), "extra records")
    n = len(index)
    check(report["records"] == n and report["views"] == len(images) == 6 * n and len(hashes) == 8 * n, "card count")
    split = Counter(r["split"] for r in index.values())
    for s, ratio in (("test", 0.075), ("calibration", 0.05), ("val", 0.075)):
        check(split[s] == round(n * ratio), s)
    for s in SPLITS:
        part = [r for r in index.values() if r["split"] == s]
        check(len(part) == report["splits"][s]["count"], s)
        for field in ("grade", "era", "source", "orientation", "sport"):
            check(Counter(str(r[field]) for r in part) == report["splits"][s][field], (s, field))
    train = [r for r in index.values() if r["split"] == "train"]
    test = [r for r in index.values() if r["split"] == "test"]
    other = {r["design_family"] for r in index.values() if r["split"] != "test"}
    familiar = {r["card_design_id"] for r in train if r["design_corroborated"] and r["card_design_id"]}
    for r in test:
        if r["test_cohort"] == "unseen":
            check(r["design_corroborated"] and r["design_family"] not in other, r["id"])
        if r["test_cohort"] == "familiar":
            check(r["design_corroborated"] and r["card_design_id"] in familiar, r["id"])
    clean = [r["id"] for r in test if not r["prior_fit_overlap"]]
    check(
        len(clean) == report["test_no_prior_fit"] and clean == [r["id"] for r in rows(root / "test_no_prior_fit.csv")],
        "legacy holdout",
    )
    check(
        len({r["card_design_id"] for r in train if r["card_design_id"]}) == report["training_designs"], "train designs"
    )
    print("verified labels, split membership and image identities", flush=True)
    excluded = {}
    sources = Counter(r["source"] for r in index.values())
    for q in rows(root / "quarantine.jsonl"):
        i = q["id"]
        check(i not in index and i not in excluded and q["reason"], i)
        excluded[i] = q["reason"]
        sources[q["source"]] += 1
    check((trial or sources == INVENTORY) and sum(sources.values()) == report["source_records"], sources)
    check(
        len(excluded) == report["excluded"] and Counter(excluded.values()) == report["exclusion_counts"], "exclusions"
    )
    for name, size in (
        ("copy_resolution", len(index) + len(excluded)),
        ("v5_review_resolution", 7101),
        ("v6_resolution", 55143),
    ):
        seen = set()
        for q in rows(root / (name + ".csv")):
            i = q["id"]
            check(i not in seen and (i in index or i in excluded), i)
            check(
                q["reason"] == excluded.get(i, "")
                and q.get("split", q.get("v7_split")) == index.get(i, {}).get("split", ""),
                i,
            )
            seen.add(i)
        check(len(seen) == size, (name, len(seen), size))
    if parent:
        parent_check(parent, index, excluded)
    seen = set()
    for f in rows(root / "cv_features_v7.jsonl"):
        i = f["id"]
        check(i in index and i not in seen, i)
        validate_features(f, index[i])
        seen.add(i)
    check(seen == index.keys(), "feature coverage")
    pairs(root, index, report)
    check_review(root, index)
    schedules(root, train, report)
    print(
        json.dumps(
            dict(
                records=n,
                splits=split,
                excluded=len(excluded),
                ranking=report["pair_count"],
                source_inventory=sources,
                unique_certs=len(certs),
                unique_hashes=len(hashes),
                views=len(images),
                epochs=8,
                review_cases=5000,
                verified_parent=bool(parent),
            )
        ),
        flush=True,
    )
    return images


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("package", type=Path)
    p.add_argument("--parent", type=Path)
    p.add_argument("--seal", action="store_true")
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--metadata-only", action="store_true")
    p.add_argument("--trial", action="store_true")
    a = p.parse_args()
    check(not a.seal or a.parent and not a.metadata_only, "seal requires parent and images")
    check(not a.trial or a.metadata_only, "trial metadata only")
    images = validate(a.package, a.parent, a.trial)
    if not a.metadata_only:
        verify_files(a.package, images, workers=a.workers, seal=a.seal)
