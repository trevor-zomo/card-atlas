#!/usr/bin/env python3
"""Collect PSA-graded sports cards (front and back images, grade, cert number) from the
Fanatics Collect sales history, the archive of what PWCC and Fanatics Collect have sold.

FOR PRIVATE USE ONLY. The site's Terms of Use (3.5, 11.3.8) forbid automated downloading; the
owner of this project decided on 2026-11-21 to collect for a private, non-commercial model.
Do not publish or pass on the images or the lists made from them. The collector stays slow on
purpose: one API request at a time, and it backs off for minutes whenever the API refuses.

What the API gives (found by trying, 2026-11-21):
- ``GET /api/v1/pub/sales`` lists sales: 50 rows a page and never more than 1,000 rows of one
  query, so the queries are cut by grade and by the year of the card until they are small enough.
  Filters used: ``gradingService``, ``grades`` (the grade as PSA gave it; only sales since about
  2021 carry it, which are also the ones with large images), ``category``, ``yearMin``/``yearMax``.
- ``GET /api/v1/pub/sales/item/<id>`` adds ``largeImage1`` (front) and ``largeImage2`` (back).
- Sales before about 2021 have images of 533x852 or on a host that is gone: they are not asked for.
- The API refuses (HTTP 403) after roughly 100 requests in 5 minutes, whoever they come from on this
  network: hence one request every 3.5 seconds, about 1,000 cards an hour. Do not run two at once.

Only Python's standard library is needed, so it runs on a DGX Spark as it stands:

    python3 collect_fanatics_psa_scans.py --out ~/card-grading/datasets/fanatics_collect

It can be stopped (Ctrl-C or ``kill``) and started again: it reads what it already has
(``records.jsonl``, ``items.jsonl``, ``manifest.jsonl``, ``state.json``) and carries on.

Layout under ``--out``:
    images/psa<grade>/<cert>_front.jpg, <cert>_back.jpg     the images as served
    manifest.jsonl     one line for every card that is complete: grade, cert, year, sport, title,
                       sale, sizes in pixels and bytes, where the images came from
    records.jsonl      every sale listed, with why it was or was not taken
    items.jsonl        the item answers, kept so that a restart does not ask again
    STATUS.txt         counts by grade, rewritten every minute or so
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import json
import re
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API = "https://sales-history-api.services.fanaticscollect.com/api/v1/pub/sales"
USER_AGENT = "card-grading-research/1.0 (private, non-commercial)"

# Sports only: no Pokemon or other card games, no non-sport cards, no tickets. These are the names
# the API knows (2026-11-21); "UFC", "Miscellaneous" and "Multi-Sport" hold nothing.
SPORTS = ["Baseball", "Basketball", "Football", "Hockey", "Soccer", "Golf", "Racing", "Tennis", "Boxing & MMA"]

# Grades of which every sports card is taken, and grades that are plentiful and so are capped
# for every stretch of card years (the caps keep old cards among the high grades: a model that
# only sees old cards in low grades learns the age of a card instead of its condition).
ALL_OF = ["1", "1.5", "2", "2.5", "3", "3.5", "4", "4.5", "5", "5.5"]
CAPPED = ["6", "7", "8", "9", "10", "6.5", "7.5", "8.5"]
YEAR_BINS = [(1800, 1949), (1950, 1959), (1960, 1969), (1970, 1979), (1980, 1989),
             (1990, 1999), (2000, 2009), (2010, 2019), (2020, 2030)]
SORTS = ["soldDate,desc", "soldDate,asc", "purchasePrice,desc", "purchasePrice,asc"]
MAX_ROWS = 1000   # what one query gives at most
PAGE = 50

LOT_RE = re.compile(r"\blots?\b|\blot\(|\(\d+\)\s*(?:cards?|different)|\bcomplete set\b|\bpartial set\b", re.I)
# "PSA 3 MK", "PSA 8 NM-MT (OC)", "PSA 1(mc) PR": a grade with a qualifier is not a plain grade
QUALIFIER_RE = re.compile(r"\(\s*(?:OC|ST|PD|OF|MK|MC)\s*\)|(?-i:\b(?:OC|ST|PD|OF|MK|MC)\b)", re.I)
# Why the images of a card are not to be had. After any other failure the next run asks again
FINAL_RE = re.compile(r"front (too small|not a JPEG \(b.(?!<)|HTTP 404|HTTP 410|gone)|no large image")
# What some hosts answer for an image that they do not have, and others to whatever they are asked too fast
NOT_GIVEN = ("refused with HTTP 403", "refused with a page")
MAX_MISSING = 50   # cards in a row that are not given while others are: there may be gaps in an archive
STOP = threading.Event()


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


class Api:
    """One request at a time, with a pause between requests that grows when the API refuses."""

    def __init__(self, interval: float, floor: float) -> None:
        self.interval = interval
        self.floor = floor
        self.least = floor   # the pace asked for; a refusal raises the floor above it for a while
        self.answered = 0
        self.calls = 0
        self.refused = 0
        self._refusals = 0   # in a row
        self._ok_run = 0
        self._last = 0.0

    def get(self, path: str = "", params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The answer, ``{}`` when the API knows of no such thing, or None when it does not answer."""
        url = API + path + ("?" + urllib.parse.urlencode(params, safe=",") if params else "")
        attempt = 0
        while not STOP.is_set():
            wait = self._last + self.interval - time.time()
            if wait > 0:
                STOP.wait(wait)
            self._last = time.time()
            self.calls += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=45) as resp:
                    data = json.loads(resp.read())
                self._refusals = 0
                self._ok_run += 1
                self.answered += 1
                if self.answered % 1500 == 0:   # a refusal is not held against the API for ever
                    self.floor = max(self.least, self.floor * 0.97)
                if self._ok_run >= 300 and self.interval > self.floor:   # it has been quiet: a little faster
                    self.interval = max(self.floor, self.interval * 0.93)
                    self._ok_run = 0
                return data
            except urllib.error.HTTPError as err:
                code = err.code
                if code in (400, 404):
                    self._refusals = 0
                    return {}
                reason = f"HTTP {code}"
                told = err.headers.get("Retry-After") or ""
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError, OSError) as err:
                code = 0
                reason = f"{type(err).__name__}: {err}"
            attempt += 1
            self._ok_run = 0
            if code in (403, 429):   # refused: the API is saying "slower"
                self.refused += 1
                self._refusals += 1
                if self._refusals == 5:
                    log(f"the API refused five requests in a row ({reason}): stopping")
                    STOP.set()
                    return None
                self.floor = max(self.floor, min(10.0, self.interval * 1.1))   # never again as fast as this
                self.interval = min(15.0, self.interval * 1.35)
                pause = int(told) if told.isdigit() else min(900, 90 * attempt)
            else:
                pause = min(300, 15 * attempt)
            log(f"API {reason}; waiting {pause}s (request interval now {self.interval:.2f}s)")
            STOP.wait(pause)
            if attempt >= 12:
                log(f"giving up on {url}")
                return None
        return None


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """Width and height of a JPEG from its header, without an imaging library."""
    if data[:2] != b"\xff\xd8":
        return None
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD9:
            i += 2
            continue
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + seg
    return None


