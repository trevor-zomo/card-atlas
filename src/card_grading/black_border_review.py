"""Build a portable, read-only visual scale from a frozen duplex sample."""

from __future__ import annotations

import argparse
import base64
import io
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from operator import itemgetter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import black_border, capture, condition, consistency, ink_analysis, scanner_profile


def _tile(rgb, side, dpi, center, edge, line=None):
    """Use original aligned pixels. Present every cut horizontally with the backing above."""
    px = dpi / 25.4
    face = black_border._oriented(rgb, side)
    height, width = face.shape[:2]

    def orient(point):
        x, y = point if side in ("top", "bottom") else point[::-1]
        return x, height - 1 - y if side in ("right", "bottom") else y

    x = orient(center)[0] if center else width // 2
    slope, offset = edge["line"]
    cut = round(slope * x + offset)
    half, above, below = round(10 * px), round(1.2 * px), round(8.8 * px)
    x0, y0 = x - half, cut - above
    # Pad areas outside the scan transparently, never as extra stock.
    tile = Image.new("RGBA", (2 * half, above + below))
    left, top = max(x0, 0), max(y0, 0)
    data = face[top:y0 + tile.height, left:x0 + tile.width]
    tile.paste(Image.fromarray(data), (left - x0, top - y0))
    buffer = io.BytesIO()
    tile.save(buffer, "PNG")
    result = {"image": base64.b64encode(buffer.getvalue()).decode("ascii"),
              "away_from_tip": min(x, width - x) >= 11 * px}
    if line:
        result["guide"] = [[u - x0 + .5, v - y0 + .5] for u, v in map(orient, (line["start"], line["end"]))]
    return result


def _record(row, pair, side, edge, outline, rgb):
    wear = edge.get("wear", {})
    level = wear.get("level", "unknown")
    line = wear.get("line")
    primary = wear.get("primary", 0)
    mark = edge["patches"][primary] if edge.get("patches") else None
    gains = wear.get("brightness", [None, None])
    info = dict(card_id=row["card_id"], player=row["player"], edge=side, level=level,
                reason=wear.get("reason", edge["status"]), tested_mm=wear.get("tested_mm"),
                light_mm=wear.get("light_mm"), deep_mm=wear.get("deep_mm"), deep_pct=wear.get("deep_pct"),
                lower_bound=wear.get("lower_bound"), site=wear["sites"][primary] if mark else None,
                excess_mm=mark["excess_mm"] if mark else None, length_mm=mark["length_mm"] if mark else None,
                patch_at_limit=mark["at_limit"] if mark else None, patch_index=primary + 1 if mark else None,
                minus_5=gains[0], plus_5=gains[1], sensitive=bool(wear and any(v != level for v in gains)),
                line=line["region"] if line else "", inward_mm=line["inward_mm"] if line else None,
                line_sensitive=line.get("sensitive", False) if line else None,
                line_index=line["index"] + 1 if line else None, front_sha256=pair["front_sha256"])
    if wear:
        dpi = int(row["dpi"])
        info["tile"] = _tile(rgb, side, dpi, mark["focus"] if mark else None, outline.edges[side])
        if line:
            info["trace"] = _tile(rgb, side, dpi, line["start"], outline.edges[side], line)
    return info


def _measure(library, item):
    row, pair = item
    dpi = int(row["dpi"])
    if dpi < ink_analysis.MIN_DPI:
        return []
    front, back = consistency._paths(library, row)
    image = consistency._source(front, pair["front_sha256"])
    consistency._source(back, pair["back_sha256"]).close()
    cut = capture.is_cut_off(row)
    view, outline, plan, _ = condition.measure_boundary(image, dpi, "front", cut)
    if not outline or outline.border_kind != "dark":
        return []
    rgb = np.asarray(plan.apply(image) if plan else image)
    tests = ink_analysis.edges(rgb, outline, dpi, view["cut_edge_candidates"])
    ink_analysis.brightness_check(image, dpi, cut, tests)
    return [_record(row, pair, side, edge, outline, rgb) for side, edge in tests.items()]


def _select(rows):
    """Pick stable examples across each group and reserve separate cases for uncertainty."""
    picked = []
    used = set()

    def add(group, cases, n):
        unique = {}
        for r in cases:
            if r["card_id"] not in used:
                unique.setdefault(r["card_id"], r)
        values = list(unique.values())
        for j in np.linspace(0, len(values) - 1, min(n, len(values)), dtype=int):
            r = values[j]
            r.update(rank=len(picked) + 1, group=group)
            picked.append(r)
            used.add(r["card_id"])

    print_checks = [r for r in rows if r["reason"] == "print" and r["site"] == "print"]
    reserved = set(list(dict.fromkeys(r["card_id"] for r in print_checks))[:2])
    used.update(reserved)
    for level, pattern in zip(black_border.LEVELS, ("texture", "whitening", "chip", "broad"), strict=True):
        cases = [r for r in rows if r["level"] == level and not r["line"] and not r["sensitive"]
                 and not r["lower_bound"] and r["site"] not in (None, "print") and r["tile"]["away_from_tip"]
                 and r["card_id"] not in used]
        # Give each visual reference one characteristic patch, then sample
        # the rest of the range. Avoid a neighbouring corner in the crop.
        examples = [r for r in cases if r["site"] == pattern]
        if examples:
            if level in ("texture", "minor"):
                target = .17 if level == "texture" else .34
                example = min(examples, key=lambda r, t=target: (abs(r["excess_mm"] - t), abs(r["length_mm"] - 1)))
            else:
                example = max(examples, key=itemgetter("excess_mm", "length_mm"))
            add(level, [example], 1)
        add(level, sorted(cases, key=itemgetter("deep_pct", "excess_mm", "length_mm")), 3 if examples else 4)
    for region in ("interior", "corner"):
        lines = [r for r in rows if r["line"] == region and not r["line_sensitive"]]
        add(region, sorted(lines, key=lambda r: -r["inward_mm"]), 2)
    add("sensitive", [r for r in rows if r["level"] != "unknown" and r["sensitive"]], 2)
    used.difference_update(reserved)
    add("print", print_checks, 2)
    return picked


def _write(out, rows):
    available = [r for r in rows if "tile" in r]
    if not available:
        raise ValueError("No measured black borders in this sample")
    chosen = _select(available)
    counts = Counter(r["level"] for r in rows)
    summary = dict(cards=len({r["card_id"] for r in rows}), edges=counts, examples=len(chosen),
                   sensitive=sum(r["sensitive"] and r["level"] != "unknown" for r in rows),
                   lines=Counter(r["line"] for r in available if r["line"]))
    template = Path(__file__).with_name("black_border_review.html").read_text(encoding="utf-8")
    payload = json.dumps(available, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    out.mkdir(parents=True, exist_ok=True)
    (out / "review.html").write_text(template.replace("@@DATA@@", payload), encoding="utf-8")
    for name, selection in (("edges", rows), ("review-first", chosen)):
        if selection:
            scanner_profile._csv(out / f"{name}.csv", [
                {k: v for k, v in r.items() if k not in ("tile", "trace")} |
                {"rank": r.get("rank"), "group": r.get("group")} for r in selection])
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def run(library: Path, sample: Path, out: Path, workers: int):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    items = scanner_profile._sample(library, sample)
    with ProcessPoolExecutor(workers, initializer=cv2.setNumThreads, initargs=(1,)) as pool:
        rows = [r for batch in pool.map(partial(_measure, library), items) for r in batch]
    return _write(out, rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(run(args.library, args.sample, args.out, args.workers)))


if __name__ == "__main__":
    main()
