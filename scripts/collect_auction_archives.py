#!/usr/bin/env python3
"""Collect clean, single-card sports PSA 1-10 scans from open auction archives.

Supports:
  - rea:        Robert Edward Auctions (collectrea.com/archives) -> front + back
  - hs:         Huggins & Scott (hugginsandscott.com/archives) -> front + back
  - cleansweep: Clean Sweep Auctions (cleansweepauctions.com/past-auctions) -> front

Saves full-resolution verified JPEGs atomically under:
  <out_dir>/raw/psa<grade>/<lot_id>/front.jpg (and back.jpg when present)
alongside resumable manifest.jsonl, seen_lots.txt, refused_images.txt, and status.json.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from PIL import Image

USER_AGENT = "card-grading-research/1.0"
MAX_MISSING = 50  # images in a row that a host refuses while it gives others: there may be gaps in an archive
# The page of a bot check, which may come with status 200 in place of the one that was asked for
CHALLENGE_RE = re.compile(r"<title>\s*Just a moment|_cf_chl_opt|captcha-delivery\.com|_Incapsula_Resource", re.I)

# Strict single-card sports PSA 1-10 filters
QUAL_OR_AUTH_RE = re.compile(
    r"\((?:OC|ST|PD|OF|MK|MC|Q)\)"
    r"|\b(?:OC|ST|PD|OF|MK|MC|QUALIFIER|AUTO|AUTOGRAPH|AUTOGRAPHED|SIGNED|"
    r"PSA/DNA|PSA-DNA|PSADNA|DNA|AUTH|AUTHENTIC|ALTERED|TRIMMED|RECOLORED|"
    r"RESTORED|REPRINT|PROOF|SPECIMEN)\b",
    re.I,
)
OTHER_GRADER_RE = re.compile(
    r"\b(?:SGC|BGS|BVG|BCCG|CGC|CSG|GAI|KSA|TAG|JSA|MEARS|BECKETT)\b",
    re.I,
)
MULTI_CARD_RE = re.compile(
    r"\b(?:lot\s+of|group\s+of|collection\s+of|pair\s+of|trio\s+of|run\s+of|"
    r"partial\s+run|complete\s+set|near[\s-]+set|partial\s+set|starter\s+set|"
    r"master\s+set|team\s+set|wax\s+pack|cello\s+pack|rack\s+pack|unopened|"
    r"wax\s+box|display\s+box|vending\s+box|factory\s+set|graded\s+pair|"
    r"graded\s+trio|graded\s+group|multi[\s-]?card|cards?\s+lot|uncut\s+sheet|"
    r"panel|strip\s+of)\b"
    r"|\b(?:\d+\s+cards?|\(\d+\s*(?:cards?|different)\))",
    re.I,
)
MEMORABILIA_RE = re.compile(
    r"\b(?:ticket|stub|program|scorecard|photograph|photo|wire\s+photo|"
    r"type\s+i|type\s+1|type\s+ii|game[\s-]?used\s+bat|signed\s+bat|"
    r"autographed\s+bat|cracked\s+bat|broken\s+bat|mini(?:ature)?\s+bat|"
    r"jersey|uniform|helmet|glove|game[\s-]?used\s+cap|team\s+cap|"
    r"baseball\s+cap|hat|puck|championship\s+ring|world\s+series\s+ring|"
    r"super\s+bowl\s+ring|trophy|banner|pennant|poster|broadside|"
    r"magazine|publication|almanac|comic|wrapper|pinback|pin|button|coin|"
    r"medal|stamps?|matchbook|cabinet|postcard|(?:signed|canceled|cancelled|bank|payroll)\s+check|"
    r"letter|contract|menu|yearbook|schedule|store\s+display|counter\s+display|"
    r"advertising\s+display|advertisement|signed\s+baseball|"
    r"game[\s-]?used\s+baseball|official\s+baseball|team[\s-]?signed)\b",
    re.I,
)
NON_SPORTS_RE = re.compile(
    r"\b(?:pokemon|pok[eé]mon|magic\s+the\s+gathering|yu-?gi-?oh|garbage\s+pail|"
    r"star\s+wars|marvel|batman|superman|non[\s-]?sport|americana|presidential|"
    r"historical|mars\s+attacks|wacky\s+packages|beatles|elvis|entertainment|"
    r"political|nonsport|tarzan|three\s+stooges|james\s+bond|charlie\s+chaplin|"
    r"charizard|pikachu)\b",
    re.I,
)
HALF_OR_RANGE_RE = re.compile(
    r"\bPSA\b[^,;]{0,20}(?:\d\.5|\+)"
    r"|\bPSA\s+\d+\s*(?:to|-|–|&|and)\s*(?:PSA\s+)?\d+\b",
    re.I,
)
PSA_GRADE_RE = re.compile(
    r"\bPSA\s+(?:(?:POOR|PR|GOOD|GD|VG[-/]?EX|VGEX|VG|EX[-/]?MT|EXMT|EX|"
    r"NM[-/]?MT|NMMT|NM|MINT|MT|GEM[\s-]?MINT|GEM[\s-]?MT|GEM)\s+)?"
    r"(10|[1-9])(?![.\d+]|s\b)",
    re.I,
)

SLUG_REJECT_RE = re.compile(
    r"(?:^|[-/])(?:psadna|psa-dna|sgc|bgs|bvg|bccg|cgc|csg|jsa|mears|beckett|"
    r"lot-of|group-of|collection-of|complete-set|near-set|partial-set|"
    r"wax-pack|cello-pack|rack-pack|wax-box|unopened|ticket|stub|program|"
    r"game-used|signed-bat|jersey|photo|wire-photo|postcard|signed|autograph|"
    r"autographed|pokemon|non-sport|nonsport|comic)(?:$|[-/])"
    r"|psa-(?:[a-z]+-){0,3}(?:15|25|35|45|55|65|75|85)(?:$|[-/])",
    re.I,
)

REA_GRADE_QUERIES: list[tuple[int, str]] = [
    (1, '"PSA POOR 1"'),
    (2, '"PSA GOOD 2"'),
    (3, '"PSA VG 3"'),
    (4, '"PSA VG-EX 4"'),
    (5, '"PSA EX 5"'),
    (6, '"PSA EX-MT 6"'),
    (7, '"PSA NM 7"'),
    (8, '"PSA NM-MT 8"'),
    (9, '"PSA MINT 9"'),
    (10, '"PSA GEM MINT 10"'),
]

HS_NAV_HEADINGS = {
    "search",
    "auction",
    "company",
    "quick links",
    "follow us",
    "contact",
    "filter",
    "categories",
}


def normalize_text(raw: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def parse_clean_single_sports_psa(title: str) -> int | None:
    """Return whole-number PSA grade 1..10 for a clean single sports card, else None."""
    norm = normalize_text(title)
    if not norm:
        return None
    if QUAL_OR_AUTH_RE.search(norm):
        return None
    if OTHER_GRADER_RE.search(norm):
        return None
    if MULTI_CARD_RE.search(norm):
        return None
    if MEMORABILIA_RE.search(norm):
        return None
    if NON_SPORTS_RE.search(norm):
        return None
    if HALF_OR_RANGE_RE.search(norm):
        return None
    matches = PSA_GRADE_RE.findall(norm)
    if len(matches) != 1:
        return None
    grade = int(matches[0])
    return grade if 1 <= grade <= 10 else None


def slug_looks_candidate(slug: str) -> bool:
    """Quick pre-filter on URL slug before fetching an individual lot page."""
    low = slug.lower()
    if "psa" not in low:
        return False
    return not bool(SLUG_REJECT_RE.search(low))


class PoliteClient:
    """HTTP client with polite delay, exponential backoff, and block detection."""

    def __init__(self, delay: float = 0.4) -> None:
        self.delay = max(0.0, delay)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        # in a row, by host, of pages and of its images, and whether they were a 403 for an image, which may be gone
        self.refusals: Counter[tuple[str, bool, bool]] = Counter()
        self.had: dict[str, str] = {}  # an image of each host that it gave before
        self.refused_before: set[str] = set()  # images that an earlier run was refused while others were given
        self.refused_now: list[str] = []
        self.missing: Counter[str] = Counter()  # of these, in a row, by host
        self.unanswered = 0
        self._asking = threading.Lock()
        self._last_html_ts = 0.0

    def _go_on(self, host: str, image: bool) -> None:
        if self.refusals[host, image, False] >= 5 or (
            self.refusals[host, image, True] >= 5 and not self._gives_others(host)
        ):
            raise RuntimeError(f"Aborting: {host} refused 5 requests in a row")
        if self.missing[host] >= MAX_MISSING:
            raise RuntimeError(f"Aborting: {host} refused {MAX_MISSING} new images in a row")

    def _gives_others(self, host: str) -> bool:
        """Whether a host that refuses an image still gives one that was had from it before."""
        with self._asking:
            known = self.had.pop(host, "")  # (when that is refused too, it is not asked for again)
            if not known:
                return False
            try:
                with self.session.get(known, timeout=(10, 30), stream=True) as resp:
                    given = resp.status_code == 200 and "html" not in resp.headers.get("Content-Type", "")
            except requests.RequestException:
                given = False
            if given:
                self.had[host], self.refusals[host, True, True] = known, 0
            return given

    def _get(self, url: str, attempts: int, pause: float, image: bool = False) -> tuple[requests.Response | None, str]:
        """The answer of the site, or None when it gives none for now, and what went wrong then.

        A refusal is a 403, a 429 or a bot check."""
        host, problem = urllib.parse.urlsplit(url).netloc, ""
        for attempt in range(attempts):
            self._go_on(host, image)
            wait = pause * 2**attempt
            try:
                resp = self.session.get(url, timeout=(10, 30))
            except requests.RequestException as err:
                problem = str(err)
            else:
                page = resp.text if "html" in resp.headers.get("Content-Type", "") else ""
                problem = "a bot check" if CHALLENGE_RE.search(page) else f"HTTP {resp.status_code}"
                if problem in ("HTTP 403", "HTTP 429", "a bot check"):
                    self.refusals[host, image, image and problem == "HTTP 403"] += 1
                    self._go_on(host, image)
                    told = resp.headers.get("Retry-After", "")
                    wait = int(told) if told.isdigit() else 3.0 * 2**attempt
                    if resp.status_code != 429:  # a block is not to be got around: go on without this one
                        time.sleep(wait)
                        break
                elif resp.status_code < 500:
                    self.refusals[host, image, True] = self.refusals[host, image, False] = 0
                    return resp, ""
            if attempt < attempts - 1:
                time.sleep(wait)
        print(f"[WARN] No answer for {url}: {problem}", flush=True)
        return None, problem

    def get_html(self, url: str) -> str | None:
        """A page, "" when the site has none there, or None when it did not answer."""
        elapsed = time.monotonic() - self._last_html_ts
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        resp, _ = self._get(url, attempts=4, pause=1.5)
        self._last_html_ts = time.monotonic()
        if resp is None:
            self.unanswered += 1
            return None
        if resp.status_code not in (200, 404):
            print(f"[WARN] HTTP {resp.status_code} on {url}", flush=True)
        return resp.text if resp.status_code < 400 else ""

    def fetch_image_bytes(self, url: str) -> bytes | None:
        """An image, b"" when the site has none there, or None when it did not answer."""
        host = urllib.parse.urlsplit(url).netloc
        resp, problem = self._get(url, attempts=3, pause=1.0, image=True)
        if problem == "HTTP 403" and self._gives_others(host):
            resp, problem = self._get(url, attempts=1, pause=1.0, image=True)
            if problem == "HTTP 403":
                # Some stores say so for an image that they do not have, others when they are asked too fast:
                # it is gone when the next run is refused it as well
                if url in self.refused_before:
                    return b""
                self.refused_now.append(url)
                self.missing[host] += 1
        if resp is None:
            self.unanswered += 1
            return None
        if resp.status_code >= 400:
            return b""
        self.had[host], self.missing[host] = url, 0
        return resp.content


def verify_and_decode_jpeg(raw: bytes) -> tuple[Image.Image, tuple[int, int]] | None:
    """Decode bytes with PIL, verify aspect ratio & minimum side >= 400."""
    try:
        im = Image.open(io.BytesIO(raw))
        im.verify()
        im = Image.open(io.BytesIO(raw))
        im.load()
        im = im.convert("RGB")
    except Exception:
        return None
    w, h = im.size
    if min(w, h) < 400:
        return None
    ar = min(w, h) / float(max(w, h))
    if not (0.45 <= ar <= 0.85):
        return None
    return im, (w, h)


def save_image_atomic(im: Image.Image, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".jpg.tmp")
    im.save(tmp, format="JPEG", quality=93)
    os.replace(tmp, dest)


def sanitize_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_")


def check_free_space(out_dir: Path, min_free_gb: float) -> float:
    free_gb = shutil.disk_usage(out_dir).free / float(1024**3)
    if free_gb < min_free_gb:
        raise RuntimeError(
            f"Free space {free_gb:.1f} GB fell below --min-free-gb={min_free_gb:.1f} GB; stopping cleanly."
        )
    return free_gb


# ---------------------------------------------------------------------------
# Source adapters: yield lot candidates & parse lot pages
# ---------------------------------------------------------------------------


def parse_rea_lot(lot_path: str, lot_html: str) -> dict[str, Any] | None:
    m_title = re.search(r"<title>(.*?)</title>", lot_html, re.S | re.I)
    title = ""
    if m_title:
        title = re.sub(r"\s*\|\s*REA Archive\s*$", "", normalize_text(m_title.group(1)), flags=re.I)
    if not title:
        h1s = re.findall(r"<h1[^>]*>(.*?)</h1>", lot_html, re.S | re.I)
        if h1s:
            title = normalize_text(h1s[-1])

    grade = parse_clean_single_sports_psa(title)
    if grade is None:
        return None

    imgs = list(
        dict.fromkeys(
            re.findall(
                r"https://rea-image-archive\.nyc3\.cdn\.digitaloceanspaces\.com/[^\s\"'<>]+\.(?:jpg|jpeg|png)",
                lot_html,
                re.I,
            )
        )
    )
    imgs = [u for u in imgs if not any(k in u.lower() for k in ("missing", "logo", "icon"))]
    if not (1 <= len(imgs) <= 4):
        return None

    m_lot = re.match(r"^/archives/(\d{4})/([^/]+)/(\d+)/", lot_path, re.I)
    if m_lot:
        lot_id = sanitize_id(f"rea_{m_lot.group(1)}_{m_lot.group(2).lower()}_{m_lot.group(3)}")
    else:
        lot_id = "rea_" + hashlib.sha1(lot_path.encode()).hexdigest()[:12]

    return {
        "id": lot_id,
        "source": "rea",
        "grade": grade,
        "title": title,
        "lot_url": f"https://collectrea.com{lot_path}",
        "front_url": imgs[0],
        "back_url": imgs[1] if len(imgs) >= 2 else None,
    }


def parse_hs_lot(lot_path: str, lot_html: str) -> dict[str, Any] | None:
    headings = [normalize_text(h) for h in re.findall(r"<h[23][^>]*>(.*?)</h[23]>", lot_html, re.S | re.I)]
    candidates = [h for h in headings if h and h.lower() not in HS_NAV_HEADINGS]
    psa_headings = [h for h in candidates if "psa" in h.lower()]
    if psa_headings:
        title = max(psa_headings, key=len)
    elif candidates:
        title = max(candidates, key=len)
    else:
        return None

    grade = parse_clean_single_sports_psa(title)
    if grade is None:
        return None

    imgs = list(
        dict.fromkeys(
            re.findall(
                r"https://hs-image-archive\.nyc3\.cdn\.digitaloceanspaces\.com/[^\s\"'<>]+\.(?:jpg|jpeg|png)",
                lot_html,
                re.I,
            )
        )
    )
    imgs = [u for u in imgs if not any(k in u.lower() for k in ("missing", "logo", "icon"))]
    if not (1 <= len(imgs) <= 4):
        return None

    m_lot = re.match(r"^/auction/(\d{4})/([^/]+)/(\d+)/", lot_path, re.I)
    if m_lot:
        lot_id = sanitize_id(f"hs_{m_lot.group(1)}_{m_lot.group(2).lower()}_{m_lot.group(3)}")
    else:
        lot_id = "hs_" + hashlib.sha1(lot_path.encode()).hexdigest()[:12]

    return {
        "id": lot_id,
        "source": "hs",
        "grade": grade,
        "title": title,
        "lot_url": f"https://hugginsandscott.com{lot_path}",
        "front_url": imgs[0],
        "back_url": imgs[1] if len(imgs) >= 2 else None,
    }


def parse_cleansweep_lot(lot_path: str, lot_html: str) -> dict[str, Any] | None:
    h1s = re.findall(r"<h1[^>]*>(.*?)</h1>", lot_html, re.S | re.I)
    if not h1s:
        return None
    title = normalize_text(h1s[0])

    grade = parse_clean_single_sports_psa(title)
    if grade is None:
        return None

    imgs = list(
        dict.fromkeys(
            re.findall(
                r"https?://marketplace\.cleansweepauctions\.com/images/[^\s\"'<>]+\.(?:jpg|jpeg|png)",
                lot_html,
                re.I,
            )
        )
    )
    imgs = [u for u in imgs if not any(k in u.lower() for k in ("thumb", "logo", "banner", "icon"))]
    if not (1 <= len(imgs) <= 4):
        return None

    parts = [p for p in lot_path.strip("/").split("/") if p]
    auc_slug = parts[1] if len(parts) >= 2 else "unknown"
    lot_id = sanitize_id(f"cs_{auc_slug}_{hashlib.sha1(lot_path.encode()).hexdigest()[:10]}")

    return {
        "id": lot_id,
        "source": "cleansweep",
        "grade": grade,
        "title": title,
        "lot_url": f"https://www.cleansweepauctions.com{lot_path}",
        "front_url": imgs[0],
        "back_url": imgs[1] if len(imgs) >= 2 else None,
    }


def iter_rea_pages(client: PoliteClient, start_grade: int = 1):
    """Yield (label, list_of_lot_paths) across grades start_grade..10 and years 2026..2004."""
    link_re = re.compile(
        r'href=["\'](?:https?://(?:www\.)?collectrea\.com)?(/archives/\d{4}/[^"\']+/\d+/[^"\'?#]+)["\']',
        re.I,
    )
    for grade, query in REA_GRADE_QUERIES:
        if grade < start_grade:
            continue
        for year in range(2026, 2003, -1):
            base_params = {"pageSize": 100, "soldYear": str(year), "query": query}
            sorts: list[str | None] = [None]
            idx = 0
            while idx < len(sorts):
                sort_by = sorts[idx]
                idx += 1
                for page in range(1, 11):
                    params = dict(base_params, page=page)
                    if sort_by:
                        params["sortBy"] = sort_by
                    url = "https://collectrea.com/archives?" + urllib.parse.urlencode(params)
                    html_doc = client.get_html(url)
                    if not html_doc:
                        break
                    lots = list(dict.fromkeys(link_re.findall(html_doc)))
                    if page == 1 and sort_by is None and "more than 1000 matching lots" in html_doc:
                        sorts.extend(["Price:asc", "Price:desc"])
                    if not lots:
                        break
                    yield grade, f"rea y={year} g={grade} sort={sort_by or 'best'} p={page}", lots
                    if len(lots) < 100:
                        break


def iter_hs_pages(client: PoliteClient):
    """Yield (hint_grade_or_None, label, list_of_lot_paths) across H&S auctions newest-first."""
    index_html = client.get_html("https://hugginsandscott.com/archives")
    if not index_html:
        raise RuntimeError("Failed to fetch https://hugginsandscott.com/archives")

    auctions = list(dict.fromkeys(re.findall(r'name="Auction\[\]"\s+value="([^"]+)"', index_html)))
    auctions.reverse()  # Dropdown runs oldest -> newest; reverse to scan newest high-res auctions first
    print(f"[hs] Discovered {len(auctions)} auctions (newest={auctions[:3]})", flush=True)

    link_re = re.compile(
        r'href=["\'](?:https?://(?:www\.)?hugginsandscott\.com)?(/auction/\d{4}/[^"\']+/\d+/[^"\'?#]+)["\']',
        re.I,
    )
    for auction in auctions:
        query_plans: list[tuple[str, str | None]] = [("PSA", None)]
        idx = 0
        while idx < len(query_plans):
            q, sort_by = query_plans[idx]
            idx += 1
            for page in range(1, 11):
                params: list[tuple[str, Any]] = [
                    ("pageSize", 100),
                    ("query", q),
                    ("Auction[]", auction),
                    ("page", page),
                ]
                if sort_by:
                    params.append(("sortBy", sort_by))
                url = "https://hugginsandscott.com/archives?" + urllib.parse.urlencode(params)
                html_doc = client.get_html(url)
                if not html_doc:
                    break
                lots = list(dict.fromkeys(link_re.findall(html_doc)))
                if page == 1 and q == "PSA" and sort_by is None and "more than 1000 matching lots" in html_doc:
                    query_plans.extend([("PSA", "Price:asc"), ("PSA", "Price:desc")])
                    for g in range(1, 7):
                        query_plans.append((f'"PSA {g}"', None))
                if not lots:
                    break
                yield None, f"hs auc={auction} q={q} sort={sort_by or 'best'} p={page}", lots
                if len(lots) < 90:  # H&S pageSize=100 occasionally returns ~97 valid lot links
                    break


def iter_cleansweep_pages(client: PoliteClient):
    """Yield (None, label, list_of_lot_paths) across Clean Sweep past auctions."""
    index_html = client.get_html("https://www.cleansweepauctions.com/past-auctions")
    if not index_html:
        raise RuntimeError("Failed to fetch https://www.cleansweepauctions.com/past-auctions")

    auctions = list(
        dict.fromkeys(
            re.findall(
                r'href=["\'](?:https?://www\.cleansweepauctions\.com)?(/past-auctions/[a-z0-9-]+)["\']',
                index_html,
                re.I,
            )
        )
    )
    print(f"[cleansweep] Discovered {len(auctions)} past auctions", flush=True)

    for auc_path in auctions:
        seen_in_auc: set[str] = set()
        link_re = re.compile(
            rf'href=["\'](?:https?://www\.cleansweepauctions\.com)?({re.escape(auc_path)}/[^"\'?#]+)["\']',
            re.I,
        )
        page = 1
        while page <= 200:
            url = f"https://www.cleansweepauctions.com{auc_path}?page={page}"
            html_doc = client.get_html(url)
            if not html_doc:
                break
            lots = [lot for lot in dict.fromkeys(link_re.findall(html_doc)) if lot not in seen_in_auc]
            if not lots:
                break
            seen_in_auc.update(lots)
            yield None, f"cs {auc_path} p={page}", lots
            page += 1


# ---------------------------------------------------------------------------
# Collector orchestration
# ---------------------------------------------------------------------------


def iter_seen_replay_pages(
    seen_path: Path,
    saved_paths: set[str],
    pattern: str,
    batch_size: int = 100,
):
    """Yield batches of previously seen but unsaved lot paths matching `pattern`."""
    if not seen_path.is_file():
        return
    rx = re.compile(pattern, re.I)
    candidates: list[str] = []
    seen_unique: set[str] = set()
    with seen_path.open() as f:
        for line in f:
            lp = line.strip()
            if not lp or lp in seen_unique or lp in saved_paths:
                continue
            seen_unique.add(lp)
            if slug_looks_candidate(lp) and rx.search(lp):
                candidates.append(lp)
    print(f"[replay] Found {len(candidates)} unsaved seen lot paths matching {pattern!r}", flush=True)
    for idx in range(0, len(candidates), batch_size):
        chunk = candidates[idx : idx + batch_size]
        yield None, f"replay {idx + 1}-{idx + len(chunk)}/{len(candidates)}", chunk


class AuctionCollector:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out_dir: Path = args.out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir = self.out_dir / "raw"
        self.raw_dir.mkdir(parents=True, exist_ok=True)

        self.manifest_path = self.out_dir / "manifest.jsonl"
        self.seen_path = self.out_dir / "seen_lots.txt"
        self.status_path = self.out_dir / "status.json"
        self.refused_path = self.out_dir / "refused_images.txt"

        self.client = PoliteClient(delay=args.delay)
        self.seen_lots: set[str] = set()
        self.saved_paths: set[str] = set()
        self.saved_ids: set[str] = set()
        self.grade_counts: Counter[int] = Counter()
        self.skips: Counter[str] = Counter()
        self.pages_scanned = 0
        self.lots_inspected = 0
        self.started_at = time.time()

        self._load_resume_state()

    def _load_resume_state(self) -> None:
        if self.refused_path.is_file():
            self.client.refused_before.update(self.refused_path.read_text().splitlines())
        if self.seen_path.is_file():
            with self.seen_path.open() as f:
                for line in f:
                    s = line.strip()
                    if s:
                        self.seen_lots.add(s)
        if self.manifest_path.is_file():
            with self.manifest_path.open() as f:
                for line in f:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    self.saved_ids.add(rec["id"])
                    self.client.had[urllib.parse.urlsplit(rec["front_url"]).netloc] = rec["front_url"]
                    self.grade_counts[int(rec["grade"])] += 1
                    lot_url = rec.get("lot_url", "")
                    if lot_url:
                        path = urllib.parse.urlparse(lot_url).path
                        self.seen_lots.add(path)
                        self.saved_paths.add(path)
        if self.seen_lots or self.saved_ids:
            print(
                f"[{self.args.source}] Resuming: {len(self.seen_lots)} seen lots, "
                f"{len(self.saved_ids)} saved cards, grades={dict(sorted(self.grade_counts.items()))}",
                flush=True,
            )

    def _record_seen(self, lot_paths: list[str]) -> None:
        if not lot_paths:
            return
        with self.seen_path.open("a") as f:
            for p in lot_paths:
                f.write(p + "\n")
                self.seen_lots.add(p)

    def _grade_capped(self, grade: int | None) -> bool:
        return (
            self.args.max_high_grade > 0
            and grade is not None
            and grade >= 8
            and self.grade_counts[grade] >= self.args.max_high_grade
        )

    def _download_and_save_one(self, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        grade = int(item["grade"])
        lot_id = item["id"]
        if lot_id in self.saved_ids:
            return "already_saved", None
        if self._grade_capped(grade):
            return "grade_capped", None

        f_bytes = self.client.fetch_image_bytes(item["front_url"])
        if f_bytes is None:
            return "front_dl_err", None
        f_dec = verify_and_decode_jpeg(f_bytes)
        if f_dec is None:
            return "front_invalid_or_small", None
        f_im, f_size = f_dec

        b_im: Image.Image | None = None
        b_size: tuple[int, int] | None = None
        back_url = item.get("back_url")
        if back_url:
            b_bytes = self.client.fetch_image_bytes(back_url)
            if b_bytes is None:
                return "back_dl_err", None
            b_dec = verify_and_decode_jpeg(b_bytes)
            if b_dec is not None:
                b_im, b_size = b_dec

        card_dir = self.raw_dir / f"psa{grade}" / lot_id
        save_image_atomic(f_im, card_dir / "front.jpg")
        rel_dir = f"raw/psa{grade}/{lot_id}"
        paths: dict[str, str] = {"front": f"{rel_dir}/front.jpg"}
        if b_im is not None:
            save_image_atomic(b_im, card_dir / "back.jpg")
            paths["back"] = f"{rel_dir}/back.jpg"

        record = {
            "id": lot_id,
            "source": item["source"],
            "grade": grade,
            "title": item["title"],
            "lot_url": item["lot_url"],
            "front_url": item["front_url"],
            "back_url": back_url if b_im is not None else None,
            "has_back": b_im is not None,
            "front_size": list(f_size),
            "back_size": list(b_size) if b_size else None,
            "paths": paths,
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }
        return "saved", record

    def _write_status(self, free_gb: float, label: str = "") -> None:
        payload = {
            "source": self.args.source,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_s": round(time.time() - self.started_at, 1),
            "pages_scanned": self.pages_scanned,
            "lots_inspected": self.lots_inspected,
            "total_saved": sum(self.grade_counts.values()),
            "grade_counts": {str(k): v for k, v in sorted(self.grade_counts.items())},
            "skips": dict(self.skips.most_common(12)),
            "free_gb": round(free_gb, 1),
            "last_page": label,
        }
        tmp = self.status_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp, self.status_path)

    def run(self) -> None:
        if self.args.source == "rea":
            page_iter = iter_rea_pages(self.client, start_grade=self.args.start_grade)
            lot_base = "https://collectrea.com"
            lot_parser = parse_rea_lot
        elif self.args.source == "hs":
            page_iter = iter_hs_pages(self.client)
            lot_base = "https://hugginsandscott.com"
            lot_parser = parse_hs_lot
        else:
            page_iter = iter_cleansweep_pages(self.client)
            lot_base = "https://www.cleansweepauctions.com"
            lot_parser = parse_cleansweep_lot

        replay_mode = bool(self.args.replay_seen_regex)
        if replay_mode:
            page_iter = iter_seen_replay_pages(
                self.seen_path, self.saved_paths, self.args.replay_seen_regex
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=self.args.img_workers) as pool:
            for hint_grade, label, lot_paths in page_iter:
                free_gb = check_free_space(self.out_dir, self.args.min_free_gb)
                self.pages_scanned += 1
                if self._grade_capped(hint_grade):
                    self.skips["hint_grade_capped"] += len(lot_paths)
                    continue

                newly_seen: list[str] = []
                unanswered: set[str] = set()  # not on the seen list, so that the next run asks for them again
                accepted_items: list[dict[str, Any]] = []
                for lp in lot_paths:
                    if not replay_mode and lp in self.seen_lots:
                        continue
                    if replay_mode and lp in self.saved_paths:
                        continue
                    if not replay_mode:
                        newly_seen.append(lp)
                    if not slug_looks_candidate(lp):
                        self.skips["slug_filtered"] += 1
                        continue
                    lot_html = self.client.get_html(lot_base + lp)
                    self.lots_inspected += 1
                    if not lot_html:
                        self.skips["lot_http_err"] += 1
                        if lot_html is None:
                            unanswered.add(lp)
                        continue
                    item = lot_parser(lp, lot_html)
                    if item is None:
                        self.skips["title_or_img_filtered"] += 1
                        continue
                    if self._grade_capped(item["grade"]):
                        self.skips["grade_capped"] += 1
                        continue
                    accepted_items.append(item | {"lot_path": lp})
                    if (
                        self.args.max_lots
                        and sum(self.grade_counts.values()) + len(accepted_items) >= self.args.max_lots
                    ):
                        break

                blocked = None
                if accepted_items:
                    def attempt(item: dict[str, Any]) -> tuple[str, Any]:
                        try:
                            return self._download_and_save_one(item)
                        except RuntimeError as error:  # the site refuses: what was had is written down first
                            return "front_dl_err", error

                    results = list(pool.map(attempt, accepted_items))
                    blocked = next((rec for _, rec in results if isinstance(rec, RuntimeError)), None)
                    with self.manifest_path.open("a") as mf:
                        for item, (status, rec) in zip(accepted_items, results, strict=True):
                            if status == "saved" and rec is not None:
                                if not self._grade_capped(rec["grade"]):
                                    mf.write(json.dumps(rec) + "\n")
                                    self.saved_ids.add(rec["id"])
                                    self.grade_counts[int(rec["grade"])] += 1
                            else:
                                self.skips[status] += 1
                                if status in ("front_dl_err", "back_dl_err"):
                                    unanswered.add(item["lot_path"])

                self._record_seen([lp for lp in newly_seen if lp not in unanswered])
                with self.refused_path.open("a") as f:
                    while self.client.refused_now:
                        f.write(self.client.refused_now.pop() + "\n")
                self._write_status(free_gb, label)
                if blocked:
                    raise blocked
                print(
                    f"[{self.args.source}] {label} | saved={sum(self.grade_counts.values())} "
                    f"grades={dict(sorted(self.grade_counts.items()))} free={free_gb:.0f}GB",
                    flush=True,
                )

                if self.args.max_lots and sum(self.grade_counts.values()) >= self.args.max_lots:
                    print(f"[{self.args.source}] Reached --max-lots={self.args.max_lots}; stopping.", flush=True)
                    break

        free_gb = shutil.disk_usage(self.out_dir).free / float(1024**3)
        missed = self.client.unanswered
        ended = f"UNFINISHED ({missed} requests were not answered: run again)" if missed else "COMPLETE"
        self._write_status(free_gb, "unfinished" if missed else "completed")
        print(
            f"[{self.args.source}] {ended} saved={sum(self.grade_counts.values())} "
            f"grades={dict(sorted(self.grade_counts.items()))} skips={dict(self.skips.most_common(8))}",
            flush=True,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect sports PSA 1-10 scans from open auction archives.")
    parser.add_argument("--source", required=True, choices=["rea", "hs", "cleansweep"])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument(
        "--max-high-grade",
        type=int,
        default=2500,
        help="Cap per grade for PSA 8, 9, 10 (0=unlimited)",
    )
    parser.add_argument(
        "--start-grade",
        type=int,
        default=1,
        help="Starting PSA grade for REA scans (1-10, skips earlier grades on resume)",
    )
    parser.add_argument(
        "--replay-seen-regex",
        default="",
        help="Optional regex to replay unsaved paths from seen_lots.txt (e.g. previously capped PSA 8 lots, or "
             "lots that a run before December 2026 gave up although the site had only refused for a while)",
    )
    parser.add_argument("--min-free-gb", type=float, default=150.0, help="Stop cleanly below this free disk GB")
    parser.add_argument("--delay", type=float, default=0.4, help="Seconds between HTML requests")
    parser.add_argument("--img-workers", type=int, default=4, help="Concurrent image download workers")
    parser.add_argument("--max-lots", type=int, default=0, help="Optional cap on total saved cards (0=unlimited)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        AuctionCollector(args).run()
    except KeyboardInterrupt:
        print(f"[{args.source}] Interrupted; state saved cleanly.", file=sys.stderr, flush=True)
        sys.exit(130)


if __name__ == "__main__":
    main()
