"""Reproducible, read-only inspection of local surface variations on a frozen scan sample."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from card_grading import line_review, scanner_profile, texture

TRIALS = ("dimmer", "brighter", "turned")
KINDS = ("pressure", "ink", "abrasion", "color")


def _stability(rgb, originals):
    """Rerun detection on each buffer independently and match in the original axes."""
    if not originals:
        return
    for label, buffer in (("dimmer", cv2.convertScaleAbs(rgb, alpha=.95)),
                          ("brighter", cv2.convertScaleAbs(rgb, alpha=1.05)),
                          ("turned", np.rot90(rgb))):
        options = []
        candidates = texture.spots(buffer)
        for i, m in enumerate(originals):
            for j, q in enumerate(candidates):
                x, y = q["x"], q["y"]
                if label == "turned":
                    x, y = rgb.shape[1] - 1 - y, x
                gap = np.hypot(x - m["x"], y - m["y"])
                if m["kind"] == q["kind"] and gap <= .6 * texture.PX:
                    options.append((gap, i, j))
        used, matched = set(), set()
        for _, i, j in sorted(options):
            if j not in used and i not in matched:
                used.add(j)
                matched.add(i)
        for i, mark in enumerate(originals):
            mark[label] = i in matched
    for mark in originals:
        mark["stable"] = all(mark[key] for key in TRIALS)


def _plant(rgb, x, y, kind):
    """Known pixel patterns for software sensitivity checks. Never encode them in a review."""
    out = rgb.copy()
    dst = out[y-20:y+21, x-20:x+21]
    v, u = np.mgrid[-20:21, -20:21]
    if kind == "pressure":
        lobes = 38 * (np.exp(-((u - 4)**2 + v*v) / 18) - np.exp(-((u + 4)**2 + v*v) / 18))
        dst[:] = np.clip(dst + lobes[:, :, None], 0, 255)
    elif kind == "color":
        tone = np.exp(-(u*u + v*v) / 58)
        dst[:] = np.clip(dst + tone[:, :, None] * [26, -22, -48], 0, 255)
    elif kind == "ink":
        dst[(u / 3)**2 + (v / 4)**2 < 1] = [237, 234, 214]
    elif kind == "abrasion":
        for dx, dy in ((-4, -4), (-5, 2), (-1, 5), (0, 0), (4, -3), (5, 2)):
            patch = dst[20+dy:22+dy, 20+dx:22+dx]
            patch[:] = np.clip(patch.astype("f") * .47 + 125, 0, 255)
    else:
        raise ValueError(kind)
    return out


def _controls(rgb, digest):
    """Fixed hash selection, one arbitrary point and one low-variation patch when available."""
    if int(digest[:8], 16) % 8 or min(rgb.shape[:2]) < 150:
        return []
    h, w = rgb.shape[:2]
    rng = np.random.default_rng(int(digest[8:20], 16))
    positions = rng.integers([50, 50], [w - 50, h - 50], size=(501, 2)).tolist()
    sites = {"random": positions[0]}
    gray = cv2.GaussianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (5, 5), 1)
    for x, y in positions[1:]:
        patch = gray[y-22:y+23, x-22:x+23]
        if 45 <= patch.mean() <= 175 and patch.std() <= 5:
            sites["quiet"] = (x, y)
            break
    records = []
    baseline = texture.spots(rgb)
    for site, (x, y) in sites.items():
        for kind in ("unchanged", *KINDS):
            results = baseline if kind == "unchanged" else texture.spots(_plant(rgb, x, y, kind))
            hits = sorted({r["kind"] for r in results if np.hypot(r["x"] - x, r["y"] - y) <= 8})
            records.append(dict(site=site, x=x, y=y, pattern=kind, detected=" ".join(hits), recovered=kind in hits))
    return records


def _measure(item):
    front, back, dpi, report, copies, lines, _ = line_review._inspect(item, include_tracks=False)
    detail = texture.inspect(front, back, dpi, report["duplex"], lines, copies)
    controls = []
    if detail["status"] == "checked":
        rgb = texture.normalized(front, dpi)
        _stability(rgb, detail["spots"])
        controls = _controls(rgb, item[1]["front_sha256"])
    if lines["findings"] or detail["spots"]:
        detail["overview"] = {"image": line_review._overview(front), "size": front.size}
    return dict(detail, controls=controls, traces=lines["findings"], ceiling=report["ceiling"],
                source=lines["status"], orientation=lines.get("orientation"))


def measure(library, items, workers):
    with ProcessPoolExecutor(workers, initializer=line_review._init, initargs=(library, [r for r, _ in items])) as pool:
        return list(pool.map(_measure, items, chunksize=4))


def _priority(rows):
    """Choose distinct cards for review, including repeats and unstable examples."""
    chosen = {}
    ordered = sorted(rows, key=lambda r: (not r.get("stable", False), -r.get("contrast", 0),
                                          -(r.get("flanks") or {}).get("density_pct", 0), r["card_id"]))

    def take(reason, count, match):
        for r in ordered:
            if len(chosen) == 20 or count <= 0:
                return
            if r["card_id"] in chosen or not match(r):
                continue
            r.update(rank=len(chosen) + 1, reason=reason)
            chosen[r["card_id"]] = r
            count -= 1

    take("Line, wear and copy difference", 3, lambda m: m.get("adjacent") and m.get("comparison") == "different")
    take("Check both faces", 3, lambda m: m.get("site") and m["assessment"] == "both")
    take("Inspect under angled light", 3, lambda m: m["kind"] == "pressure" and m["assessment"] != "repeated")
    take("Compare possible ink loss", 3, lambda m: m["kind"] == "ink" and m["assessment"] == "different")
    take("Compare texture", 3, lambda m: m["kind"] == "abrasion" and m["assessment"] == "different")
    take("Check the color change", 3, lambda m: m["kind"] == "color" and m["assessment"] == "different")
    take("Inspect beside the line", 2, lambda m: m.get("adjacent"))
    take("Inspect the ring", 1, lambda m: m["kind"] == "ring")
    take("Printed reference", 2, lambda m: m["assessment"] == "repeated")
    take("Changes under retest", 2, lambda m: m.get("stable") is False)
    take("Other observations", 20, lambda m: True)
    return list(chosen.values())


def _record(m):
    record = {k: m.get(k) for k in (
        "rank", "reason", "card_id", "player", "year", "brand", "number", "dpi", "site", "line", "kind",
        "assessment", "comparison", "copy_id", "status", "orientation", "focus", "path", "radius_mm",
        "area_mm2", "light", "dark", "color_shift", "grain", "nearby", "separation_mm", "flecks",
        "dimmer", "brighter", "turned", "stable", "adjacent", "ceiling", "front_sha256", "back_sha256")}
    record["copies"] = json.dumps(m.get("comparisons", {}))
    record["back_pressure"] = m.get("reverse") if m.get("site") else None
    record["back_crop_available"] = bool(m.get("back"))
    for name in ("pairs", "flecks", "density_pct", "control_pct", "elevated"):
        record["beside_" + name] = (m.get("flanks") or {}).get(name)
    return record


def _write(out, items, measurements):
    cards, spots, traces, controls, overviews = [], [], [], [], {}
    for (row, pair), data in zip(items, measurements, strict=True):
        key = row["card_id"]
        base = {k: pair[k] for k in ("card_id", "year", "brand", "number", "dpi", "front_sha256", "back_sha256")}
        base.update(player=row.get("player", ""), status=data["source"], orientation=data["orientation"],
                    ceiling=data["ceiling"])
        if "overview" in data:
            overviews[key] = data["overview"]
        for n, mark in enumerate(data["spots"], 1):
            spots.append(dict(base, site=n, **mark))
        for n, (trace, extra) in enumerate(zip(data["traces"], data["lines"], strict=True), 1):
            adjacent = bool(extra and extra["elevated"] and trace["kind"] in ("corner", "edge")
                            and trace["assessment"] != "artwork")
            traces.append(dict(base, line=n, adjacent=adjacent, flanks=extra, **trace))
        controls.extend(dict(card_id=key, **trial) for trial in data["controls"])
        cards.append(dict(base, coverage=data["status"], shown=len(data["spots"]), total=data.get("total", 0),
                          tested_copies=" ".join(data["references"]), lines=len(data["traces"])))
    findings = spots + traces
    queue = _priority(findings)
    pressure = [m for m in spots if m["kind"] == "pressure"]
    simulation = {}
    for location in ("quiet", "random"):
        trials = [t for t in controls if t["site"] == location]
        simulation[location] = dict(
            sites=sum(r["pattern"] == "unchanged" for r in trials),
            existing=sum(bool(r["detected"]) for r in trials if r["pattern"] == "unchanged"),
            recovered={k: sum(r["recovered"] for r in trials if r["pattern"] == k) for k in KINDS})
    summary = dict(
        cards=len(cards), checked=sum(r["coverage"] == "checked" for r in cards),
        cards_with_spots=sum(r["shown"] > 0 for r in cards), spots=len(spots),
        omitted=sum(c["total"] - c["shown"] for c in cards), kinds=Counter(m["kind"] for m in spots),
        assessments=Counter(m["assessment"] for m in spots),
        stable={k: sum(m[k] for m in spots) for k in (*TRIALS, "stable")},
        different_cards=len({m["card_id"] for m in spots if m["assessment"] == "different"}),
        stable_differences=sum(m["stable"] and m["assessment"] == "different" for m in spots),
        pressure_views=sum("back" in m for m in pressure),
        pressure_tested=sum(m["reverse"] is not None for m in pressure),
        lines=len(traces), lines_tested=sum(bool(m["flanks"]) for m in traces),
        line_texture=sum(m["adjacent"] for m in traces),
        line_texture_cards=len({m["card_id"] for m in traces if m["adjacent"]}),
        repeated_lines_with_texture=sum(m["assessment"] == "artwork" and bool((m["flanks"] or {}).get("elevated"))
                                        for m in traces),
        first=len(queue), simulated=simulation, scan_ceiling_differences=sum(
            str(c["ceiling"] or "") != p["scan_ceiling"] for c, (_, p) in zip(cards, items, strict=True)
            if "scan_ceiling" in p))
    template = Path(__file__).with_name("line_review.html").read_text(encoding="utf-8")
    out.mkdir(parents=True, exist_ok=True)
    for name, selected in (("review", findings), ("review-first", queue)):
        images = {m["card_id"]: overviews[m["card_id"]] for m in selected if m["card_id"] in overviews}
        payload = json.dumps({"summary": summary, "rows": selected, "overviews": images, "texture": True,
                              "shortlist": name == "review-first"}, separators=(",", ":"), allow_nan=False)
        (out / f"{name}.html").write_text(template.replace("@@DATA@@", payload.replace("<", r"\u003c")),
                                           encoding="utf-8")
    for filename, entries in (("spots", spots), ("beside-lines", traces), ("review-first", queue)):
        line_review._csv(out / f"{filename}.csv", map(_record, entries), list(_record({})))
    line_review._csv(out / "cards.csv", cards, list(cards[0]))
    line_review._csv(out / "software-controls.csv", controls,
                     ["card_id", "site", "x", "y", "pattern", "detected", "recovered"])
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def run(library: Path, sample: Path, out: Path, workers: int = 4):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    items = scanner_profile._sample(library, sample)
    return _write(out, items, measure(library, items, workers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(run(**vars(args)), indent=2))


if __name__ == "__main__":
    main()
