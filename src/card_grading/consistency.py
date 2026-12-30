"""Compare each scan with independent perturbations of the same original duplex pixels."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import cv2
import PIL
from PIL import Image, ImageEnhance

from card_grading import (
    app_cards,
    app_settings,
    boundary,
    capture,
    centering,
    condition,
    confidence,
    consistency_report,
    grade_calibration,
    grader,
    prices,
)

VERSION = 1
SEED = "grading-consistency-v1"
ANGLE = .6
BACKING = (198, 207, 215)
SCENARIOS = {
    "original": "Original",
    "padding": "Extra backing only",
    "rotate_left": "Rotate 0.6° left",
    "rotate_right": "Rotate 0.6° right",
    "darker": "Brightness −5%",
    "brighter": "Brightness +5%",
    "softer": "Contrast −5%",
    "stronger": "Contrast +5%",
    "jpeg80": "JPEG quality 80",
    "trim": "Trim 0.2 mm per side",
    "half": "Half resolution and DPI",
    "repeat": "Unchanged repeat",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _paths(library: Path, row: dict) -> tuple[Path, Path]:
    return (grade_calibration._image(library, row["front_file"]),
            grade_calibration._image(library, row["back_file"]))


def select(library: Path, exclude: list[Path], *, sets: tuple[str, ...] = (), per_set: int = 0,
           ai_per_set: int = 0, seed: str = SEED) -> list[dict]:
    """Select before looking at measurements, once per unique design, using the physical pilot exclusions."""
    if min(per_set, ai_per_set) < 0 or (per_set and ai_per_set > per_set):
        raise ValueError("Invalid per-set limits")
    rows = grade_calibration._rows(library / "cards.csv")
    skip = {r["card_id"] for path in exclude for r in grade_calibration._rows(path)}
    pool = grade_calibration.candidates(rows, {}, skip, seed)
    cards, seen, counts = [], set(), Counter()
    for row in pool:
        group = (row["year"], row["brand"], row["dpi"])
        if sets and f"{group[0]} {group[1]}" not in sets:
            continue
        if not row["year"].isdigit() or not row["brand"] or (per_set and counts[group] >= per_set):
            continue
        if not row["dpi"].isdigit() or int(row["dpi"]) <= 0:
            raise ValueError(f"Missing resolution on {row['card_id']}")
        hashes = grade_calibration._hashes(*_paths(library, row))
        if len(set(hashes.values())) != 2 or seen.intersection(hashes.values()):
            raise ValueError(f"Repeated image on {row['card_id']}")
        seen.update(hashes.values())
        counts[group] += 1
        if counts[group] <= ai_per_set:
            grade_calibration.measured_candidate(library, row)
        cards.append({k: row[k] for k in ("card_id", "year", "brand", "card_number", "player", "front_file",
                                         "back_file")} | hashes | {
            "dpi": int(row["dpi"]), "cut": capture.is_cut_off(row), "ai": counts[group] <= ai_per_set})
    if not cards:
        raise ValueError("No eligible duplex cards")
    return cards


def _variant(image: Image.Image, case: str, dpi: int) -> Image.Image:
    if case in ("original", "repeat"):
        return image
    if case == "padding":
        # Match both rotated canvases exactly, without resampling the card.
        size = Image.new("1", image.size).rotate(ANGLE, expand=True).size
        out = Image.new("RGB", size, BACKING)
        out.paste(image, ((size[0] - image.width) // 2, (size[1] - image.height) // 2))
        return out
    if case in ("rotate_left", "rotate_right"):
        angle = ANGLE if case == "rotate_left" else -ANGLE
        return image.rotate(angle, Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING)
    if case in ("darker", "brighter"):
        return ImageEnhance.Brightness(image).enhance(.95 if case == "darker" else 1.05)
    if case in ("softer", "stronger"):
        return ImageEnhance.Contrast(image).enhance(.95 if case == "softer" else 1.05)
    if case == "jpeg80":
        data = io.BytesIO()
        image.save(data, "JPEG", quality=80, subsampling=2)
        with Image.open(data) as compressed:
            return compressed.convert("RGB")
    if case == "trim":
        trim = max(1, round(.2 * dpi / 25.4))
        if min(image.size) <= 2 * trim:
            raise ValueError("Scan too small to trim")
        return image.crop((trim, trim, image.width - trim, image.height - trim))
    if case == "half":
        return image.resize((round(image.width / 2), round(image.height / 2)), Image.Resampling.LANCZOS)
    raise ValueError(f"Unknown perturbation {case}")


def _source(path: Path, digest: str) -> Image.Image:
    blob = path.read_bytes()
    if _sha(blob) != digest:
        raise ValueError(f"Scan changed since selection: {path.name}")
    with Image.open(io.BytesIO(blob)) as image:
        if image.getexif().get(274, 1) != 1:
            raise ValueError(f"Non-upright EXIF orientation: {path.name}")
        return image.convert("RGB")


def trials(library: Path, card: dict) -> Iterator[tuple[str, Image.Image, Image.Image, float]]:
    """Never chain perturbations. Both faces keep their original physical resolution except in the half trial."""
    front, back = _paths(library, card)
    a = _source(front, card["front_sha256"])
    b = _source(back, card["back_sha256"])
    dpi = card["dpi"]
    for case in SCENARIOS:
        yield case, _variant(a, case, dpi), _variant(b, case, dpi), dpi / 2 if case == "half" else dpi


def model_state(library: Path) -> dict:
    url = app_settings.load_settings(library)["grader_url"]
    health = grader.fetch_health(url, timeout=5)
    if not health.get("model"):
        raise ValueError("The grader did not identify its model")
    return health | {"url": url, "reachable": True}


def model_id(state: dict) -> dict:
    keys = ("model", "backbone", "epoch", "members", "temperature", "validation_parity", "tta",
            "use_cv_fusion", "full_hw", "corner_size")
    fingerprint = _sha(json.dumps({k: state.get(k) for k in keys}, sort_keys=True).encode())
    return {"model": state["model"], "settings_sha256": fingerprint}


def infer(library: Path, cards: list[dict], state: dict, path: Path) -> None:
    """Serial real predictions through the app's preprocessing. No catalogue assignments or uploads to training."""
    signature = model_id(state)
    rows = {r["card_id"]: r for r in grade_calibration._rows(library / "cards.csv")}
    with tempfile.TemporaryDirectory(prefix="card-consistency-") as folder, path.open("x", encoding="utf-8") as f:
        front, back = Path(folder) / "front.bmp", Path(folder) / "back.bmp"
        for card in cards:
            if not card["ai"]:
                continue
            current = rows.get(card["card_id"])
            if not current or any(current.get(k) != card[k] for k in ("front_file", "back_file")):
                raise ValueError(f"Scan changed for {card['card_id']}")
            grade_calibration.measured_candidate(library, current)
            for case, a, b, _ in trials(library, card):
                # Lossless staging for the path-based grader avoids a second JPEG generation.
                a.save(front)
                b.save(back)
                response = grader.grade_for_model(front, back, state)
                if (response.get("model") != state["model"] or response.get("has_back") is not True
                        or not grader.parse_probs(response.get("probs"))):
                    raise ValueError(f"Invalid duplex prediction for {card['card_id']} / {case}")
                record = {"card_id": card["card_id"], "case": case, "prediction": response["grade"],
                          "expected": response["expected_grade"], "probs": response["probs"]}
                print(json.dumps(record, separators=(",", ":")), file=f, flush=True)
            if model_id(model_state(library)) != signature:
                raise ValueError("Grader settings changed during the benchmark")
            print(f"Completed AI checks on {card['card_id']}", flush=True)