def fetch_image(url: str, dest: Path) -> dict[str, Any]:
    """Download one image to ``dest``; returns its size, or ``{"error": ...}``."""
    last = "?"
    for attempt in range(4):
        if attempt and STOP.is_set():
            return {"error": "stopped"}
        wait = 5 * (attempt + 1)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            size = jpeg_size(data)
            if size is None and data.lstrip().startswith(b"<"):
                return {"error": NOT_GIVEN[1]}
            if size is None:
                return {"error": f"not a JPEG ({data[:8]!r}, {len(data)} bytes)"}
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(dest)
            return {"bytes": len(data), "width": size[0], "height": size[1]}
        except urllib.error.HTTPError as err:
            last = f"HTTP {err.code}"
            if err.code in (404, 410):
                break
            if err.code == 403:
                return {"error": NOT_GIVEN[0]}
            told = err.headers.get("Retry-After") or ""
            wait = int(told) if told.isdigit() else wait
            last = "refused with HTTP 429" if err.code == 429 else last
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
            last = f"{type(err).__name__}: {err}"
        STOP.wait(wait)
    return {"error": last}


def grade_dir(grade: str) -> str:
    return "psa" + grade.replace(".", "_")


def grade_in_title(title: str, grade: str) -> re.Match[str] | None:
    return re.search(r"PSA\s*" + re.escape(grade) + r"(?![\d.])", title or "", re.I)


