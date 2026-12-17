"""Audit scan ceilings and collect independent physical severity labels offline."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from card_grading import grade_calibration, line_review, scanner_profile, severity, texture


def _measure(item):
    row, pair = item
    front, back, dpi, report, copies, lines, _ = line_review._inspect(item, include_tracks=False, with_severity=True)
    effects = report["severity"]
    if "scan_ceiling" in pair and str(effects["baseline"] or "") != pair["scan_ceiling"]:
        raise ValueError(f"Scan ceiling changed for {row['card_id']}")
    detail = texture.inspect(front, back, dpi, report["duplex"], lines, copies)
    effects["sites"] = severity.review_sites(lines, detail, dpi)
    for site in effects["sites"]:
        cues = []
        if site["line"] is not None:
            trace = lines["findings"][site["line"]]
            cues.append(dict(kind="line", length=trace["length_mm"], path=trace["path"]))
        for index in site["spots"]:
            spot = detail["spots"][index]
            cues.append(dict(kind=spot["kind"], area=spot["area_mm2"], point=spot["focus"]))
        site["cues"] = cues
    faces = report["duplex"].get("faces", {})
    tips = {side: {key: tip["point"] for key, tip in face["corners"].items()} for side, face in faces.items()}
    return {**{k: pair[k] for k in ("card_id", "year", "brand", "number", "front_sha256", "back_sha256")},
            "player": row.get("player", ""), "batch": row.get("batch", ""), "position": row.get("position", ""),
            "dpi": dpi, "effects": effects, "limits": report["limiters"],
            "size": list(front.size), "back_size": list(back.size), "tips": tips,
            "front": line_review._overview(front), "back": line_review._overview(back)}


def measure(library, items, workers):
    with ProcessPoolExecutor(workers, initializer=line_review._init, initargs=(library, [r for r, _ in items])) as pool:
        return list(pool.map(_measure, items, chunksize=4))


SCHEMA = "defect-severity-v1"
IDENTITY = ("card_id", "batch", "position", "player", "year", "brand", "number", "front_sha256", "back_sha256")
KINDS = ("none", "centering", "corner", "edge", "marks", "crease", "dent", "abrasion", "other")
LEVELS = ("none", "minor", "moderate", "severe")


def _summary(card):
    e = card["effects"]
    baseline = e["baseline"]
    changes = [t[k] for t in e["sensitive"] for k in ("less", "more")]
    sites = e["sites"]
    return {**{key: card[key] for key in IDENTITY}, "dpi": card["dpi"], "ceiling": baseline,
            "without_allowance": e["without_allowance"], "limits": len(card["limits"]), "locations": len(e["groups"]),
            "paired": sum(len({m["side"] for m in g["measures"]}) > 1 for g in e["groups"]),
            "needed": e["minimum"][0].bit_count() if e["minimum"] else None,
            "alternatives": len(e["minimum"]), "sensitive": bool(changes), "can_lose_ceiling": None in changes,
            "max_shift": max((abs(v - baseline) for v in changes if v is not None), default=0) if baseline else None,
            "review": sum(s["priority"] in ("both", "check") for s in sites),
            "printing": sum(s["repeat"] for s in sites), "sites": len(sites)}


def _freeze(rows, sample, excluded):
    """Use unique, locatable copies. Selection targets rule failures, not population frequencies."""
    def design(row):
        return row["year"], row["brand"].strip().casefold(), row["card_number"].strip().lstrip("0")

    designs = Counter(design(r) for r in rows)
    eligible = {r["card_id"] for r in rows if r["card_id"] not in excluded and designs[design(r)] == 1
                and r["year"] and r["brand"] and r["card_number"] and r.get("player")
                and not r.get("ai_grade") and not r.get("own_grade")}
    pool = [r for r in sample if r["card_id"] in eligible and r["ceiling"] is not None]
    pool.sort(key=lambda r: r["front_sha256"])
    selected = {}
    for key, matches in (
        ("surface", lambda r: r["review"]),
        ("print", lambda r: r["printing"] and not r["review"]),
        ("sensitive", lambda r: r["max_shift"] >= 2 or r["can_lose_ceiling"]),
        ("paired", lambda r: r["paired"]),
        ("multiple", lambda r: (r["needed"] or 0) >= 2),
        ("stable", lambda r: r["needed"] == 1 and not r["sensitive"] and not r["sites"]),
    ):
        candidates = [r for r in pool if r["card_id"] not in selected and matches(r)]
        for r in candidates[:4]:
            selected[r["card_id"]] = dict(r, sample_group=key)
    return {"schema": SCHEMA, "cards": sorted(selected.values(), key=lambda r: r["card_id"])}


def _agreement(records):
    return dict(graded=len(records), above_ceiling=sum(t["grade"] > t["ceiling"] for t in records),
                below_ceiling=sum(t["grade"] < t["ceiling"] for t in records),
                at_ceiling=sum(t["grade"] == t["ceiling"] for t in records))


def score(study, export):
    """One-sided comparisons only. A ceiling is an upper bound, not a point prediction."""
    if (not isinstance(study, dict) or not isinstance(export, dict) or study.get("schema") != SCHEMA
            or export.get("schema") != SCHEMA or export.get("study") != grade_calibration.study_id(study)
            or export.get("locked") is not True):
        raise ValueError("Expected a locked physical review for this frozen study")
    entries = export.get("reviews")
    cards = {r["card_id"]: r for r in study["cards"]}
    if (not cards or len(cards) != len(study["cards"]) or not isinstance(entries, list)
            or len(entries) != len(cards)):
        raise ValueError("Expected one decision per selected card")
    records, skipped = [], Counter()
    for entry in entries:
        cid = entry.get("card_id") if isinstance(entry, dict) else None
        row = cards.pop(cid, None) if isinstance(cid, str) else None
        if not row or any(row[k] != entry.get(k) for k in ("front_sha256", "back_sha256")):
            raise ValueError("Unknown or repeated card, or changed scan")
        decision, grade = entry.get("decision"), entry.get("grade")
        kind, level = entry.get("kind"), entry.get("level")
        if decision in grade_calibration.SKIPS:
            if entry.get("in_hand") is not False or any(v is not None for v in (kind, level, grade)):
                raise ValueError("Skipped cards cannot contribute grades or severity")
            skipped[decision] += 1
        elif (decision == "graded" and entry.get("in_hand") is True and type(grade) is int and 1 <= grade <= 10
              and kind in KINDS and level in LEVELS and (kind == "none") == (level == "none")):
            records.append(dict(card_id=cid, grade=grade, kind=kind, level=level, ceiling=row["ceiling"],
                                group=row["sample_group"], surface_check=bool(row["review"]),
                                without_allowance=row["without_allowance"]))
        else:
            raise ValueError("Expected an independent physical grade, primary finding and severity")
    # Show the costs of each candidate threshold without fitting and validating a rule on the same labels.
    candidates = [r for r in records if r["surface_check"]]
    trials = []
    for cap in range(1, 11):
        changed = [r for r in candidates if cap < r["ceiling"]]
        trials.append(dict(cap=cap, lowered=len(changed),
                           new_conflicts=sum(cap < r["grade"] <= r["ceiling"] for r in changed)))
    strict = [t for t in records if t["without_allowance"] < t["ceiling"]]
    return {"selected": len(entries), "skipped": dict(skipped), "overall": _agreement(records),
            "without_corner_allowance": {
                "lowered": len(strict),
                "new_conflicts": sum(t["without_allowance"] < t["grade"] <= t["ceiling"] for t in strict),
                "already_exceeded": sum(t["grade"] > t["ceiling"] for t in strict),
            },
            "by_severity": {k: _agreement([t for t in records if t["level"] == k]) for k in LEVELS},
            "by_finding": {k: _agreement([t for t in records if t["kind"] == k]) for k in KINDS},
            "by_group": {k: _agreement([t for t in records if t["group"] == k])
                         for k in sorted({r["sample_group"] for r in study["cards"]})},
            "surface_checks_graded": len(candidates), "hypothetical_surface_caps": trials, "cards": records}


def _page(template, payload):
    folder = Path(__file__).parent
    html = (folder / template).read_text(encoding="utf-8")
    if "@@SCRIPT@@" in html:
        assets = folder / "app_static"
        html = html.replace("@@SCRIPT@@", (assets / "js/severity.js").read_text(encoding="utf-8"))
        html = html.replace("@@CSS@@", (assets / "severity.css").read_text(encoding="utf-8"))
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return html.replace("@@DATA@@", data)


def _write(out, rows, measurements, excluded):
    cards = [_summary(c) for c in measurements]
    study = _freeze(rows, cards, excluded)
    by_id = {c["card_id"]: c for c in measurements}
    prompts = [{**{k: r[k] for k in IDENTITY}, "front": by_id[r["card_id"]]["front"]}
               for r in study["cards"]]
    graded = [c for c in cards if c["ceiling"] is not None]
    summary = dict(cards=len(cards), measurable=len(graded), unavailable=len(cards) - len(graded),
                   scenarios=sum(len(c["effects"]["scores"]) - 1 for c in measurements),
                   one=sum(r["needed"] == 1 for r in graded), multiple=sum((r["needed"] or 0) >= 2 for r in graded),
                   no_higher=sum(not r["needed"] for r in graded),
                   alternatives=sum(r["alternatives"] > 1 for r in graded),
                   allowance_matters=sum(r["ceiling"] != r["without_allowance"] for r in graded),
                   paired_cards=sum(bool(r["paired"]) for r in cards), sensitive=sum(r["sensitive"] for r in graded),
                   lost_ceiling=sum(r["can_lose_ceiling"] for r in graded),
                   two_or_more=sum(r["max_shift"] >= 2 for r in graded), physical_sample=len(prompts))
    out.mkdir(exist_ok=True, parents=True)
    if prompts:
        public = dict(schema=SCHEMA, study=grade_calibration.study_id(study), cards=prompts, kinds=KINDS, levels=LEVELS)
        (out / "in-hand.html").write_text(_page("severity_physical.html", public), encoding="utf-8")
        (out / "frozen.json").write_text(json.dumps(study, indent=2), encoding="utf-8")
        line_review._csv(out / "pull-list.csv", ({k: r[k] for k in IDENTITY} for r in prompts), list(IDENTITY))
    payload = dict(cards=measurements, held=[p["card_id"] for p in prompts])
    (out / "review.html").write_text(_page("severity_review.html", payload), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    line_review._csv(out / "cards.csv", cards, list(cards[0]))
    return summary


def run(library, sample, out, workers=4, exclude=()):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    items = scanner_profile._sample(library, sample)
    rows = grade_calibration._rows(library / "cards.csv")
    excluded = {r["card_id"] for path in exclude for r in grade_calibration._rows(path)}
    return _write(out, rows, measure(library, items, workers), excluded)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    prepare = actions.add_parser("prepare")
    for key in ("library", "sample", "out"):
        prepare.add_argument("--" + key, type=Path, required=True)
    prepare.add_argument("--workers", type=int, default=4)
    prepare.add_argument("--exclude", type=Path, action="append", default=[], help="IDs to omit from the physical pass")
    check = actions.add_parser("score")
    check.add_argument("--study", type=Path, required=True)
    check.add_argument("--reviews", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "prepare":
        report = run(args.library, args.sample, args.out, args.workers, args.exclude)
    else:
        report = score(*(json.loads(p.read_text(encoding="utf-8")) for p in (args.study, args.reviews)))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
