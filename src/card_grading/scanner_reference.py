"""Make a private working reference from frozen scanner cases and operator-confirmed returns.

python -m card_grading.scanner_reference --library my_cards --pilot logs/dataset_build_v6/scanner_v6 --out NEW_DIR
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from card_grading import capture, catalogue, duplicates, specimens
from card_grading.app_settings import read_catalogue

FIELDS = ("physical_card_id", "card_id", "year", "brand", "card_number", "player", "dpi", "missing_dpi",
          "specimen_id", "capture_id", "match_status", "independent_grade", "grade_source", "certificate",
          "verified_date", "second_scan_reference", "evaluation_status")


def match(pilot, library, rows, links, outcomes):
    cards = {r["card_id"]: r for r in rows}
    groups = defaultdict(list)
    for cid, link in links.items():
        groups[link["specimen_id"]].append(cards[cid])
    used = Counter(links[r["card_id"]]["specimen_id"] for r in pilot if r["card_id"] in links)
    for item in pilot:
        result = {k: item[k] for k in FIELDS[:8]}
        result["evaluation_status"] = "pending"
        cid = item["card_id"]
        card = cards.get(cid)
        if card is None:
            yield dict(result, match_status="missing_card")
            continue
        sid = links[cid]["specimen_id"]
        if used[sid] != 1 or not duplicates.original(card) or (card.get("same_as") and not card.get("duplicate")):
            yield dict(result, match_status="check_copy")
            continue
        if any(str(card.get(k)) != str(item[k]) for k in (*specimens.IDENTITY, "dpi")):
            yield dict(result, match_status="check_identity")
            continue
        expected = {side: item["files"][side]["sha256"] for side in ("front", "back")}
        if specimens.face_hashes(library, card) != expected:
            yield dict(result, match_status="check_scans")
            continue
        result.update(specimen_id=sid, capture_id=links[cid]["capture_id"], match_status="matched")
        for other in groups[sid]:
            if (str(other.get("dpi")) == str(item["missing_dpi"]) and other.get("duplicate") == duplicates.RESCAN
                    and not duplicates.pending(other) and len(specimens.face_hashes(library, other)) == 2):
                result["second_scan_reference"] = other["card_id"]
                break
        confirmed = []
        for cap, snapshot, outcome in outcomes.get(sid, []):
            if (cap == result["capture_id"] and snapshot["hashes"] == expected and
                    all(snapshot[k] == item[k] for k in specimens.IDENTITY) and
                    outcome.get("verification") == "operator_confirmed" and
                    outcome.get("evidence") in specimens.SOURCES):
                confirmed.append(outcome)
        if len(confirmed) == 1:
            verdict = confirmed[0]
            result.update(independent_grade=verdict["grade"], grade_source=verdict["evidence"],
                          certificate=verdict["certificate"], verified_date=verdict["verified_date"],
                          evaluation_status="eligible" if verdict["grade"].isdigit() else "half_grade")
        elif outcomes.get(sid):
            result["evaluation_status"] = "check_evidence"
        yield result


def export(library: Path, pilot: Path, out: Path):
    if any(out.resolve().is_relative_to(p.resolve()) for p in (library, pilot)):
        raise ValueError("Keep working references outside the frozen pilot and collection.")
    pending = (pilot / "pending.jsonl").read_bytes()
    expected = hashlib.sha256(pending).hexdigest() + "  pending.jsonl"
    if expected not in (pilot / "SHA256SUMS").read_text().splitlines():
        raise ValueError("Frozen pilot inventory checksum mismatch.")
    cases = list(map(json.loads, pending.splitlines()))
    if not cases or len({r["card_id"] for r in cases}) != len(cases):
        raise ValueError("Expected unique scanner captures.")
    if not catalogue.catalogue_exists(library):
        raise ValueError("Choose an existing card library.")
    out.mkdir(mode=0o700, parents=True)
    with capture.catalogue_lock(library):
        _, rows = read_catalogue(library)
        links = specimens.registry(library, rows)
        outcomes = defaultdict(list)
        for sid, cap, snapshot, result in catalogue.review_data(
                library, "SELECT specimen_id,capture_id,snapshot,result FROM grading_submissions "
                         "WHERE result IS NOT NULL AND voided_at IS NULL"):
            outcomes[sid].append((cap, json.loads(snapshot), json.loads(result)))
        records = list(match(cases, library, rows, links, outcomes))
    with (out / "reference_grades.csv").open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(records)
    summary = dict(captures=len(links), pilot=len(cases), matches=Counter(r["match_status"] for r in records),
                   outcomes=Counter(r["evaluation_status"] for r in records),
                   second_scans=sum(bool(r.get("second_scan_reference")) for r in records))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("library", "pilot", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(export(**vars(parser.parse_args()))))
