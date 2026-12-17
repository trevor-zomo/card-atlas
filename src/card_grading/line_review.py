"""Read-only review of possible creases, scratches, printed detail and scanner tracks."""

from __future__ import annotations

import argparse
import base64
import csv
import io
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import capture, consistency, defects, duplex_index, line_evidence, line_tracks, scanner_profile
from card_grading.app_card_ops import CardOpsMixin

SIDES = ("front", "back")


class _Reader(CardOpsMixin):
    """Use the app's linked-copy rules, with the reference pool restricted to the sample."""

    def __init__(self, library, rows):
        self.library, self.rows = library, rows


def _init(library, rows):
    global reader
    reader = _Reader(library, rows)
    cv2.setNumThreads(1)


def _stroke(gray, path, contrast):
    mask = np.zeros_like(gray)
    cv2.line(mask, *np.rint(path).astype(int), 255, 2, cv2.LINE_AA)
    return np.clip(gray + mask.astype("f") * (contrast / 255), 0, 255).astype(np.uint8)


def _controls(front, back, dpi, report, digest):
    """Test the line geometry on temporary buffers. Keep the true orientations frozen."""
    pair = report["duplex"]
    transform = line_evidence.register(pair, dpi)
    if dpi < 300 or not transform or transform[2] < 2 or pair["status"] == "load":
        return []
    matrix, shift, _ = transform
    g, b = (line_evidence.gray(im, dpi) for im in (front, back))
    if min(g.shape) < 400 or min(b.shape) < 400:
        return []
    rng = np.random.default_rng(int(digest[:12], 16))
    angle = rng.uniform(.25, 1.25) * rng.choice([-1, 1])
    dx, dy = np.cos(angle), np.sin(angle)
    center = np.array(g.shape[::-1]) * rng.uniform(.36, .64, 2)
    path = center + np.outer([-7.5, 7.5], np.array([dx, dy]) * line_evidence.PX)
    target = path @ matrix.T + shift
    offset = np.array([-dy, dx]) @ matrix.T * 5 * line_evidence.PX
    trials = {"original_back": b, "paired": _stroke(b, target, -52), "shifted": _stroke(b, target + offset, -52)}

    def same(q):
        # The trace must cover at least 70% of the intended segment.
        lo, hi = sorted((q - center) @ np.array([dx, dy]) / line_evidence.PX)
        return min(hi, 7.5) - max(lo, -7.5) >= 10.5 and line_evidence._overlaps(path, q)

    records = []
    for contrast in (0, 35, 70, 110):
        altered = _stroke(g, path, contrast)
        paths = line_evidence._paths(altered, dpi, report)
        extra = list(line_evidence._diagonals(altered))
        matches = [q @ matrix.T + shift for q, *_ in paths if same(q)]
        row = dict(contrast=contrast, front_only=bool(matches), path=path.round(2).tolist())
        for label, image in trials.items():
            hit = any((line_evidence._reverse_test(image, q) or {}).get("matched") for q in matches)
            if label == "paired":
                row["paired_first_pass"] = hit
            row[label] = hit or any(same(q) for q, *_ in line_evidence._supplement(paths, extra, image, transform))
        records.append(row)
    return records


def _inspect(item, *, include_tracks, with_severity=False):
    row, pair = item
    lib = reader.library
    dpi = float(row["dpi"])
    hashes = {side: pair[side + "_sha256"] for side in SIDES}
    photos, tracks = {}, {}
    for side, path in zip(SIDES, consistency._paths(lib, row), strict=True):
        image = photos[side] = consistency._source(path, hashes[side])
        if not include_tracks:
            continue
        original = lib / capture.ORIGINALS_DIR / path.relative_to((lib / "images").resolve())
        turn = (duplex_index._turn(original, image)
                if original.resolve().is_relative_to(lib.resolve() / capture.ORIGINALS_DIR) else None)
        tracks[side] = line_tracks.profiles(image, dpi, turn)
    front, back = photos.values()
    report = defects.inspect(front, dpi, "front", capture.is_cut_off(row), back,
                             with_severity=with_severity)["defects"]
    duplex_index.apply_hint(lib, row, hashes, report["duplex"])
    copies = list(reader._printed_copies(reader.rows, row, hashes["front"]))
    result = line_evidence.inspect(front, back, dpi, report, copies)
    return front, back, dpi, report, copies, result, tracks


def _overview(front):
    thumbnail = front.copy()
    thumbnail.thumbnail((260, 335), Image.Resampling.LANCZOS)
    with io.BytesIO() as buf:
        thumbnail.save(buf, format="JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _measure(item):
    front, back, dpi, report, _, result, tracks = _inspect(item, include_tracks=True)
    if result["findings"]:
        result["overview"] = _overview(front)
        result["size"] = front.size
    controls = _controls(front, back, dpi, report, item[1]["front_sha256"])
    return dict(result, tracks=tracks, ceiling=report["ceiling"], controls=controls)


def measure(library, items, workers):
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(library, [r for r, _ in items])) as pool:
        return list(pool.map(_measure, items, chunksize=4))


