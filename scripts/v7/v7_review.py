"""Resolve earlier training audit queues and generate the blinded annotation workload."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from itertools import groupby

from v6_groups import csv_rows, key
from v6_release import save, table
from v7_match import fingerprint

FACETS = ("corner", "edge", "surface", "structure", "centering", "print", "color", "capture")
STATES = ("present", "absent", "unobservable")


def blind_cases(train, per_grade=500):
    # Prefer a different printing at each draw. Round-robin by era and
    # photography source within a grade, exhausting small cells first.
    seen = set()
    result = []
    for grade, group in groupby(sorted(train, key=lambda r: r["grade"]), key=lambda r: r["grade"]):
        strata = defaultdict(deque)
        for r in group:
            if r["split"] != "train":
                raise ValueError("holdout in reviewer pool")
            strata[r["era"], r["source"]].append(r)
        chosen = []
        spill = []
        while len(chosen) < per_grade and strata:
            for k in sorted(list(strata)):
                queue = strata[k]
                while queue:
                    r = queue.popleft()
                    design = r["card_design_id"] or r["id"]
                    if design in seen:
                        spill.append(r)
                        continue
                    seen.add(design)
                    chosen.append(r)
                    break
                if not queue:
                    del strata[k]
                if len(chosen) == per_grade:
                    break
        chosen += spill[: per_grade - len(chosen)]
        if len(chosen) != per_grade:
            raise ValueError(f"too few grade {grade} records for review")
        result.extend(chosen)
    return sorted(result, key=lambda r: key("v7-blind/" + r["id"]))


def write_review(out, train, index, rejected, options, pairs, review):
    cases = blind_cases(train)
    save(
        out / "defect_review_train.jsonl",
        (
            dict(
                case_id=fingerprint("blind/" + r["id"]),
                paths=r["paths"],
                status="pending",
                labels=dict.fromkeys(FACETS),
                reviewer=None,
            )
            for r in cases
        ),
    )
    # Join keys and labels are never in the same file as the blinded review.
    table(
        out / "defect_review_keys.csv", ["case_id", "id"], ((fingerprint("blind/" + r["id"]), r["id"]) for r in cases)
    )
    edges = {(p["low_id"], p["high_id"]) for p in options}
    selected = {(p["low_id"], p["high_id"]) for p in pairs}
    flagged = list(csv_rows(review / "pair_review.csv"))
    table(
        out / "pair_review_resolution.csv",
        ["low_id", "high_id", "status", "decision"],
        ((q["low_id"], q["high_id"], q["status"], "excluded_from_pairs") for q in flagged),
    )
    t206 = []
    for q in csv_rows(review / "t206_candidates.csv"):
        e = (q["low_id"], q["high_id"])
        result = "included" if e in selected else "eligible_reserve" if e in edges else "excluded"
        t206.append((*e, q["review_order"], result))
    table(out / "t206_resolution.csv", ["low_id", "high_id", "review_order", "decision"], t206)
    by_grade = defaultdict(list)
    for r in train:
        if r["origin"] != "v6" and r["card_design_id"]:
            by_grade[r["card_design_id"], r["grade"]].append(r["id"])

    def matches(a, mid, b):
        return (a, mid) in edges and (mid, b) in edges

    leads = []
    for q in csv_rows(review / "quarantine_leads.csv"):
        i, lo, hi = q["candidate_id"], q["low_id"], q["high_id"]
        leads.append(
            (
                i,
                lo,
                hi,
                q["target"],
                index.get(i, {}).get("split", ""),
                rejected.get(i, {}).get("reason", ""),
                matches(lo, i, hi),
            )
        )
    table(
        out / "quarantine_leads_resolution.csv",
        ["candidate_id", "low_id", "high_id", "target", "split", "reason", "matches_both"],
        leads,
    )
    gaps = []
    for q in csv_rows(review / "missing_grades.csv"):
        lo, hi = q["low_id"], q["high_id"]
        g = int(q["wanted_grade"])
        design = index.get(lo, {}).get("card_design_id")
        valid = [i for i in by_grade[design, g] if matches(lo, i, hi)]
        result = "filled" if valid else "recheck_anchors" if (lo, hi) not in edges else "open"
        gaps.append((lo, hi, g, q["design_id"], design, result, "|".join(sorted(valid))))
    table(
        out / "gap_resolution.csv",
        ["low_id", "high_id", "wanted_grade", "v6_design", "v7_design", "decision", "matched_new_train_ids"],
        gaps,
    )
    # New search list only uses exact corroborated train anchors.
    eligible = {(r["card_design_id"], r["grade"]) for r in train if r["card_design_id"]}
    new_gaps = {}
    for p in sorted(options, key=lambda p: -min(p["front_similarity"], p["back_similarity"])):
        if p["grade_delta"] != 2 or p["source_low"] != p["source_high"]:
            continue
        a, b = index[p["low_id"]], index[p["high_id"]]
        if not (a["design_corroborated"] and b["design_corroborated"]):
            continue
        gap = (p["issue_key"], p["grade_low"] + 1)
        if gap not in eligible:
            new_gaps.setdefault(
                gap,
                (
                    *gap,
                    a["id"],
                    b["id"],
                    a["year"],
                    a["set_name"],
                    a["card_number"],
                    a["subject"],
                    "|".join(a["edition_terms"]),
                    a["source"],
                ),
            )
    table(
        out / "missing_grades.csv",
        [
            "design",
            "wanted_grade",
            "low_id",
            "high_id",
            "year",
            "set_name",
            "card_number",
            "subject",
            "edition_terms",
            "source",
        ],
        sorted(new_gaps.values(), key=lambda x: (x[1] not in (8, 9), -x[1], x[0])),
    )
    return dict(
        blocked_pairs=len(flagged),
        t206_audit=Counter(x[-1] for x in t206),
        priority_candidates=len(leads),
        priority_admitted=sum(bool(x[4]) for x in leads),
        priority_matches_both=sum(x[-1] for x in leads),
        parent_gaps=Counter(x[5] for x in gaps),
        new_gaps=len(new_gaps),
        pending_cases=len(cases),
        completed_annotations=0,
    )
