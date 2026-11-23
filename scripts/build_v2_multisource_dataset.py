#!/usr/bin/env python3
"""Build a balanced, zero-leakage multi-source PSA 1-10 6-view training dataset.

Combines front+back high-resolution sports PSA 1-10 cards from four local sources under
``--datasets-root`` (default ``~/card-grading/datasets``):

1. ``fanatics_collect/manifest.jsonl`` (``source="fc"``, raw slabs)
2. ``all_sports_psa/manifest.jsonl`` (``source="cc"``, already cropped 6-view fast path)
3. ``external/rea/manifest.jsonl`` (``source="rea"``, raw slabs)
4. ``external/huggins_and_scott/manifest.jsonl`` (``source="hs"``, raw slabs with bottom
   auction-watermark guard)

Produces ``manifest.jsonl``, stratified zero-leakage ``train.jsonl`` / ``val.jsonl`` /
``test.jsonl`` splits, and ``cards/psa<g>/<id>/{front,back,tl,tr,bl,br}.jpg`` directly
compatible with ``scripts/train_convnext_ordinal_grader.py``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import shutil
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

VIEW_KEYS: tuple[str, ...] = ("front", "back", "tl", "tr", "bl", "br")
CLEAN_SOURCES: tuple[str, ...] = ("fc", "cc", "rea")
SOURCE_PRIORITY: dict[str, int] = {"fc": 0, "cc": 1, "rea": 2, "hs": 3}

# Strict whole-number grade 1..10
WHOLE_GRADE_STR_RE = re.compile(r"^(?:[1-9]|10)$")

# Brand name exception: preserve "SP Authentic" unless followed/accompanied by standalone Authentic
SP_AUTHENTIC_RE = re.compile(r"\bSP\s+Authentic\b", re.I)

# Slashed PSA qualifiers: O/C, M/K, S/T, P/D, O/F, M/C
SLASH_QUAL_RE = re.compile(r"(?<![A-Za-z])(?:O/C|M/K|S/T|P/D|O/F|M/C)(?![A-Za-z])", re.I)

# Parenthesized PSA qualifiers: (OC), (MK), (ST), (PD), (OF), (MC), (Q), including slashed inside parens
PAREN_QUAL_RE = re.compile(r"\(\s*(?:O/?C|M/?K|S/?T|P/?D|O/?F|M/?C|Q)\s*\)", re.I)

# Qualifier immediately attached to or following a PSA grade (e.g. "PSA 8 OC", "PSA 8ST", "PSA NM-MT 8 OF")
PSA_GRADE_QUAL_RE = re.compile(
    r"\bPSA\s+(?:(?:POOR|PR|GOOD|GD|VG[-/]?EX|VGEX|VG|EX[-/]?MT|EXMT|EX|"
    r"NM[-/]?MT|NMMT|NM|MINT|MT|GEM[\s-]?MINT|GEM[\s-]?MT|GEM)\s+)?"
    r"(?:10|[1-9])(?:\s*[- ]\s*|\s*)(?:OC|MK|ST|PD|OF|MC|Q)\b",
    re.I,
)

# Standalone uppercase qualifier tokens that never collide with normal English ("of", "St.")
UPPER_QUAL_RE = re.compile(r"\b(?:OC|MK|PD|MC)\b")

# Extra grade_text-only qualifier check (where ST/OF/Q are unambiguous)
GRADE_TEXT_QUAL_RE = re.compile(r"\b(?:OC|MK|ST|PD|OF|MC|Q)\b", re.I)

# Auth / altered / trimmed / auto / PSA-DNA disqualifiers
BAD_SLAB_WORDS_RE = re.compile(
    r"\b(?:AUTH|AUTHENTIC|ALTERED|TRIMMED|AUTO|AUTOS|AUTOGRAPH|AUTOGRAPHED|AUTOGRAPHS|"
    r"PSA\s*/\s*DNA|PSA-DNA|PSADNA)\b",
    re.I,
)

YEAR_IN_TEXT_RE = re.compile(r"\b(18[89]\d|19\d\d|20[0-2]\d|2030)\b")
PRE1975_BASEBALL_BRAND_RE = re.compile(r"\b(?:topps|bowman|goudey|t206|play\s*ball|leaf)\b", re.I)

# Canonical sport normalization for explicit category/sport fields
SPORT_ALIASES: dict[str, str] = {
    "baseball": "Baseball",
    "mlb": "Baseball",
    "basketball": "Basketball",
    "nba": "Basketball",
    "wnba": "Basketball",
    "football": "Football",
    "nfl": "Football",
    "hockey": "Hockey",
    "nhl": "Hockey",
    "soccer": "Soccer",
    "futbol": "Soccer",
    "golf": "Golf",
    "pga": "Golf",
    "boxing": "Boxing & MMA",
    "mma": "Boxing & MMA",
    "ufc": "Boxing & MMA",
    "boxing & mma": "Boxing & MMA",
    "boxing and mma": "Boxing & MMA",
    "boxing/mma": "Boxing & MMA",
    "wrestling": "Boxing & MMA",
    "racing": "Racing",
    "nascar": "Racing",
    "formula 1": "Racing",
    "f1": "Racing",
    "motorsports": "Racing",
    "tennis": "Tennis",
}

# Explicit sport keyword patterns (checked first so e.g. "1979 O-Pee-Chee Baseball" -> Baseball)
EXPLICIT_SPORT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Baseball", re.compile(r"\b(?:baseball|mlb)\b", re.I)),
    ("Basketball", re.compile(r"\b(?:basketball|nba|wnba|aba)\b", re.I)),
    ("Football", re.compile(r"\b(?:football|nfl|afl|heisman|super\s+bowl)\b", re.I)),
    ("Hockey", re.compile(r"\b(?:hockey|nhl|wha|stanley\s+cup)\b", re.I)),
    ("Soccer", re.compile(r"\b(?:soccer|fifa|uefa|premier\s+league|champions\s+league|world\s+cup|mls)\b", re.I)),
    ("Golf", re.compile(r"\b(?:golf|pga|lpga)\b", re.I)),
    ("Boxing & MMA", re.compile(r"\b(?:boxing|boxer|mma|ufc|bellator|heavyweight|wrestling|wwe|wwf)\b", re.I)),
    ("Racing", re.compile(r"\b(?:racing|nascar|formula\s*1|f1|indycar|indy\s*500)\b", re.I)),
    ("Tennis", re.compile(r"\b(?:tennis|wimbledon|atp|wta)\b", re.I)),
)

# Secondary league/brand/player/team heuristics when explicit sport word is absent
HEURISTIC_SPORT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Basketball",
        re.compile(
            r"\b(?:hoops|skybox|michael\s+jordan|kobe\s+bryant|lebron\s+james|"
            r"wilt\s+chamberlain|bill\s+russell|kareem\s+abdul|magic\s+johnson|"
            r"larry\s+bird|julius\s+erving|pete\s+maravich|oscar\s+robertson|"
            r"jerry\s+west|elgin\s+baylor|george\s+mikan|shaquille\s+o'?neal|"
            r"stephen\s+curry|luka\s+doncic|victor\s+wembanyama|kevin\s+durant|"
            r"giannis\s+antetokounmpo|celtics|lakers|bulls|knicks|warriors|76ers|"
            r"pistons|spurs|nuggets|bucks|cavaliers|mavericks|rockets|suns|pacers|"
            r"trail\s*blazers|raptors|clippers|pelicans|grizzlies|timberwolves|thunder)\b",
            re.I,
        ),
    ),
    (
        "Football",
        re.compile(
            r"\b(?:quarterback|running\s+back|wide\s+receiver|tom\s+brady|"
            r"patrick\s+mahomes|joe\s+montana|jerry\s+rice|walter\s+payton|"
            r"jim\s+brown|johnny\s+unitas|barry\s+sanders|emmitt\s+smith|"
            r"dan\s+marino|john\s+elway|peyton\s+manning|joe\s+namath|bart\s+starr|"
            r"brett\s+favre|lawrence\s+taylor|bronko\s+nagurski|sammy\s+baugh|"
            r"otto\s+graham|gale\s+sayers|dick\s+butkus|roger\s+staubach|"
            r"terry\s+bradshaw|franco\s+harris|aaron\s+rodgers|josh\s+allen|"
            r"lamar\s+jackson|joe\s+burrow|justin\s+herbert|cowboys|packers|"
            r"steelers|49ers|bears|patriots|chiefs|eagles|dolphins|raiders|"
            r"broncos|vikings|seahawks|ravens|bengals|bills|chargers|colts|"
            r"saints|falcons|panthers|buccaneers|jaguars|texans|titans|browns|"
            r"redskins|commanders)\b",
            re.I,
        ),
    ),
    (
        "Hockey",
        re.compile(
            r"\b(?:o-?pee-?chee|parkhurst|wayne\s+gretzky|gordie\s+howe|bobby\s+orr|"
            r"mario\s+lemieux|connor\s+mcdavid|sidney\s+crosby|alex\s+ovechkin|"
            r"patrick\s+roy|maurice\s+richard|jean\s+beliveau|bobby\s+hull|"
            r"stan\s+mikita|terry\s+sawchuk|jacques\s+plante|guy\s+lafleur|"
            r"ken\s+dryden|mark\s+messier|steve\s+yzerman|auston\s+matthews|"
            r"connor\s+bedard|young\s+guns|maple\s+leafs|canadiens|bruins|"
            r"blackhawks|red\s+wings|oilers|penguins|flyers|avalanche|capitals|"
            r"lightning|flames|canucks|sabres|islanders|devils|sharks|nordiques|"
            r"whalers|north\s+stars)\b",
            re.I,
        ),
    ),
    (
        "Soccer",
        re.compile(
            r"\b(?:lionel\s+messi|cristiano\s+ronaldo|pel[eé]|maradona|mbapp[eé]|"
            r"haaland|neymar|david\s+beckham|lamine\s+yamal|jude\s+bellingham|"
            r"manchester\s+united|real\s+madrid|barcelona|liverpool|arsenal|"
            r"chelsea|juventus|bayern\s+munich|la\s+liga|bundesliga|serie\s+a)\b",
            re.I,
        ),
    ),
    (
        "Golf",
        re.compile(
            r"\b(?:tiger\s+woods|jack\s+nicklaus|arnold\s+palmer|ben\s+hogan|"
            r"bobby\s+jones|sam\s+snead|gary\s+player|rory\s+mcilroy|scottie\s+scheffler)\b",
            re.I,
        ),
    ),
    (
        "Boxing & MMA",
        re.compile(
            r"\b(?:muhammad\s+ali|cassius\s+clay|mike\s+tyson|joe\s+louis|"
            r"jack\s+dempsey|jack\s+johnson|sugar\s+ray|rocky\s+marciano|"
            r"joe\s+frazier|george\s+foreman|floyd\s+mayweather|manny\s+pacquiao|"
            r"conor\s+mcgregor|khabib|jon\s+jones|t218|t220)\b",
            re.I,
        ),
    ),
    (
        "Racing",
        re.compile(
            r"\b(?:dale\s+earnhardt|richard\s+petty|jeff\s+gordon|lewis\s+hamilton|"
            r"max\s+verstappen|ayrton\s+senna|michael\s+schumacher|charles\s+leclerc)\b",
            re.I,
        ),
    ),
    (
        "Tennis",
        re.compile(
            r"\b(?:roger\s+federer|rafael\s+nadal|novak\s+djokovic|serena\s+williams|"
            r"venus\s+williams|carlos\s+alcaraz|pete\s+sampras|andre\s+agassi|"
            r"john\s+mcenroe|bjorn\s+borg|martina\s+navratilova|billie\s+jean\s+king|"
            r"steffi\s+graf)\b",
            re.I,
        ),
    ),
    (
        "Baseball",
        re.compile(
            r"\b(?:world\s+series|babe\s+ruth|mickey\s+mantle|ty\s+cobb|honus\s+wagner|"
            r"lou\s+gehrig|ted\s+williams|joe\s+dimaggio|jackie\s+robinson|willie\s+mays|"
            r"hank\s+aaron|roberto\s+clemente|sandy\s+koufax|nolan\s+ryan|pete\s+rose|"
            r"stan\s+musial|cy\s+young|walter\s+johnson|christy\s+mathewson|"
            r"shoeless\s+joe|jimmie\s+foxx|bob\s+gibson|tom\s+seaver|johnny\s+bench|"
            r"mike\s+schmidt|george\s+brett|rickey\s+henderson|cal\s+ripken|"
            r"ken\s+griffey|derek\s+jeter|mike\s+trout|shohei\s+ohtani|aaron\s+judge|"
            r"juan\s+soto|ronald\s+acuna|albert\s+pujols|ichiro|greg\s+maddux|"
            r"pedro\s+martinez|randy\s+johnson|mariano\s+rivera|yankees|dodgers|"
            r"red\s+sox|white\s+sox|cubs|mets|phillies|pirates|braves|astros|padres|"
            r"mariners|orioles|tigers|indians|guardians|twins|royals|brewers|angels|"
            r"athletics|reds|expos|blue\s+jays|marlins|rockies|diamondbacks|rays|"
            r"nationals|t206|t205|t202|e90|e92|cracker\s+jack|goudey|play\s*ball|"
            r"diamond\s+stars|allen\s*&\s*ginter)\b",
            re.I,
        ),
    ),
)


@dataclass(frozen=True)
class CardCandidate:
    cid: str
    source: str
    psa_cert: str
    grade: int
    sport: str
    year: int
    item_name: str
    front_path: Path
    back_path: Path
    precropped_paths: dict[str, Path] | None = None
    resolution_hint: int = 0


def parse_whole_grade(raw: Any) -> int | None:
    """Accept only clean whole-number PSA grades 1..10 (int or clean integer string)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 10 else None
    if isinstance(raw, str):
        s = raw.strip()
        if WHOLE_GRADE_STR_RE.fullmatch(s):
            return int(s)
        return None
    return None


