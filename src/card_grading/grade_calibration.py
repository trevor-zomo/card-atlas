"""Freeze a matched, blind in-hand review and compare the owner's grades with the frozen AI."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import math
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from PIL import Image, ImageOps

from card_grading import app_cards, app_settings, catalogue, confidence, grader

LEVELS = ("high", "moderate", "low")
SCHEMA = "physical-grades-v1"
IDENTITY = ("card_id", "batch", "position", "year", "brand", "card_number", "player", "team", "dpi")
SKIPS = ("unsure", "missing", "seen")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def study_id(study: dict) -> str:
    """Bind each export to both scans, the model outputs, the selection and the confidence rules' results."""
    return _digest(json.dumps(study, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "card_id" not in (reader.fieldnames or ()):
            raise ValueError(f"{path} needs a card_id column")
        return list(reader)


def candidates(rows: list[dict], match: dict, excluded: set[str], seed: str) -> list[dict]:
    """Preselect by identity only, before looking at the grader. Exclude every copy of ambiguous numbers."""
    def design(row: dict) -> tuple[str, str, str]:
        return row["year"], row["brand"].strip().casefold(), row["card_number"].strip().lstrip("0")

    if len({r["card_id"] for r in rows}) != len(rows):
        raise ValueError("Catalogue contains duplicate IDs")
    copies = Counter(map(design, rows))
    pool = [
        r for r in rows if all(r[k] == v for k, v in match.items())
        and r["status"] == "ok" and r["card_id"] and r["card_id"] not in excluded
        and not confidence.pair_issue(r) and r["position"].isdigit() and r["player"].strip()
        and not r["player"].strip().upper().startswith("CHECKLIST")
        and r["card_number"].isdigit() and copies[design(r)] == 1
        and not any(r.get(k) for k in ("duplicate", "same_as", "own_grade", "psa_grade", "ai_grade"))
    ]
    return sorted(pool, key=lambda r: _digest(f"{seed}:{r['card_id']}".encode()))


def _image(library: Path, relative: str) -> Path:
    path = (library / relative).resolve()
    if not path.is_relative_to((library / "images").resolve()) or not path.is_file():
        raise ValueError(f"Invalid library scan {relative}")
    return path


def _hashes(front: Path, back: Path) -> dict:
    return {"front_sha256": _digest(front.read_bytes()), "back_sha256": _digest(back.read_bytes())}


def measured_candidate(library: Path, row: dict) -> dict:
    """Keep source checks while replacing every old measurement, including any missing result."""
    measured = app_cards.measured_row(library, row)
    fresh = row | dict.fromkeys(app_cards.MEASURE_COLUMNS, "") | measured
    if not measured or not grader.batch_eligible(fresh):
        raise ValueError(f"Measurements are ineligible for standard grading on {row['card_id']}")
    return fresh


def freeze(library: Path, pool: list[dict], *, seed: str, per_level: int, limit: int,
           model: str, predict: Callable[[Path, Path], dict]) -> dict:
    """Take the first N in each *combined* confidence group. Never fall back to a scan ceiling."""
    if not model or per_level < 1 or min(limit, len(pool)) < per_level * len(LEVELS):
        raise ValueError("Need a named model and enough candidates for all three groups")
    if any(confidence.pair_issue(row) for row in pool[:limit]):
        raise ValueError("Calibration includes a card that is ineligible for standard grading")
    selected, counts, seen = [], Counter(), set()
    for n, row in enumerate(pool[:limit], 1):
        front, back = (_image(library, row[f"{side}_file"]) for side in ("front", "back"))
        hashes = _hashes(front, back)
        if len(set(hashes.values())) < 2 or seen.intersection(hashes.values()):
            raise ValueError(f"Repeated scan in {row['card_id']}")
        seen.update(hashes.values())
        fresh = measured_candidate(library, row)
        result = predict(front, back)
        if (result.get("model") != model or result.get("has_back") is not True
                or type(result.get("grade")) is not int or not 1 <= result["grade"] <= 10
                or not grader.parse_probs(result.get("probs")) or hashes != _hashes(front, back)):
            raise ValueError(f"Invalid prediction, model change or changed scans on {row['card_id']}")
        grader.apply_grade_to_row(fresh, result)
        review = app_cards.card_view(fresh)["grade_review"]
        level = review["level"]
        if level not in LEVELS or review["prediction"] != result["grade"] or review["within_one"] is None:
            raise ValueError(f"Missing AI evidence on {row['card_id']}")
        if counts[level] < per_level:
            selected.append({k: row[k] for k in IDENTITY} | hashes | {"review": review})
            counts[level] += 1
        if len(selected) == per_level * len(LEVELS):
            return {"schema": SCHEMA, "model": model, "created": datetime.now(timezone.utc).isoformat(),
                    "seed": seed, "eligible": len(pool), "evaluated": n, "per_level": per_level,
                    "cards": sorted(selected, key=lambda c: int(c["position"]))}
    raise ValueError(f"Insufficient coverage for {per_level} per level. Selected {dict(counts)}")


def _thumbnail(path: Path, digest: str) -> str:
    """A portable identity picture. Only the original scans go to the grader."""
    data = path.read_bytes()
    if _digest(data) != digest:
        raise ValueError("Front scan changed after scoring")
    with Image.open(io.BytesIO(data)) as image:
        thumb = ImageOps.exif_transpose(image).convert("RGB")
        thumb.thumbnail((320, 450))
        out = io.BytesIO()
        thumb.save(out, "JPEG", quality=85)
        return base64.b64encode(out.getvalue()).decode("ascii")


def write_review(out: Path, study: dict, library: Path, rows: list[dict]) -> None:
    """A self-contained offline page. The UI opens the comparison only after all decisions are locked."""
    by_id = {r["card_id"]: r for r in rows}
    prompts, answers = [], {}
    for card in study["cards"]:
        cid = card["card_id"]
        row = by_id[cid]
        if _digest(_image(library, row["back_file"]).read_bytes()) != card["back_sha256"]:
            raise ValueError("Back scan changed after scoring")
        photo = _thumbnail(_image(library, row["front_file"]), card["front_sha256"])
        prompts.append({k: v for k, v in card.items() if k != "review"} | {"photo": photo})
        answers[cid] = card["review"]
    public = {"schema": SCHEMA, "study": study_id(study), "model": study["model"], "cards": prompts}
    template = Path(__file__).with_name("grade_review.html").read_text(encoding="utf-8")
    # Encoding keeps the key out of the prompts and ordinary text searches. It is not access control.
    key = base64.b64encode(json.dumps(answers).encode()).decode("ascii")
    html = template.replace("__REPORT_KEY__", key).replace("__STUDY__", json.dumps(public).replace("<", r"\u003c"))
    out.mkdir(parents=True, exist_ok=False)
    (out / "review.html").write_text(html, encoding="utf-8")
    (out / "frozen.json").write_text(json.dumps(study, indent=2) + "\n", encoding="utf-8")
    with (out / "pull-list.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=IDENTITY, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(study["cards"])


def _wilson(hits: int, n: int) -> list[float] | None:
    """Descriptive 95% Wilson interval for agreement in one sampled group."""
    if not n:
        return None
    z = 1.959963984540054
    center = hits + z * z / 2
    radius = z * math.sqrt(hits * (n - hits) / n + z * z / 4)
    return [max(0.0, (center - radius) / (n + z * z)), min(1.0, (center + radius) / (n + z * z))]


def _summary(items: list[dict]) -> dict:
    graded = [d for d in items if d["decision"] == "graded"]
    errors = [d["error"] for d in graded]
    capped = [d for d in graded if d["ceiling"] is not None]
    within = sum(abs(e) <= 1 for e in errors)
    observed = within / len(errors) if errors else None
    expected = mean(d["within_one"] for d in graded) if graded else None
    return {
        "selected": len(items), "graded": len(graded),
        "skipped": {s: sum(d["decision"] == s for d in items) for s in SKIPS},
        "exact": errors.count(0), "within_one": within, "misses_over_one": len(errors) - within,
        "within_one_rate": observed, "within_one_wilson95": _wilson(within, len(errors)),
        "model_within_one": expected, "observed_minus_model": observed - expected if graded else None,
        "mae": mean(map(abs, errors)) if errors else None, "mean_ai_minus_owner": mean(errors) if errors else None,
        "ceilings": len(capped), "owner_above_ceiling": sum(d["grade"] > d["ceiling"] for d in capped),
    }


def score(study: dict, export: dict) -> dict:
    """Assess a completed blind pass offline. Missing and exposed copies never enter accuracy denominators."""
    if (not isinstance(export, dict) or study.get("schema") != SCHEMA or export.get("schema") != SCHEMA
            or export.get("study") != study_id(study) or export.get("locked") is not True):
        raise ValueError("Expected the locked in-hand review for this frozen sample")
    cards = {c["card_id"]: c for c in study["cards"]}
    records = export.get("reviews")
    if (not isinstance(records, list) or len(records) != len(cards) or len(study["cards"]) != len(cards)
            or not cards):
        raise ValueError("Expected one decision per card")
    items = []
    for entry in records:
        cid = entry.get("card_id") if isinstance(entry, dict) else None
        card = cards.pop(cid, None) if isinstance(cid, str) else None
        if not card or any(entry.get(k) != card[k] for k in ("front_sha256", "back_sha256")):
            raise ValueError("Unknown or repeated card, or mismatched scan")
        decision, grade = entry.get("decision"), entry.get("grade")
        if decision == "graded":
            if entry.get("in_hand") is not True or type(grade) is not int or not 1 <= grade <= 10:
                raise ValueError("Expected an independent in-hand grade from 1 to 10")
        elif decision not in SKIPS or grade is not None or entry.get("in_hand") is not False:
            raise ValueError("Invalid skip decision")
        review = card["review"]
        items.append({"card_id": cid, "decision": decision, "grade": grade,
                      "error": review["prediction"] - grade if grade is not None else None,
                      **{k: review[k] for k in ("level", "prediction", "within_one", "ceiling", "conflict")}})
    return {"study": study_id(study), "model": study["model"], "reference": "owner_in_hand",
            "levels": {level: _summary([d for d in items if d["level"] == level]) for level in LEVELS},
            "cards": items}


def main(argv: Iterable[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare", help="Send selected duplex scans to the configured library grader")
    for name in ("batch", "year", "brand", "dpi", "seed"):
        prep.add_argument(f"--{name}", required=True)
    prep.add_argument("--library", type=Path, default=Path("my_cards"))
    prep.add_argument("--out", type=Path, required=True)
    prep.add_argument("--exclude", type=Path, action="append", default=[], help="Repeat for each CSV of card IDs.")
    prep.add_argument("--per-level", type=int, default=6)
    prep.add_argument("--limit", type=int, default=100)
    check = commands.add_parser("score", help="Compare a locked review export offline")
    check.add_argument("frozen", type=Path)
    check.add_argument("export", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "score":
            result = score(json.loads(args.frozen.read_text()), json.loads(args.export.read_text()))
            print(json.dumps(result, indent=2))
            return
        if args.out.exists():
            raise ValueError("Choose a new output directory to preserve existing reviews")
        rows = catalogue.snapshot_rows(args.library)
        excluded = {r["card_id"] for path in args.exclude for r in _rows(path)}
        match = {k: getattr(args, k) for k in ("batch", "year", "brand", "dpi")}
        pool = candidates(rows, match, excluded, args.seed)
        url = app_settings.load_settings(args.library)["grader_url"]
        state = grader.fetch_health(url) | {"url": url, "reachable": True}
        study = freeze(args.library, pool, seed=args.seed, per_level=args.per_level, limit=args.limit,
                       model=state.get("model", ""), predict=lambda f, b: grader.grade_for_model(f, b, state))
        write_review(args.out, study, args.library, rows)
        print(f"Open {args.out / 'review.html'} to grade {len(study['cards'])} cards in hand.")
    except (OSError, ValueError, KeyError, grader.GraderError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
