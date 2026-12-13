"""Select disjoint geometry and barcode retry jobs from the frozen parent build."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from v6_groups import csv_rows, read

GEOMETRY = {
    "inconsistent_face_dimensions",
    "possible_holder_inset",
    "edge_fit_front",
    "edge_fit_back",
    "edges_missing_back",
    "edges_missing_front",
    "weak_edge_fit",
    "unresolved_clip",
    "suspect_surround",
    "header_proximity",
    "inconsistent_refined_dimensions",
}
LABELS = {
    "unverified_front_certificate",
    "unverified_back_certificate",
    "ambiguous_grade_glyph",
    "inconsistent_holder_orientation",
    "cannot_locate_header",
}


def write(path, records):
    with path.open("x") as f:
        for r in records:
            print(json.dumps(r, separators=(",", ":")), file=f)


def run(old, out):
    out.mkdir(mode=0o700, exist_ok=True, parents=True)
    urgent = {q["candidate_id"] for q in csv_rows(old / "training_sample_review/quarantine_leads.csv")}
    rejected = {q["id"]: q["reason"] for q in read(old / "all_sports_psa_v6/quarantine.jsonl")}
    groups = defaultdict(list)
    checks = defaultdict(list)
    for path in sorted((old / "mirror/parts/render").glob("*/*.jsonl")):
        for r in read(path):
            n = 2 if r["source"] == "fc" else 1
            if rejected.get(r["id"]) in GEOMETRY:
                r["previous"] = rejected[r["id"]]
                groups[n].append(r)
            elif r["reason"] in LABELS:
                if (
                    r["reason"]
                    in {"inconsistent_holder_orientation", "ambiguous_grade_glyph", "unverified_front_certificate"}
                    and not r["scans"]["back"]["codes"]
                ):
                    continue
                r["recheck"] = r.pop("reason")
                r["reason"] = None
                checks[n].append(r)
    for n in (1, 2):
        groups[n].sort(key=lambda r: (r["id"] not in urgent, r["id"]))
        checks[n].sort(
            key=lambda r: (
                r["recheck"] == "unverified_back_certificate",
                r["recheck"] == "cannot_locate_header",
                r["id"],
            )
        )
        write(out / f"jobs{n}.jsonl", groups[n])
        write(out / f"checks{n}.jsonl", checks[n])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("old", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    run(a.old, a.out)
