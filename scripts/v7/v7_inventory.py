"""Join verified candidates to the frozen parent, preserving split assignments and audit history."""

from __future__ import annotations

import html
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from v6_groups import csv_rows, describe, history, key, near_candidates, read
from v6_measure import corrected
from v6_release import confirm, record, save, screen
from v6_validate import digest
from v7_guard import flagged, scores
from v7_match import identify

PARENT_INDEX = "e6586b19e3b9c937036022432cc44ddd38aa67268b8d1842bd0c18bc7e063eb4"
SHARDS = {
    "sparky1_new_catalog": 9538,
    "sparky1_recovery": 9106,
    "sparky2_recovery": 20865,
    "sparky1_supplement": 34654,
    "sparky2_supplement": 12704,
    "sparky1_stock": 9106,
    "sparky2_stock": 20865,
    "sparky1_lines": 9106,
    "sparky2_lines": 20865,
    "sparky1_contours": 3593,
    "sparky2_contours": 12090,
}
NONSPORT = re.compile(
    r"\b(?:disney|star trek|look ['’]n see|u.s. caramel .?presidents|presidents & wives|"
    r"cinema (?:stars|artistes|& tv stars)|lone ranger|world on wheels|marvel deadpool|"
    r"great americans|famous (?:explorers|men|film stars|airmen|aviators)|sea captains|"
    r"scientific inventions and discoveries|inventors|film favourites|winston churchill|albert einstein|"
    r"city flags|sea raiders|semi-barbarous chiefs and rulers|red indians|the bionic woman|"
    r"mc[hH]ale['’]s navy|cantanti 72|topps .?good times|charles chaplin|season pass|playoff pass|"
    r"american indian chiefs|john f\. kennedy|u\.s\. presidents|george washington|harry houdini|"
    r"mars attacks|hollywood stars of the silver screen|"
    r"tv westerns|star wars|presidential portraits|battlestar galactica|garbage pail|marvel masterpieces|"
    r"presidential candidates|american presidents|presidents of the united states|president of the united states)\b",
    re.I,
)


def outside_scope(title):
    title = html.unescape(title)
    if re.search(r"\bbugs bunny\b", title, re.I) and not re.search(r"\b(?:michael jordan|lebron james)\b", title, re.I):
        return True
    if re.search(r"#274 travis scott\b", title, re.I):
        return True
    return bool(NONSPORT.search(title) and not re.search(r"\bbabe ruth\b", title, re.I))


def parent_files(parent):
    if digest(parent / "SHA256SUMS") != PARENT_INDEX:
        raise ValueError("wrong v6 parent")
    for line in (parent / "SHA256SUMS").read_text().splitlines():
        h, path = line.split("  ", 1)
        if not path.startswith("cards/") and digest(parent / path) != h:
            raise ValueError(path)


def batches(work, partial):
    pending = {}
    for folder in (work, work / "extra", work / "stock", work / "lines", work / "contours"):
        for name, n in SHARDS.items():
            correct = work / (
                name.split("_")[-1]
                if name.endswith(("_stock", "_lines", "_contours"))
                else "extra"
                if name.endswith("_supplement")
                else ""
            )
            if folder != correct:
                continue
            for i in range(0, n, 96):
                rel = Path(name) / f"{i // 96:04}.jsonl"
                files = [folder / k / rel for k in ("processed", "measured", "signatures")]
                if partial and not all(f.is_file() for f in files):
                    continue
                rows = list(read(files[0]))
                if not name.endswith(("_stock", "_lines", "_contours")) and len(rows) != min(n - i, 96):
                    raise ValueError(files[0])
                features = {j["features"]["id"]: j for j in read(files[1])}
                signs = {j["id"]: j for j in read(files[2])}
                if name.endswith("_new_catalog"):
                    retry = work / "rerun"
                    paths = [
                        retry / k / "sparky1_catalog_retry" / rel.name for k in ("processed", "measured", "signatures")
                    ]
                    if not partial or all(p.is_file() for p in paths):
                        recovered = {j["id"]: j for j in read(paths[0])}
                        for j, row in enumerate(rows):
                            if row["id"] not in recovered:
                                continue
                            replacement = recovered.pop(row["id"])
                            if (
                                not row["reason"]
                                or replacement["reason"]
                                or any(
                                    row.get(k) != replacement.get(k)
                                    for k in (
                                        "source",
                                        "year",
                                        "grade",
                                        "item_name",
                                        "supplied",
                                        "original_image_paths",
                                    )
                                )
                            ):
                                raise ValueError("invalid catalog override")
                            rows[j] = dict(replacement, catalog_retry=row["reason"])
                        if recovered:
                            raise ValueError("unknown catalog override")
                        features.update({j["features"]["id"]: j for j in read(paths[1])})
                        signs.update({j["id"]: j for j in read(paths[2])})
                for r in rows:
                    rid = r["id"]
                    if name.endswith(("_stock", "_lines", "_contours")):
                        if rid not in pending:
                            if partial:
                                continue
                            raise ValueError("stock overrides a nonfailure " + rid)
                        pending.pop(rid)
                    if r["reason"] and name.endswith("_recovery"):
                        pending[rid] = True
                    feat = sig = None
                    if not r["reason"]:
                        feat = features.pop(rid)
                        sig = signs.pop(rid)
                        if not feat["image_hashes"] == sig["image_hashes"] == r["image_hashes"]:
                            raise ValueError(rid)
                    yield name, r, feat, sig
                if (features or signs) and not partial:
                    raise ValueError(rel)


