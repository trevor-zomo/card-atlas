"""Repeatability of corner fits and scan ceilings under independent changes to the same scans."""

from __future__ import annotations

import argparse
import base64
import io
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import cv2
from PIL import Image

from card_grading import (
    assess,
    capture,
    condition,
    consistency,
    corner_precision,
    edge_recovery,
    grade_calibration,
    line_review,
    scanner_profile,
    severity,
)

CASES = ("repeat", "softer", "stronger", "padding", "rotate_left", "rotate_right", "trim", "reduced", "half")
SIDES = ("front", "back")


def _measure_pair(images, dpi, cut, *, recovery=None):
    views, outlines, looks = {}, {}, {}
    for side in SIDES:
        views[side], outlines[side], plan, looks[side] = condition.measure_boundary(images[side], dpi, side, cut)
        if recovery is not None:
            recovery[side] = edge_recovery.face(images[side], views[side], outlines[side], plan, controls=True)
    front = images["front"]
    if looks["front"]:
        center = looks["front"].centring
    else:
        center = assess.front_measurement(front, tuple(views["front"]["cut_edge_candidates"]))
    detail = corner_precision.inspect(views, outlines, looks, center, dpi, cut)
    return detail, views, looks, center


def _tile(image, point, dpi):
    """A native-pixel crop. Never invent extra surround at the edge of a cropped scan."""
    width = min(*image.size, round(6 * dpi / 25.4))
    x, y = (max(0, min(limit - width, round(p - width / 2))) for p, limit in zip(point, image.size, strict=True))
    tile = image.crop((x, y, x + width, y + width))
    with io.BytesIO() as buf:
        tile.save(buf, format="PNG")
        return dict(image=base64.b64encode(buf.getvalue()).decode("ascii"), width=width,
                    point=[round(point[0] - x, 2), round(point[1] - y, 2)])


def _trial(images, original, dpi, cut, case):
    if case == "reduced":
        scale = .9
        photos = {s: im.resize(tuple(round(v * scale) for v in im.size), Image.Resampling.LANCZOS)
                  for s, im in images.items()}
    else:
        scale = .5 if case == "half" else 1.
        photos = {s: consistency._variant(im, case, dpi) for s, im in images.items()}
    detail, views, looks, _ = _measure_pair(photos, dpi * scale, cut)
    reference, base_views, base, center = original
    # A change in which edge or corner was visible is itself important. Do
    # not mistake a different set of observations for a change in wear.
    def confirmed(view):
        return {k for k, v in view["corners"].items() if v["point"] is not None and not v.get("provisional")}

    coverage = any(confirmed(views[s]) != confirmed(base_views[s]) for s in SIDES)
    feed = any(set(views[s]["cut_edge_candidates"]) != set(base_views[s]["cut_edge_candidates"]) for s in SIDES)
    isolated = None
    if (not coverage and not feed and all(bool(base[s]) == bool(looks[s]) for s in SIDES)
            and not any(v.get("provisional_corners") for vs in (views, base_views) for v in vs.values())):
        # Keep the original resolution gate and print measurements. Substitute only the new setbacks.
        repl = {s: replace(t, wear=looks[s].wear) if t else None for s, t in base.items()}
        isolated = severity.scan_ceiling(repl, center, dpi, cut)
    if case == "repeat" and detail != reference:
        raise ValueError("An unchanged scan yielded different measurements")
    return dict(case=case, dpi=dpi * scale, ceiling=detail["baseline"], median=detail["median"],
                status=detail["status"], low=detail["low"], high=detail["high"], measured=detail["measured"],
                coverage=coverage, feed=feed, wear_only=isolated)


def _measure(item):
    library, row, pair = item
    dpi, cut = float(row["dpi"]), capture.is_cut_off(row)
    images = {side: consistency._source(path, pair[side + "_sha256"])
              for side, path in zip(SIDES, consistency._paths(library, row), strict=True)}
    original = _measure_pair(images, dpi, cut)
    detail, views, _, _ = original
    if "scan_ceiling" in pair and str(detail["baseline"] or "") != pair["scan_ceiling"]:
        raise ValueError(f"Baseline changed for {row['card_id']}")
    trials = [_trial(images, original, dpi, cut, case) for case in CASES if case != "half" or dpi >= 600]
    for r in detail["corners"]:
        if r["wear"] is not None:
            side = r["side"]
            r["crop"] = _tile(images[side], views[side]["corners"][r["key"]]["point"], dpi)
    return {**{k: pair[k] for k in ("card_id", "year", "brand", "number", "front_sha256", "back_sha256")},
            "player": row.get("player", ""), "dpi": dpi, "precision": detail, "trials": trials,
            "photo": line_review._overview(images["front"])}