def has_disqualifying_text(text: str) -> bool:
    """Return True if title/item_name contains PSA qualifiers, AUTH/ALTERED/TRIMMED, or AUTO/PSA-DNA.

    Preserves the ``SP Authentic`` brand name unless accompanied by another standalone
    ``Authentic``/``AUTH`` token or another disqualifier.
    """
    if not text:
        return False
    # Remove only the "SP Authentic" brand phrase before checking AUTH/AUTHENTIC
    cleaned = SP_AUTHENTIC_RE.sub(" ", text)
    if SLASH_QUAL_RE.search(cleaned):
        return True
    if PAREN_QUAL_RE.search(cleaned):
        return True
    if PSA_GRADE_QUAL_RE.search(cleaned):
        return True
    if UPPER_QUAL_RE.search(cleaned):
        return True
    if BAD_SLAB_WORDS_RE.search(cleaned):
        return True
    return False


def has_disqualifying_grade_text(grade_text: str) -> bool:
    """Return True if a slab's grade_text string contains a qualifier or half-grade."""
    if not grade_text:
        return False
    if has_disqualifying_text(grade_text):
        return True
    if GRADE_TEXT_QUAL_RE.search(grade_text):
        return True
    if re.search(r"\b\d+\.5\b", grade_text):
        return True
    return False