def why_not(rec: dict[str, Any], grade: str) -> str | None:
    """Why a listed sale is not taken, or None when it is."""
    title = rec.get("title") or ""
    if (rec.get("gradingService") or "") != "PSA":
        return "not PSA"
    if rec.get("grade") is None or abs(float(rec["grade"]) - float(grade)) > 1e-6:
        return "grade field differs"
    found = grade_in_title(title, grade)
    if found is None:
        return "title does not name the grade"
    if QUALIFIER_RE.search(title[found.end():]):
        return "qualifier"
    if LOT_RE.search(title):
        return "lot"
    medium = rec.get("mediumImage1") or ""
    if not medium:
        return "no image"
    if "cdn.shopify.com" in medium:
        return "seller's own photo"
    if "jwcinc.net" in medium or "dw7591lwb84er" in medium:
        return "old small image"
    return None


class Collector:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out).expanduser()
        (self.out / "images").mkdir(parents=True, exist_ok=True)
        self.api = Api(args.interval, args.min_interval)
        self.lock = threading.Lock()
        self.records: dict[str, dict[str, Any]] = {}     # sale id -> what was written to records.jsonl
        self.items: dict[str, dict[str, Any]] = {}       # sale id -> item answer
        self.done_keys: set[str] = set()                 # cert (or sale id) of every card in the manifest
        self.failed: dict[str, str] = {}                 # sale id -> why its images are not to be had
        self.refused = 0                                 # cards in a row that the image host turned away
        self.missing = 0                                 # and that it did not give although it gave others
        self.had: dict[str, str] = {}                    # an image of each host that it gave before
        self.asking = threading.Lock()
        self.taken_keys: set[str] = set()                # keys of taken sales, so a card sold twice is taken once
        self.by_grade: collections.Counter[str] = collections.Counter()
        self.bytes = 0
        self.skips: collections.Counter[str] = collections.Counter()
        self.state: dict[str, Any] = {"slices": {}}
        self.started = time.time()
        self.unanswered = 0
        self.taken_now = 0
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=args.workers)
        self.inflight = threading.Semaphore(args.workers * 6)
        self._load()
        self.f_records = (self.out / "records.jsonl").open("a")
        self.f_items = (self.out / "items.jsonl").open("a")
        self.f_manifest = (self.out / "manifest.jsonl").open("a")
        self.f_failed = (self.out / "failed.jsonl").open("a")

    # ---- what is already there -------------------------------------------------------------
    def _load(self) -> None:
        def lines(name: str):
            path = self.out / name
            if path.exists():
                with path.open() as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            try:
                                yield json.loads(line)
                            except json.JSONDecodeError:
                                continue
        for rec in lines("records.jsonl"):
            self.records[rec["id"]] = rec
            if rec.get("taken"):
                self.taken_keys.add(rec["key"])
        for item in lines("items.jsonl"):
            self.items[item["id"]] = item
        for row in lines("manifest.jsonl"):
            self.done_keys.add(row["key"])
            self.by_grade[row["grade"]] += 1
            self.bytes += row["front"]["bytes"] + (row.get("back") or {}).get("bytes", 0)
            url = self.items.get(row["id"], {}).get("largeImage1") or ""
            self.had[urllib.parse.urlparse(url).netloc] = url
        for row in lines("failed.jsonl"):
            if FINAL_RE.match(row["why"]):
                self.failed[row["id"]] = row["why"]
        state = self.out / "state.json"
        if state.exists():
            self.state = json.loads(state.read_text())
            if "whole" not in self.state:
                # Earlier versions took a page without an answer for the last one: such queries are asked again when
                # none of the sales can be of their last page. (One that was cut listed none itself)
                listed = collections.Counter(rec["slice"] for rec in self.records.values())
                self.state["slices"] = {
                    key: walked for key, walked in self.state["slices"].items()
                    if listed[key] > (min(walked["total"], MAX_ROWS) - 1) // PAGE * PAGE}
        self.state["whole"] = True
        self.refused_before = set(self.state.setdefault("refused", []))
        if self.records:
            log(f"resuming: {len(self.records)} sales listed, {len(self.done_keys)} cards complete, "
                f"{len(self.state['slices'])} queries finished")

    def _save_state(self) -> None:
        tmp = self.out / "state.json.part"
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.out / "state.json")

    # ---- one card --------------------------------------------------------------------------
    def _key(self, rec: dict[str, Any]) -> str:
        serial = re.sub(r"\D", "", str(rec.get("serial") or ""))
        return serial if len(serial) >= 6 else re.sub(r"[^A-Za-z0-9_-]", "_", rec["id"])

    def _note(self, rec: dict[str, Any], grade: str, slice_key: str) -> bool:
        """Write a listed sale to records.jsonl once; True when it is taken."""
        if rec["id"] in self.records:
            return False
        why = why_not(rec, grade)
        key = self._key(rec)
        if why is None and key in self.taken_keys:
            why = "same card sold again"
        row = {"id": rec["id"], "key": key, "grade": grade, "taken": why is None, "why_not": why,
               "slice": slice_key, "title": rec.get("title"), "year": rec.get("year"),
               "category": rec.get("category"), "serial": rec.get("serial"), "soldDate": rec.get("soldDate"),
               "auctionType": rec.get("auctionType"), "price": rec.get("purchasePrice"),
               "mediumImage1": rec.get("mediumImage1")}
        self.records[rec["id"]] = row
        self.f_records.write(json.dumps(row) + "\n")
        if why is None:
            self.taken_keys.add(key)
        else:
            with self.lock:
                self.skips[why] += 1
        return why is None

    def _fail(self, row: dict[str, Any], why: str) -> None:
        with self.lock:
            if FINAL_RE.match(why):
                self.failed[row["id"]] = why
                self.f_failed.write(json.dumps({"id": row["id"], "key": row["key"], "why": why}) + "\n")
                self.f_failed.flush()
            else:
                self.unanswered += 1
            self.skips["images: " + why.split(" (")[0].split(":")[0]] += 1
            self.refused = self.refused + 1 if "refused" in why else 0
            self.missing += "not given" in why
            if self.refused == 5 or self.missing == MAX_MISSING:
                log(f"the image host refused {'five' if self.refused == 5 else MAX_MISSING} cards in a row: stopping")
                STOP.set()

    def _gives_others(self, host: str) -> bool:
        """Whether a host that refuses an image still gives one that was had from it before."""
        with self.asking:
            known = self.had.pop(host, "")   # (when that is refused too, it is not asked for again)
            if not known:
                return False
            try:
                with urllib.request.urlopen(urllib.request.Request(known, headers={"User-Agent": USER_AGENT}),
                                            timeout=60) as resp:
                    given = resp.read(2) == b"\xff\xd8"
            except OSError:
                given = False
            if given:
                self.had[host] = known
            return given

    def _image(self, url: str, dest: Path) -> dict[str, Any]:
        """``fetch_image``. One that is refused while others are given is gone when the next run is refused it too."""
        host = urllib.parse.urlparse(url).netloc
        got = fetch_image(url, dest)
        if got.get("error") in NOT_GIVEN and self._gives_others(host):
            got = fetch_image(url, dest)
            if got.get("error") in NOT_GIVEN:
                if url in self.refused_before:
                    return {"error": "gone"}
                self.state["refused"].append(url)
                return {"error": "not given"}
        if "error" not in got:
            self.had[host] = url
        return got

    def _download(self, row: dict[str, Any], item: dict[str, Any]) -> None:
        try:
            folder = self.out / "images" / grade_dir(row["grade"])
            folder.mkdir(parents=True, exist_ok=True)
            front = self._image(item["largeImage1"], folder / f"{row['key']}_front.jpg")
            if "error" in front:
                if front["error"] == "stopped":
                    return None   # not a failure: the next run fetches it
                return self._fail(row, "front " + front["error"])
            if max(front["width"], front["height"]) < self.args.min_long_side:
                (folder / f"{row['key']}_front.jpg").unlink(missing_ok=True)
                return self._fail(row, f"front too small ({front['width']}x{front['height']})")
            back = None
            if item.get("largeImage2"):
                back = self._image(item["largeImage2"], folder / f"{row['key']}_back.jpg")
                problem = back.get("error", "")
                if problem == "stopped":
                    return None
                if problem and not FINAL_RE.match("front " + problem):
                    return self._fail(row, "back " + problem)
                if problem:   # there is none
                    back = None
            host = urllib.parse.urlparse(item["largeImage1"]).netloc
            rel = "images/" + grade_dir(row["grade"])
            line = {"key": row["key"], "id": row["id"], "grade": row["grade"], "psa_cert": row.get("serial") or "",
                    "year": row.get("year"), "category": row.get("category"), "title": row.get("title"),
                    "soldDate": row.get("soldDate"), "auctionType": row.get("auctionType"), "price": row.get("price"),
                    "image_source": "vault scan" if host.startswith("cdn-vault") else "auction photo",
                    "front": {"path": f"{rel}/{row['key']}_front.jpg", **front},
                    "back": {"path": f"{rel}/{row['key']}_back.jpg", **back} if back else None}
            with self.lock:
                self.f_manifest.write(json.dumps(line) + "\n")
                self.f_manifest.flush()
                self.done_keys.add(row["key"])
                self.refused = self.missing = 0
                self.by_grade[row["grade"]] += 1
                self.bytes += front["bytes"] + (back or {}).get("bytes", 0)
        except Exception as err:   # never let one card stop the run
            self._fail(row, f"{type(err).__name__}: {err}")
        finally:
            self.inflight.release()

    def _take(self, row: dict[str, Any]) -> None:
        """Ask for the item of a taken sale and hand its images to the downloaders."""
        if row["key"] in self.done_keys or row["id"] in self.failed or STOP.is_set():
            return
        item = self.items.get(row["id"])
        if item is None:
            answer = self.api.get("/item/" + urllib.parse.quote(row["id"]))
            if answer is None:
                if not STOP.is_set():
                    self._fail(row, "item not answered")
                return
            item = {"id": row["id"], **{k: answer.get(k) for k in ("largeImage1", "largeImage2", "serial", "grade")}}
            self.items[row["id"]] = item
            self.f_items.write(json.dumps(item) + "\n")
        if not item.get("largeImage1"):
            return self._fail(row, "no large image")
        self.inflight.acquire()
        self.pool.submit(self._download, row, item)

    # ---- the queries -----------------------------------------------------------------------
    def _query(self, grade: str, years: tuple[int, int], sort: str, page: int) -> tuple[list[dict[str, Any]], int]:
        """The sales of a page and how many the query has, -1 when it is not answered."""
        answer = self.api.get(params={
            "gradingService": "PSA", "grades": grade, "category": ",".join(SPORTS),
            "yearMin": years[0], "yearMax": years[1], "page": page, "size": PAGE, "sort": sort})
        if answer is None or not (answer or page):   # (a page after the last one may be unknown to the API)
            return [], -1
        return ((answer.get("_embedded") or {}).get("SalesRecords") or [],
                int((answer.get("page") or {}).get("totalElements") or 0))

    def _ask_later(self, grade: str, years: tuple[int, int]) -> bool:
        if not STOP.is_set():
            log(f"PSA {grade}, {years[0]}-{years[1]}: the query was not answered; it is asked again by the next run")
            self.unanswered += 1
        return False

    def _slice(self, grade: str, years: tuple[int, int], cap: int | None) -> bool:
        """Take the sales of one grade and one stretch of card years; cut the stretch when it holds too many.

        True when all of it was listed, now or by an earlier run."""
        key = f"{grade}|{years[0]}-{years[1]}"
        if self.state["slices"].get(key, {}).get("done"):
            return True
        if STOP.is_set():
            return False
        rows, total = self._query(grade, years, SORTS[0], 0)
        if total < 0 or STOP.is_set():
            return self._ask_later(grade, years)
        if total > MAX_ROWS and cap is None and years[0] != years[1]:
            log(f"PSA {grade}, {years[0]}-{years[1]}: {total} sales, cutting by year")
            first = max(years[0], 1860)
            parts = [(years[0], first - 1)] if years[0] < first else []
            span = years[1] - first + 1
            if span > 10:
                mid = first + span // 2
                parts += [(first, mid - 1), (mid, years[1])]
            else:
                parts += [(year, year) for year in range(first, years[1] + 1)]
            done = all([self._slice(grade, part, cap) for part in parts])
            if done:
                self.state["slices"][key] = {"done": True, "total": total, "cut": True}
                self._save_state()
            return done
        want = total if cap is None else min(cap, total)
        taken = sum(1 for r in self.records.values() if r["slice"] == key and r["taken"])
        sorts = SORTS if (cap is None and total > MAX_ROWS) else SORTS[:1]
        for sort in sorts:
            page = 0
            while not STOP.is_set() and taken < want and page * PAGE < MAX_ROWS:
                if not (sort == SORTS[0] and page == 0):
                    rows, answered = self._query(grade, years, sort, page)
                    if answered < 0:
                        return self._ask_later(grade, years)
                if not rows:
                    break
                for rec in rows:
                    if cap is not None and taken >= want:
                        break
                    if self._note(rec, grade, key):
                        taken += 1
                        self.taken_now += 1
                        self._take(self.records[rec["id"]])
                        self._status()   # a page of 50 cards takes minutes: keep STATUS.txt fresh meanwhile
                        if self.args.limit and self.taken_now >= self.args.limit:
                            STOP.set()
                            break
                self.f_records.flush()
                self.f_items.flush()
                page += 1
                self._status()
            if STOP.is_set():
                return False
        if cap is None and total > MAX_ROWS:
            log(f"PSA {grade}, {years[0]}: {total} sales; the API lets through about {len(SORTS) * MAX_ROWS} of them")
        self.state["slices"][key] = {"done": True, "total": total, "taken": taken}
        self._save_state()
        log(f"PSA {grade}, {years[0]}-{years[1]}: {total} sales listed, {taken} taken"
            + (f" (cap {cap})" if cap is not None else ""))
        return True

    def _status(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - getattr(self, "_status_at", 0) < 60:
            return
        self._status_at = now
        free = shutil.disk_usage(self.out).free
        cards = len(self.done_keys)
        hours = (now - self.started) / 3600
        lines = [f"Fanatics Collect sales history, PSA sports cards. Written {time.strftime('%Y-%m-%d %H:%M:%S')}",
                 f"cards complete: {cards}   images: {self.bytes / 1e9:.1f} GB   free on disk: {free / 1e9:.0f} GB",
                 f"this run: {hours:.1f} h, {self.api.calls} API requests ({self.api.refused} refused), "
                 f"one every {self.api.interval:.2f} s",
                 "by grade: " + "  ".join(f"{g}:{self.by_grade[g]}" for g in sorted(self.by_grade, key=float)),
                 "not taken: " + ", ".join(f"{why} {n}" for why, n in self.skips.most_common(12))]
        (self.out / "STATUS.txt").write_text("\n".join(lines) + "\n")
        if force or now - getattr(self, "_logged_at", 0) > 600:
            self._logged_at = now
            log(" | ".join(lines[1:4]))
        if free < self.args.keep_free_gb * 1e9:
            log(f"only {free / 1e9:.0f} GB free: stopping (the floor is {self.args.keep_free_gb} GB)")
            STOP.set()

    def run(self) -> None:
        # first what an earlier run listed and did not finish
        pending = [r for r in self.records.values()
                   if r["taken"] and r["key"] not in self.done_keys and r["id"] not in self.failed]
        if pending:
            log(f"{len(pending)} cards listed by an earlier run are fetched first")
        for row in pending:
            if STOP.is_set():
                break
            self._take(row)
            self.f_items.flush()
            self._status()
        grades = [g for g in ALL_OF + CAPPED if not self.args.grades or g in self.args.grades]
        for grade in grades:
            cap = None
            if grade in CAPPED and self.args.cap > 0:
                cap = self.args.cap if "." not in grade else max(50, self.args.cap // 3)
            for years in YEAR_BINS:
                if STOP.is_set():
                    break
                self._slice(grade, years, cap)
        self.pool.shutdown(wait=True)
        for f in (self.f_records, self.f_items, self.f_manifest, self.f_failed):
            f.close()
        self._save_state()
        self._status(force=True)
        if self.args.limit and self.taken_now >= self.args.limit:
            log(f"trial run: stopped after {self.taken_now} cards")
        elif STOP.is_set() or self.unanswered:
            log("stopped before the end; run again to carry on")
        else:
            log("finished: every query was walked to its end")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default="~/card-grading/datasets/fanatics_collect")
    parser.add_argument("--cap", type=int, default=0,
                        help="cards of a plentiful grade (6 to 10) taken per year bin (0 = uncapped, default)")
    parser.add_argument("--grades", nargs="*", help="only these grades, for example 1 1.5 2")
    parser.add_argument("--interval", type=float, default=3.5, help="seconds between API requests at the start")
    parser.add_argument("--min_interval", type=float, default=3.3, help="never ask faster than this")
    parser.add_argument("--workers", type=int, default=4, help="image downloads at a time")
    parser.add_argument("--min_long_side", type=int, default=1500, help="smaller fronts are not kept")
    parser.add_argument("--keep_free_gb", type=float, default=250, help="stop when the disk has less than this free")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many cards (for a trial run)")
    args = parser.parse_args()
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    Collector(args).run()


if __name__ == "__main__":
    sys.exit(main())