def measure(library, items, workers):
    with ProcessPoolExecutor(workers, initializer=cv2.setNumThreads, initargs=(1,)) as pool:
        jobs = ((library, row, pair) for row, pair in items)
        return list(pool.map(_measure, jobs, chunksize=2))


def _outcome(original, trial):
    if original is None:
        return "appeared" if trial is not None else "unavailable"
    if trial is None:
        return "lost"
    return "changed" if original != trial else "same"


def _summarize(records):
    """Keep missing results explicit, and avoid counting multiple trials as multiple cards."""
    cards, corners, trials = [], [], []
    for record in records:
        e = record["precision"]
        identity = {k: record[k] for k in ("card_id", "player", "year", "brand", "number", "dpi",
                                             "front_sha256", "back_sha256")}
        row = {**identity, **{k: v for k, v in e.items() if k != "corners"}}
        corners.extend({"card_id": record["card_id"], **{k: v for k, v in r.items() if k != "crop"}}
                       for r in e["corners"])
        for t in record["trials"]:
            comparable = not t["coverage"] and not t["feed"]
            trials.append(dict(card_id=record["card_id"], baseline=e["baseline"], original_status=e["status"],
                               **t, outcome=_outcome(e["baseline"], t["ceiling"]),
                               wear_outcome=_outcome(e["baseline"], t["wear_only"]) if comparable else "coverage"))
        cards.append(row)
    counts = Counter(r["status"] for r in cards)
    by_case = {}
    for key in CASES:
        sample = [t for t in trials if t["case"] == key]
        if not sample:
            continue
        by_case[key] = {"trials": len(sample), "outcomes": dict(Counter(t["outcome"] for t in sample)),
                        "coverage_or_feed": sum(t["coverage"] or t["feed"] for t in sample),
                        "wear_outcomes": dict(Counter(t["wear_outcome"] for t in sample))}
    # Six common perturbations per pair. Exclude repeat/padding controls and the 600-only half-resolution study.
    stress = [t for t in trials if t["case"] not in ("repeat", "padding", "half")]
    sensitivity = {}
    for status in ("stable", "borderline", "limited"):
        common = [t for t in stress if t["original_status"] == status and t["wear_outcome"] in ("same", "changed")]
        moved = [t for t in common if t["wear_outcome"] == "changed"]
        sensitivity[status] = dict(cards=len({t["card_id"] for t in common}),
                                   changed_cards=len({t["card_id"] for t in moved}),
                                   trials=len(common), changed_trials=len(moved))
    downsample = {}
    for status in ("stable", "borderline", "limited", "unavailable"):
        # Classify the simulated coarse image before comparing to the original fine scan.
        subset = [t for t in trials if t["case"] == "half" and t["status"] == status]
        downsample[status] = dict(Counter(_outcome(t["ceiling"], t["baseline"]) for t in subset))
    summary = dict(cards=len(cards), statuses=dict(counts), tests=len(trials),
                   measured_tips=sum(r["measured"] for r in cards), tested_tips=sum(r["tested"] for r in cards),
                   refits=sum(r["fits"] for r in corners), rescan_600=sum(r["action"] == "higher_dpi" for r in cards),
                   cases=by_case, same_tip_wear=sensitivity, simulated_300_to_original_600=downsample)
    return summary, cards, corners, trials


def _write(out, records):
    summary, cards, corners, trials = _summarize(records)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("cards", cards), ("corners", corners), ("trials", trials)):
        fields = list(dict.fromkeys(k for r in rows for k in r))
        line_review._csv(out / (name + ".csv"), rows, fields)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    src = Path(__file__).parent
    assets = src / "app_static"
    html = (src / "precision_review.html").read_text(encoding="utf-8")
    html = html.replace("@@CSS@@", (assets / "precision.css").read_text(encoding="utf-8"))
    html = html.replace("@@SCRIPT@@", (assets / "js/precision.js").read_text(encoding="utf-8"))
    def page(name, selected):
        payload = json.dumps(selected, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
        (out / name).write_text(html.replace("@@DATA@@", payload), encoding="utf-8")

    page("review.html", records)
    queue = sorted((r for r in cards if r["action"] == "higher_dpi"),
                   key=lambda r: (r["low"] - r["high"], r["card_id"]))
    if queue:
        lookup = {r["card_id"]: r for r in records}
        page("rescan.html", [lookup[r["card_id"]] for r in queue])
        line_review._csv(out / "rescan.csv", queue, list(queue[0]))
    return summary


def run(library: Path, sample: Path, out: Path, workers=4, exclude=()):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    skip = {r["card_id"] for path in exclude for r in grade_calibration._rows(path)}
    items = [item for item in scanner_profile._sample(library, sample) if item[0]["card_id"] not in skip]
    if not items:
        raise ValueError("No eligible pairs remain")
    return _write(out, measure(library, items, workers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("library", "sample", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--exclude", type=Path, action="append", default=[], help="CSV of card IDs to exclude")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