def normalize_cert(raw: Any) -> str:
    """Normalize a PSA cert string; returns empty string when absent/placeholder."""
    s = str(raw or "").strip()
    if not s or s.lower() in {"none", "null", "n/a", "na", "0"}:
        return ""
    return s


def parse_year(raw_year: Any, title: str = "") -> int:
    """Parse card year in [1880, 2030] from explicit field or title; returns 0 if unknown."""
    if raw_year is not None and not isinstance(raw_year, bool):
        s = str(raw_year).strip()
        if s.isdigit():
            y = int(s)
            if 1880 <= y <= 2030:
                return y
        m = YEAR_IN_TEXT_RE.search(s)
        if m:
            return int(m.group(1))
    if title:
        m = YEAR_IN_TEXT_RE.search(title)
        if m:
            return int(m.group(1))
    return 0


def infer_sport(raw_sport: Any, title: str, year: int = 0) -> str:
    """Infer canonical sport from category/sport field if present, else from card title."""
    s = str(raw_sport or "").strip()
    if s and s.lower() not in {"sports", "sport", "unknown", "other", "misc", "miscellaneous", "none"}:
        alias = SPORT_ALIASES.get(s.lower())
        return alias if alias is not None else s

    for sport_name, pat in EXPLICIT_SPORT_PATTERNS:
        if pat.search(title):
            return sport_name

    for sport_name, pat in HEURISTIC_SPORT_PATTERNS:
        if pat.search(title):
            return sport_name

    eff_year = year if 1880 <= year <= 2030 else parse_year(None, title)
    if 1880 <= eff_year < 1975 and PRE1975_BASEBALL_BRAND_RE.search(title):
        return "Baseball"

    return "Sports"


