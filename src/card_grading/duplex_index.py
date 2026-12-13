"""Optional read-only inspection hints for a known duplex feeder load.

Only the derived index is written. A changed image pair or a different capture
group invalidates its hint. A hint never overrides evidence on the card itself.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading import capture, defects, duplex

INDEX = "duplex-orientations.json"
MIN_VOTES = 5
NAMES = tuple(name for name, _ in duplex.REFLECTIONS)


def _group(row: dict) -> list:
    return [row.get(key, "") for key in ("batch", "scanned_at", "dpi")]


def _turn(original: Path, current: Image.Image) -> int | None:
    """Recover quarter turns since import. An absent original means no recorded turn."""
    if not original.exists():
        return 0 if current.height > current.width else None
    with Image.open(original) as saved:
        if saved.width >= saved.height or sorted(saved.size) != sorted(current.size):
            return None
        a = np.asarray(saved.convert("L").resize((64, 64)), dtype=float)
    b = np.asarray(current.convert("L").resize((64, 64)), dtype=float)
    errors = sorted((float(np.abs(np.rot90(a, n) - b).mean()), n) for n in range(4))
    error, n = errors[0]
    if error > 4 or errors[1][0] - error < 8 or (n % 2 == 1) != (current.width > current.height):
        return None
    return n


def _record(library: Path, row: dict) -> dict | None:
    if (not all(_group(row)) or row.get("status") != capture.STATUS_OK
            or row.get("sides") != capture.SIDES_CHECKED or "may be of different cards" in row.get("note", "")):
        return None
    images, hashes, turns = {}, {}, 0
    dpi = float(row["dpi"])
    if not math.isfinite(dpi) or dpi < 150:
        return None
    for side in ("front", "back"):
        path = (library / row[side + "_file"]).resolve()
        relative = path.relative_to((library / "images").resolve())
        original = library / capture.ORIGINALS_DIR / relative
        if not original.resolve().is_relative_to(library.resolve() / capture.ORIGINALS_DIR):
            return None
        blob = path.read_bytes()
        hashes[side] = hashlib.sha256(blob).hexdigest()
        with Image.open(io.BytesIO(blob)) as image:
            if image.getexif().get(274, 1) != 1:
                return None
            turn = _turn(original, image)
            if turn is None:
                return None
            turns += turn
            images[side] = image.convert("RGB")
    if hashes["front"] == hashes["back"]:
        return None
    view = defects.inspect(images["front"], dpi, "front", capture.is_cut_off(row), images["back"])
    report = view["defects"]["duplex"]
    if not report.get("suggested") and report["status"] != "ambiguous":
        return None
    return {"id": row["card_id"], "group": _group(row), "hashes": hashes, "turns": turns,
            "direct": report.get("suggested")}


def _hints(records: list[dict]) -> dict:
    """Require independent, unanimous anchors from the exact same timestamp, batch and resolution."""
    groups = defaultdict(list)
    for record in records:
        groups[tuple(record["group"])].append(record)
    hints = {}
    for group in groups.values():
        votes = set()
        anchors = set()
        count = 0
        for r in group:
            if r["direct"]:
                # Both faces were portrait at import. Undo independent CCW rotations.
                votes.add((NAMES.index(r["direct"]) + r["turns"]) % 4)
                # A reused image cannot contribute another independent vote,
                # even if it moves to the opposite side in a different pair.
                if anchors.isdisjoint(r["hashes"].values()):
                    count += 1
                anchors.update(r["hashes"].values())
        if count < MIN_VOTES or len(votes) != 1:
            continue
        reflection = votes.pop()
        for r in group:
            if not r["direct"] and anchors.isdisjoint(r["hashes"].values()):
                hints[r["id"]] = {"group": r["group"], "hashes": r["hashes"], "votes": count,
                                  "suggested": NAMES[(reflection - r["turns"]) % 4]}
    return hints


def apply_hint(library: Path, row: dict, hashes: dict, report: dict) -> None:
    """Only an otherwise undecided pair can receive a load-based preview."""
    path = library / INDEX
    if (report["status"] != "ambiguous" or row.get("status") != capture.STATUS_OK
            or row.get("sides") != capture.SIDES_CHECKED or path.is_symlink() or not path.is_file()):
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        hint = data["hints"][row["card_id"]]
        if (data["version"] == 1 and hint["group"] == _group(row) and hint["hashes"] == hashes
                and type(hint["votes"]) is int and hint["votes"] >= MIN_VOTES
                and hint["suggested"] in report["options"]):
            report.update(status="load", suggested=hint["suggested"], votes=hint["votes"])
    except (OSError, ValueError, KeyError, TypeError):
        return  # A missing or unreadable optional index leaves the two manual choices.


def build(library: Path, sample: Path, workers: int = 3) -> int:
    """Index just the selected captures. Read the CSV mirror without triggering catalogue migration."""
    with sample.open(encoding="utf-8-sig", newline="") as f:
        selected = {r["card_id"] for r in csv.DictReader(f)}
    with (library / "cards.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["card_id"] in selected]
    if not selected or len(rows) != len(selected) or {r["card_id"] for r in rows} != selected:
        raise ValueError("Selection must contain existing card IDs")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        hints = _hints([r for r in pool.map(partial(_record, library), rows) if r])
    with tempfile.NamedTemporaryFile(dir=library, mode="w", encoding="utf-8", delete=False) as output:
        json.dump({"version": 1, "hints": hints}, output)
    Path(output.name).replace(library / INDEX)
    return len(hints)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--sample", type=Path, required=True, help="CSV with a card_id column")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    print(f"Saved {build(args.library, args.sample, args.workers)} optional orientation hints")


if __name__ == "__main__":
    main()
