"""Conservative copy resolution and design matching for the offline v6 release."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from itertools import combinations

import numpy as np
from card_ladder_index import (
    PARALLEL_PATTERNS,
    extract_brand_subset,
    extract_card_num,
    extract_subject_tokens,
)


def key(value):
    return hashlib.sha256(("psa-v6|" + value).encode()).hexdigest()


def read(path):
    with path.open() as f:
        yield from map(json.loads, f)


def csv_rows(path):
    with path.open() as f:
        yield from csv.DictReader(f)


def era(y):
    if not y:
        return "unknown"
    return next(
        n
        for end, n in [(1950, "pre-1950"), (1970, "1950-69"), (1990, "1970-89"), (2010, "1990-2009"), (9999, "2010+")]
        if y < end
    )


def history(folder):
    ids = defaultdict(set)
    certs = defaultdict(set)
    for r in csv_rows(folder / "card_groups.csv"):
        split = "v5_" + r["split"]
        ids[r["id"]].add(split)
        if r["cert_candidate"]:
            certs[r["cert_candidate"]].add(split)
    for gen in ("v2", "v3"):
        for split in ("train", "val", "test"):
            for r in read(folder / ("all_sports_psa_" + gen) / (split + ".jsonl")):
                ids[r["id"]].add(gen + "_" + split)
                cert = str(r.get("psa_cert") or "").lstrip("0")
                if cert:
                    certs[cert].add(gen + "_" + split)
    sample = {r["id"] for r in csv_rows(folder / "paired-512.csv")}
    screened = {r["id"] for r in csv_rows(folder / "test_diagnostics.csv") if r["screened"] == "True"}
    return ids, certs, sample, screened


def focus(r):
    title = r["item_name"].lower()
    if r["sport"] not in ("Sports", "Baseball"):
        return None
    if r["year"] == 1975 and "topps" in title and "mini" in title:
        return "1975 Topps Mini"
    if r["year"] == 1981 and "fleer" in title and "sticker" not in title:
        return "1981 Fleer"
    if (
        r["year"] == 1971
        and "topps" in title
        and not re.search(
            r"super|greatest moments|tattoo|scratch|coin|basketball|football|hockey|sticker|stamp|poster", title
        )
    ):
        return "1971 Topps"
    return None


def describe(r):
    title = r["item_name"]
    printed = r["printed_title"]
    y = r["year"]
    brand = extract_brand_subset(title)
    num = extract_card_num(title)
    subset = focus(r)
    variation = next((s for s, pat in PARALLEL_PATTERNS if pat.search(title)), None)
    details = re.findall(
        r"\b(?:white back|gr[ae]y back|yellow (?:letters|name)|[a-z]+ refractor|"
        r"corrected|error|variation|short print|first edition|no name|no print|traded|sticker)\b",
        title.lower(),
    )
    if details:
        variation = " ".join(sorted(set([*details, *([variation] if variation else [])])))
    noise = set(
        "topps upper deck fleer bowman rookie chrome baseball basketball football hockey psa vg mint nm ex gem "
        "o pee chee back white gray grey yellow red black green blue gold silver panini finest optic prizm "
        "standard topps goudey donruss sports sticker future stars limited edition league refractor".split()
    )
    # On most holders the name follows the year and set line. Keep token order,
    # drop marketing text, and require the token in the listing as well.
    words = extract_subject_tokens(title) - noise
    lines = printed.lower().replace("'", "").splitlines()
    subject = []
    for line in [*lines[1:2], *lines[:1], *lines[2:]]:
        subject = [word for word in re.findall(r"[a-z]{2,}", line) if word in words]
        if subject:
            break
    # Group conservatively for evaluation. All possible variations of a numbered
    # issue stay in the same family when testing a genuinely unseen design.
    family = f"{y} {brand} #{num}" if y and brand and num else None
    design = f"{family} {r['sport']} {variation or 'base'}" if family else None
    corroborated = bool(family and subject and extract_card_num(printed) == num and str(y) in printed)
    material = None
    if re.search(r"\b(?:chrome|finest|prizm|optic|refractor)\b", title, re.I):
        material = "chrome_or_prismatic"
    elif re.search(r"\bfoil\b", title, re.I):
        material = "foil"
    elif re.search(r"\bglossy\b", title, re.I):
        material = "glossy"
    elif subset:
        material = "vintage_cardstock"
    maker = next(
        (
            m
            for m in (
                "Topps",
                "Bowman",
                "Fleer",
                "Upper Deck",
                "Panini",
                "Donruss",
                "Goudey",
                "SkyBox",
                "Leaf",
                "Score",
                "O-Pee-Chee",
            )
            if re.search(r"\b" + re.escape(m) + r"\b", title, re.I)
        ),
        None,
    )
    r.update(
        record_id=r["id"],
        physical_card_id="copy_" + key("cert:" + r["psa_cert"])[:24],
        card_design_id=("design_" + key(design)[:24]) if design else None,
        design_family=family,
        design_corroborated=corroborated,
        manufacturer=maker,
        set_name=subset or brand,
        card_number=num or None,
        subject=" ".join(subject) or None,
        variation=variation,
        card_material=material,
        focus_set=subset,
        era=era(y),
        material_basis="title_hint" if material else None,
    )
    return r


def thumb(row, side):
    a = np.frombuffer(base64.b64decode(row["thumbs"][side]), dtype=np.uint8).reshape(32, 32).astype(np.float32)
    return a[1:-1, 1:-1].flatten()


def normalized(a):
    a = a - a.mean()
    return a / max(float(np.linalg.norm(a)), 1e-6)


def near_candidates(rows):
    """Four disjoint words guarantee retrieval of every combined 128-bit distance of at most three.

    Also look for close same-design photos using full front/back distances. Distinct serials
    and shared artwork alone are insufficient evidence that two copies are identical.
    """
    index = defaultdict(list)
    by_design = defaultdict(list)
    hashes = []
    for n, r in enumerate(rows):
        both = int(r["perceptual_hashes"]["front"] + r["perceptual_hashes"]["back"], 16)
        hashes.append(both)
        family = r["design_family"]
        candidates = set()
        for shift in range(0, 128, 32):
            chunk = (shift, both >> shift & 0xFFFFFFFF)
            candidates.update(index[chunk])
            index[chunk].append(n)
        if family:
            candidates.update(by_design[family])
            by_design[family].append(n)
        for j in sorted(candidates):
            dist = (hashes[j] ^ both).bit_count()
            if dist > 9:
                continue
            other = rows[j]
            corr = []
            mad = []
            for side in ("front", "back"):
                a, b = thumb(r, side), thumb(other, side)
                corr.append(float(normalized(a) @ normalized(b)))
                mad.append(float(np.abs(a - b).mean()))
            if min(corr) > 0.997 and max(mad) < 3.25:
                yield other["id"], r["id"], dist, min(corr), max(mad)


def reconcile(rows, prior):
    ids, certs, paired, screened = prior
    reasons = {}
    conflicts = defaultdict(set)
    groups = defaultdict(list)
    owners = {}
    for r in rows:
        group = r["psa_cert"]
        groups[group].append(r)
        for h in [*r["image_hashes"].values(), *(s["sha256"] for s in r["scans"].values())]:
            first = owners.setdefault(h, group)
            if first != group:
                conflicts[first].add("different_cert_same_photo")
                conflicts[group].add("different_cert_same_photo")
    selected = []
    for cert, copies in sorted(groups.items()):
        if len({r["grade"] for r in copies}) > 1:
            conflicts[cert].add("same_cert_different_grade")
        if conflicts[cert]:
            reasons.update({r["id"]: "|".join(sorted(conflicts[cert])) for r in copies})
            continue

        # Resolve repeats without looking at predictions. Retain the strongest
        # supported geometry, then prefer the larger original within a tie.
        def rank(r):
            scans = r["scans"].values()
            return (min(s["support"] for s in scans), min(min(s["native_size"]) for s in scans), r["id"])

        keep = max(copies, key=rank)
        prior_hits = set(certs.get(cert, ()))
        for r in copies:
            prior_hits.update(ids.get(r["id"], ()))
            if r is not keep:
                reasons[r["id"]] = "repeat_certificate"
        keep.update(
            prior_splits=sorted(prior_hits),
            repeat_ids=sorted(r["id"] for r in copies if r is not keep),
            historical_eligible=keep["id"] in screened and not prior_hits.intersection({"v5_train", "v5_val"}),
            paired_eligible=keep["id"] in paired
            and keep["id"] in screened
            and not prior_hits.intersection({"v5_train", "v5_val", "v3_train", "v3_val"}),
        )
        selected.append(describe(keep))
    near = list(near_candidates(selected))
    for a, b, *_ in near:
        reasons[a] = reasons[b] = "near_duplicate_needs_review"
    return [r for r in selected if r["id"] not in reasons], reasons, near


def partition(rows):
    """Allocate exact cumulative targets using per-stratum largest remainders.

    Every row represents one distinct copy. Benchmark anchors must stay in test.
    Unfamiliar families are determined against *all* non-test splits.
    """
    n = len(rows)
    counts = {"test": round(n * 0.075), "calibration": round(n * 0.05), "val": round(n * 0.075)}
    bins = defaultdict(list)
    for r in rows:
        bins[(r["source"], r["era"], r["grade"])].append(r)
    used = set()
    for split, target in counts.items():
        remain = {k: [r for r in a if r["id"] not in used] for k, a in bins.items()}
        denom = n - len(used)
        desired = {k: len(a) * target / denom for k, a in remain.items()}
        quota = {
            k: max(int(desired[k]), sum(split == "test" and r["paired_eligible"] for r in a)) for k, a in remain.items()
        }
        for delta in (1, -1):
            while delta * (target - sum(quota.values())) > 0:
                choices = [
                    k
                    for k, a in remain.items()
                    if (
                        quota[k] < len(a)
                        if delta == 1
                        else quota[k] > sum(split == "test" and r["paired_eligible"] for r in a)
                    )
                ]
                if not choices:
                    raise ValueError("benchmark anchors exceed test capacity")
                k = max(choices, key=lambda k: (delta * (desired[k] - quota[k]), k))
                quota[k] += delta
        for k, a in remain.items():

            def rank(r, split=split):
                return (
                    split == "test" and not r["paired_eligible"],
                    any(s.endswith(("_train", "_val")) for s in r.get("prior_splits", ())),
                    split == "test" and not r["historical_eligible"],
                    any(s in ("v5_train", "v5_val") for s in r.get("prior_splits", ())),
                    key(split + r["id"]),
                )

            for r in sorted(a, key=rank)[: quota[k]]:
                r["split"] = split
                used.add(r["id"])
    for r in rows:
        r.setdefault("split", "train")
    trained = {(r["card_design_id"], r["subject"]) for r in rows if r["split"] == "train" and r["design_corroborated"]}
    other = {r["design_family"] for r in rows if r["split"] != "test"}
    for r in rows:
        family = r["design_family"]
        r["test_cohort"] = None
        if r["split"] == "test":
            r["test_cohort"] = (
                "unknown"
                if not r["design_corroborated"]
                else "familiar"
                if (r["card_design_id"], r["subject"]) in trained
                else "unseen"
                if family not in other
                else "ambiguous_or_validation_only"
            )
    return Counter(r["split"] for r in rows)


def weights(rows):
    """Reduce joint grade/era/source skew while bounding the influence of scarce examples."""
    train = [r for r in rows if r["split"] == "train"]
    if not train:
        return {}
    freq = Counter(r["card_design_id"] for r in train if r["card_design_id"])
    w = np.asarray([min(1.0, (8 / max(1, freq[r["card_design_id"]])) ** 0.5) for r in train])

    def bucket(keys):
        return np.unique(["|".join(str(r[k]) for k in keys) for r in train], return_inverse=True)[1].ravel()

    def adjust(parent, child, power):
        pairs = np.unique(np.column_stack((parent, child)), axis=0, return_inverse=True)[1].ravel()
        masses = np.bincount(pairs, weights=w)
        targets = np.bincount(parent, weights=w) / np.bincount(
            np.unique(np.column_stack((parent, child)), axis=0)[:, 0]
        )
        w[:] *= (targets[parent] / masses[pairs]) ** power
        w[:] = np.clip(w / w.mean(), 0.14, 12.0)

    grade = bucket(["grade"])
    age = bucket(["era"])
    for _ in range(3):
        adjust(bucket(["grade", "era"]), bucket(["source"]), 0.18)
        adjust(grade, age, 0.30)
        adjust(age, grade, 0.22)
        adjust(np.zeros(len(w), dtype=int), grade, 0.86)
    # Put an absolute ceiling on expected draws per design in one train-sized
    # epoch. Keep unidentified records separate and preserve a mean weight of one.
    group = np.unique([r["card_design_id"] or r["id"] for r in train], return_inverse=True)[1].ravel()
    for _ in range(30):
        w[:] = np.minimum(w / w.mean(), 12.0)
        w[:] *= np.minimum(1.0, 32.0 / np.bincount(group, weights=w))[group]
        if abs(1 - w.mean()) < 1e-11:
            break
    if abs(1 - w.mean()) > 1e-8:
        raise ValueError("insufficient design diversity to apply the sampling cap")
    return {r["id"]: round(float(val), 8) for r, val in zip(train, w, strict=True)}


def ranking(rows):
    groups = defaultdict(list)
    for r in rows:
        if r["split"] == "train" and r["card_design_id"] and r["subject"] and r["card_number"]:
            groups[r["card_design_id"]].append(r)
    candidates = defaultdict(list)
    for design, group in sorted(groups.items()):
        if len(group) < 2:
            continue
        pixels = {r["id"]: [normalized(thumb(r, k)) for k in ("front", "back")] for r in group}
        options = []
        for a, b in combinations(group, 2):
            if a["subject"] != b["subject"] or a["grade"] == b["grade"]:
                continue
            low, high = sorted((a, b), key=lambda r: r["grade"])
            delta = high["grade"] - low["grade"]
            if delta > 2:
                continue
            fr, bk = [float(x @ y) for x, y in zip(pixels[low["id"]], pixels[high["id"]], strict=True)]
            if fr < 0.83 or bk < 0.72:
                continue
            priority = (delta, low["grade"] < 7, -fr - bk, low["id"], high["id"])
            pair = dict(
                low_id=low["id"],
                high_id=high["id"],
                grade_low=low["grade"],
                grade_high=high["grade"],
                grade_delta=delta,
                issue_key=design,
                source_low=low["source"],
                source_high=high["source"],
                front_similarity=round(fr, 5),
                back_similarity=round(bk, 5),
            )
            options.append((priority, pair))
        use = Counter()
        taken = 0
        for priority, pair in sorted(options):
            lo, hi = pair["low_id"], pair["high_id"]
            if max(use[lo], use[hi]) >= 3:
                continue
            use.update([lo, hi])
            candidates[pair["source_low"], pair["source_high"]].append((priority, pair))
            taken += 1
            if taken == 20:
                break
    result = []
    for (lo, hi), items in sorted(candidates.items()):
        n = len(items) if lo == hi else min(len(items), len(candidates.get((hi, lo), ())))
        result.extend(row for _, row in sorted(items)[:n])
    return sorted(result, key=lambda r: key(r["low_id"] + "|" + r["high_id"]))