def make_cid(source: str, raw_id: str) -> str:
    """Create a filesystem-safe, source-scoped card ID."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_id.strip()).strip("._")
    if not safe:
        safe = "card"
    prefix = f"{source}_"
    return safe if safe.startswith(prefix) else f"{prefix}{safe}"


def _size_pair_area(pair: Any) -> int:
    if isinstance(pair, (list, tuple)) and len(pair) == 2:
        try:
            w, h = int(pair[0]), int(pair[1])
            return max(0, w * h)
        except (TypeError, ValueError):
            return 0
    return 0


def _front_pixel_area(cand: CardCandidate) -> int:
    """Return front image area in pixels (using manifest hint if present, else PIL header)."""
    if cand.resolution_hint > 0:
        return cand.resolution_hint
    try:
        with Image.open(cand.front_path) as im:
            w, h = im.size
        return int(w) * int(h)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Slab-cropping geometry (matching build_all_sports_psa_dataset.py + H&S guard)
# ---------------------------------------------------------------------------


def trim_uniform_margin(rgb: np.ndarray) -> np.ndarray:
    """Trim pure-white or pure-black studio margin ONLY (never trims inside the slab)."""
    h, w = rgb.shape[:2]
    if h < 6 or w < 6:
        return rgb
    corners = np.array([rgb[2, 2], rgb[2, -3], rgb[-3, 2], rgb[-3, -3]], dtype=np.float32)
    if np.std(corners, axis=0).max() > 15:
        return rgb
    bg = np.median(corners, axis=0)
    if not (bg.min() > 235 or bg.max() < 15):
        return rgb
    dist = np.abs(rgb.astype(np.float32) - bg[None, None, :]).max(axis=2)
    ys = np.where((dist > 20).any(axis=1))[0]
    xs = np.where((dist > 20).any(axis=0))[0]
    if ys.size < h * 0.4 or xs.size < w * 0.4:
        return rgb
    return rgb[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1]


def _red_strip_score(strip: np.ndarray) -> float:
    s = strip.astype(np.int16)
    r, g, b = s[..., 0], s[..., 1], s[..., 2]
    return float(((r > 120) & (r - g > 50) & (r - b > 50)).mean())


def _find_front_red_bottom(rgb: np.ndarray) -> float | None:
    h, w = rgb.shape[:2]
    mid = rgb[: int(h * 0.25), w // 4 : (3 * w) // 4].astype(np.int16)
    if mid.size == 0:
        return None
    r, g, b = mid[..., 0], mid[..., 1], mid[..., 2]
    rows = np.flatnonzero(((r > 110) & (r - g > 45) & (r - b > 45)).mean(axis=1) >= 0.45)
    if rows.size == 0:
        return None
    first = int(rows[0])
    cands = rows[(rows >= first + int(h * 0.08)) & (rows <= first + int(h * 0.22))]
    return float(cands[-1]) / h if cands.size else None


def crop_psa_pair(
    front_im: Image.Image,
    back_im: Image.Image,
    *,
    hs_watermark_guard: bool = False,
) -> tuple[Image.Image | None, Image.Image | None, str]:
    """Crop the physical card out of front & back PSA slab scans with zero label leakage.

    When ``hs_watermark_guard=True`` (for Huggins & Scott scans), trims the bottom watermark
    zone off ``front`` (``y1_frac = 0.895`` for portrait, bottom 5% of cropped ``f_card`` for
    landscape) so the white ``"Huggins and Scott Auctions"`` stamp never leaks into the
    cropped front or ``bl``/``br`` corner loupes.
    """
    f_rgb = trim_uniform_margin(np.asarray(ImageOps.exif_transpose(front_im).convert("RGB")))
    b_rgb = trim_uniform_margin(np.asarray(ImageOps.exif_transpose(back_im).convert("RGB")))
    fh, fw = f_rgb.shape[:2]
    bh, bw = b_rgb.shape[:2]

    f_ar = min(fw, fh) / max(fw, fh)
    b_ar = min(bw, bh) / max(bw, bh)
    if not (0.53 <= f_ar <= 0.66 and 0.53 <= b_ar <= 0.66):
        return None, None, f"non_standard_ar({f_ar:.2f},{b_ar:.2f})"
    if (fw > fh) != (bw > bh):
        return None, None, "orient_mismatch"

    if fw > fh:
        # Landscape slab: front flip is on left or right; back flip is on the exact opposite side
        left_r = _red_strip_score(f_rgb[:, : int(fw * 0.22)])
        right_r = _red_strip_score(f_rgb[:, int(fw * 0.78) :])
        flip_on_right = right_r >= left_r
        if flip_on_right:
            f_card = f_rgb[int(fh * 0.095) : int(fh * 0.905), int(fw * 0.065) : int(fw * 0.750)]
            b_card = b_rgb[int(bh * 0.095) : int(bh * 0.905), int(bw * 0.250) : int(bw * 0.935)]
        else:
            f_card = f_rgb[int(fh * 0.095) : int(fh * 0.905), int(fw * 0.250) : int(fw * 0.935)]
            b_card = b_rgb[int(bh * 0.095) : int(bh * 0.905), int(bw * 0.065) : int(bw * 0.750)]
        if hs_watermark_guard:
            f_card = f_card[: max(1, int(f_card.shape[0] * 0.95)), :]
        orient = f"landscape(right={flip_on_right})"
    else:
        # Portrait slab: PSA red flip ends ~19.2%, inner black card well begins ~25.2%
        red_bot = _find_front_red_bottom(f_rgb)
        y0_frac = max(0.250, (red_bot + 0.045) if red_bot is not None else 0.250)
        if y0_frac > 0.30:
            return None, None, f"suspicious_red_bot({red_bot:.3f})"
        f_y1_frac = 0.895 if hs_watermark_guard else 0.935
        f_card = f_rgb[int(fh * y0_frac) : int(fh * f_y1_frac), int(fw * 0.095) : int(fw * 0.905)]
        b_card = b_rgb[int(bh * y0_frac) : int(bh * 0.935), int(bw * 0.095) : int(bw * 0.905)]
        orient = f"portrait(y0={y0_frac:.3f})"

    return Image.fromarray(f_card), Image.fromarray(b_card), orient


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


# ---------------------------------------------------------------------------
# Source loading, cleaning, deduplication, and balanced selection
# ---------------------------------------------------------------------------


def _iter_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def load_all_candidates(
    datasets_root: Path,
    sources: set[str] | None = None,
) -> tuple[list[CardCandidate], Counter[str]]:
    """Load and clean front+back PSA 1-10 candidates from selected local sources."""
    candidates: list[CardCandidate] = []
    stats: Counter[str] = Counter()

    # 1. Fanatics Collect (source="fc", raw slabs)
    if sources is None or "fc" in sources:
        fc_root = datasets_root / "fanatics_collect"
        for row in _iter_jsonl(fc_root / "manifest.jsonl"):
            grade = parse_whole_grade(row.get("grade"))
            if grade is None:
                stats["fc:skip_grade"] += 1
                continue
            title = str(row.get("title") or "").strip()
            if has_disqualifying_text(title):
                stats["fc:skip_qualifier"] += 1
                continue
            front_info = row.get("front")
            back_info = row.get("back")
            if not isinstance(front_info, dict) or not isinstance(back_info, dict):
                stats["fc:skip_missing_images"] += 1
                continue
            f_rel = front_info.get("path")
            b_rel = back_info.get("path")
            if not f_rel or not b_rel:
                stats["fc:skip_missing_images"] += 1
                continue
            f_path = fc_root / str(f_rel)
            b_path = fc_root / str(b_rel)
            if not f_path.is_file() or not b_path.is_file():
                stats["fc:skip_missing_files"] += 1
                continue
            raw_id = str(row.get("id") or row.get("key") or "").strip()
            if not raw_id:
                stats["fc:skip_no_id"] += 1
                continue
            year = parse_year(row.get("year"), title)
            sport = infer_sport(row.get("category"), title, year)
            res_hint = int(front_info.get("width") or 0) * int(front_info.get("height") or 0)
            candidates.append(
                CardCandidate(
                    cid=make_cid("fc", raw_id),
                    source="fc",
                    psa_cert=normalize_cert(row.get("psa_cert")),
                    grade=grade,
                    sport=sport,
                    year=year,
                    item_name=title,
                    front_path=f_path,
                    back_path=b_path,
                    precropped_paths=None,
                    resolution_hint=res_hint,
                )
            )
            stats["fc:loaded"] += 1

    # 2. Collector Crypt all_sports_psa (source="cc", already cropped 6-view)
    if sources is None or "cc" in sources:
        cc_root = datasets_root / "all_sports_psa"
        for row in _iter_jsonl(cc_root / "manifest.jsonl"):
            grade = parse_whole_grade(row.get("grade"))
            if grade is None:
                stats["cc:skip_grade"] += 1
                continue
            item_name = str(row.get("item_name") or row.get("title") or "").strip()
            grade_text = str(row.get("grade_text") or "").strip()
            if has_disqualifying_text(item_name) or has_disqualifying_grade_text(grade_text):
                stats["cc:skip_qualifier"] += 1
                continue
            paths = row.get("paths")
            if not isinstance(paths, dict):
                stats["cc:skip_missing_images"] += 1
                continue
            view_paths: dict[str, Path] = {}
            missing = False
            for k in VIEW_KEYS:
                rel = paths.get(k)
                if not rel:
                    missing = True
                    break
                p = cc_root / str(rel)
                if not p.is_file():
                    missing = True
                    break
                view_paths[k] = p
            if missing:
                stats["cc:skip_missing_files"] += 1
                continue
            raw_id = str(row.get("id") or "").strip()
            if not raw_id:
                stats["cc:skip_no_id"] += 1
                continue
            year = parse_year(row.get("year"), item_name)
            sport = infer_sport(row.get("sport") or row.get("category"), item_name, year)
            res_hint = (
                _size_pair_area(row.get("orig_front_size"))
                or _size_pair_area(row.get("crop_front_size"))
                or _size_pair_area(row.get("saved_front_size"))
            )
            candidates.append(
                CardCandidate(
                    cid=make_cid("cc", raw_id),
                    source="cc",
                    psa_cert=normalize_cert(row.get("psa_cert")),
                    grade=grade,
                    sport=sport,
                    year=year,
                    item_name=item_name,
                    front_path=view_paths["front"],
                    back_path=view_paths["back"],
                    precropped_paths=view_paths,
                    resolution_hint=res_hint,
                )
            )
            stats["cc:loaded"] += 1

    # 3 & 4. External auction archives: REA (source="rea") and Huggins & Scott (source="hs")
    for source_code, rel_subdir in (("rea", Path("external") / "rea"), ("hs", Path("external") / "huggins_and_scott")):
        if sources is not None and source_code not in sources:
            continue
        ext_root = datasets_root / rel_subdir
        for row in _iter_jsonl(ext_root / "manifest.jsonl"):
            grade = parse_whole_grade(row.get("grade"))
            if grade is None:
                stats[f"{source_code}:skip_grade"] += 1
                continue
            title = str(row.get("title") or row.get("item_name") or "").strip()
            if has_disqualifying_text(title):
                stats[f"{source_code}:skip_qualifier"] += 1
                continue
            paths = row.get("paths")
            if not isinstance(paths, dict):
                stats[f"{source_code}:skip_missing_images"] += 1
                continue
            f_rel = paths.get("front")
            b_rel = paths.get("back")
            if not f_rel or not b_rel:
                stats[f"{source_code}:skip_missing_images"] += 1
                continue
            f_path = ext_root / str(f_rel)
            b_path = ext_root / str(b_rel)
            if not f_path.is_file() or not b_path.is_file():
                stats[f"{source_code}:skip_missing_files"] += 1
                continue
            raw_id = str(row.get("id") or "").strip()
            if not raw_id:
                stats[f"{source_code}:skip_no_id"] += 1
                continue
            year = parse_year(row.get("year"), title)
            sport = infer_sport(row.get("sport") or row.get("category"), title, year)
            res_hint = _size_pair_area(row.get("front_size"))
            candidates.append(
                CardCandidate(
                    cid=make_cid(source_code, raw_id),
                    source=source_code,
                    psa_cert=normalize_cert(row.get("psa_cert")),
                    grade=grade,
                    sport=sport,
                    year=year,
                    item_name=title,
                    front_path=f_path,
                    back_path=b_path,
                    precropped_paths=None,
                    resolution_hint=res_hint,
                )
            )
            stats[f"{source_code}:loaded"] += 1

    return candidates, stats


def _is_better_candidate(new: CardCandidate, cur: CardCandidate) -> bool:
    """Return True if ``new`` beats ``cur`` under priority fc > cc > rea > hs, then higher resolution."""
    new_prio = SOURCE_PRIORITY.get(new.source, 99)
    cur_prio = SOURCE_PRIORITY.get(cur.source, 99)
    if new_prio != cur_prio:
        return new_prio < cur_prio
    return _front_pixel_area(new) > _front_pixel_area(cur)


def deduplicate_candidates(candidates: Sequence[CardCandidate]) -> tuple[list[CardCandidate], int]:
    """Deduplicate by ``cid`` and exact non-empty ``psa_cert`` (priority fc > cc > rea > hs, highest res)."""
    # Step 1: dedup duplicate cid entries within the same source
    by_cid: dict[str, CardCandidate] = {}
    dropped = 0
    for cand in candidates:
        existing = by_cid.get(cand.cid)
        if existing is None:
            by_cid[cand.cid] = cand
        else:
            dropped += 1
            if _is_better_candidate(cand, existing):
                by_cid[cand.cid] = cand

    # Step 2: dedup exact non-empty psa_cert across sources
    by_cert: dict[str, CardCandidate] = {}
    no_cert: list[CardCandidate] = []
    for cand in by_cid.values():
        if not cand.psa_cert:
            no_cert.append(cand)
            continue
        existing = by_cert.get(cand.psa_cert)
        if existing is None:
            by_cert[cand.psa_cert] = cand
        else:
            dropped += 1
            if _is_better_candidate(cand, existing):
                by_cert[cand.psa_cert] = cand

    deduped = list(by_cert.values()) + no_cert
    return deduped, dropped


def select_balanced_candidates(
    candidates: Sequence[CardCandidate],
    *,
    max_per_grade: int = 1100,
    oversample_factor: float = 1.20,
    seed: int = 42,
    mix_hs: bool = False,
) -> list[CardCandidate]:
    """Select balanced per-grade candidates prioritizing clean sources (fc, cc, rea) over hs.

    Within each grade 1..10:
    - Shuffles each pool source bucket with ``seed`` and interleaves round-robin across
      available sources for maximum source diversity. When ``mix_hs`` is True, ``hs`` joins
      that equal round-robin pool directly instead of acting as a fallback filler.
    - When ``max_per_grade <= 0``, no upper cap is applied.
    """
    rng = random.Random(seed)
    by_grade_source: dict[int, dict[str, list[CardCandidate]]] = defaultdict(lambda: defaultdict(list))
    for cand in candidates:
        by_grade_source[cand.grade][cand.source].append(cand)

    cap: int | None = None if max_per_grade <= 0 else max(0, int(round(max_per_grade * oversample_factor)))
    pool_sources: tuple[str, ...] = ("fc", "cc", "rea", "hs") if mix_hs else CLEAN_SOURCES
    selected: list[CardCandidate] = []

    for grade in range(1, 11):
        source_map = by_grade_source.get(grade)
        if not source_map or cap == 0:
            continue

        # Sort deterministically by cid before shuffling so input order never affects selection
        clean_buckets: dict[str, list[CardCandidate]] = {}
        for src in pool_sources:
            items = sorted(source_map.get(src, []), key=lambda c: c.cid)
            if items:
                rng.shuffle(items)
                clean_buckets[src] = items

        grade_selected: list[CardCandidate] = []
        active_clean = [src for src in pool_sources if src in clean_buckets]
        idx = {src: 0 for src in active_clean}
        while (cap is None or len(grade_selected) < cap) and active_clean:
            progressed = False
            for src in active_clean:
                if idx[src] < len(clean_buckets[src]) and (cap is None or len(grade_selected) < cap):
                    grade_selected.append(clean_buckets[src][idx[src]])
                    idx[src] += 1
                    progressed = True
            if not progressed:
                break

        # Fill any remaining capacity up to cap from Huggins & Scott when hs wasn't mixed in Phase 1
        if not mix_hs and (cap is None or len(grade_selected) < cap):
            hs_items = sorted(source_map.get("hs", []), key=lambda c: c.cid)
            if hs_items:
                rng.shuffle(hs_items)
                if cap is None:
                    grade_selected.extend(hs_items)
                else:
                    remaining = cap - len(grade_selected)
                    grade_selected.extend(hs_items[:remaining])

        selected.extend(grade_selected)

    return selected


# ---------------------------------------------------------------------------
# Card processing (cc fast-path copy/hardlink + raw slab cropping)
# ---------------------------------------------------------------------------


def copy_or_link(src: Path, dst: Path) -> None:
    """Hardlink ``src`` to ``dst`` with transparent fallback to ``shutil.copy2``."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        try:
            if os.path.samefile(src, dst):
                return
        except OSError:
            pass
        dst.unlink()
    elif dst.is_symlink():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _make_record(cand: CardCandidate) -> dict[str, Any]:
    rel_dir = f"cards/psa{cand.grade}/{cand.cid}"
    return {
        "id": cand.cid,
        "source": cand.source,
        "psa_cert": cand.psa_cert,
        "grade": cand.grade,
        "sport": cand.sport,
        "year": cand.year,
        "item_name": cand.item_name,
        "paths": {k: f"{rel_dir}/{k}.jpg" for k in VIEW_KEYS},
    }


