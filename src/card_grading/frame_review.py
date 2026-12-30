"""Validate alternate print frames against verified front scans without changing the library."""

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
import numpy as np
from PIL import Image

from card_grading import (
    assess,
    capture,
    centering,
    condition,
    consistency,
    grade_calibration,
    line_review,
    print_frame,
    scanner_profile,
    severity,
)


def _photo(image):
    preview = image.copy()
    preview.thumbnail((740, 840), Image.Resampling.LANCZOS)
    with io.BytesIO() as buf:
        preview.save(buf, format="JPEG", quality=86)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _trial(report, looks, dpi, cut, candidates):
    """Re-run only centering, using the original faces and no inferred wear."""
    front = looks["front"]
    if report["status"] != "provisional" or not front or not front.wear:
        return None
    if set(report["uncertain"]) - set(candidates):
        return None
    estimate = centering.Centering(*report["borders"], top_share=report["top_share"],
                                   made_up=report["inferred"] or "")
    trial = looks | {"front": replace(front, centring=estimate)}
    return severity.scan_ceiling(trial, estimate, dpi, cut)


def _measure(item):
    library, row, pair = item
    dpi, cut = float(row["dpi"]), capture.is_cut_off(row)
    images = {side: consistency._source(path, pair[side + "_sha256"])
              for side, path in zip(("front", "back"), consistency._paths(library, row), strict=True)}
    image = images["front"]
    view, outline, plan, front = condition.measure_boundary(image, dpi, "front", cut)
    back = condition.measure_boundary(images["back"], dpi, "back", cut)[3]
    looks = {"front": front, "back": back}
    original = outline.centring if outline else assess.front_measurement(image, tuple(view["cut_edge_candidates"]))
    baseline = severity.scan_ceiling(looks, original, dpi, cut)
    if "scan_ceiling" in pair and str(baseline or "") != pair["scan_ceiling"]:
        raise ValueError(f"Baseline changed for {row['card_id']}")
    candidates = view["cut_edge_candidates"]
    result = print_frame.review(image, plan, candidates)
    record = {**{k: pair[k] for k in ("card_id", "year", "brand", "number", "front_sha256", "back_sha256")},
              "player": row.get("player", ""), "dpi": dpi, "width": image.width, "height": image.height,
              "original": round(original.worst, 3) if original else None, "baseline": baseline,
              "front_corners": view.get("confirmed_corners_seen", view["corners_seen"]),
              "feed": candidates, "result": result,
              "difference": None, "conflict": False, "trial": None}
    if original is None:
        record["trial"] = _trial(result, looks, dpi, cut, candidates)
    elif result["status"] == "provisional":
        record.update(difference=round(abs(result["worst"] - original.worst), 3),
                      original_lr=original.left_right, original_tb=original.top_bottom,
                      conflict=(result["layout"] == "color" and original.framed
                                and (original.top_share > .5) != (result["top_share"] > .5)))
    if original is None or record["conflict"] or (record["difference"] or 0) > 5:
        record["photo"] = _photo(image)
    return record


def _summarize(records):
    missing = [r for r in records if r["original"] is None]
    controls = [r for r in records if r["original"] is not None]
    diffs = [r["difference"] for r in controls if r["difference"] is not None]
    summary = dict(cards=len(records), missing=len(missing), outcomes=Counter(r["result"]["status"] for r in missing),
                   layouts=Counter(r["result"].get("layout", "unresolved") for r in missing),
                   reasons=Counter(r["result"]["reason"] for r in missing if r["result"]["reason"]),
                   ceiling_trials=sum(r["trial"] is not None for r in missing),
                   controls=len(controls), compared=len(diffs),
                   orientation_conflicts=sum(r["conflict"] for r in controls),
                   above_five_points=sum(d > 5 for d in diffs))
    if diffs:
        summary.update(median_pp=round(float(np.median(diffs)), 3),
                       p95_pp=round(float(np.percentile(diffs, 95)), 3), max_pp=max(diffs))
    rows = []
    for record in records:
        result = record["result"]
        row = {k: v for k, v in record.items() if k not in ("photo", "result", "feed", "front_sha256", "back_sha256")}
        row.update({k: result.get(k) for k in ("status", "reason", "kind", "layout", "left_right", "top_bottom",
                                               "worst", "inferred")})
        row.update(feed=" ".join(record["feed"]), uncertain=" ".join(result.get("uncertain", [])))
        for side in print_frame.SIDES:
            row[side + "_visible_px"] = result.get("margins", {}).get(side)
            row[side + "_support_pct"] = result.get("support", {}).get(side)
        for case, trial in result.get("checks", {}).items():
            row[case + "_frame"] = trial["frame"]
            row[case + "_shift_pp"] = trial.get("shift")
        row.update(front_sha256=record["front_sha256"], back_sha256=record["back_sha256"])
        rows.append(row)
    return summary, rows


def _write(out, records):
    summary, rows = _summarize(records)
    out.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for r in rows for k in r))
    line_review._csv(out / "cards.csv", rows, fields)
    line_review._csv(out / "missed.csv", [r for r in rows if r["original"] is None], fields)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    selected = [r for r in records if "photo" in r]
    selected.sort(key=lambda r: (r["original"] is not None, r["trial"] is None,
                                 r["result"]["status"] != "provisional", not r["conflict"], r["card_id"]))
    html = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    payload = json.dumps(dict(summary=summary, records=selected), allow_nan=False, separators=(",", ":"))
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
        records = list(pool.map(_measure, ((library, row, pair) for row, pair in items), chunksize=2))
    return _write(out, records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("library", "sample", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--exclude", type=Path, action="append", default=[], help="CSV of reserved card IDs")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
