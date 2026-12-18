"""Reconcile four private sources and audit possible prior exposure without modifying a release."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
from pathlib import Path

from research_archive import CATALOG, PHOTO, check, private_dir

SOURCES = {"cc", "fc", "rea", "hs"}
PARTS = ("train", "val", "calibration", "test")
SCHEMA = """
CREATE TABLE candidates(id TEXT PRIMARY KEY, source TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT,
                        split TEXT, certificate TEXT, grade INTEGER, design_id TEXT, release_copy_id TEXT);
CREATE INDEX cert_lookup ON candidates(certificate);
CREATE TABLE originals(id TEXT, side TEXT, version TEXT, sha256 TEXT, PRIMARY KEY(id,side));
CREATE TABLE catalog(id TEXT PRIMARY KEY, company TEXT, certificate TEXT, kind TEXT);
CREATE TABLE membership(version TEXT, split TEXT, id TEXT, certificate TEXT, PRIMARY KEY(version,split,id));
CREATE INDEX prior_cert ON membership(certificate);
CREATE TABLE exposure(test_id TEXT, version TEXT, split TEXT, evidence TEXT, previously_flagged INTEGER,
                      PRIMARY KEY(test_id,version,split,evidence));
CREATE TABLE inputs(name TEXT PRIMARY KEY, sha256 TEXT);
CREATE VIEW repeated_certificates AS
 SELECT company,certificate,count(*) AS records FROM catalog WHERE certificate IS NOT NULL AND company IS NOT NULL
 GROUP BY company,certificate HAVING count(*)>1;
CREATE TABLE certificate_pairs(
    first_id TEXT, second_id TEXT, first_created TEXT, second_created TEXT, first_chain TEXT, second_chain TEXT,
    same_title INTEGER, same_grade INTEGER, same_vault INTEGER, same_vault_id INTEGER,
    same_front INTEGER, same_back INTEGER, PRIMARY KEY(first_id,second_id));
CREATE VIEW certificate_review AS
 SELECT c.company, c.certificate, p.*, a.decision AS first_decision, b.decision AS second_decision,
        a.split AS first_split, b.split AS second_split
 FROM certificate_pairs p JOIN catalog c ON p.first_id=c.id
 LEFT JOIN candidates a ON p.first_id=a.id LEFT JOIN candidates b ON p.second_id=b.id;