def process_one_card(
    cand: CardCandidate,
    cards_dir: Path,
    *,
    max_side: int = 1024,
) -> tuple[str, dict[str, Any] | None, Path | None]:
    """Materialize the 6 views for one card into ``cards_dir/psa<g>/<cid>/``.

    Returns ``(status, record_or_None, card_dir_or_None)``.
    """
    card_dir = cards_dir / f"psa{cand.grade}" / cand.cid

    # Fast path for Collector Crypt: reuse the 6 already-cropped JPEGs without re-cropping
    if cand.source == "cc" and cand.precropped_paths is not None:
        try:
            for k in VIEW_KEYS:
                src = cand.precropped_paths[k]
                if not src.is_file():
                    return "cc_missing_view", None, None
            card_dir.mkdir(parents=True, exist_ok=True)
            for k in VIEW_KEYS:
                copy_or_link(cand.precropped_paths[k], card_dir / f"{k}.jpg")
        except Exception:
            shutil.rmtree(card_dir, ignore_errors=True)
            return "cc_copy_err", None, None
        return "saved", _make_record(cand), card_dir

    # Raw slab path (fc, rea, hs)
    try:
        with Image.open(cand.front_path) as f_im_raw:
            f_im_raw.load()
            front_im = f_im_raw.convert("RGB")
        with Image.open(cand.back_path) as b_im_raw:
            b_im_raw.load()
            back_im = b_im_raw.convert("RGB")
    except Exception:
        return "img_open_err", None, None

    fc, bc, orient = crop_psa_pair(
        front_im,
        back_im,
        hs_watermark_guard=(cand.source == "hs"),
    )
    if fc is None or bc is None:
        return f"skip:{orient.split('(')[0]}", None, None

    if min(fc.size) < 320 or min(bc.size) < 320:
        return "too_small", None, None

    try:
        card_dir.mkdir(parents=True, exist_ok=True)
        # Extract 4 native-resolution 320x320 corner loupes BEFORE resizing full card
        corners = extract_corner_crops(fc, frac=0.22, out_size=320)
        for k, cim in corners.items():
            cim.save(card_dir / f"{k}.jpg", format="JPEG", quality=92)

        fc_out = resize_max_side(fc, max_side)
        bc_out = resize_max_side(bc, max_side)
        fc_out.save(card_dir / "front.jpg", format="JPEG", quality=92)
        bc_out.save(card_dir / "back.jpg", format="JPEG", quality=92)
    except Exception:
        shutil.rmtree(card_dir, ignore_errors=True)
        return "save_err", None, None

    return "saved", _make_record(cand), card_dir


