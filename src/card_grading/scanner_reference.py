"""Make a private working reference from frozen scanner cases and operator-confirmed returns.

python -m card_grading.scanner_reference --library my_cards --pilot logs/dataset_build_v6/scanner_v6 --out NEW_DIR
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from card_grading import capture, catalogue, duplicates, specimens
from card_grading.app_settings import read_catalogue

FIELDS = ("physical_card_id", "card_id", "year", "brand", "card_number", "player", "dpi", "missing_dpi",
          "specimen_id", "capture_id", "match_status", "independent_grade", "grade_source", "certificate",
          "verified_date", "second_scan_reference", "evaluation_status", "check_fields")


def match(pilot, library, rows, links=None, outcomes=None):
    """Use the same copy and image checks for blinded pulls and confirmed outcomes."""
    cards = {r["card_id"]: r for r in rows}
    if len(cards) != len(rows):
        raise ValueError("Ambiguous card IDs in the collection.")
    roots = ({cid: link["specimen_id"] for cid, link in links.items()} if links is not None else
             {cid: root["card_id"] for cid, root in specimens.original_cards(rows).items()})
    groups = defaultdict(list)
    for cid, group in roots.items():
        groups[group].append(cards[cid])
    used = Counter(roots[r["card_id"]] for r in pilot if r["card_id"] in roots)
    current = (specimens.projections(library, rows, links=links, selected={r["card_id"] for r in pilot})
               if links is not None else {})
    for item in pilot:
        result = {k: item[k] for k in FIELDS[:8]}
        result["evaluation_status"] = "pending"
        cid = item["card_id"]
        card = cards.get(cid)
        if card is None:
            yield dict(result, match_status="missing_card")
            continue
        sid = roots[cid]
        if used[sid] != 1 or not duplicates.original(card) or (card.get("same_as") and not card.get("duplicate")):
            yield dict(result, match_status="check_copy")
            continue
        expected = {side: item["files"][side]["sha256"] for side in ("front", "back")}
        actual = specimens.face_hashes(library, card)
        details = [k for k in (*specimens.IDENTITY, "dpi") if str(card.get(k)) != str(item[k])]
        changed = [side for side in expected if actual.get(side) != expected[side]]
        if details or changed:
            if links is None:
                for side in expected:
                    if side not in actual:
                        evidence = "missing"
                    elif side not in changed:
                        evidence = "pilot"
                    elif actual[side] == item["files"][side].get("original_sha256"):
                        evidence = "archived_original"
                    else:
                        evidence = "different"
                    result[side + "_match"] = evidence
            yield dict(result, match_status="check_identity" if details else "check_scans",
                       check_fields=" ".join(details + changed))
            continue
        result["match_status"] = "matched"
        for other in groups[sid]:
            if (str(other.get("dpi")) != str(item["missing_dpi"]) or other.get("duplicate") != duplicates.RESCAN
                    or duplicates.pending(other)
                    or any(other.get(k) and other[k] != card[k] for k in specimens.IDENTITY)):
                continue
            faces = specimens.face_hashes(library, other)
            if len(set(faces.values())) == 2 and set(faces.values()).isdisjoint(expected.values()):
                result["second_scan_reference"] = other["card_id"]
                break
        if links is None:
            yield result
            continue
        result.update(specimen_id=sid, capture_id=links[cid]["capture_id"])
        confirmed = []
        for cap, snapshot, outcome in outcomes.get(sid, []):
            if (cid in current and current[cid].graded == outcome and
                    cap == result["capture_id"] and snapshot["hashes"] == expected and
                    all(snapshot[k] == item[k] for k in specimens.IDENTITY) and
                    outcome.get("verification") == "operator_confirmed" and
                    outcome.get("evidence") in specimens.SOURCES):
                confirmed.append(outcome)
        if len(confirmed) == len(outcomes.get(sid, [])) == 1:
            verdict = confirmed[0]
            result.update(independent_grade=verdict["grade"], grade_source=verdict["evidence"],
                          certificate=verdict["certificate"], verified_date=verdict["verified_date"],
                          evaluation_status="eligible" if verdict["grade"].isdigit() else "half_grade")
        elif outcomes.get(sid):
            result["evaluation_status"] = "check_evidence"
        yield result


def pull_list(library, cases, out, digest):
    """Check an existing SQLite library without running migrations, imports or UUID allocation."""
    import fcntl

    lock = library / capture.LOCK_FILE
    db_path = (library / catalogue.CATALOGUE_DB_FILE).resolve()
    if not lock.is_file() or not db_path.is_file():
        raise ValueError("The read-only pull list needs an existing SQLite library and its lock file.")
    with lock.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            meta = catalogue._get_meta(db)
            if catalogue.csv_mirror() and not catalogue._db_matches_csv(
                    meta, catalogue._csv_signature(library / catalogue.CATALOGUE_FILE)):
                raise ValueError("The CSV has changed. Reconcile it with the library before selecting cards.")
            _, rows = catalogue._read_db_rows(db, meta)
        checked = list(match(cases, library, rows))

    by_id = {r["card_id"]: r for r in rows}
    ready, review = [], []
    observed = {f"library_{k}": k for k in (*specimens.IDENTITY, "dpi")}
    review_fields = ["match_status", "check_fields", "front_match", "back_match"]
    for record in checked:
        card = by_id.get(record["card_id"], {})
        row = {k: record[k] for k in FIELDS[:8]}
        row.update(batch=card.get("batch", ""), position=card.get("position", ""))
        if record["match_status"] == "matched":
            row["second_scan_reference"] = record.get("second_scan_reference", "")
            ready.append(row)
        else:
            row.update({key: record.get(key, "") for key in review_fields})
            row.update({key: card.get(field, "") for key, field in observed.items()})
            review.append(row)

    out.mkdir(mode=0o700, parents=True)
    for filename, items, extra in (("pull_list.csv", ready, ["second_scan_reference"]),
                                   ("review.csv", review, [*review_fields, *observed])):
        with (out / filename).open("x", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["batch", "position", *FIELDS[:8], *extra])
            writer.writeheader()
            writer.writerows(sorted(items, key=lambda r: (
                r["batch"], int(r["position"]) if str(r["position"]).isdigit() else -1, r["card_id"])))
    summary = dict(pilot=len(cases), pilot_sha256=digest, ready=len(ready), review=len(review),
                   missing_dpi=Counter(str(r["missing_dpi"]) for r in ready if not r["second_scan_reference"]))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def export(library: Path, pilot: Path, out: Path, *, pull_list_only=False):
    if any(out.resolve().is_relative_to(p.resolve()) for p in (library, pilot)):
        raise ValueError("Keep working references outside the frozen pilot and collection.")
    pending = (pilot / "pending.jsonl").read_bytes()
    pilot_digest = hashlib.sha256(pending).hexdigest()
    if pilot_digest + "  pending.jsonl" not in (pilot / "SHA256SUMS").read_text().splitlines():
        raise ValueError("Frozen pilot inventory checksum mismatch.")
    cases = list(map(json.loads, pending.splitlines()))
    if not cases or len({r["card_id"] for r in cases}) != len(cases):
        raise ValueError("Expected unique scanner captures.")
    if not catalogue.catalogue_exists(library):
        raise ValueError("Choose an existing card library.")
    if pull_list_only:
        return pull_list(library, cases, out, pilot_digest)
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
    # Always reserve the original IDs, even for missing or disputed captures, plus every linked scan.
    reserved = {item["card_id"] for item in cases}
    held = {links[cid]["specimen_id"] for cid in reserved if cid in links}
    reserved.update(cid for cid, link in links.items() if link["specimen_id"] in held)
    with (out / "excluded_captures.csv").open("x", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["card_id"])
        writer.writerows([cid] for cid in sorted(reserved))
    summary = dict(captures=len(links), pilot=len(cases), matches=Counter(r["match_status"] for r in records),
                   outcomes=Counter(r["evaluation_status"] for r in records),
                   excluded_captures=len(reserved), pilot_sha256=pilot_digest,
                   second_scans=sum(bool(r.get("second_scan_reference")) for r in records))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pull-list-only", action="store_true",
                        help="Read a live library without changes. Export a blinded list and separate conflicts.")
    for name in ("library", "pilot", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(export(**vars(parser.parse_args()))))
