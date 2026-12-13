"""Assemble v7 metadata from a fully reconciled private inventory."""

from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter
from pathlib import Path

import v7_match as match
import v7_sampler as sampler
from v6_groups import csv_rows, read
from v6_release import SPLITS, manifest_metrics, save, table
from v6_validate import digest
from v7_inventory import PARENT_INDEX
from v7_review import FACETS, STATES, write_review

CATALOG_HASH = "7983db7d17a25a9e786663bdbe31f001db619d499f7c3883fa0d447136431bca"
TARGETS = [
    ("pre-1950", 7, 8, 1000),
    ("pre-1950", 9, 10, 150),
    ("1950-69", 10, 10, 350),
    ("1970-89", 1, 3, 1500),
    ("1990-2009", 1, 3, 1000),
    ("2010+", 1, 3, 750),
]


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n")


def breakdown(train):
    report = []
    for era in sorted({r["era"] for r in train}):
        for a, b in [(1, 3), (4, 6), (7, 8), (9, 10)]:
            rows = [r for r in train if r["era"] == era and a <= r["grade"] <= b]
            counts = Counter(r["source"] for r in rows)
            mass = Counter()
            for r in rows:
                mass[r["source"]] += r["sample_weight"]
            report.append(
                dict(
                    era=era,
                    grades=[a, b],
                    cards=len(rows),
                    counts=counts,
                    sources=len(counts),
                    max_source_share=round(max(counts.values()) / len(rows), 5) if rows else None,
                    max_weighted_share=round(max(mass.values()) / sum(mass.values()), 5) if rows else None,
                )
            )
    return report


def goals(train, pairs, n):
    limits = []

    def add(metric, total, target):
        limits.append(dict(metric=metric, count=total, target=target, shortfall=max(0, target - total)))

    add("verified", n, 75000)
    add("training", len(train), 60000)
    add("training_designs", len({r["card_design_id"] for r in train if r["card_design_id"]}), 25000)
    add("pairs", len(pairs), 20000)
    add("adjacent", sum(p["grade_delta"] == 1 for p in pairs), 16250)
    for grade in (8, 9):
        add(f"pairs_{grade}_{grade + 1}", sum(p["grade_low"] == grade and p["grade_delta"] == 1 for p in pairs), 3000)
    for era, low, high, target in TARGETS:
        add(f"{era}_PSA_{low}_{high}", sum(r["era"] == era and low <= r["grade"] <= high for r in train), target)
    add("independent_annotations", 0, 5000)
    return limits


def schedules(out, train):
    for r, w in zip(train, sampler.weights(train), strict=True):
        r["sample_weight"] = w
    save(out / "training_weights.jsonl", (dict(id=r["id"], weight=r["sample_weight"]) for r in train))
    totals = Counter()
    results = []
    for j in range(8):
        draws = sampler.draw(train, j)
        totals.update(draws)
        save(out / f"epoch_{j:03}.jsonl", (dict(train_index=i, id=train[i]["id"]) for i in draws))
        results.append(sampler.stats(train, draws))
    if len(totals) != len(train):
        raise ValueError("incomplete coverage")
    return dict(
        seed=sampler.SEED,
        epochs=results,
        block_unique=len(totals),
        effective_size=round(len(train) ** 2 / sum(r["sample_weight"] ** 2 for r in train), 1),
    )


def audits(out, parent, records, index, rejected, build):
    inventory = {**rejected, **index}
    table(
        out / "copy_resolution.csv",
        ["id", "source", "outcome", "split", "cert_candidate", "reason"],
        (
            (
                i,
                q["source"],
                "included" if i in index else "quarantined",
                q.get("split"),
                q.get("psa_cert"),
                q.get("reason"),
            )
            for i, q in sorted(inventory.items())
        ),
    )
    table(
        out / "v5_review_resolution.csv",
        ["id", "v5_flags", "outcome", "split", "reason"],
        (
            (
                r["id"],
                r["v5_flags"],
                "included" if r["id"] in index else "quarantined",
                inventory[r["id"]].get("split"),
                inventory[r["id"]].get("reason"),
            )
            for r in csv_rows(parent / "v5_review_resolution.csv")
        ),
    )
    table(
        out / "v6_resolution.csv",
        ["id", "v6_split", "v6_cohort", "v7_split", "reason"],
        (
            (
                r["id"],
                r["split"],
                r["test_cohort"],
                index.get(r["id"], {}).get("split"),
                rejected.get(r["id"], {}).get("reason"),
            )
            for r in read(parent / "manifest.jsonl")
        ),
    )
    table(
        out / "similarity_review.csv",
        ["first", "second", "hamming_bits", "min_correlation", "max_intensity_difference"],
        [*(tuple(r.values()) for r in csv_rows(parent / "similarity_review.csv")), *build["near"]],
    )
    table(
        out / "test_cohorts.csv",
        ["id", "cohort", "prior_splits", "same_v5_test", "previous_paired_sample", "prior_fit_overlap", "v6_cohort"],
        (
            (
                r["id"],
                r["test_cohort"],
                "|".join(r["prior_splits"]),
                r["historical_eligible"],
                r["paired_eligible"],
                r["prior_fit_overlap"],
                r["v6_cohort"],
            )
            for r in records
            if r["split"] == "test"
        ),
    )
    clean = [r for r in records if r["split"] == "test" and not r["prior_fit_overlap"]]
    table(
        out / "test_no_prior_fit.csv",
        ["id", "physical_card_id", "test_cohort", "source", "grade"],
        ((r["id"], r["physical_card_id"], r["test_cohort"], r["source"], r["grade"]) for r in clean),
    )
    return len(clean)