# ---------------------------------------------------------------------------
# Stratified zero-leakage train/val/test splits
# ---------------------------------------------------------------------------


def write_stratified_splits(manifest_path: Path, out_dir: Path, seed: int = 42) -> dict[str, int]:
    """Create leak-free stratified train (85%) / val (7.5%) / test (7.5%) splits.

    Deduplicates by non-empty ``psa_cert`` (and ``id``) so no slab can ever span splits,
    and stratifies by ``(grade, source)`` so every grade 1..10 and every source is cleanly
    represented in val and test with zero overlap.
    """
    rows = _iter_jsonl(manifest_path)

    seen_ids: set[str] = set()
    seen_certs: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for r in rows:
        cid = str(r.get("id") or "")
        cert = normalize_cert(r.get("psa_cert"))
        if cid in seen_ids:
            continue
        if cert and cert in seen_certs:
            continue
        seen_ids.add(cid)
        if cert:
            seen_certs.add(cert)
        deduped.append(r)

    rng = random.Random(seed)
    by_bucket: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in deduped:
        by_bucket[(int(r["grade"]), str(r["source"]))].append(r)

    splits: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}
    for _, items in sorted(by_bucket.items()):
        items.sort(key=lambda x: str(x.get("id") or ""))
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


# ---------------------------------------------------------------------------
# End-to-end orchestration
# ---------------------------------------------------------------------------


