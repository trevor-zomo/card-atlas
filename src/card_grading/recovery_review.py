"""Build a private edge recovery study and a ranked rescan list from verified duplex scans."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from card_grading import (
    capture,
    consistency,
    edge_recovery,
    grade_calibration,
    line_review,
    precision_review,
    scanner_profile,
)

PRIORITIES = ("first", "next", "inspect", "defer")


def _measure(item):
    library, row, pair = item
    dpi = float(row["dpi"])
    images = {side: consistency._source(path, pair[side + "_sha256"])
              for side, path in zip(precision_review.SIDES, consistency._paths(library, row), strict=True)}
    faces = {}
    detail, views, looks, centre = precision_review._measure_pair(
        images, dpi, capture.is_cut_off(row), recovery=faces)
    if "scan_ceiling" in pair and str(detail["baseline"] or "") != pair["scan_ceiling"]:
        raise ValueError(f"Baseline changed for {row['card_id']}")
    report = edge_recovery.combine(faces, detail, looks, centre)
    for side, face in faces.items():
        for key, entry in face["corners"].items():
            entry["original_mm"] = views[side]["corners"][key]["wear_mm"]
            if entry["state"] in ("projected", "candidate"):
                entry["crop"] = precision_review._tile(images[side], entry["point"], dpi)
    return {**{k: pair[k] for k in ("card_id", "year", "brand", "number", "front_sha256", "back_sha256")},
            "player": row.get("player", ""), "dpi": dpi, **report,
            **{k: detail[k] for k in ("baseline", "status", "low", "high", "tested")}}


def _rank(r):
    # Missing front evidence first, then spans crossing the most grade boundaries.
    spread = (r["high"] or 0) - (r["low"] or 0)
    return (PRIORITIES.index(r["priority"]), r["action"] != "front", -spread,
            -r["candidates"], r["front_measured"], r["tested"], r["card_id"])


def _errors(rows, key):
    values = [r[key] for r in rows if key in r]
    if not values:
        return {"n": 0}
    return dict(n=len(values), median_mm=round(float(np.median(values)), 4),
                p95_mm=round(float(np.percentile(values, 95)), 4), max_mm=max(values))


def _summarize(records):
    cards, corners, edges = [], [], []
    for r in records:
        card = {k: v for k, v in r.items() if k != "faces"}
        card["sensitive"] = " ".join(r["sensitive"])
        cards.append(card)
        for side, face in r["faces"].items():
            for key, entry in face["corners"].items():
                detail = {k: v for k, v in entry.items() if k not in ("point", "crop", "styles")}
                x, y = entry["point"] or (None, None)
                corners.append(dict(card_id=r["card_id"], side=side, key=key, x=x, y=y,
                                    styles=" ".join(entry["styles"] or []), **detail))
            for key, e in face["edges"].items():
                edges.append(dict(card_id=r["card_id"], side=side, edge=key, style=e["style"],
                                  support_pct=e["support"], backing_rgb=" ".join(map(str, e["backing"] or []))))
    groups = {"all": cards}
    for r in cards:
        groups.setdefault(r["status"], []).append(r)
    coverage = {status: dict(cards=len(group), with_positions=sum(bool(c["projected"] or c["candidates"])
                                                                  for c in group),
                             with_candidates=sum(bool(c["candidates"]) for c in group))
                for status, group in groups.items()}
    groups = {"all": corners}
    designs = {r["card_id"]: f'{r["year"]} {r["brand"]}'.strip() or "Unknown set" for r in records}
    for corner in corners:
        groups.setdefault(designs[corner["card_id"]], []).append(corner)
    controls = {design: {key: _errors(group, key) for key in ("error_mm", "hidden_error_mm", "wear_error_mm")}
                for design, group in groups.items()}
    summary = dict(cards=len(cards), coverage=coverage, states=Counter(c["state"] for c in corners),
                   priorities=Counter(r["priority"] for r in cards), actions=Counter(r["action"] for r in cards),
                   hidden_mm=edge_recovery.HIDE_MM, controls=controls)
    return summary, cards, corners, edges


def _write(out, records):
    records = sorted(records, key=_rank)
    summary, cards, corners, edges = _summarize(records)
    out.mkdir(parents=True, exist_ok=True)
    rescans = []
    for card in cards:
        if card["priority"] in ("first", "next"):
            # Keep the printed pull list compact. Hashes remain in cards.csv.
            fields = ("card_id", "player", "year", "brand", "number", "priority", "advice", "dpi",
                      "status", "baseline", "front_measured", "candidates", "projected", "action")
            rescans.append({"rank": len(rescans) + 1, **{k: card[k] for k in fields}})
    for name, rows in (("cards", cards), ("corners", corners), ("edges", edges), ("rescan", rescans)):
        if rows:
            fields = list(dict.fromkeys(k for r in rows for k in r))
            line_review._csv(out / (name + ".csv"), rows, fields)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    src = Path(__file__).parent
    assets = src / "app_static"
    html = (src / "recovery_review.html").read_text(encoding="utf-8")
    html = html.replace("@@CSS@@", (assets / "recovery.css").read_text(encoding="utf-8"))
    html = html.replace("@@SCRIPT@@", (assets / "js/recovery.js").read_text(encoding="utf-8"))
    payload = json.dumps(dict(records=records, summary=summary), allow_nan=False, separators=(",", ":"))
    (out / "review.html").write_text(html.replace("@@DATA@@", payload.replace("<", r"\u003c")), encoding="utf-8")
    return summary


def run(library: Path, sample: Path, out: Path, workers=4, exclude=()):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    skip = {r["card_id"] for path in exclude for r in grade_calibration._rows(path)}
    items = [item for item in scanner_profile._sample(library, sample) if item[0]["card_id"] not in skip]
    if not items:
        raise ValueError("No eligible pairs remain")
    with ProcessPoolExecutor(workers, initializer=cv2.setNumThreads, initargs=(1,)) as pool:
        jobs = ((library, row, pair) for row, pair in items)
        records = list(pool.map(_measure, jobs, chunksize=2))
    return _write(out, records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("library", "sample", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--exclude", type=Path, action="append", default=[], help="CSV of card IDs to exclude")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
