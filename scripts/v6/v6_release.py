"""Assemble deterministic v6 manifests, supervised pairs and the private rejection ledger."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from v6_black_border import eligible
from v6_features import TOTAL
from v6_groups import csv_rows, history, key, partition, ranking, read, reconcile, weights
from v6_measure import corrected
from v6_refine import THRESHOLD
from v6_refine_features import shards
from v6_sample import epoch

SPLITS = ("train", "val", "calibration", "test")
VIEWS = {"front", "back", "tl", "tr", "bl", "br"}
FORBIDDEN = re.compile(
    r"\b(?:unopened|cut signature|die[- ]cut|ticket|wax box|cello pack|bread label|"
    r"cigar band|team set|postcard|button|album page|sheet of|wax wrapper|pinback|medallion|coin|"
    r"facsimile slab|box panel|sneaker|press photo|postcards|patch swatch|non[- ]?sports?|"
    r"pok[eé]mon|y[uū][- ]?gi[- ]?oh|star wars|garbage pail|indian gum|magic the gathering|"
    r"marvel universe|disney lorcana|civil war news|one piece tcg|dragon ball|wacky packages)\b",
    re.I,
)


def save(path, rows):
    tmp = path.with_suffix(".part")
    with tmp.open("w") as f:
        for r in rows:
            print(json.dumps(r, separators=(",", ":"), sort_keys=True, allow_nan=False), file=f)
    os.replace(tmp, path)


def table(path, columns, rows):
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)


def screen(r, manual):
    if r["id"] in manual:
        return "visual_" + manual[r["id"]]
    if r["reason"]:
        return r["reason"]
    if FORBIDDEN.search(r["item_name"]):
        return "nonstandard_product"
    if r["year"] > 2026:
        return "invalid_year"
    year = re.match(r"^((?:18|19|20)\d{2})\b", r["printed_title"])
    if year and r["year"] and int(year[1]) != r["year"]:
        return "label_year_review"
    if r["card_aspect"] < 0.45 or r["card_aspect"] > 0.86:
        return "aspect_review"
    if r["source"] == "hs" and min(r["scans"]["front"]["support"], r["scans"]["back"]["support"]) < 0.6:
        return "holder_review"
    dark = [r["measure"][k]["backing_sides"] for k in ("front", "back")]
    if sum(dark) >= 2 and not (dark[1] == 0 and r["year"] == 1971 and "topps" in r["item_name"].lower()):
        return "suspect_surround"
    if r["scans"]["front"]["turns"] % 2 and not r["scans"]["back"]["header_detected"]:
        return "ambiguous_landscape_back"
    if min(s["support"] for s in r["scans"].values()) < 0.54:
        return "weak_edge_fit"
    return None


def confirm(r):
    i = r["id"]
    if (
        not r["psa_cert"]
        or r["label_read"]["serial"] != r["psa_cert"]
        or r["label_read"]["grade"] != r["grade"]
        or type(r["grade"]) is not int
        or not 1 <= r["grade"] <= 10
    ):
        raise ValueError("invalid label " + i)
    if set(r["paths"]) != VIEWS or set(r["image_hashes"]) != VIEWS:
        raise ValueError("views " + i)
    if not all(s["codes"] == [r["psa_cert"]] for s in r["scans"].values()):
        raise ValueError("cert mismatch " + i)
    for k, v in r["paths"].items():
        if v != f"cards/{hashlib.sha256(i.encode()).hexdigest()[:2]}/{i}/{k}.jpg":
            raise ValueError(v)
    if any(len(h) != 64 for h in r["image_hashes"].values()):
        raise ValueError("missing digest " + i)


def clip_review(work):
    scores = {r["id"]: r["clips"] for r in read(work / "perimeter.jsonl")}
    revised = {}
    for rel, n in shards(work):
        batch = list(read(work / "refine" / rel))
        if len(batch) != n:
            raise ValueError(rel)
        checked = {r["features"]["id"]: r for r in read(work / "refine_features" / rel)}
        for r in batch:
            i = r["id"]
            if i in revised or max(map(max, scores[i].values())) < THRESHOLD:
                raise ValueError("unexpected clip review " + i)
            entry = None
            if not r["reason"]:
                entry = checked.pop(i)
                if entry["image_hashes"] != r["image_hashes"] or any(
                    max(s["residual_clip_scores"]) >= THRESHOLD for s in r["scans"].values()
                ):
                    raise ValueError("unverified refined image " + i)
            revised[i] = r, entry
        if checked:
            raise ValueError("unmatched refinement measurements")
    if {i for i, s in scores.items() if max(map(max, s.values())) >= THRESHOLD} != revised.keys():
        raise ValueError("missing clip review")
    return scores, revised


def load(work, history_dir, partial):
    rows = []
    inventory = {}
    reasons = {}
    manual = {r["id"]: r["reason"] for r in csv_rows(history_dir / "visual_exclusions.csv")}
    files = []
    recovered = {}
    for src in ("rea", "fc"):
        retries = work / "rescue" / (src + ".jsonl")
        if retries.exists():
            for row in read(retries):
                if not row["reason"]:
                    recovered[row["id"]] = row
        elif not partial:
            raise FileNotFoundError(retries)
    measurements = {m["features"]["id"]: m for m in read(work / "rescue" / "measurements.jsonl")}
    if measurements.keys() != recovered.keys():
        raise ValueError("missing measurements for recovered cards")
    extra = []
    scores, revised = clip_review(work)
    replaced = set()
    for src, total in sorted(TOTAL.items()):
        for j in range(0, total, 256):
            rel = Path(src) / f"{j // 256:05d}.jsonl"
            inputs = [work / "parts" / s / rel for s in ("render", "features", "measure")]
            if partial and not all(f.exists() for f in inputs):
                continue
            raw = list(read(inputs[0]))
            if len(raw) != min(256, total - j):
                raise ValueError("short shard " + str(inputs[0]))
            measures = {m["id"]: m["centering"] for m in read(inputs[2])}
            if set(measures) != {r["id"] for r in raw if not r["reason"]}:
                raise ValueError("missing measurements")
            files.append(inputs[1])
            for r in raw:
                i = r["id"]
                if i in inventory or r["source"] != src:
                    raise ValueError(i)
                if i in recovered:
                    retry = recovered.pop(i)
                    if not eligible(r) or any(
                        r[k] != retry[k] for k in ("grade", "psa_cert", "source", "original_image_paths", "label_read")
                    ):
                        raise ValueError("unexpected recovery " + i)
                    r = retry
                    entry = measurements[i]
                    if entry["image_hashes"] != r["image_hashes"]:
                        raise ValueError("stale recovery measurements " + i)
                    measures[i] = entry["measurement"]
                    if i not in revised:
                        extra.append(entry["features"])
                if not r["reason"]:
                    initial = scores.pop(i)
                    if i in revised:
                        retry, entry = revised.pop(i)
                        if retry["prior_image_hashes"] != r["image_hashes"] or any(
                            r[k] != retry[k]
                            for k in ("grade", "psa_cert", "source", "original_image_paths", "label_read")
                        ):
                            raise ValueError("wrong clip job " + i)
                        r = retry
                        if not r["reason"]:
                            measures[i] = entry["measurement"]
                            extra.append(entry["features"])
                            replaced.add(i)
                    if not r["reason"]:
                        r["clip_scores"] = {k: m.get("residual_clip_scores", initial[k]) for k, m in r["scans"].items()}
                inventory[i] = {
                    k: r.get(k)
                    for k in (
                        "id",
                        "source",
                        "source_record_id",
                        "grade",
                        "year",
                        "original_image_paths",
                        "psa_cert",
                        "item_name",
                    )
                }
                if not r["reason"]:
                    r["measure"] = measures[i]
                reason = screen(r, manual)
                if reason:
                    reasons[i] = reason
                    if r.get("label_read"):
                        inventory[i].update(
                            printed_grade=r["label_read"]["grade"], printed_identity=r.get("printed_title")
                        )
                    continue
                confirm(r)
                rows.append(r)
    if not partial and (len(inventory) != sum(TOTAL.values()) or recovered or scores or revised):
        raise ValueError("incomplete inventory")
    return rows, inventory, reasons, files, extra, replaced


def record(r, weight):
    meta = {
        k: r[k]
        for k in (
            "id",
            "record_id",
            "physical_card_id",
            "card_design_id",
            "design_family",
            "design_corroborated",
            "psa_cert",
            "grade",
            "source",
            "source_record_id",
            "year",
            "manufacturer",
            "set_name",
            "card_number",
            "subject",
            "sport",
            "variation",
            "card_material",
            "material_basis",
            "era",
            "original_image_paths",
            "paths",
            "image_hashes",
            "perceptual_hashes",
            "split",
            "item_name",
            "test_cohort",
            "prior_splits",
            "historical_eligible",
            "paired_eligible",
            "focus_set",
            "repeat_ids",
        )
    }
    scans = r["scans"]
    meta.update(
        dataset_version="v6",
        prior_fit_overlap=any(s.endswith(("_train", "_val")) for s in r["prior_splits"]),
        grade_verification_status="printed_grade_title_and_three_certificate_reads_agree",
        source_archive="sparky2" if r["source"] == "fc" else "sparky1",
        crop_method=r.get("crop_method", "independent_edges"),
        clip_scores=r["clip_scores"],
        removed_outside_paper={k: m.get("removed_outside_paper", [0, 0, 0, 0]) for k, m in scans.items()},
        original_image_sizes={k: m["raw_size"] for k, m in scans.items()},
        orientation=("landscape" if scans["front"]["turns"] % 2 else "portrait"),
        card_dimensions={k: m["native_size"] for k, m in scans.items()},
        original_image_hashes={k: m["sha256"] for k, m in scans.items()},
        crop_coordinates={k: m["source_quad"] for k, m in scans.items()},
        crop_confidence={k: m["support"] for k, m in scans.items()},
        processed_image_paths=r["paths"],
        saved_sizes={k: m["saved_size"] for k, m in scans.items()},
        source_quarter_turns={k: m["turns"] for k, m in scans.items()},
        feature_extraction_version="v6.2",
        already_cropped=True,
        label_leakage_status="six_views_screened",
        duplicate_status="best_repeat" if r["repeat_ids"] else "unique_in_screen",
        image_quality_status="passed",
        review_status="automated_checks_passed",
        sample_weight=weight,
    )
    return meta


def manifest_metrics(rows, w):
    return {
        "count": len(rows),
        "grade": dict(sorted(Counter(r["grade"] for r in rows).items())),
        "era": dict(Counter(r["era"] for r in rows)),
        "source": dict(Counter(r["source"] for r in rows)),
        "sport": dict(Counter(r["sport"] for r in rows)),
        "orientation": dict(Counter(r["orientation"] for r in rows)),
        "target_sets": dict(Counter(r["focus_set"] for r in rows if r["focus_set"])),
        "material_hints": dict(Counter(r["card_material"] or "unknown" for r in rows)),
        "era_by_grade": {
            e: dict(Counter(r["grade"] for r in rows if r["era"] == e)) for e in sorted({r["era"] for r in rows})
        },
        "source_by_grade": {
            s: dict(Counter(r["grade"] for r in rows if r["source"] == s)) for s in sorted({r["source"] for r in rows})
        },
        "effective_grade_mass": {
            g: round(sum(w.get(r["id"], 1.0) for r in rows if r["grade"] == g), 3) for g in range(1, 11)
        },
    }


def build(work, history_dir, out, partial=False):
    out.mkdir(parents=True, exist_ok=True)
    rows, inventory, reasons, files, extra, replaced = load(work, history_dir, partial)
    print("complete source rows", len(inventory), "eligible for identity checks", len(rows), flush=True)
    rows, blocked, near = reconcile(rows, history(history_dir))
    reasons.update(blocked)
    print("copies after dedup", len(rows), "near matches", len(near), flush=True)
    counts = partition(rows)
    w = weights(rows)
    pairs = ranking(rows)
    print("partitions", counts, "ranking", len(pairs), flush=True)
    rows.sort(key=lambda r: key("release|" + r["id"]))
    records = [record(r, w.get(r["id"])) for r in rows]
    index = {r["id"]: r for r in records}
    if len(index) + len(reasons) != len(inventory) or set(reasons) & set(index):
        raise ValueError("unaccounted records")
    measures = {r["id"]: r["measure"] for r in rows}
    save(out / "manifest.jsonl", records)
    split_metrics = {}
    for name in SPLITS:
        subset = [r for r in records if r["split"] == name]
        save(out / (name + ".jsonl"), subset)
        split_metrics[name] = manifest_metrics(subset, w)
    save(out / "same_card_pairs_train.jsonl", pairs)
    train = [r for r in records if r["split"] == "train"]
    schedule = list(epoch(train, 0))
    save(out / "epoch_000.jsonl", schedule)
    save(
        out / "training_weights.jsonl",
        ({"id": r["id"], "weight": w[r["id"]]} for r in records if r["split"] == "train"),
    )
    save(out / "quarantine.jsonl", (dict(inventory[i], reason=reasons[i]) for i in sorted(reasons)))
    save(
        out / "label_evidence.jsonl",
        (
            {
                "id": r["id"],
                "title_ocr": r["printed_title"],
                "grade_read": r["label_read"],
                "front_certificate": r["scans"]["front"]["codes"],
                "back_certificate": r["scans"]["back"]["codes"],
            }
            for r in rows
        ),
    )
    table(
        out / "similarity_review.csv",
        ["first", "second", "hamming_bits", "min_correlation", "max_intensity_difference"],
        near,
    )
    table(
        out / "copy_resolution.csv",
        ["id", "source", "outcome", "split", "cert_candidate", "reason"],
        (
            (
                i,
                q["source"],
                "included" if i in index else "quarantined",
                index.get(i, {}).get("split"),
                q.get("psa_cert"),
                reasons.get(i, ""),
            )
            for i, q in sorted(inventory.items())
        ),
    )
    table(
        out / "test_cohorts.csv",
        ["id", "cohort", "prior_splits", "same_v5_test", "previous_paired_sample", "prior_fit_overlap"],
        (
            (
                r["id"],
                r["test_cohort"],
                "|".join(r["prior_splits"]),
                r["historical_eligible"],
                r["paired_eligible"],
                r["prior_fit_overlap"],
            )
            for r in records
            if r["split"] == "test"
        ),
    )
    table(
        out / "test_no_prior_fit.csv",
        ["id", "physical_card_id", "test_cohort", "source", "grade"],
        (
            (r["id"], r["physical_card_id"], r["test_cohort"], r["source"], r["grade"])
            for r in records
            if r["split"] == "test" and not r["prior_fit_overlap"]
        ),
    )

    def emit():
        seen = set()
        for file in [*files, None]:
            for f in extra if file is None else read(file):
                i = f["id"]
                if i not in index or (file is not None and i in replaced):
                    continue
                if i in seen or any(index[i][k] != f[k] for k in ("grade", "source", "sport")):
                    raise ValueError(i)
                seen.add(i)
                result = corrected(f, measures[i])
                if len(result["features"]) != 23 or not all(map(math.isfinite, result["features"].values())):
                    raise ValueError(i)
                extras.update([result["condition"]["border_hint"]])
                yield result
        if len(seen) != len(index):
            raise ValueError("missing features")

    extras = Counter()
    save(out / "cv_features_v6.jsonl", emit())
    by_source = defaultdict(Counter)
    for i, reason in reasons.items():
        by_source[inventory[i]["source"]][reason] += 1
    audit = {r["id"]: r for r in csv_rows(history_dir / "review.csv")}
    new = {r["id"]: r["cohort"] for r in csv_rows(history_dir / "expansion_candidates.csv")}
    table(
        out / "v5_review_resolution.csv",
        ["id", "v5_flags", "outcome", "v6_split", "reason"],
        (
            (
                i,
                q["flags"],
                "rebuilt" if i in index else "quarantined",
                index.get(i, {}).get("split"),
                reasons.get(i, ""),
            )
            for i, q in sorted(audit.items())
            if i in inventory
        ),
    )
    if not partial and (not set(audit) <= inventory.keys() or not set(new) <= inventory.keys()):
        raise ValueError("missing audit IDs")
    report = dict(
        release="v6",
        partial=partial,
        source_records=len(inventory),
        records=len(records),
        views=6 * len(records),
        excluded=len(reasons),
        exclusion_counts=Counter(reasons.values()),
        quarantine_by_source=by_source,
        design_keys=len({r["card_design_id"] for r in records if r["card_design_id"]}),
        splits=split_metrics,
        overall=manifest_metrics(records, w),
        candidate_repeats=len(blocked),
        crop_methods=Counter(r["crop_method"] for r in records),
        near_pairs=len(near),
        centering_valid={k: sum(m[k]["valid"] for m in measures.values()) for k in ("front", "back")},
        pair_count=len(pairs),
        pair_deltas=Counter(r["grade_delta"] for r in pairs),
        pair_sources=Counter(r["source_low"] + "->" + r["source_high"] for r in pairs),
        test_cohorts=Counter(r["test_cohort"] for r in records if r["split"] == "test"),
        historical_test=sum(r["historical_eligible"] and r["split"] == "test" for r in records),
        test_no_prior_fit=sum(not r["prior_fit_overlap"] and r["split"] == "test" for r in records),
        historical_paired=sum(r["paired_eligible"] and r["split"] == "test" for r in records),
        v5_flagged_rebuilt=len(set(audit) & index.keys()),
        v5_flagged_quarantined=len(set(audit) & reasons.keys()),
        candidates_added=Counter(new[i] for i in new if i in index),
        border_hint=extras,
        effective_train_size=round(sum(w.values()) ** 2 / sum(v**2 for v in w.values())),
        sampling_epoch_0=dict(
            seed=6226,
            draws=len(schedule),
            distinct_ids=len({r["id"] for r in schedule}),
            grades=Counter(train[x["train_index"]]["grade"] for x in schedule),
        ),
        historical_overlaps=Counter(k for r in records for k in r["prior_splits"]),
    )
    (out / "distribution.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print("wrote", out, len(index), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("history", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--partial", action="store_true", help="Run on complete chunks only, for development")
    a = p.parse_args()
    build(a.work, a.history, a.output, a.partial)