def _padding_control(front: Image.Image, back: Image.Image, original: dict) -> int | None:
    """On the untouched card inside the larger canvas, hold only the excluded edges fixed."""
    edges = (original["front_feed"], original["back_feed"])
    if None in edges:  # No single baseline edge can be held fixed.
        return None
    dpi = original["dpi"]
    centre = centering.measure_centering(front, edges[0])
    scan = (front, back, bool(edges[0]), centre, dpi)
    columns = condition.assess_scans([scan], dpi, feed_edges=[edges]).columns()
    if centre is not None:
        columns["centering_worst"] = f"{centre.worst:.0f}"
    return prices.scan_grade(columns)


def _measure(library: Path, card: dict) -> list[dict]:
    records = []
    for case, front, back, dpi in trials(library, card):
        columns = app_cards.measure_images([(front, back, card["cut"], dpi)], dpi)
        evidence = confidence.review(columns | {"front_file": card["front_file"], "back_file": card["back_file"],
                                                "dpi": dpi}, dpi, {})
        candidates = [sorted(centering.scan_start_candidates(face)) if card["cut"] else []
                      for face in (front, back)]
        feed = [None if len(opts) > 1 else opts[0] if opts else "" for opts in candidates]
        records.append({"card_id": card["card_id"], "case": case, "dpi": dpi,
                        "ceiling": prices.scan_grade(columns), "level": evidence["level"],
                        "front_corners": evidence["front_corners"], "back_corners": evidence["back_corners"],
                        "front_feed": feed[0], "back_feed": feed[1], "edge_status": evidence["edge_status"],
                        "front_feed_candidates": candidates[0], "back_feed_candidates": candidates[1],
                        "left_right": columns.get("centering_left_right"),
                        "top_bottom": columns.get("centering_top_bottom"),
                        "centering": prices.centring_grade(columns), "condition": prices.condition_grade(columns),
                        "wear_mm": float(columns["corner_wear"]) if columns["corner_wear"] else None,
                        "marks": float(columns["border_marks"]) if columns["border_marks"] else None,
                        "reason": columns["condition_note"]})
        if case == "padding":
            records[-1]["fixed_feed_ceiling"] = _padding_control(front, back, records[0])
    return records


