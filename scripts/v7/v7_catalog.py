"""Expand the paired PSA catalog beyond the earlier grade-capped subset.

Fetch only catalog objects with paired photos. Stream fixed-size batches so
screening can proceed while the remaining images are arriving.
"""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fetch_cc
from build_v2_multisource_dataset import (
    has_disqualifying_grade_text,
    has_disqualifying_text,
    infer_sport,
    make_cid,
    parse_year,
)
from v6_sources import EXCLUDE, GRADE, SIDES, cert, digest, read, save

WORK = Path("build/v7")
CAT = Path("datasets/collector_crypt/sports_catalog.jsonl")


def row(meta):
    i = meta["id"]
    grade_text = meta.get("grade") or ""
    m = re.search(r"(?:^|\s)(10|[1-9])$", grade_text)
    title = meta["itemName"]
    if not m or meta.get("autographed") or meta.get("qualifiers") or meta.get("type") != "Card":
        return None
    if (
        has_disqualifying_grade_text(grade_text)
        or has_disqualifying_text(title)
        or EXCLUDE.search(title)
        or GRADE.findall(title) != [m[1]]
    ):
        return None
    y = parse_year(meta.get("year"), title)
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]+", i)
        or not cert(meta.get("gradingID"))
        or not all(meta.get(k + "Image") for k in SIDES)
    ):
        return None
    return dict(
        id=make_cid("cc", i),
        source="cc",
        source_record_id=i,
        grade=int(m[1]),
        year=y,
        sport=infer_sport(meta.get("category"), title, y),
        item_name=title,
        original_image_paths={k: str(WORK / "cc_originals" / f"{i}_{k}.jpg") for k in SIDES},
        supplied=cert(meta["gradingID"]),
        reason=None,
    )


def main():
    prior = {r["id"] for r in read("datasets/all_sports_psa/manifest.jsonl")}
    entries = {m["id"]: m for m in read(CAT) if m["gradingCompany"] == "PSA" and m["id"] not in prior}
    rows = [r for m in entries.values() if (r := row(m))]
    rows.sort(
        key=lambda r: (
            "arweave.net" in entries[r["source_record_id"]]["frontImage"],
            r["grade"] if r["year"] >= 1990 else 0,
            digest(r["id"]),
        )
    )
    fetch_cc.CACHE = WORK / "cc_originals"
    fetch_cc.CACHE.mkdir(exist_ok=True, parents=True)
    save(WORK / "new_catalog.jsonl", rows)
    print(len(entries), len(rows), Counter(r["grade"] for r in rows), flush=True)
    count = Counter()

    def fetch(item):
        i, k = item
        return fetch_cc.download((i, k, entries[i][k + "Image"]))

    with ThreadPoolExecutor(10) as pool:
        for j in range(0, len(rows), 96):
            subset = rows[j : j + 96]
            path = WORK / "download" / f"{j // 96:04}.jsonl"
            if path.exists():
                continue
            results = list(pool.map(fetch, [(r["source_record_id"], k) for r in subset for k in SIDES]))
            count.update(v[-1][:28] for v in results)
            save(path, results)
            print(j + len(subset), count.most_common(5), flush=True)


if __name__ == "__main__":
    main()