def minimal(r):
    return {
        k: r.get(k)
        for k in ("id", "source", "source_record_id", "year", "grade", "item_name", "psa_cert", "original_image_paths")
    }


def label(r):
    return dict(
        id=r["id"],
        title_ocr=r["printed_title"],
        grade_read=r["label_read"],
        front_certificate=r["scans"]["front"]["codes"],
        back_certificate=r["scans"]["back"]["codes"],
    )


def bucket(r):
    return r["source"], r["era"], r["grade"]


def assign(base, extra, protected, targets):
    # Keep every retained parent assignment. New cards with earlier fitted
    # exposure are ineligible for any new evaluation subset.
    allrows = base + extra
    sizes = Counter(r["split"] for r in base)
    for r in extra:
        if r["design_family"] in protected:
            if r["prior_fit_overlap"]:
                raise ValueError("protected and previously fitted")
            r["split"] = "test"
            sizes["test"] += 1
        elif r["prior_fit_overlap"] or r["id"] in targets:
            r["split"] = "train"
        else:
            r["split"] = None
    for split, fraction in (("test", 0.075), ("val", 0.075), ("calibration", 0.05)):
        need = round(len(allrows) * fraction) - sizes[split]
        free = defaultdict(list)
        for r in extra:
            if r["split"] is None:
                free[bucket(r)].append(r)
        if need < 0 or need > sum(map(len, free.values())):
            raise ValueError("insufficient independent additions for " + split)
        orig = Counter(bucket(r) for r in allrows)
        allocated = Counter(bucket(r) for r in allrows if r["split"] == split)
        # Largest deficits first. No moved holdouts when a cell is depleted.
        import heapq

        ranks = [(allocated[k] - fraction * orig[k], k) for k in free]
        heapq.heapify(ranks)
        for group in free.values():
            group.sort(key=lambda r: key(split + r["id"]), reverse=True)
        for _ in range(need):
            score, k = heapq.heappop(ranks)
            free[k].pop()["split"] = split
            if free[k]:
                heapq.heappush(ranks, (score + 1, k))
    for r in extra:
        if r["split"] is None:
            r["split"] = "train"
    train = {
        r["card_design_id"]
        for r in allrows
        if r["split"] == "train" and r["design_corroborated"] and r["card_design_id"]
    }
    fitted = {r["design_family"] for r in allrows if r["split"] != "test"}
    for r in allrows:
        r["test_cohort"] = None
        if r["split"] == "test":
            r["test_cohort"] = (
                "unknown"
                if not r["design_corroborated"] or not r["card_design_id"]
                else "familiar"
                if r["card_design_id"] in train
                else "unseen"
                if r["design_family"] not in fitted
                else "ambiguous_or_validation_only"
            )
    return allrows


def adjusted(work):
    directory = work / "bounds"
    result = {}
    for host, section in ((1, "adjusted"), (2, "adjusted"), (1, "tail"), (2, "tail")):
        stem = "adjust" if section == "adjusted" else section
        requests = [r["id"] for r in read(work / f"{stem}{host}.jsonl")]
        n = len(requests)
        for j in range(0, n, 96):
            rel = Path(f"sparky{host}_{section}") / f"{j // 96:04}.jsonl"
            group = list(read(directory / "processed" / rel))
            if [r["id"] for r in group] != requests[j : j + 96]:
                raise ValueError(rel)
            features = {f["features"]["id"]: f for f in read(directory / "measured" / rel)}
            sig = {s["id"]: s for s in read(directory / "signatures" / rel)}
            for r in group:
                if r["reason"]:
                    continue
                i = r["id"]
                f, s = features.pop(i), sig.pop(i)
                if i in result or not r["image_hashes"] == s["image_hashes"] == f["image_hashes"]:
                    raise ValueError("stale refit")
                result[i] = r, f, s
            if features or sig:
                raise ValueError("additional refit records")
    return result