def _shortlist(rows):
    """A balanced starting queue. Each physical card appears at most once."""
    ordered = sorted(rows, key=lambda r: (-r["length_mm"], r["card_id"], r["line"]))
    chosen = {}

    def add(reason, include, count):
        designs = set()
        for r in ordered:
            if count <= 0:
                break
            design = tuple(r.get(k) for k in ("year", "brand", "number"))
            if reason in ("Inside print", "Printed reference") and all(design) and design in designs:
                continue
            if r["card_id"] not in chosen and include(r):
                chosen[r["card_id"]] = r
                designs.add(design)
                r["rank"], r["reason"] = len(chosen), reason
                count -= 1

    add("Both faces", lambda r: r["assessment"] in ("both", "tentative"), 4)
    add("Verify orientation", lambda r: r["assessment"] == "orientation_check", 3)
    add("Check the extension", lambda r: r["extended"] and r["assessment"] == "fold_check", 8)
    add("Compare copies", lambda r: r.get("comparison") == "different", 4)
    add("Inspect corner", lambda r: r["kind"] == "corner" and r["assessment"] == "fold_check", 3)
    add("Inside print", lambda r: r["assessment"] in ("scratch_check", "unresolved"), 2)
    add("Printed reference", lambda r: r["assessment"] == "artwork", 2)
    add("Other line", lambda r: True, 20 - len(chosen))
    return list(chosen.values())


def _table_row(r):
    record = {k: r.get(k) for k in (
        "rank", "reason", "card_id", "line", "player", "year", "brand", "number", "dpi", "kind",
        "length_mm", "extended", "sensitive", "paired_search", "assessment", "review_before_grading", "status",
        "orientation",
        "tips", "copy_id", "comparison", "ceiling", "path", "back_path", "front_sha256", "back_sha256")}
    test = r.get("reverse") or {}
    for key in ("matched", "support", "control", "offset_mm", "polarity"):
        record["back_" + key] = test.get(key)
    record["unverified_positions"] = json.dumps({
        key: {k: v for k, v in opt.items() if k != "back"} for key, opt in r.get("alternatives", {}).items()
    }, separators=(",", ":"))
    return record


def _csv(path, rows, columns):
    def cell(v):
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows({k: cell(v) for k, v in row.items()} for row in rows)


def _write(out, items, results):
    findings, cards, tracks, trials = [], [], [], []
    overviews = {}
    for (row, pair), result in zip(items, results, strict=True):
        base = {k: pair[k] for k in ("card_id", "year", "brand", "number", "dpi", "front_sha256", "back_sha256")}
        base.update(player=row.get("player", ""), status=result["status"], orientation=result.get("orientation"),
                    ceiling=result["ceiling"])
        if "overview" in result:
            overviews[base["card_id"]] = {"image": result["overview"], "size": result["size"]}
        trials.extend(dict(card_id=base["card_id"], **t) for t in result["controls"])
        for index, mark in enumerate(result["findings"], 1):
            findings.append(dict(base, line=index, **mark))
        card = dict(base, lines=len(result["findings"]), registered=result.get("registered", False),
                    tips=result.get("tips"))
        for side, profiles in result["tracks"].items():
            card[side + "_checked"] = profiles is not None
            for p in profiles or []:
                tracks.append(dict(p, card_id=base["card_id"], side=side, sha256=base[side + "_sha256"],
                                   design=tuple(base[k] for k in ("year", "brand", "number")),
                                   batch=row["batch"], scanned_at=row["scanned_at"], dpi=base["dpi"]))
        cards.append(card)
    flagged = line_tracks.repeats(tracks)
    for t in tracks:
        t["repeated"] = (t["card_id"], t["side"], t["y"], t["polarity"]) in flagged
        t["position_mm"] = round(t["y"] / line_evidence.PX, 2)
    queue = _shortlist(findings)
    checks = {}
    for delta in sorted({t["contrast"] for t in trials}):
        subset = [t for t in trials if t["contrast"] == delta]
        checks[delta] = {"pairs": len(subset), **{name: sum(t[name] for t in subset) for name in (
            "front_only", "paired_first_pass", "paired", "original_back", "shifted")}}
    summary = dict(
        cards=len(cards), cards_with_lines=sum(bool(c["lines"]) for c in cards), lines=len(findings),
        by_kind=Counter(r["kind"] for r in findings), assessments=Counter(r["assessment"] for r in findings),
        extended=sum(r["extended"] for r in findings), first=len(queue),
        reverse_tests=Counter(r["status"] for r in findings if r.get("reverse")),
        unverified_positions=sum(bool(r.get("alternatives")) for r in findings),
        aligned_copy=Counter(r["comparison"] for r in findings if "comparison" in r),
        review_before_grading=sum(r["review_before_grading"] for r in findings),
        faces_checked=sum(c[s + "_checked"] for c in cards for s in SIDES),
        scanner_candidates=len(tracks), repeated_positions=len(flagged), synthetic_controls=checks,
        scan_ceiling_differences=sum(str(c["ceiling"] or "") != pair["scan_ceiling"]
                                     for c, (_, pair) in zip(cards, items, strict=True) if "scan_ceiling" in pair))
    template = Path(__file__).with_name("line_review.html").read_text(encoding="utf-8")
    payload = json.dumps({"summary": summary, "rows": findings, "overviews": overviews},
                         separators=(",", ":"), allow_nan=False)
    out.mkdir(parents=True, exist_ok=True)
    (out / "review.html").write_text(template.replace("@@DATA@@", payload.replace("<", r"\u003c")), encoding="utf-8")
    for name, entries in (("findings", findings), ("review-first", queue)):
        _csv(out / f"{name}.csv", map(_table_row, entries), list(_table_row({})))
    _csv(out / "cards.csv", cards, list(cards[0]))
    _csv(out / "synthetic-controls.csv", trials, ["card_id", "contrast", "path", "front_only", "paired_first_pass",
                                                 "paired", "original_back", "shifted"])
    _csv(out / "scanner-tracks.csv", tracks, ["card_id", "side", "batch", "scanned_at", "dpi", "design", "y",
                                             "position_mm", "polarity", "coverage", "profile", "repeated", "sha256"])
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