"""


def cert(value):
    raw = str(value or "").strip()
    return (raw.lstrip("0") or None) if raw.isdecimal() else None


def records(path):
    with path.open(encoding="utf-8") as src:
        if path.suffix == ".csv":
            yield from csv.DictReader(src)
        else:
            for line in src:
                yield json.loads(line)


def compare_certificates(db, observations, originals):
    """Store comparisons, never owner or vault identifiers. NULL means evidence is absent."""

    def same(a, b):
        return int(a == b) if a not in (None, "") and b not in (None, "") else None

    for group in observations.values():
        for left, right in combinations(sorted(group, key=lambda r: (r["createdAt"] or "", r["id"])), 2):
            a, b = left["id"], right["id"]
            db.execute(
                "INSERT INTO certificate_pairs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    a,
                    b,
                    left["createdAt"],
                    right["createdAt"],
                    left["blockchain"],
                    right["blockchain"],
                    *(same(left[k], right[k]) for k in ("itemName", "grade", "vault", "vaultId")),
                    *(same(originals.get((a, side)), originals.get((b, side))) for side in ("front", "back")),
                ),
            )


def audit(root, inventory, out, db):
    data = root / "datasets"
    release = data / "all_sports_psa_v7"
    recorded = {}

    def input_file(path):
        with path.open("rb") as src:
            digest = hashlib.sha256()
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
        name = str(path.relative_to(root))
        recorded[name] = digest.hexdigest()
        return path

    db.executescript(SCHEMA)
    raw_bytes = inventory.read_bytes()
    recorded["originals_manifest"] = hashlib.sha256(raw_bytes).hexdigest()
    raw = json.loads(raw_bytes)
    cat = input_file(root / CATALOG)
    provenance = json.loads(input_file(release / "provenance.json").read_text())
    check(
        provenance["catalog_sha256"] == recorded[CATALOG] == raw["files"][CATALOG]["sha256"],
        "Catalog does not match the original inventory and release",
    )
    cc = {}
    observations = defaultdict(list)
    for row in records(cat):
        cid = "cc_" + row["id"]
        company = (row.get("gradingCompany") or "").strip().upper() or None
        serial = cert(row.get("gradingID")) if company == "PSA" else (row.get("gradingID") or None)
        db.execute("INSERT INTO catalog VALUES(?,?,?,?)", (cid, company, serial, row["type"]))
        if company and serial:
            fields = ("createdAt", "blockchain", "itemName", "grade", "vault", "vaultId")
            observations[company, serial].append({"id": cid, **{k: row.get(k) for k in fields}})
        if row["type"] == "Card":
            cc[cid] = serial if company == "PSA" else None
    originals = {}
    for name, info in raw["files"].items():
        if name == CATALOG:
            continue
        m = PHOTO.fullmatch(name)
        check(m and "cc_" + m[2] in cc, "Unknown original")
        cid = "cc_" + m[2]
        db.execute("INSERT INTO originals VALUES(?,?,?,?)", (cid, m[3], m[1], info["sha256"]))
        originals[cid, m[3]] = info["sha256"]
    compare_certificates(db, observations, originals)

    by_id, by_cert = defaultdict(set), defaultdict(set)
    history = {}

    def member(version, split, cid, certificate):
        check(split in PARTS and cid, "Invalid historical membership")
        key = (version, split, cid)
        if key in history:
            check(history[key] == certificate, "Inconsistent historical certificate")
            return
        history[key] = certificate
        if split != "test":
            by_id[cid].add((version, split))
            if certificate:
                by_cert[certificate].add((version, split))

    for version in (1, 2, 3, 5, 6):
        folder = data / ("all_sports_psa" if version == 1 else f"all_sports_psa_v{version}")
        for split in PARTS:
            if split == "calibration" and version < 6:
                continue
            for row in records(input_file(folder / f"{split}.jsonl")):
                cid = ("cc_" if version == 1 else "") + row["id"]
                member(f"v{version}", split, cid, cert(row.get("psa_cert")))
    for row in records(input_file(root / "build/v6/audit/card_groups.csv")):
        # Barcode candidates extend the supplied v5 certificate evidence.
        if (c := cert(row["cert_candidate"])) and row["split"] != "test":
            by_cert[c].add(("v5-barcode", row["split"]))
    for split in ("train", "val"):
        for row in records(input_file(data / "vlm_distill_v4" / f"distill_{split}.jsonl")):
            for cid in row["card_id"].split("|"):
                if not cid:
                    continue
                if "cc_" + cid in cc:
                    cid = "cc_" + cid
                member("v4-distill", split, cid, cc.get(cid))
    db.executemany("INSERT INTO membership VALUES(?,?,?,?)", ((*k, v) for k, v in history.items()))

    ledger = {}
    for row in records(input_file(release / "copy_resolution.csv")):
        cid = row["id"]
        check(
            row["source"] in SOURCES and cid not in ledger and cid.startswith(row["source"] + "_"),
            "Unknown or duplicate source identity",
        )
        check(row["outcome"] in ("included", "quarantined"), "Unknown release decision")
        if row["source"] == "cc":
            check(cid in cc, "Noncard or missing Collector Crypt match")
        ledger[cid] = row
    clean = {r["id"] for r in records(input_file(release / "test_no_prior_fit.csv"))}
    seen, hashes, certificates, copies, test = set(), set(), set(), set(), set()
    hits = Counter()
    excluded = set()
    cc_checks = 0
    for split in PARTS:
        for row in records(input_file(release / f"{split}.jsonl")):
            cid, c = row["id"], cert(row["psa_cert"])
            entry = ledger[cid]
            check(
                cid not in seen and c and c not in certificates and row["physical_card_id"] not in copies,
                "Repeated record, certificate or release copy",
            )
            check(
                entry["outcome"] == "included"
                and entry["split"] == row["split"] == split
                and entry["source"] == row["source"]
                and cert(entry["cert_candidate"]) == c,
                "Ledger conflict",
            )
            seen.add(cid)
            certificates.add(c)
            copies.add(row["physical_card_id"])
            for k, n in (("original_image_hashes", 2), ("image_hashes", 6)):
                check(len(row[k]) == n, "Incomplete image hashes")
                for digest in row[k].values():
                    check(digest and digest not in hashes, "Repeated image hash")
                    hashes.add(digest)
            if row["source"] == "cc":
                check(cc[cid] == c, "Source certificate conflict")
                for side in ("front", "back"):
                    check(originals[cid, side] == row["original_image_hashes"][side], "Source photo conflict")
                    cc_checks += 1
            entry.update(grade=row["grade"], design=row.get("card_design_id"), copy=row["physical_card_id"])
            if split == "test":
                test.add(cid)
                check((cid in clean) == (not row["prior_fit_overlap"]), "Frozen cohort conflict")
                for version, part in by_id[cid] | by_cert[c]:
                    evidence = "+".join(
                        key for key, pool in (("id", by_id[cid]), ("cert", by_cert[c])) if (version, part) in pool
                    )
                    db.execute(
                        "INSERT INTO exposure VALUES(?,?,?,?,?)", (cid, version, part, evidence, int(cid not in clean))
                    )
                    if cid in clean:
                        hits[f"{version}_{part}"] += 1
                        excluded.add(cid)
    check(
        clean <= test and seen == {i for i, e in ledger.items() if e["outcome"] == "included"},
        "Split union differs from ledger",
    )
    db.executemany(
        "INSERT INTO candidates VALUES(?,?,?,?,?,?,?,?,?)",
        (
            (
                i,
                r["source"],
                r["outcome"],
                r["reason"],
                r["split"] or None,
                cert(r["cert_candidate"]),
                r.get("grade"),
                r.get("design"),
                r.get("copy"),
            )
            for i, r in ledger.items()
        ),
    )
    db.executemany("INSERT INTO inputs VALUES(?,?)", recorded.items())
    review = db.execute(
        "SELECT count(*),count(same_front+same_back),count(*) FILTER (WHERE same_front AND same_back),"
        "count(*) FILTER (WHERE first_split IS NOT NULL AND second_split IS NOT NULL) FROM certificate_review"
    ).fetchone()
    db.commit()
    check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "Database integrity check failed")
    with (out / "test_no_prior_fit_extended.csv").open("x", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "physical_card_id", "test_cohort", "source", "grade"])
        for r in records(release / "test_no_prior_fit.csv"):
            if r["id"] not in excluded:
                writer.writerow([r[k] for k in ("id", "physical_card_id", "test_cohort", "source", "grade")])
    return dict(
        source_candidates=len(ledger),
        accepted=len(seen),
        quarantined=len(ledger) - len(seen),
        sources=dict(Counter(r["source"] for r in ledger.values())),
        checked_cc_faces=cc_checks,
        repeated_certificates=db.execute("SELECT count(*) FROM repeated_certificates").fetchone()[0],
        certificate_pairs=dict(
            zip(("pairs", "both_photographed", "both_faces_identical", "both_admitted"), review, strict=True)
        ),
        hashes=len(hashes),
        test=len(test),
        previous_cohort=len(clean),
        additional_by_split=dict(hits),
        additional_ids=len(excluded),
        extended_cohort=len(clean - excluded),
    )


def build(root, manifest, output):
    private_dir(output.parent)
    check(not output.exists() and not output.is_symlink(), "Choose a new private output")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "audit"
        stage.mkdir(mode=0o700)
        with closing(sqlite3.connect(stage / "research.sqlite")) as db:
            summary = audit(root, manifest, stage, db)
        (stage / "report.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        stage.rename(output)
    return summary


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "manifest", "output"):
        parser.add_argument(name, type=Path)
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