def assemble(old, work, partial=False):
    parent = old / "all_sports_psa_v6"
    parent_files(parent)
    review = old / "training_sample_review"
    priority = {r["candidate_id"] for r in csv_rows(review / "quarantine_leads.csv")}
    excluded = {r["id"]: r for r in read(parent / "quarantine.jsonl")}
    raw = {i: q.copy() for i, q in excluded.items()}
    ev = {r["id"]: r for r in read(parent / "label_evidence.jsonl")}
    sig = {r["id"]: r for r in read(work / "original_signatures.jsonl")}
    feature = {}
    original = []
    protected = set()
    known = set()
    for r in read(parent / "manifest.jsonl"):
        i = r["id"]
        if r["image_hashes"] != sig[i]["image_hashes"]:
            raise ValueError("changed base images")
        raw[i] = minimal(r)
        known.add(r["psa_cert"])
        if outside_scope(r["item_name"]):
            excluded[i] = dict(raw[i], reason="v7_outside_sports_scope")
            continue
        if r["test_cohort"] == "unseen":
            protected.add(r["design_family"])
        r.update(dataset_version="v7", origin="v6", v6_split=r["split"], v6_cohort=r["test_cohort"])
        identify(r, ev[i]["title_ocr"])
        original.append(r)
    ids, certs, _, _ = history(old / "history")
    prior = {r["id"]: r["reason"] for r in read(parent / "quarantine.jsonl")}
    roots = {}
    seen = set()
    extra = []
    by_id = {}
    rail = scores(work)
    revised = adjusted(work)
    for name, r, measurement, s in batches(work, partial):
        i = r["id"]
        fresh = name.endswith("_new_catalog")
        if name.endswith(("_stock", "_lines", "_contours")):
            if i not in seen or i not in excluded:
                raise ValueError("illegitimate stock retry")
        elif i in seen or (i in raw if fresh else i not in prior):
            raise ValueError("inventory mismatch " + i)
        seen.add(i)
        if fresh:
            raw[i] = minimal(r)
        q = raw[i]
        if not fresh and any(r[k] != q[k] for k in ("source", "year", "grade", "item_name", "original_image_paths")):
            raise ValueError("changed input " + i)
        if r.get("psa_cert"):
            q["psa_cert"] = r["psa_cert"]

        def reject(reason, q=q, i=i, name=name):
            excluded[i] = dict(q, reason=reason, v6_reason=prior.get(i), retry_stage=name)

        if r["reason"]:
            reject("v7_" + r["reason"])
            continue
        if i in revised:
            alt, measurement, s = revised.pop(i)
            if any(
                alt[k] != r[k]
                for k in (
                    "grade",
                    "item_name",
                    "original_image_paths",
                    "source",
                    "psa_cert",
                    "printed_title",
                    "label_read",
                )
            ):
                raise ValueError("refit changed identity")
            if any(alt["scans"][side]["sha256"] != r["scans"][side]["sha256"] for side in ("front", "back")):
                raise ValueError("changed original")
            r = alt
        elif i not in rail and partial:
            reject("pending_guard")
            continue
        elif flagged(i, rail):
            reject("v7_unresolved_holder_margin")
            continue
        r["measure"] = measurement["measurement"]
        why = screen(r, {})
        if why or outside_scope(r["item_name"]):
            reject("v7_" + (why or "outside_sports_scope"))
            continue
        confirm(r)
        c = r["psa_cert"]
        if c in known:
            reject("v7_existing_certificate")
            continue
        describe(r)
        hist = sorted(ids.get(i, set()) | certs.get(c, set()))
        r.update(
            split="train",
            test_cohort=None,
            prior_splits=hist,
            repeat_ids=[],
            historical_eligible=False,
            paired_eligible=False,
        )
        card = record(r, None)
        card.update(
            dataset_version="v7",
            origin=name.split("_", 1)[1],
            v6_split=None,
            v6_cohort=None,
            recovery_reason=prior.get(i) or r.get("catalog_retry"),
            glyph_consensus=r.get("glyph_consensus"),
            refit=r.get("adjustment_reason"),
        )
        identify(card, r["printed_title"])
        if card["design_family"] in protected and card["prior_fit_overlap"]:
            reject("v7_protected_family")
            continue
        if i in by_id:
            raise ValueError("candidate appeared twice")
        by_id[i] = card
        ev[i] = label(r)
        sig[i] = s
        feature[i] = corrected(measurement["features"], r["measure"])
        roots[i] = "sparky1_catalog_retry" if r.get("catalog_retry") else name
        excluded.pop(i, None)
    if not partial and (revised or len(raw) != 154174 + 9538 or len(seen) != 29971 + 47358 + 9538):
        raise ValueError((len(raw), len(seen)))
    # Original membership takes precedence. New conflicts never enter training.
    owners = {}
    collisions = set()
    conflicts = defaultdict(set)
    base_ids = {r["id"] for r in original}
    for r in [*original, *by_id.values()]:
        c = r["psa_cert"]
        conflicts[c].add(r["grade"])
        for h in (*r["image_hashes"].values(), *r["original_image_hashes"].values()):
            other = owners.setdefault(h, c)
            if c != other:
                collisions.update((c, other))
    groups = defaultdict(list)
    for r in by_id.values():
        groups[r["psa_cert"]].append(r)
    for c, group in sorted(groups.items()):
        group.sort(key=lambda r: (-min(r["crop_confidence"].values()), -min(r["saved_sizes"]["front"]), r["id"]))
        for j, r in enumerate(group):
            why = (
                "v7_hash_conflict"
                if c in collisions
                else "v7_grade_conflict"
                if len(conflicts[c]) > 1
                else "v7_repeat"
                if j
                else None
            )
            if why:
                excluded[r["id"]] = dict(raw[r["id"]], reason=why)
            else:
                r["repeat_ids"] = [other["id"] for other in group[1:]]
                r["prior_splits"] = sorted({z for other in group for z in other["prior_splits"]})
                r["prior_fit_overlap"] = any(z.endswith(("_train", "_val")) for z in r["prior_splits"])
                if r["prior_fit_overlap"] and r["design_family"] in protected:
                    excluded[r["id"]] = dict(raw[r["id"]], reason="v7_protected_family")
                else:
                    extra.append(r)
    hits = []
    for r in original + extra:
        r["thumbs"] = sig[r["id"]]["thumbs"]
    for a, b, dist, corr, mad in near_candidates(original + extra):
        if a in base_ids and b in base_ids:
            continue
        hits.append((a, b, dist, corr, mad))
        for i in (a, b):
            if i not in base_ids:
                excluded[i] = dict(raw[i], reason="v7_near_duplicate_review")
    for r in original + extra:
        r.pop("thumbs")
    extra = [r for r in extra if r["id"] not in excluded]
    rows = assign(original, extra, protected, priority)
    rows.sort(key=lambda r: key("release-v7|" + r["id"]))
    if len(rows) + len(excluded) != len(raw):
        raise ValueError("source reconciliation")
    return rows, excluded, ev, sig, feature, roots, hits


def cache(old, work, target, partial=False):
    target.mkdir(parents=True, exist_ok=True)
    rows, excluded, ev, sig, feature, roots, hits = assemble(old, work, partial)
    print("accepted", len(rows), Counter(r["origin"] for r in rows), "excluded", len(excluded), flush=True)
    for name, scope in [
        ("records", rows),
        ("quarantine", (excluded[i] for i in sorted(excluded))),
        ("label_evidence", (ev[r["id"]] for r in rows)),
        ("new_features", (feature[r["id"]] for r in rows if r["id"] in feature)),
        ("signals", (sig[r["id"]] for r in rows)),
    ]:
        save(target / (name + ".jsonl"), scope)
    (target / "build.json").write_text(
        json.dumps(
            dict(partial=partial, roots={r["id"]: roots[r["id"]] for r in rows if r["id"] in roots}, near=hits),
            sort_keys=True,
        )
    )
    print("splits", Counter(r["split"] for r in rows), Counter(r["source"] for r in rows), flush=True)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("old", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("target", type=Path)
    p.add_argument("--partial", action="store_true")
    a = p.parse_args()
    cache(a.old, a.work, a.target, a.partial)