def sample(out, rows):
    selected = {}
    for attr in ("origin", "split", "source", "grade"):
        for val in sorted({r[attr] for r in rows}):
            for r in rows:
                if r[attr] == val and r["id"] not in selected:
                    selected[r["id"]] = (attr + "=" + str(val), r)
                    break
    for r in rows:
        if len(selected) >= 64:
            break
        if r["id"] not in selected and r["origin"] != "v6":
            selected[r["id"]] = ("addition", r)
    table(
        out / "visual_review_sample.csv",
        ["id", "stratum", "source", "split", "grade", "era", "orientation", "origin", "page", "slot"],
        (
            (
                r["id"],
                k,
                r["source"],
                r["split"],
                r["grade"],
                r["era"],
                r["orientation"],
                r["origin"],
                i // 16 + 1,
                i % 16 + 1,
            )
            for i, (k, r) in enumerate(selected.values())
        ),
    )


def features(parent, cache, index):
    pending = set(index)
    for path in (parent / "cv_features_v6.jsonl", cache / "new_features.jsonl"):
        for f in read(path):
            i = f["id"]
            if i in index:
                pending.remove(i)
                yield f
    if pending:
        raise ValueError("missing features")


def build(old, work, cache, out, trial=False):
    parent = old / "all_sports_psa_v6"
    review = old / "training_sample_review"
    job = json.loads((cache / "build.json").read_text())
    if job["partial"] and not trial:
        raise ValueError("incomplete inventory")
    if out.exists() and any(p.name != "cards" for p in out.iterdir()):
        raise ValueError("output already populated")
    out.mkdir(exist_ok=True, parents=True)
    records = list(read(cache / "records.jsonl"))
    index = {r["id"]: r for r in records}
    train = [r for r in records if r["split"] == "train"]
    sig = {r["id"]: r for r in read(cache / "signals.jsonl")}
    rejected = {r["id"]: r for r in read(cache / "quarantine.jsonl")}
    print("loaded", len(records), flush=True)
    sampling = schedules(out, train)
    weights = {r["id"]: r["sample_weight"] for r in train}
    blocked = {(r["low_id"], r["high_id"]) for r in csv_rows(review / "pair_review.csv")}
    options = list(match.candidates(train, sig, blocked))
    pairs = match.select(options)
    conservative = match.select(pairs, cap=3, per_design=20)
    save(out / "same_card_pairs_core_train.jsonl", conservative)
    save(out / "same_card_pairs_train.jsonl", pairs)
    audit = write_review(out, train, index, rejected, options, pairs, review)
    print("ranking", len(pairs), audit, flush=True)
    save(out / "manifest.jsonl", records)
    metrics = {}
    for split in SPLITS:
        subset = [r for r in records if r["split"] == split]
        metrics[split] = manifest_metrics(subset, weights)
        save(out / (split + ".jsonl"), subset)
    for k in ("quarantine.jsonl", "label_evidence.jsonl"):
        shutil.copyfile(cache / k, out / k)
    save(out / "cv_features_v7.jsonl", features(parent, cache, index))
    save(out / "image_quality.jsonl", (dict(id=r["id"], **sig[r["id"]]["quality"]) for r in records))
    sample(out, records)
    clean = audits(out, parent, records, index, rejected, job)
    boundaries = Counter(f"{p['grade_low']}-{p['grade_high']}" for p in pairs)
    designs = {r["card_design_id"] for r in train if r["card_design_id"]}
    report = dict(
        dataset="all_sports_psa_v7",
        release="v7",
        partial=job["partial"] or trial,
        source_records=len(index) + len(rejected),
        records=len(records),
        views=6 * len(records),
        excluded=len(rejected),
        exclusion_counts=Counter(q["reason"] for q in rejected.values()),
        splits=metrics,
        overall=manifest_metrics(records, weights),
        crop_methods=Counter(r["crop_method"] for r in records),
        pair_deltas=Counter(p["grade_delta"] for p in pairs),
        pair_sources=Counter(p["source_low"] + "-" + p["source_high"] for p in pairs),
        origin=Counter(r["origin"] for r in records),
        train_origin=Counter(r["origin"] for r in train),
        training_designs=len(designs),
        corroborated_train_designs=len(
            {r["card_design_id"] for r in train if r["design_corroborated"] and r["card_design_id"]}
        ),
        training_cards_with_design=sum(bool(r["card_design_id"]) for r in train),
        test_cohorts=Counter(r["test_cohort"] for r in records if r["split"] == "test"),
        test_no_prior_fit=clean,
        paired_eligible=sum(r["paired_eligible"] for r in records),
        historical_eligible=sum(r["historical_eligible"] for r in records),
        pair_count=len(pairs),
        core_pair_count=len(conservative),
        core_adjacent_pairs=sum(p["grade_delta"] == 1 for p in conservative),
        refit_cards=sum(bool(r.get("refit")) for r in records),
        pair_boundaries=boundaries,
        pair_rules=Counter(p["match_rule"] for p in pairs),
        pair_cards=len({p[k] for p in pairs for k in ("low_id", "high_id")}),
        pair_designs=len({p["issue_key"] for p in pairs}),
        adjacent_pairs=sum(p["grade_delta"] == 1 for p in pairs),
        training_goals=goals(train, pairs, len(records)),
        training_sources=breakdown(train),
        sampling=sampling,
        audit=audit,
    )
    write_json(out / "distribution.json", report)
    table(
        out / "training_targets.csv",
        ["metric", "count", "target", "shortfall"],
        (tuple(r.values()) for r in report["training_goals"]),
    )
    write_json(
        out / "defect_review_schema.json",
        dict(
            facets=FACETS,
            allowed=STATES,
            protocol=(
                "Two independent reviews per case. Treat a hidden or illegible area as unobservable. "
                "Resolve disagreements before any supervised use. Null means pending. Keep the key and "
                "grade files away from reviewers."
            ),
        ),
    )
    write_json(
        out / "provenance.json",
        dict(
            dataset_version="v7",
            parent_sha256sums=PARENT_INDEX,
            catalog_sha256=CATALOG_HASH,
            sources=["fc", "rea", "cc", "hs"],
            personal_scans=0,
            new_image_sources=["Collector Crypt sports catalog"],
            inputs={
                p.name: digest(p)
                for p in [
                    *(
                        work / f
                        for f in (
                            "jobs1.jsonl",
                            "jobs2.jsonl",
                            "checks1.jsonl",
                            "checks2.jsonl",
                            "new_catalog.jsonl",
                            "contours1.jsonl",
                            "contours2.jsonl",
                            "adjust1.jsonl",
                            "adjust2.jsonl",
                            "tail1.jsonl",
                            "tail2.jsonl",
                        )
                    ),
                    *review.glob("*.csv"),
                ]
            },
            scripts={p.name: digest(p) for p in Path(__file__).parent.glob("v7_*.py")},
            trainers={p.name: digest(p) for p in Path(__file__).parents[1].glob("train_*_ordinal_grader.py")},
            seed=sampler.SEED,
        ),
    )
    (out / "README.md").write_text(f"""# All sports PSA v7

**TL;DR:** Private research data with {len(records):,} unique PSA certificates, {len(train):,} training
records and {len(pairs):,} selected training comparisons. Use only the six JPEG views as visual inputs. Do not
redistribute the photos.

Use train.jsonl for fitting, val.jsonl for model selection, calibration.jsonl for calibration and test.jsonl
only for final evaluation. The test_no_prior_fit.csv subset omits known earlier fit exposure. Keep results on
familiar and unseen designs separate. The unchanged records shared with v6 retain their split. Source scope
and automated crop and match checks can still miss errors.

Epoch files 000 through 007 are zero-based indices into train.jsonl and include intentional repeats. Use them
once per epoch without another weighted sampler. Use only explicitly listed low_id and high_id pairs. Ignore
unobserved centering values via feature_validity. The title, label evidence, quality diagnostics, certificate,
file name, split, source and grade metadata are for audit or supervision only.

Pass --v7_schedule to either project trainer to use these weights. The multiview trainer groups eligible
pairs within the draw budget. The main library allows 8 comparisons per card and 64 per design. The core
subset uses the previous limits of 3 and 20. Neither library introduces additional training draws.

The 5,000 training-only defect review cases are pending. Null is unlabeled. Keep the review key private. No
inferred defects are ground truth. See distribution.json, training_targets.csv and gap_resolution.csv for
shortfalls and review outcomes.
""")
    print("done", len(records), len(train), len(designs), len(pairs), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in ("old", "work", "cache", "out"):
        p.add_argument(k, type=Path)
    p.add_argument("--trial", action="store_true")
    a = p.parse_args()
    build(a.old, a.work, a.cache, a.out, a.trial)
