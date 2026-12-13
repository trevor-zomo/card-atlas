#!/usr/bin/env python3
"""Reconcile the six-view PSA manifests, image audits, slab scans and ranking data.

Run this on private copies of the audit outputs. The CSV is a review list, never a
deletion list. Source records and splits are read only. See docs/dataset_audit_v5.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from audit_card_images import VIEWS
from card_ladder_index import cert_dedup_key
from export_training_pairs import SPLITS
from extract_card_cv_features import CENTERING_MIN_CONFIDENCE, FEATURE_NAMES

# A screening rule for auction lots. Restrict it to the two archives to avoid
# matching product names such as "E98 Set of 30" and "Museum Collection".
LOT = re.compile(
    r"^\s*\(\d+\)|\b(?:collection|group(?:ing)?|cards|singles|set|lot|run)\s*\(\d+|"
    r"\b(?:trio|pair|both PSA|all PSA|each PSA|graded set)\b",
    re.I,
)


def read(path):
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            try:
                yield json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{n}: {exc}") from exc


def checked(path, expected):
    """Require exactly one report per expected card, even for failed/empty barcode reads."""
    remaining = set(expected)
    for row in read(path):
        cid = row["id"]
        if cid not in remaining:
            raise ValueError(f"{path}: duplicate or unexpected ID {cid}")
        remaining.remove(cid)
        if row.get("error") or row.get("errors"):
            raise ValueError(f"{path}: read failure for {cid}: {row.get('error') or row.get('errors')}")
        yield cid, row
    if remaining:
        raise ValueError(f"{path}: missing {len(remaining)} IDs, e.g. {min(remaining)}")


def load_manifest(dataset):
    rows = {}
    for row in read(dataset / "manifest.jsonl"):
        cid, grade = row["id"], row["grade"]
        if not cid or cid in rows or type(grade) is not int or not 1 <= grade <= 10:
            raise ValueError(f"Invalid or repeated card ID or grade at {cid!r}")
        if not cid.startswith(row["source"] + "_") or Path(cid).name != cid:
            raise ValueError(f"Invalid source or ID at {cid}")
        if row["paths"] != {k: f"cards/psa{grade}/{cid}/{k}.jpg" for k in VIEWS}:
            raise ValueError(f"Unexpected grade, card or view path at {cid}")
        rows[cid] = row
    split = {}
    for name in SPLITS:
        for row in read(dataset / f"{name}.jsonl"):
            cid = row["id"]
            if cid in split or rows.get(cid) != row:
                raise ValueError(f"Duplicate or inconsistent {name} row at {cid}")
            split[cid] = name
    if split.keys() != rows.keys() or set(split.values()) != set(SPLITS):
        raise ValueError("The three nonempty splits must partition the manifest")
    return rows, split


def audit_images(folder, rows, flags):
    groups = {"front": defaultdict(list), "back": defaultdict(list), "both": defaultdict(list)}
    sizes = {}
    a = checked(folder / "images1.jsonl", rows)
    b = checked(folder / "images2.jsonl", rows)
    for (cid, record), (other, replica) in zip(a, b, strict=True):
        hashes = record["sha256"]
        if cid != other or hashes != replica["sha256"] or set(hashes) != set(VIEWS):
            raise ValueError(f"Replica order or digest mismatch at {cid}")
        for k in VIEWS:
            if not re.fullmatch("[a-f0-9]{64}", hashes[k]):
                raise ValueError(f"Invalid image digest at {cid}/{k}")
            if k in VIEWS[2:] and record[k]["size"] != [320, 320]:
                raise ValueError(f"Invalid corner size at {cid}/{k}")
        for k in ("front", "back"):
            groups[k][hashes[k]].append(cid)
        groups["both"][hashes["front"], hashes["back"]].append(cid)
        if hashes["front"] == hashes["back"]:
            flags[cid].add("identical_sides")
        sizes[cid] = record["front"]["size"]
    return sizes, groups


def audit_barcodes(folder, rows, flags):
    raw_ids = {i for i, r in rows.items() if r["source"] in ("fc", "rea", "hs")}
    certs = {i: {cert_dedup_key(r["psa_cert"])} - {""} for i, r in rows.items()}
    for side in ("front", "back"):
        for i, r in checked(folder / f"barcodes_{side}.jsonl", raw_ids):
            certs[i].update(cert_dedup_key(c) for c in r["codes"] if cert_dedup_key(c))
    by_cert = defaultdict(list)
    for i, readings in certs.items():
        if len(readings) == 1:
            by_cert[next(iter(readings))].append(i)
        elif readings:
            flags[i].add("ambiguous_cert")
        else:
            flags[i].add("missing_cert")
    for i, r in checked(folder / "crops.jsonl", rows):
        for side, readings in r["codes"].items():
            if any(c != "-" for _, c in readings):
                flags[i].add("code_in_" + side)
            elif readings:
                flags[i].add("other_qr")
    return certs, by_cert


def audit_landscape(path, rows, sizes, flags):
    expected = {i for i, (w, h) in sizes.items() if w > h and rows[i]["source"] != "cc"}
    counts = Counter(cards=len(expected))
    for i, row in checked(path, expected):
        front, back = row["front"], row["back"]
        if "side" in front and "side" in back:
            counts["both_located"] += 1
            counts["same_end"] += front["side"] == back["side"]
        for side in ("front", "back"):
            if "new_codes" in row[side]:
                flags[i].add("wrong_window_" + side)
                counts["proposed_views"] += 1
                counts["still_decodable"] += bool(row[side]["new_codes"])
        if "new_codes" in front or "new_codes" in back:
            counts["proposed_cards"] += 1
    return counts


def action(reasons):
    if any(s.startswith("grade_conflict_") for s in reasons) or "identical_sides" in reasons:
        return "01_verify_label_and_sides"
    if reasons.intersection({"ambiguous_cert", "possible_lot", "wax"}):
        return "02_verify_single_card"
    if any(s.startswith(("wrong_window_", "code_in_")) for s in reasons):
        return "03_check_crop"
    if any(s.startswith("cross_split_") for s in reasons):
        return "04_resolve_split_overlap"
    if any(s.startswith("repeat_") for s in reasons):
        return "05_review_repeat"
    return "06_check_identity"


def duplicate_summary(groups, split, rows, flags, label):
    repeated = [ids for ids in groups.values() if len(ids) > 1]
    overlaps = Counter()
    conflicts = 0
    for ids in repeated:
        partitions = {split[i] for i in ids}
        conflict = len({rows[i]["grade"] for i in ids}) > 1
        conflicts += conflict
        for i in ids:
            flags[i].add("repeat_" + label)
            if conflict:
                flags[i].add("grade_conflict_" + label)
            if len(partitions) > 1:
                flags[i].add("cross_split_" + label)
                overlaps[split[i]] += 1
                if "train" in partitions and split[i] != "train":
                    flags[i].add("seen_in_train_" + label)
    return {
        "groups": len(repeated),
        "rows": sum(map(len, repeated)),
        "conflicting_grades": conflicts,
        "cross_split_groups": sum(len({split[i] for i in ids}) > 1 for ids in repeated),
        "cross_split_rows": overlaps,
    }


def write_groups(path, rows, groups, split, certs, flags):
    """Connect possible repeat sales transitively. Leave all split decisions to the next build."""
    parent = {i: i for i in rows}

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for key in ("cert", "front", "back"):
        for ids in groups[key].values():
            if len(ids) < 2:
                continue
            for i in ids[1:]:
                a, b = root(ids[0]), root(i)
                parent[max(a, b)] = min(a, b)
    sizes = Counter(root(i) for i in rows)
    partitions = defaultdict(set)
    for i in rows:
        partitions[root(i)].add(split[i])
    with path.open("w", newline="", encoding="utf-8") as file:
        out = csv.writer(file)
        out.writerow(
            [
                "candidate_group",
                "group_size",
                "existing_splits",
                "id",
                "split",
                "source",
                "sport",
                "year",
                "grade",
                "cert_candidate",
                "flags",
            ]
        )
        for i in sorted(rows, key=lambda i: (root(i), i)):
            row = rows[i]
            key = root(i)
            out.writerow(
                [
                    key,
                    sizes[key],
                    "|".join(sorted(partitions[key])),
                    i,
                    split[i],
                    row["source"],
                    row["sport"],
                    row.get("year"),
                    row["grade"],
                    next(iter(certs[i])) if len(certs[i]) == 1 else "",
                    "|".join(sorted(flags.get(i, ()))),
                ]
            )
    return {
        "groups": len(sizes),
        "multiple_rows": sum(n > 1 for n in sizes.values()),
        "cross_split_groups": sum(len(names) > 1 for names in partitions.values()),
    }


def audit_pairs(path, rows, split):
    pairs = set()
    sources = Counter()
    for row in read(path):
        lo, hi = row["low_id"], row["high_id"]
        if (lo, hi) in pairs or split.get(lo) != "train" or split.get(hi) != "train":
            raise ValueError(f"Duplicate or non-training pair {lo}, {hi}")
        pairs.add((lo, hi))
        grades = rows[lo]["grade"], rows[hi]["grade"]
        origin = rows[lo]["source"], rows[hi]["source"]
        if (
            grades != (row["grade_low"], row["grade_high"])
            or grades[0] >= grades[1]
            or row["grade_delta"] != grades[1] - grades[0]
            or origin != (row["source_low"], row["source_high"])
        ):
            raise ValueError(f"Inconsistent pair {lo}, {hi}")
        sources[" to ".join(origin)] += 1
    return {"count": len(pairs), "source_low_to_high": sources}


def audit(dataset, folder, feature_file, landscape=None):
    rows, split = load_manifest(dataset)
    flags = defaultdict(set)
    sizes, groups = audit_images(folder, rows, flags)
    certs, groups["cert"] = audit_barcodes(folder, rows, flags)
    geometry = audit_landscape(landscape, rows, sizes, flags) if landscape else None
    duplicates = {k: duplicate_summary(g, split, rows, flags, k) for k, g in groups.items()}
    front_ok = back_ok = both_ok = size_changes = 0
    for i, row in checked(feature_file, rows):
        f = row["features"]
        if (
            any(row[k] != rows[i][k] for k in ("source", "sport", "grade"))
            or set(f) != set(FEATURE_NAMES)
            or not all(math.isfinite(v) for v in f.values())
        ):
            raise ValueError(f"Invalid feature record at {i}")
        front = f["front_centering_conf"] >= CENTERING_MIN_CONFIDENCE
        back = f["back_centering_conf"] >= CENTERING_MIN_CONFIDENCE
        front_ok += front
        back_ok += back
        both_ok += front and back
        size_changes += f["front_min_dim"] != min(sizes[i])
    for i, row in rows.items():
        if row["source"] in ("rea", "hs") and LOT.search(row["item_name"]):
            flags[i].add("possible_lot")
        if row["sport"].lower().startswith("wax "):
            flags[i].add("wax")
    summary = {
        "splits": Counter(split.values()),
        "grades": Counter(r["grade"] for r in rows.values()),
        "sources": Counter(r["source"] for r in rows.values()),
        "verified_views": len(rows) * len(VIEWS),
        "cert_in_manifest": sum(bool(cert_dedup_key(r["psa_cert"])) for r in rows.values()),
        "distinct_cert_candidates_per_row": Counter(map(len, certs.values())),
        "duplicates": duplicates,
        "pairs": audit_pairs(dataset / "same_card_pairs_train.jsonl", rows, split),
        "features": {
            "confident_front": front_ok,
            "confident_back": back_ok,
            "confident_both": both_ok,
            "changed_min_dimension": size_changes,
        },
        "flag_counts": Counter(reason for reasons in flags.values() for reason in reasons),
        "landscape": geometry,
        "review_actions": Counter(action(reasons) for reasons in flags.values()),
        "flagged_rows": len(flags),
    }
    summary["candidate_groups"] = write_groups(folder / "card_groups.csv", rows, groups, split, certs, flags)
    with (folder / "review.csv").open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["action", "id", "split", "source", "grade", "cert_candidates", "flags", "front_path"])
        for i in sorted(flags, key=lambda cid: (action(flags[cid]), cid)):
            r = rows[i]
            out.writerow(
                [
                    action(flags[i]),
                    i,
                    split[i],
                    r["source"],
                    r["grade"],
                    "|".join(sorted(certs[i])),
                    "|".join(sorted(flags[i])),
                    r["paths"]["front"],
                ]
            )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("audit_dir", type=Path)
    parser.add_argument("--features", type=Path)
    parser.add_argument("--landscape", type=Path, help="Optional --side landscape JSONL")
    args = parser.parse_args()
    result = audit(args.dataset, args.audit_dir, args.features or args.dataset / "cv_features_v5.jsonl", args.landscape)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
