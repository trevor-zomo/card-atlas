"""Cross-check edge shading by leaving out whole feeder loads and overlapping designs.

Run with a frozen duplex scan-pairs.csv. No images or grades are written.
Only --install publishes the optional inspector preview to the library.
"""

from __future__ import annotations

import argparse
import csv
import json
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import cv2

from card_grading import capture, consistency, defects, duplex_index, duplicates, grade_calibration
from card_grading import scanner_bands as bands


def import_edge(edge: str, turns: int) -> str:
    """Undo any CCW display rotation relative to the first stored crop."""
    return bands.EDGES[(bands.EDGES.index(edge) + turns) % 4]


def _measure(library: Path, item: tuple[dict, dict]) -> list[dict]:
    row, pair = item
    front, back = consistency._paths(library, row)
    image = consistency._source(front, pair["front_sha256"])
    consistency._source(back, pair["back_sha256"]).close()
    original = library / capture.ORIGINALS_DIR / front.relative_to((library / "images").resolve())
    if not original.resolve().is_relative_to(library.resolve() / capture.ORIGINALS_DIR):
        raise ValueError("Original outside the library")
    turns = duplex_index._turn(original, image)
    dpi = int(row["dpi"])
    cut = capture.is_cut_off(row)
    records = []
    for mode in (("native", "half") if dpi == 600 else ("native",)):
        pixels = image if mode == "native" else consistency._variant(image, "half", dpi)
        effective = dpi if mode == "native" else dpi // 2
        result = bands.measure(pixels, effective, cut)
        record = {k: row[k] for k in ("card_id", "batch", "year", "brand", "card_size", "card_code", "dpi")}
        record["number"] = row["card_number"].strip().upper().lstrip("0")
        record.update(mode=mode, effective_dpi=effective, load=row["scanned_at"], turns=turns,
                      cut=cut, border=result["border"], excluded=result["excluded"], edges=result["edges"])
        records.append(record)
    return records


def _eligible(r: dict) -> bool:
    return (r["turns"] is not None and r["border"] == "plain"
            and all(r[k] for k in ("batch", "year", "brand", "card_size", "card_code", "number", "load")))


def _fit(records: list[dict], target: str) -> tuple[dict, int]:
    """Remove all copies of every target design. Pick representatives before testing edge visibility."""
    # Year and brand are fixed in each group. A spelling change in the player
    # name must not let a second copy of the same numbered card leak through.
    excluded = {r["number"] for r in records if r["load"] == target}
    designs = {}
    for r in sorted(records, key=lambda x: x["card_id"]):
        if r["number"] not in excluded and _eligible(r):
            designs.setdefault(r["number"], r)
    samples = defaultdict(list)
    for r in designs.values():
        for edge, band in r["edges"].items():
            samples[import_edge(edge, r["turns"])].append((r["load"], band))
    return {edge: m for edge, rows in samples.items() if (m := bands.template(rows))}, len(designs)


def evaluate(records: list[dict]) -> list[dict]:
    """Attach only matching, out-of-load profiles, mapped back into displayed image coordinates."""
    groups = defaultdict(list)
    keys = ("mode", "batch", "year", "brand", "card_size", "dpi")
    for r in records:
        groups[tuple(r[k] for k in keys)].append(r)
        r["models"] = {}
        r["tested"] = {}
    folds = []
    for group, rows in groups.items():
        for target in sorted({r["load"] for r in rows if _eligible(r)}):
            models, n = _fit(rows, target)
            folds.append(dict(zip(keys, group, strict=True), target=target, training_designs=n, edges=models))
            for r in rows:
                if r["load"] != target or not _eligible(r):
                    continue
                for edge, band in r["edges"].items():
                    model = models.get(import_edge(edge, r["turns"]))
                    if model:
                        r["tested"][edge] = model
                        if bands.compatible(band, model):
                            r["models"][edge] = model
    return folds


def _edges(r: dict):
    for edge in bands.EDGES:
        band = r["edges"].get(edge)
        model = r["tested"].get(edge)
        if edge in r["excluded"]:
            status = "possible cut"
        elif r["border"] != "plain":
            status = "unsupported border"
        elif not band:
            status = "insufficient coverage"
        else:
            status = "band" if band["width"] else "clear"
        yield dict(card_id=r["card_id"], mode=r["mode"], load=r["load"], dpi=r["effective_dpi"],
                   display_edge=edge, import_edge=import_edge(edge, r["turns"]) if r["turns"] is not None else "",
                   status=status, sections=band and band["sections"], hits=band and band["hits"],
                   width_px=band and band["width"], width_mm=band and band["mm"],
                   rgb_drop_by_pixel=json.dumps(band["curve"], separators=(",", ":")) if band else "",
                   model_width_px=model and model["width"], model_designs=model and model["designs"],
                   match=edge in r["models"] if model else None)


