#!/usr/bin/env python3
"""Build a balanced, zero-leakage All-Sports PSA 1-10 high-res training dataset from Collector Crypt.

Reads a Collector Crypt sports catalog JSONL (from ``api.collectorcrypt.com/marketplace``),
selects clean whole-number PSA 1-10 cards across all sports (excluding qualifiers, auto-only,
and authentic slabs), downloads full-resolution front + back PWCC/PSA vault scans, strips the
PSA slab header and outer rails where both faces can be located,
extracts 4 native-resolution 320x320 corner loupes, and writes stratified train/val/test JSONL splits.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import random
import re
import threading
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from PIL import Image

if __package__:
    from .slab_crop import crop_psa_pair as crop_psa_pair
    from .slab_crop import trim_uniform_margin as trim_uniform_margin
else:
    from slab_crop import crop_psa_pair as crop_psa_pair
    from slab_crop import trim_uniform_margin as trim_uniform_margin

QUAL_RE = re.compile(
    r"\((?:OC|ST|PD|OF|MK|MC)\)|\b(?:OC|ST|PD|OF|MK|MC|AUTO|AUTH|AUTHENTIC|ALTERED|TRIMMED)\b",
    re.I,
)
GRADE_RE = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d)?)(?![\d.])")

USER_AGENT = "card-grading-research/1.0"


def parse_clean_psa_grade(card: dict[str, Any]) -> int | None:
    """Return whole-number PSA grade 1..10 if the slab is clean (no qualifiers/auto/auth), else None."""
    if (card.get("gradingCompany") or "").strip() != "PSA":
        return None
    if card.get("qualifiers"):
        return None
    grade_str = (card.get("grade") or "").strip()
    if not grade_str or QUAL_RE.search(grade_str):
        return None
    nums = GRADE_RE.findall(grade_str)
    if not nums:
        return None
    val = float(nums[-1])
    if not val.is_integer():
        return None
    g = int(val)
    return g if 1 <= g <= 10 else None


def parse_year(card: dict[str, Any]) -> int:
    yr = str(card.get("year") or "").strip()
    return int(yr) if yr.isdigit() and 1880 <= int(yr) <= 2030 else 2025


def select_balanced_candidates(
    catalog_path: Path,
    *,
    max_per_grade: int = 850,
    oversample_factor: float = 1.20,
    seed: int = 42,
) -> list[tuple[int, dict[str, Any]]]:
    """Select clean PSA cards balanced by grade, stratified by sport, prioritizing vintage (<2000) first."""
    rng = random.Random(seed)
    by_grade_sport: dict[int, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))

    with catalog_path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            card = json.loads(line)
            grade = parse_clean_psa_grade(card)
            if grade is None:
                continue
            if not card.get("frontImage") or not card.get("backImage"):
                continue
            sport = (card.get("category") or "Sports").strip()
            by_grade_sport[grade][sport].append(card)

    selected: list[tuple[int, dict[str, Any]]] = []
    # Process rarer low grades first, then cap high grades with stratified round-robin across sports
    for grade in range(1, 11):
        sport_buckets = by_grade_sport.get(grade, {})
        if not sport_buckets:
            continue
        # Within each sport bucket: vintage (<2000) first (shuffled), then modern (shuffled)
        ordered_buckets: dict[str, list[dict[str, Any]]] = {}
        for sport, cards in sport_buckets.items():
            vintage = [c for c in cards if parse_year(c) < 2000]
            modern = [c for c in cards if parse_year(c) >= 2000]
            rng.shuffle(vintage)
            rng.shuffle(modern)
            ordered_buckets[sport] = vintage + modern

        total_avail = sum(len(v) for v in ordered_buckets.values())
        cap = int(round(max_per_grade * oversample_factor))
        if total_avail <= cap:
            for cards in ordered_buckets.values():
                for c in cards:
                    selected.append((grade, c))
            continue

        # Round-robin across sports (major sports get natural balanced share, minor sports included fully)
        sports = sorted(ordered_buckets.keys(), key=lambda s: -len(ordered_buckets[s]))
        picked = 0
        idx = {s: 0 for s in sports}
        while picked < cap:
            progressed = False
            for s in sports:
                if idx[s] < len(ordered_buckets[s]) and picked < cap:
                    selected.append((grade, ordered_buckets[s][idx[s]]))
                    idx[s] += 1
                    picked += 1
                    progressed = True
            if not progressed:
                break

    return selected


def extract_corner_crops(im: Image.Image, frac: float = 0.22, out_size: int = 320) -> dict[str, Image.Image]:
    """Extract 4 magnified corner crops directly from the full-resolution cropped front scan."""
    w, h = im.size
    size = max(1, min(w, h, round(min(w, h) * frac)))
    boxes = {
        "tl": (0, 0, size, size),
        "tr": (w - size, 0, w, size),
        "bl": (0, h - size, size, h),
        "br": (w - size, h - size, w, h),
    }
    return {
        k: im.crop(box).resize((out_size, out_size), Image.Resampling.LANCZOS)
        for k, box in boxes.items()
    }


def resize_max_side(im: Image.Image, max_side: int) -> Image.Image:
    w, h = im.size
    longest = max(w, h)
    if longest <= max_side:
        return im
    scale = max_side / float(longest)
    return im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)


def fetch_image(url: str, timeout: int = 30, retries: int = 3) -> Image.Image:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            im = Image.open(io.BytesIO(raw))
            im.load()
            return im.convert("RGB")
        except Exception as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(0.5 * (attempt + 1))
    raise last_err or RuntimeError("fetch failed")


def process_one_card(
    grade: int,
    card: dict[str, Any],
    cards_dir: Path,
    max_side: int = 1024,
) -> tuple[str, dict[str, Any] | None]:
    """Download, crop, extract native 4-corner loupes, and save one card."""
    cid = str(card.get("id") or card.get("nftAddress") or "").strip()
    if not cid:
        return "no_id", None

    min_dim_req = 320 if grade <= 5 else 480
    front_url = card.get("frontImage")
    back_url = card.get("backImage")
    imgs = card.get("images") or {}

    try:
        try:
            front_im = fetch_image(front_url)
        except Exception:
            if imgs.get("frontM"):
                front_im = fetch_image(imgs["frontM"])
            else:
                return "front_dl_err", None
        try:
            back_im = fetch_image(back_url)
        except Exception:
            if imgs.get("backS"):
                back_im = fetch_image(imgs["backS"])
            else:
                return "back_dl_err", None
    except Exception:
        return "dl_err", None

    orig_f = list(front_im.size)
    orig_b = list(back_im.size)
    fc, bc, orient = crop_psa_pair(front_im, back_im)
    if fc is None or bc is None:
        return f"skip:{orient.split('(')[0]}", None

    if min(fc.size) < min_dim_req or min(bc.size) < min_dim_req:
        return "too_small", None

    card_dir = cards_dir / f"psa{grade}" / cid
    card_dir.mkdir(parents=True, exist_ok=True)

    # Extract 4 native-resolution corner loupes BEFORE resizing full card!
    corners = extract_corner_crops(fc, frac=0.22, out_size=320)
    for k, cim in corners.items():
        cim.save(card_dir / f"{k}.jpg", format="JPEG", quality=92)

    fc_out = resize_max_side(fc, max_side)
    bc_out = resize_max_side(bc, max_side)
    fc_out.save(card_dir / "front.jpg", format="JPEG", quality=92)
    bc_out.save(card_dir / "back.jpg", format="JPEG", quality=92)

    rel_dir = f"cards/psa{grade}/{cid}"
    record = {
        "id": cid,
        "psa_cert": str(card.get("gradingID") or "").strip(),
        "grade": grade,
        "grade_text": str(card.get("grade") or "").strip(),
        "sport": (card.get("category") or "Sports").strip(),
        "year": parse_year(card),
        "item_name": str(card.get("itemName") or "").strip(),
        "autographed": bool(card.get("autographed")),
        "orient": orient,
        "orig_front_size": orig_f,
        "orig_back_size": orig_b,
        "crop_front_size": list(fc.size),
        "saved_front_size": list(fc_out.size),
        "paths": {
            "front": f"{rel_dir}/front.jpg",
            "back": f"{rel_dir}/back.jpg",
            "tl": f"{rel_dir}/tl.jpg",
            "tr": f"{rel_dir}/tr.jpg",
            "bl": f"{rel_dir}/bl.jpg",
            "br": f"{rel_dir}/br.jpg",
        },
    }
    return "saved", record


def write_stratified_splits(manifest_path: Path, out_dir: Path, seed: int = 42) -> dict[str, int]:
    """Create leak-free stratified train (85%) / val (7.5%) / test (7.5%) splits grouped by PSA cert."""
    rows = [json.loads(line) for line in manifest_path.open() if line.strip()]
    # Deduplicate by psa_cert (when present) so identical slab never spans train & val/test
    seen_certs: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for r in rows:
        cert = r.get("psa_cert") or r["id"]
        if cert in seen_certs:
            continue
        seen_certs.add(cert)
        deduped.append(r)

    rng = random.Random(seed)
    by_bucket: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in deduped:
        by_bucket[(r["grade"], r["sport"])].append(r)

    splits: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}
    for _, items in sorted(by_bucket.items()):
        rng.shuffle(items)
        n = len(items)
        if n <= 2:
            splits["train"].extend(items)
            continue
        n_test = max(1, round(n * 0.075))
        n_val = max(1, round(n * 0.075))
        if n_test + n_val >= n:
            n_val = 1 if n >= 3 else 0
            n_test = 1 if n >= 4 else 0
        splits["test"].extend(items[:n_test])
        splits["val"].extend(items[n_test : n_test + n_val])
        splits["train"].extend(items[n_test + n_val :])

    for name, items in splits.items():
        rng.shuffle(items)
        with (out_dir / f"{name}.jsonl").open("w") as f:
            for r in items:
                f.write(json.dumps(r) + "\n")
    return {k: len(v) for k, v in splits.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build All-Sports PSA 1-10 training dataset from Collector Crypt")
    parser.add_argument("--catalog", type=Path, required=True, help="Path to sports_catalog.jsonl")
    parser.add_argument("--out_dir", type=Path, required=True, help="Output dataset directory")
    parser.add_argument("--max_per_grade", type=int, default=800, help="Target max cards per grade (for 8, 9, 10)")
    parser.add_argument("--workers", type=int, default=16, help="Concurrent download/crop threads")
    parser.add_argument("--max_side", type=int, default=1024, help="Max side pixels for saved full front/back")
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    cards_dir = args.out_dir / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out_dir / "manifest.jsonl"

    # Resume support: load already processed IDs and current grade counts
    done_ids: set[str] = set()
    grade_saved: Counter[int] = Counter()
    if manifest_path.is_file():
        with manifest_path.open() as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    done_ids.add(r["id"])
                    grade_saved[int(r["grade"])] += 1
        print(f"Resuming: {len(done_ids)} cards already saved: {dict(sorted(grade_saved.items()))}", flush=True)

    candidates = select_balanced_candidates(args.catalog, max_per_grade=args.max_per_grade, oversample_factor=1.30)
    print(f"Selected {len(candidates)} candidate clean PSA sports cards across grades 1-10", flush=True)

    lock = threading.Lock()
    stats: Counter[str] = Counter()
    t0 = time.time()
    processed_now = 0

    def worker(item: tuple[int, dict[str, Any]]) -> None:
        nonlocal processed_now
        grade, card = item
        cid = str(card.get("id") or "")
        with lock:
            if cid in done_ids or grade_saved[grade] >= args.max_per_grade:
                return
        status, rec = process_one_card(grade, card, cards_dir, max_side=args.max_side)
        with lock:
            processed_now += 1
            stats[status] += 1
            if status == "saved" and rec is not None and grade_saved[grade] < args.max_per_grade:
                with manifest_path.open("a") as mf:
                    mf.write(json.dumps(rec) + "\n")
                done_ids.add(cid)
                grade_saved[grade] += 1
            if processed_now % 100 == 0:
                elapsed = time.time() - t0
                rate = processed_now / max(elapsed, 0.1)
                print(
                    f"[{processed_now:4d} proc | {sum(grade_saved.values()):4d} saved | {rate:.1f}/s] "
                    f"grades={dict(sorted(grade_saved.items()))} skips={dict(stats.most_common(4))}",
                    flush=True,
                )

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        list(ex.map(worker, candidates))

    elapsed = time.time() - t0
    print(f"\nDONE in {elapsed:.1f}s | Total saved: {sum(grade_saved.values())}", flush=True)
    print("Final per-grade counts:", dict(sorted(grade_saved.items())), flush=True)
    print("Status breakdown:", dict(stats.most_common()), flush=True)

    splits = write_stratified_splits(manifest_path, args.out_dir)
    print("Stratified splits written:", splits, flush=True)


if __name__ == "__main__":
    main()