def build_dataset(
    datasets_root: Path,
    out_dir: Path,
    *,
    max_per_grade: int = 1100,
    oversample_factor: float = 1.20,
    workers: int = 12,
    max_side: int = 1024,
    seed: int = 42,
    sources: set[str] | None = None,
    mix_hs: bool = False,
) -> dict[str, Any]:
    """Run the full multi-source dataset build pipeline and return summary statistics."""
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    cards_dir = out_dir / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.jsonl"

    done_ids: set[str] = set()
    done_certs: set[str] = set()
    grade_saved: Counter[int] = Counter()
    source_saved: Counter[str] = Counter()

    if manifest_path.is_file():
        for r in _iter_jsonl(manifest_path):
            cid = str(r.get("id") or "")
            cert = normalize_cert(r.get("psa_cert"))
            done_ids.add(cid)
            if cert:
                done_certs.add(cert)
            grade_saved[int(r["grade"])] += 1
            source_saved[str(r.get("source") or "unknown")] += 1
        if done_ids:
            print(
                f"Resuming: {len(done_ids)} cards already saved: {dict(sorted(grade_saved.items()))}",
                flush=True,
            )

    raw_candidates, load_stats = load_all_candidates(datasets_root, sources=sources)
    deduped, dedup_dropped = deduplicate_candidates(raw_candidates)
    remaining_candidates = [
        c for c in deduped if c.cid not in done_ids and (not c.psa_cert or c.psa_cert not in done_certs)
    ]
    selected = select_balanced_candidates(
        remaining_candidates,
        max_per_grade=max_per_grade,
        oversample_factor=oversample_factor,
        seed=seed,
        mix_hs=mix_hs,
    )

    print(
        f"Loaded {len(raw_candidates)} valid raw candidates -> {len(deduped)} after cert dedup "
        f"(dropped {dedup_dropped}) -> {len(selected)} selected across grades 1-10",
        flush=True,
    )

    lock = threading.Lock()
    stats: Counter[str] = Counter()
    processed_now = 0

    def run_phase(phase_candidates: list[CardCandidate]) -> None:
        nonlocal processed_now
        if not phase_candidates:
            return

        def worker(cand: CardCandidate) -> None:
            nonlocal processed_now
            with lock:
                if (
                    cand.cid in done_ids
                    or (cand.psa_cert and cand.psa_cert in done_certs)
                    or (max_per_grade > 0 and grade_saved[cand.grade] >= max_per_grade)
                ):
                    return

            status, rec, card_dir = process_one_card(cand, cards_dir, max_side=max_side)

            with lock:
                processed_now += 1
                stats[status] += 1
                if status == "saved" and rec is not None:
                    if (
                        cand.cid not in done_ids
                        and (not cand.psa_cert or cand.psa_cert not in done_certs)
                        and (max_per_grade <= 0 or grade_saved[cand.grade] < max_per_grade)
                    ):
                        with manifest_path.open("a") as mf:
                            mf.write(json.dumps(rec) + "\n")
                        done_ids.add(cand.cid)
                        if cand.psa_cert:
                            done_certs.add(cand.psa_cert)
                        grade_saved[cand.grade] += 1
                        source_saved[cand.source] += 1
                    elif card_dir is not None:
                        shutil.rmtree(card_dir, ignore_errors=True)
                if processed_now % 200 == 0:
                    elapsed = time.time() - t0
                    rate = processed_now / max(elapsed, 0.1)
                    print(
                        f"[{processed_now:5d} proc | {sum(grade_saved.values()):5d} saved | {rate:.1f}/s] "
                        f"grades={dict(sorted(grade_saved.items()))} sources={dict(source_saved)}",
                        flush=True,
                    )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            list(ex.map(worker, phase_candidates))

    if mix_hs:
        run_phase(selected)
    else:
        # Phase 1: process all unwatermarked sources (fc, cc, rea) first
        run_phase([c for c in selected if c.source != "hs"])
        # Phase 2: fill any remaining per-grade deficit from Huggins & Scott (hs)
        run_phase([c for c in selected if c.source == "hs"])

    if not manifest_path.exists():
        manifest_path.touch()

    splits = write_stratified_splits(manifest_path, out_dir, seed=seed)
    elapsed = time.time() - t0
    print(f"\nDONE in {elapsed:.1f}s | Total saved: {sum(grade_saved.values())}", flush=True)
    print("Final per-grade counts:", dict(sorted(grade_saved.items())), flush=True)
    print("Final per-source counts:", dict(sorted(source_saved.items())), flush=True)
    print("Status breakdown:", dict(stats.most_common()), flush=True)
    print("Stratified splits written:", splits, flush=True)

    return {
        "total_saved": sum(grade_saved.values()),
        "grade_counts": dict(sorted(grade_saved.items())),
        "source_counts": dict(sorted(source_saved.items())),
        "dedup_dropped": dedup_dropped,
        "load_stats": dict(load_stats),
        "process_stats": dict(stats),
        "splits": splits,
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build balanced, zero-leakage multi-source PSA 1-10 6-view training dataset"
    )
    parser.add_argument(
        "--datasets-root",
        "--datasets_root",
        dest="datasets_root",
        type=Path,
        default=Path("~/card-grading/datasets").expanduser(),
        help="Root directory containing fanatics_collect/, all_sports_psa/, external/rea/, external/huggins_and_scott/",
    )
    parser.add_argument(
        "--out-dir",
        "--out_dir",
        dest="out_dir",
        type=Path,
        required=True,
        help="Output dataset directory",
    )
    parser.add_argument(
        "--max-per-grade",
        "--max_per_grade",
        dest="max_per_grade",
        type=int,
        default=1100,
        help="Target maximum cards saved per PSA grade 1..10",
    )
    parser.add_argument(
        "--oversample-factor",
        "--oversample_factor",
        dest="oversample_factor",
        type=float,
        default=1.20,
        help="Candidate oversampling factor per grade to absorb crop skips",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=12,
        help="Concurrent worker threads for cropping and copying",
    )
    parser.add_argument(
        "--max-side",
        "--max_side",
        dest="max_side",
        type=int,
        default=1024,
        help="Maximum side length in pixels for saved full front/back JPEGs",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for deterministic shuffling and stratified splits",
    )
    parser.add_argument(
        "--sources",
        default="",
        help="Optional comma-separated subset of sources to include (fc,cc,rea,hs; empty = all)",
    )
    parser.add_argument(
        "--mix-hs",
        "--mix_hs",
        dest="mix_hs",
        action="store_true",
        help="Mix Huggins & Scott equally into round-robin selection instead of reserving it as Phase 2 filler",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    valid_sources = {"fc", "cc", "rea", "hs"}
    sources = {s.strip().lower() for s in args.sources.split(",") if s.strip()} or None
    if sources and not sources.issubset(valid_sources):
        raise SystemExit(f"Unknown --sources value(s): {sorted(sources - valid_sources)}")
    build_dataset(
        args.datasets_root.expanduser(),
        args.out_dir.expanduser(),
        max_per_grade=args.max_per_grade,
        oversample_factor=args.oversample_factor,
        workers=args.workers,
        max_side=args.max_side,
        seed=args.seed,
        sources=sources,
        mix_hs=args.mix_hs,
    )


if __name__ == "__main__":
    main()