def _csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _replay(library: Path, trial: tuple[dict, dict, dict]) -> dict:
    """Recompute both faces only after the models are frozen. Never feed ceilings back into fitting."""
    row, pair, models = trial
    front, back = consistency._paths(library, row)
    with (consistency._source(front, pair["front_sha256"]) as a,
          consistency._source(back, pair["back_sha256"]) as b):
        view = defects.inspect(a, float(row["dpi"]), "front", capture.is_cut_off(row), b, profile=models)
    report = view["defects"]
    result = dict(card_id=row["card_id"], measured=report["ceiling"], local_preview=report["without_shadows"],
                  profile_preview=report.get("scanner_profile", {}).get("ceiling"), matched_edges=" ".join(models))
    for code in ("tl", "tr", "bl", "br"):
        tip = report["corners"].get(code, {})
        sampled = bool(tip.get("stock"))
        result[code + "_local_px"] = tip.get("shadow_count")
        result[code + "_profile_px"] = sum(run[2] for run in tip.get("profile", [])) if sampled else None
        result[code + "_protected"] = bool(tip.get("profile_protected")) if sampled else None
    return result


def _publish(library: Path, index: dict) -> None:
    with tempfile.TemporaryDirectory(dir=library) as folder:
        temp = Path(folder) / bands.INDEX
        with temp.open("w", encoding="utf-8") as f:
            json.dump(index, f, allow_nan=False)
        temp.replace(library / bands.INDEX)


def _sample(library: Path, sample: Path) -> list[tuple[dict, dict]]:
    rows = grade_calibration._rows(library / "cards.csv")
    by_id = {r["card_id"]: r for r in rows}
    pairs = grade_calibration._rows(sample)
    if (not pairs or len(by_id) != len(rows) or len({p["card_id"] for p in pairs}) != len(pairs)
            or len({p[k] for p in pairs for k in ("front_sha256", "back_sha256")}) != 2 * len(pairs)):
        raise ValueError("Expected unique IDs and unique front and back scans")
    result = []
    for pair in pairs:
        row = by_id.get(pair["card_id"])
        if (not row or row["status"] != capture.STATUS_OK or row["sides"] != capture.SIDES_CHECKED
                or row.get("duplicate") == duplicates.RESCAN or "may be of different cards" in row["note"]
                or any(pair[k] != row[k] for k in ("dpi", "year", "brand"))
                or pair["number"] != row["card_number"]):
            raise ValueError(f"Unverified pair or changed metadata for {pair['card_id']}")
        result.append((row, pair))
    return result


def run(library: Path, sample: Path, out: Path, workers: int, install: bool = False, replay: bool = False) -> None:
    items = _sample(library, sample)
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory")
    sources = {row["card_id"]: (row, pair) for row, pair in items}
    with ProcessPoolExecutor(workers, initializer=cv2.setNumThreads, initargs=(1,)) as pool:
        records = [r for batch in pool.map(partial(_measure, library), items) for r in batch]
        folds = evaluate(records)
        eligible = [r for r in records if r["mode"] == "native" and r["tested"]]
        trials = [(*sources[r["card_id"]], r["models"]) for r in eligible]
        previews = list(pool.map(partial(_replay, library), trials)) if replay else []
    cards = {row["card_id"]: dict(identity=bands.identity(row), sha256=pair["front_sha256"], models=models)
             for row, pair, models in trials}
    scans = []
    for r in records:
        _, pair = sources[r["card_id"]]
        scan = {k: v for k, v in r.items() if k not in ("edges", "models", "tested", "excluded")}
        scan.update(excluded=" ".join(r["excluded"]), matched=" ".join(r["models"]),
                    front_sha256=pair["front_sha256"], back_sha256=pair["back_sha256"])
        scans.append(scan)
    out.mkdir(parents=True, exist_ok=True)
    _csv(out / "scans.csv", scans)
    _csv(out / "edges.csv", [e for r in records for e in _edges(r)])
    if previews:
        _csv(out / "trials.csv", previews)
    (out / "profiles.json").write_text(json.dumps(folds, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if install:
        _publish(library, {"version": bands.VERSION, "cards": cards})
    print(f"{len(items)} verified pairs, {len(cards)} fronts tested, "
          f"{sum(bool(c['models']) for c in cards.values())} with at least one matching edge")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--install", action="store_true", help="Replace the optional local inspection index")
    parser.add_argument("--replay", action="store_true", help="Replay both faces of tested cards into trials.csv")
    args = parser.parse_args()
    run(args.library.resolve(), args.sample, args.out, args.workers, args.install, args.replay)


if __name__ == "__main__":
    main()