def measure(library: Path, cards: list[dict], workers: int, path: Path) -> None:
    """Bound peak memory to the active image pairs and preserve selection order on disk."""
    with path.open("x", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=workers) as pool:
        for n, records in enumerate(pool.map(partial(_measure, library), cards), 1):
            for record in records:
                print(json.dumps(record, separators=(",", ":")), file=f)
            f.flush()
            if n % 20 == 0 or n == len(cards):
                print(f"Measured {n} of {len(cards)} cards", flush=True)


def _readings(folder: Path, cards: list[dict]) -> dict:
    """Reject incomplete matrices and duplicate trials before any averages are calculated."""
    readings = {}
    for ai, filename in ((False, "scans.jsonl"), (True, "ai.jsonl")):
        missing = {(card["card_id"], case) for card in cards if not ai or card["ai"] for case in SCENARIOS}
        if not missing:
            continue
        with (folder / filename).open(encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                key = row["card_id"], row["case"]
                if key not in missing:
                    raise ValueError(f"Unexpected or repeated trial in {filename}: {key}")
                missing.remove(key)
                if ai:
                    grade = row["prediction"]
                    if (type(grade) is not int or not 1 <= grade <= 10 or not 1 <= row["expected"] <= 10
                            or not grader.parse_probs(row["probs"])):
                        raise ValueError(f"Bad prediction for {key}")
                    readings[key].update({k: row[k] for k in ("prediction", "expected", "probs")})
                else:
                    readings[key] = row
        if missing:
            raise ValueError(f"Missing {len(missing)} trials in {filename}")
    return readings


def _protocol() -> dict:
    return {"version": VERSION, "cases": SCENARIOS, "pillow": PIL.__version__}


def _fingerprint(data: dict) -> str:
    return _sha(json.dumps(data, sort_keys=True).encode())


def baseline(folder: Path, with_ai: bool) -> tuple[dict, list[dict]]:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest.pop("digest") != _fingerprint(manifest):
        raise ValueError("The baseline manifest has changed")
    if any(manifest[k] != v for k, v in _protocol().items()):
        raise ValueError("The perturbation protocol or Pillow version has changed")
    cards = manifest["cards"]
    if with_ai and not manifest["model"]:
        raise ValueError("Baseline has no AI sample")
    for name, sha in manifest["outputs"].items():
        if name not in ("scans.jsonl", "ai.jsonl") or _sha((folder / name).read_bytes()) != sha:
            raise ValueError(f"Changed baseline measurements in {name}")
    previous = consistency_report.pairs(cards, SCENARIOS, _readings(folder, cards))
    return manifest, previous


def finish(folder: Path, cards: list[dict], model: dict | None, selection: dict,
           prior: tuple[dict, list[dict]] | None = None) -> list[str]:
    if not cards or len({c["card_id"] for c in cards}) != len(cards) or bool(model) != any(c["ai"] for c in cards):
        raise ValueError("Inconsistent sample or model")
    readings = _readings(folder, cards)
    rows = consistency_report.pairs(cards, SCENARIOS, readings)
    summary = consistency_report.summarize(rows, prior[1] if prior else None)
    paths = ["scans.jsonl"] + (["ai.jsonl"] if model else [])
    modules = (app_cards, boundary, capture, centering, condition, confidence, prices, grader)
    manifest = _protocol() | {
        "created": datetime.now(timezone.utc).isoformat(), "cards": cards, "model": model,
        "selection": selection, "opencv": cv2.__version__,
        "engine": {m.__name__: _sha(Path(m.__file__).read_bytes()) for m in modules},
        "outputs": {name: _sha((folder / name).read_bytes()) for name in paths},
        "baseline": _fingerprint(prior[0]) if prior else None,
        "baseline_model": prior[0]["model"] if prior else None,
    }
    manifest["digest"] = _fingerprint(manifest)
    consistency_report.write(folder, manifest, rows, summary)
    with (folder / "manifest.json").open("x", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return consistency_report.failures(summary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New results directory")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--check", action="store_true", help="Exit 1 on repeat errors or aggregate regressions")
    parser.add_argument("--baseline", type=Path, help="Use a completed run's exact scans and compare shifts")
    parser.add_argument("--replay-ai", action="store_true", help="Send the same AI sample to the configured grader")
    parser.add_argument("--set", dest="sets", action="append", default=[], help="YEAR BRAND (repeatable)")
    parser.add_argument("--exclude", type=Path, action="append", default=[], help="CSV of reserved IDs (repeatable)")
    parser.add_argument("--per-set", type=int, default=0, help="Limit per set and DPI, zero for all eligible cards")
    parser.add_argument("--ai-per-set", type=int, default=0, help="Send this many per set and DPI to the grader")
    parser.add_argument("--seed", default=SEED)
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.replay_ai and not args.baseline:
        parser.error("--replay-ai needs a baseline")
    prior = None
    try:
        if args.baseline:
            if args.sets or args.exclude or args.per_set or args.ai_per_set or args.seed != SEED:
                parser.error("A baseline fixes the sample. Use --replay-ai to include its AI cards.")
            prior = baseline(args.baseline, args.replay_ai)
            selection = prior[0]["selection"]
            cards = [c | {"ai": c["ai"] and args.replay_ai} for c in prior[0]["cards"]]
        else:
            selection = {"sets": args.sets, "per_set": args.per_set, "ai_per_set": args.ai_per_set,
                         "seed": args.seed, "excluded": {p.name: _sha(p.read_bytes()) for p in args.exclude}}
            cards = select(args.library, args.exclude, sets=tuple(args.sets), per_set=args.per_set,
                           ai_per_set=args.ai_per_set, seed=args.seed)
        args.out.mkdir(parents=True, exist_ok=False)
        print(f"Selected {len(cards)} cards, including {sum(c['ai'] for c in cards)} for AI", flush=True)
        previous_threads = cv2.getNumThreads()
        try:
            cv2.setNumThreads(1)
            measure(args.library, cards, args.workers, args.out / "scans.jsonl")
        finally:
            cv2.setNumThreads(previous_threads)
        signature = None
        if any(c["ai"] for c in cards):
            state = model_state(args.library)
            signature = model_id(state)
            infer(args.library, cards, state, args.out / "ai.jsonl")
        issues = finish(args.out, cards, signature, selection, prior)
    except (OSError, ValueError, KeyError, grader.GraderError) as exc:
        parser.error(str(exc))
    print(args.out / "report.html")
    for issue in issues:
        print(issue)
    return int(args.check and bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
