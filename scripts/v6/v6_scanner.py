"""Reserve real scanner captures separately from all auction data. Never infer a reference grade."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

SETS = {"1971": "TOPPS", "1975": "TOPPS MINI", "1981": "FLEER"}


def selection(cards, count):
    selected = []
    for year, brand in SETS.items():
        found = set()
        eligible = [
            r
            for r in cards
            if r["year"] == year
            and r["brand"] == brand
            and r["card_number"]
            and not any(r[k] for k in ("same_as", "duplicate", "needs_look"))
            and r["dpi"] in ("300", "600")
            and r["front_file"]
            and r["back_file"]
        ]
        for r in sorted(eligible, key=lambda r: hashlib.sha256(("v6-scanner|" + r["card_id"]).encode()).digest()):
            if r["card_number"] in found:
                continue
            selected.append(r)
            found.add(r["card_number"])
            if len(found) == count:
                break
        if len(found) != count:
            raise ValueError("Not enough distinct scans for " + year)
    return selected


def collect(r, folder, library, url):
    cid = r["card_id"]
    if not re.fullmatch("[a-zA-Z0-9_-]+", cid):
        raise ValueError(cid)
    item = {k: r[k] for k in ("card_id", "year", "brand", "card_number", "player", "dpi")}
    item.update(
        physical_card_id="scanner-" + cid,
        grade=None,
        grade_source=None,
        scorable=False,
        missing_dpi=600 if r["dpi"] == "300" else 300,
        split="scanner_pending",
        files={},
    )
    dest = folder / "scans" / cid / r["dpi"]
    dest.mkdir(exist_ok=True, parents=True)
    for side in ("front", "back"):
        path = Path(r[side + "_file"])
        if path.is_absolute() or ".." in path.parts or path.parts[0] != "images":
            raise ValueError(str(path))
        local = (library / path).read_bytes()
        if url:
            with urllib.request.urlopen(url + "/image/" + urllib.parse.quote(str(path)), timeout=30) as response:
                data = response.read()
        else:
            data = local
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            size = im.size
        face = dest / (side + ".jpg")
        face.write_bytes(data)
        original = library / "originals" / Path(*path.parts[1:])
        # Preserve the pre-edit copy as a separate file when the library has one.
        source = original.read_bytes() if original.exists() else local
        if source != data:
            (dest / (side + "_original.jpg")).write_bytes(source)
        item["files"][side] = dict(
            path=str(face.relative_to(folder)),
            library_path=str(path),
            sha256=hashlib.sha256(data).hexdigest(),
            size=size,
            original_sha256=hashlib.sha256(source).hexdigest(),
            local_matches_live=local == data,
        )
    return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--library", type=Path, default=Path("my_cards"))
    parser.add_argument("--url")
    args = parser.parse_args()
    selected = selection(json.loads(args.catalogue.read_text()), 50)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda r: collect(r, args.output, args.library, args.url), selected))
    hashes = {f["sha256"] for r in results for f in r["files"].values()}
    if len(hashes) != 2 * len(results):
        raise ValueError("identical scanner images need review")
    with (args.output / "pending.jsonl").open("w") as out:
        for r in results:
            print(json.dumps(r, sort_keys=True), file=out)
    with (args.output / "reference_grades.csv").open("w", newline="") as out:
        writer = csv.writer(out)
        fields = ["physical_card_id", "card_id", "year", "brand", "card_number", "player", "dpi", "missing_dpi"]
        writer.writerow([*fields, "independent_grade", "grade_source", "verified_date", "second_scan_reference"])
        for r in results:
            writer.writerow([*(r[k] for k in fields), "", "", "", ""])
    print(len(results), Counter(r["dpi"] for r in results), len(hashes), "distinct faces")
    print("local matches", sum(f["local_matches_live"] for r in results for f in r["files"].values()))


if __name__ == "__main__":
    main()
