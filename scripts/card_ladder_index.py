#!/usr/bin/env python3
"""Build a cross-source PSA card ladder index and same-card comparison pairs.

Scans sports PSA dataset manifests under ``--datasets-root`` (default
``~/card-grading/datasets``), normalizes card identities into
``(year, brand_subset, card_num)`` buckets verified by player/subject token
overlap, deduplicates exact ``psa_cert`` collisions across sources, and writes:

  1. ``ladder_index.json`` — qualifying cards grouped by normalized card
     identity across multiple PSA grades.
  2. ``comparison_pairs.jsonl`` — same-card ``vs_anchor`` and ``step``
     comparison pairs with deterministic leak-free ``train``/``val``/``test``
     splits grouped strictly by ``card_key``.

Pure Python 3.12 standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Source definitions
# ---------------------------------------------------------------------------

SOURCE_SPECS: tuple[tuple[str, str, str, bool], ...] = (
    # (source_code, subdir, manifest_name, already_cropped)
    ("cc", "all_sports_psa", "manifest.jsonl", True),
    ("rea", "external/rea", "manifest.jsonl", False),
    ("hs", "external/huggins_and_scott", "manifest.jsonl", False),
    ("cs", "external/clean_sweep", "manifest.jsonl", False),
    ("fc", "fanatics_collect", "manifest.jsonl", False),
)

SOURCE_PRIORITY: dict[str, int] = {
    "cc": 0,
    "fc": 1,
    "rea": 2,
    "hs": 3,
    "cs": 4,
}

# Sources whose scans carry visible auction-house watermarks (e.g., Huggins & Scott)
WATERMARKED_SOURCES: frozenset[str] = frozenset({"hs"})

# Anchor tie-break priority favoring clean, unwatermarked sources ahead of hs
ANCHOR_SOURCE_PRIORITY: dict[str, int] = {
    "fc": 0,
    "cc": 1,
    "rea": 2,
    "cs": 3,
    "hs": 4,
}

# Known vintage issues that are genuinely unnumbered (identified by player/subject)
UNNUMBERED_BRANDS: frozenset[str] = frozenset(
    {
        "t206",
        "t205",
        "t202",
        "t201",
        "t3 turkey red",
        "e121",
        "e90-1",
        "e92",
        "red heart",
        "exhibit",
    }
)

# ---------------------------------------------------------------------------
# Regexes & normalization tables
# ---------------------------------------------------------------------------

YEAR_RANGE_RE = re.compile(r"(?<!#)\b((?:18|19|20)\d{2})\s*[-/]\s*(\d{2,4})\b")
SINGLE_YEAR_RE = re.compile(r"(?<!#)\b((?:18|19|20)\d{2})\b")

CARD_NUM_RE = re.compile(
    r"(?:#|\bNo\.?\s*)([A-Za-z]{0,4}-?\d{1,4}[A-Za-z]{0,3})\b(?!\s*/\s*\d)",
    re.I,
)
CARD_NUM_BAD_PREFIX_RE = re.compile(r"(?:^|\b)(?:lot|cert|psa|pop|serial|box)\s*$", re.I)
CARD_NUM_BAD_SUFFIX_RE = re.compile(
    r"^\s*(?:draft(?:\s+pick)?|pick|overall|choice|grading|graded|slab)\b",
    re.I,
)

_PSA_GRADE_WORDS_PATTERN = (
    r"(?:POOR|PR|GOOD|GD|VG[-/]?EX|VGEX|VG|EX[-/]?MT|EXMT|EX|"
    r"NM[-/]?MT|NMMT|NM|MINT|MT|GEM[\s-]?MINT|GEM[\s-]?MT|GEM)"
)

PSA_GRADE_PHRASE_RE = re.compile(
    rf"\bPSA\s+(?:{_PSA_GRADE_WORDS_PATTERN}\s+)?"
    r"\d{1,2}(?:\.\d)?(?:\s*\([A-Z]{2}\))?"
    rf"(?:\s+{_PSA_GRADE_WORDS_PATTERN})?\b",
    re.I,
)

# PSA qualifier / non-numeric / altered tags to reject on ingestion
PSA_QUALIFIER_RE = re.compile(
    r"(?:"
    # Slashed PSA qualifiers: O/C, M/K, S/T, P/D, O/F, M/C (bare or parenthesized)
    r"(?<![A-Za-z])(?:O/C|M/K|S/T|P/D|O/F|M/C)(?![A-Za-z])"
    r"|"
    # Parenthesized or bracketed standard qualifiers: (OC), (MK), (ST), (PD), (OF), (MC), (Q)
    r"\(\s*(?:OC|MK|ST|PD|OF|MC|Q)\s*\)|\[\s*(?:OC|MK|ST|PD|OF|MC|Q)\s*\]"
    r"|"
    # Plain qualifiers following a PSA grade: PSA 9 OC, PSA 9OC, PSA NM-MT 8 OC, etc.
    rf"\bPSA\s+(?:{_PSA_GRADE_WORDS_PATTERN}\s+)?\d{{1,2}}(?:\.\d)?"
    rf"(?:\s+{_PSA_GRADE_WORDS_PATTERN})?[\s-]*(?:OC|MK|ST|PD|OF|MC|Q)\b"
    r"|"
    # Non-numeric / altered / trimmed qualifiers (excluding "SP Authentic" brand name)
    r"\b(?:AUTH|ALTERED|TRIMMED)\b"
    r"|"
    r"(?<!\bsp\s)\bAUTHENTIC\b"
    r")",
    re.I,
)

# Ordered longest / most-specific brand+subset patterns first.
BRAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Vintage iconic issues checked early so compound titles unify cleanly
    ("sport kings", re.compile(r"\bsport\s+kings?\b", re.I)),
    ("diamond stars", re.compile(r"\bdiamond\s+stars?\b", re.I)),
    ("cracker jack", re.compile(r"\bcracker\s+jacks?\b", re.I)),
    ("red heart", re.compile(r"\bred\s+heart\b", re.I)),
    ("play ball", re.compile(r"\bplay\s*ball\b", re.I)),
    ("t206", re.compile(r"\bt-?206\b", re.I)),
    ("t205", re.compile(r"\bt-?205\b", re.I)),
    ("t202", re.compile(r"\bt-?202\b", re.I)),
    ("t201", re.compile(r"\bt-?201\b", re.I)),
    ("t3 turkey red", re.compile(r"\b(?:t-?3\s+turkey\s+red|turkey\s+red|\bt3\b)", re.I)),
    ("e121", re.compile(r"\be-?121\b", re.I)),
    ("e90-1", re.compile(r"\be-?90-?1\b", re.I)),
    ("e92", re.compile(r"\be-?92\b", re.I)),
    ("goudey", re.compile(r"\b(?:goudey|r319)\b", re.I)),
    ("national chicle", re.compile(r"\bnational\s+chicle\b", re.I)),
    ("world wide gum", re.compile(r"\b(?:world\s+wide\s+gum|v353)\b", re.I)),
    ("batter up", re.compile(r"\bbatter[\s-]+up\b", re.I)),
    ("delong", re.compile(r"\bdelong\b", re.I)),
    ("wilson franks", re.compile(r"\bwilson\s+franks\b", re.I)),
    ("berk ross", re.compile(r"\bberk\s+ross\b", re.I)),
    ("dan dee", re.compile(r"\bdan[\s-]+dee\b", re.I)),
    ("johnston cookies", re.compile(r"\bjohnston\s+cookies\b", re.I)),
    ("parkhurst", re.compile(r"\bparkhurst\b", re.I)),
    ("o-pee-chee premier", re.compile(r"\b(?:o[\s-]?pee[\s-]?chee|opc)\s+premier\b", re.I)),
    ("o-pee-chee", re.compile(r"\b(?:o[\s-]?pee[\s-]?chee|opc)\b", re.I)),
    # Topps family (specific subsets before base Topps)
    ("topps chrome sapphire", re.compile(r"\btopps\s+chrome\s+sapphire\b", re.I)),
    ("topps cosmic chrome", re.compile(r"\btopps\s+cosmic\s+chrome\b", re.I)),
    ("topps chrome update", re.compile(r"\btopps\s+chrome\s+update\b", re.I)),
    ("topps chrome", re.compile(r"\btopps\s+chrome\b", re.I)),
    ("topps traded", re.compile(r"\btopps\s+traded\b", re.I)),
    ("topps tiffany", re.compile(r"\btopps\s+tiffany\b", re.I)),
    ("topps update", re.compile(r"\btopps\s+update\b", re.I)),
    ("topps heritage", re.compile(r"\btopps\s+heritage\b", re.I)),
    ("topps archives", re.compile(r"\btopps\s+archives?\b", re.I)),
    ("topps gold label", re.compile(r"\btopps\s+gold\s+label\b", re.I)),
    ("topps gallery", re.compile(r"\btopps\s+gallery\b", re.I)),
    ("topps pristine", re.compile(r"\btopps\s+pristine\b", re.I)),
    ("topps tribute", re.compile(r"\btopps\s+tribute\b", re.I)),
    ("topps now", re.compile(r"\btopps\s+now\b", re.I)),
    ("allen & ginter", re.compile(r"\b(?:topps\s+)?allen\s*(?:&|and)\s*ginter\b", re.I)),
    ("stadium club", re.compile(r"\b(?:topps\s+)?stadium\s+club\b", re.I)),
    (
        "finest",
        re.compile(
            r"(?<!the\s)\b(?:topps\s+)?finest\b(?!\s+(?:known|example|graded|copy|specimen))",
            re.I,
        ),
    ),
    ("bowmans best", re.compile(r"\b(?:topps\s+)?bowman'?s\s+best\b", re.I)),
    ("topps", re.compile(r"\btopps\b", re.I)),
    # Bowman family
    ("bowman chrome draft", re.compile(r"\bbowman\s+chrome\s+draft\b", re.I)),
    ("bowman chrome", re.compile(r"\bbowman\s+chrome\b", re.I)),
    ("bowman draft", re.compile(r"\bbowman\s+draft\b", re.I)),
    ("bowman sterling", re.compile(r"\bbowman\s+sterling\b", re.I)),
    ("bowman platinum", re.compile(r"\bbowman\s+platinum\b", re.I)),
    ("bowman heritage", re.compile(r"\bbowman\s+heritage\b", re.I)),
    ("bowman", re.compile(r"\bbowman\b", re.I)),
    # Fleer family
    ("fleer sticker", re.compile(r"\bfleer\s+stickers?\b", re.I)),
    ("fleer ultra", re.compile(r"\b(?:fleer\s+)?ultra\b", re.I)),
    ("fleer metal", re.compile(r"\b(?:fleer\s+metal|metal\s+universe)\b", re.I)),
    ("fleer update", re.compile(r"\bfleer\s+update\b", re.I)),
    ("fleer glossy", re.compile(r"\bfleer\s+glossy\b", re.I)),
    ("fleer tradition", re.compile(r"\bfleer\s+tradition\b", re.I)),
    ("flair", re.compile(r"(?<!ric\s)\b(?:fleer\s+)?flair(?:\s+showcase)?\b", re.I)),
    ("fleer", re.compile(r"\bfleer\b", re.I)),
    # Skybox family
    (
        "skybox e-x",
        re.compile(r"\b(?:skybox\s+e-x(?:\s*(?:2000|2001))?|e-x\s*(?:2000|2001))\b", re.I),
    ),
    ("skybox metal", re.compile(r"\bskybox\s+metal\b", re.I)),
    ("skybox z-force", re.compile(r"\b(?:skybox\s+)?z-?force\b", re.I)),
    ("skybox premium", re.compile(r"\bskybox\s+premium\b", re.I)),
    ("skybox", re.compile(r"\bskybox\b", re.I)),
    # Upper Deck family
    ("sp authentic", re.compile(r"\b(?:upper\s+deck\s+)?sp\s+authentic\b", re.I)),
    ("spx", re.compile(r"\b(?:upper\s+deck\s+)?spx\b", re.I)),
    ("exquisite", re.compile(r"\b(?:upper\s+deck\s+)?exquisite\b", re.I)),
    ("black diamond", re.compile(r"\b(?:upper\s+deck\s+)?black\s+diamond\b", re.I)),
    ("collectors choice", re.compile(r"\b(?:upper\s+deck\s+)?collector'?s\s+choice\b", re.I)),
    ("upper deck sp", re.compile(r"\bupper\s+deck\s+sp\b", re.I)),
    ("upper deck", re.compile(r"\bupper\s+deck\b", re.I)),
    # Panini / Donruss / Score / Hoops sub-brands (before bare Panini / Donruss)
    ("optic", re.compile(r"\b(?:panini\s+)?(?:donruss\s+)?optic\b", re.I)),
    ("prizm", re.compile(r"\b(?:panini\s+)?prizm\b", re.I)),
    ("select", re.compile(r"(?<!all[- ])\b(?:panini\s+)?select\b", re.I)),
    ("mosaic", re.compile(r"\b(?:panini\s+)?mosaic\b", re.I)),
    ("hoops", re.compile(r"\b(?:panini\s+|nba\s+)?hoops\b", re.I)),
    ("national treasures", re.compile(r"\b(?:panini\s+)?national\s+treasures\b", re.I)),
    ("panini flawless", re.compile(r"\b(?:panini\s+)?flawless\b", re.I)),
    ("panini immaculate", re.compile(r"\b(?:panini\s+)?immaculate\b", re.I)),
    ("panini contenders", re.compile(r"\b(?:panini\s+)?contenders\b", re.I)),
    ("panini chronicles", re.compile(r"\b(?:panini\s+)?chronicles\b", re.I)),
    ("panini spectra", re.compile(r"\b(?:panini\s+)?spectra\b", re.I)),
    ("panini revolution", re.compile(r"\b(?:panini\s+)?revolution\b", re.I)),
    ("court kings", re.compile(r"\b(?:panini\s+)?court\s+kings\b", re.I)),
    ("panini obsidian", re.compile(r"\b(?:panini\s+)?obsidian\b", re.I)),
    ("panini prestige", re.compile(r"\b(?:panini\s+)?prestige\b", re.I)),
    ("panini absolute", re.compile(r"\b(?:panini\s+)?absolute\b", re.I)),
    ("panini certified", re.compile(r"\b(?:panini\s+)?certified\b", re.I)),
    ("donruss elite", re.compile(r"\bdonruss\s+elite\b", re.I)),
    ("donruss the rookies", re.compile(r"\bdonruss\s+the\s+rookies\b", re.I)),
    ("donruss", re.compile(r"\b(?:panini\s+)?donruss\b", re.I)),
    ("score traded", re.compile(r"\bscore\s+(?:traded|update)\b", re.I)),
    ("score", re.compile(r"(?<!box\s)(?<!high\s)\b(?:panini\s+)?score\b", re.I)),
    ("panini", re.compile(r"\bpanini\b", re.I)),
    # Other classic brands (checked after major brands to avoid team/name collisions)
    (
        "philadelphia",
        re.compile(
            r"\bphiladelphia(?:\s+gum)?\b(?!\s+(?:phillies|eagles|76ers|sixers|flyers|warriors|athletics|a's))",
            re.I,
        ),
    ),
    ("leaf", re.compile(r"(?<!maple\s)\bleaf\b", re.I)),
    ("exhibit", re.compile(r"\bexhibits?\b", re.I)),
    ("star", re.compile(r"\bstar\s+(?:co\.?|company|basketball)\b", re.I)),
    ("pro set", re.compile(r"\bpro\s+set\b", re.I)),
    ("pinnacle", re.compile(r"\bpinnacle\b", re.I)),
    ("pacific", re.compile(r"\bpacific\b", re.I)),
    ("bazooka", re.compile(r"\bbazooka\b", re.I)),
    ("kelloggs", re.compile(r"\bkellogg'?s\b", re.I)),
    ("hostess", re.compile(r"\bhostess\b", re.I)),
    ("classic", re.compile(r"\bclassic\s+(?:draft|four\s+sport|best|games)\b", re.I)),
)

# Unambiguous parallel / variant modifiers that alter card appearance
PARALLEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("superfractor", re.compile(r"\bsuperfractor\b", re.I)),
    ("xfractor", re.compile(r"\bx-?fractor\b", re.I)),
    ("gold refractor", re.compile(r"\bgold\s+refractor\b", re.I)),
    ("blue refractor", re.compile(r"\bblue\s+refractor\b", re.I)),
    ("green refractor", re.compile(r"\bgreen\s+refractor\b", re.I)),
    ("red refractor", re.compile(r"\bred\s+refractor\b", re.I)),
    ("purple refractor", re.compile(r"\bpurple\s+refractor\b", re.I)),
    ("orange refractor", re.compile(r"\borange\s+refractor\b", re.I)),
    ("pink refractor", re.compile(r"\bpink\s+refractor\b", re.I)),
    ("atomic refractor", re.compile(r"\batomic\s+refractor\b", re.I)),
    ("sepia refractor", re.compile(r"\bsepia\s+refractor\b", re.I)),
    ("refractor", re.compile(r"\brefractor\b", re.I)),
    ("silver prizm", re.compile(r"\bsilver\s+prizm\b|\bprizm\s+silver\b", re.I)),
    ("green prizm", re.compile(r"\bgreen\s+prizm\b|\bprizm\s+green\b", re.I)),
    ("red prizm", re.compile(r"\bred\s+prizm\b|\bprizm\s+red\b", re.I)),
    ("blue prizm", re.compile(r"\bblue\s+prizm\b|\bprizm\s+blue\b", re.I)),
    ("gold prizm", re.compile(r"\bgold\s+prizm\b|\bprizm\s+gold\b", re.I)),
    ("purple prizm", re.compile(r"\bpurple\s+prizm\b|\bprizm\s+purple\b", re.I)),
    ("orange prizm", re.compile(r"\borange\s+prizm\b|\bprizm\s+orange\b", re.I)),
    ("pink prizm", re.compile(r"\bpink\s+prizm\b|\bprizm\s+pink\b", re.I)),
    ("hyper prizm", re.compile(r"\bhyper\s+prizm\b|\bprizm\s+hyper\b", re.I)),
    ("disco prizm", re.compile(r"\bdisco\s+prizm\b|\bprizm\s+disco\b", re.I)),
    ("cracked ice", re.compile(r"\bcracked\s+ice\b", re.I)),
    ("fast break", re.compile(r"\bfast\s+break\b", re.I)),
    ("holo", re.compile(r"\bholo\b", re.I)),
    ("mojo", re.compile(r"\bmojo\b", re.I)),
    ("shimmer", re.compile(r"\bshimmer\b", re.I)),
    ("blank back", re.compile(r"\bblank\s+back\b", re.I)),
    ("mini", re.compile(r"\bmini\b", re.I)),
)

SPORT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("baseball", re.compile(r"\b(?:baseball|mlb)\b", re.I)),
    ("basketball", re.compile(r"\b(?:basketball|nba|wnba)\b", re.I)),
    ("football", re.compile(r"\b(?:football|nfl)\b", re.I)),
    ("hockey", re.compile(r"\b(?:hockey|nhl)\b", re.I)),
    ("soccer", re.compile(r"\b(?:soccer|fifa|mls|premier\s+league|uefa)\b", re.I)),
    ("golf", re.compile(r"\b(?:golf|pga)\b", re.I)),
    ("boxing", re.compile(r"\b(?:boxing|mma|ufc)\b", re.I)),
    ("tennis", re.compile(r"\b(?:tennis|atp|wta)\b", re.I)),
    ("racing", re.compile(r"\b(?:racing|nascar|formula\s*1|f1)\b", re.I)),
    ("wrestling", re.compile(r"\b(?:wrestling|wwe|wwf|wcw)\b", re.I)),
)

# Multi-word phrases removed before subject-token extraction so player names
# like "Cy Young", "Ray Allen", "Ryan Leaf", "Jack Lambert", "Reggie White",
# "Draymond Green", "Magic Johnson" keep their real name tokens intact.
NON_SUBJECT_PHRASES_RE = re.compile(
    r"\b(?:"
    r"hall\s+of\s+fame|young\s+guns|rated\s+rookie|rookie\s+card|all[\s-]+stars?|"
    r"high\s+number|low\s+number|short\s+print|world\s+series|super\s+bowl|"
    r"stanley\s+cup|first\s+bowman|1st\s+bowman|finest\s+known|one\s+of\s+the\s+finest|"
    r"sweet\s+caporal|old\s+mill|polar\s+bear|american\s+beauty|american\s+caramel|"
    r"el\s+principe\s+de\s+gales|broad\s+leaf|carolina\s+brights|"
    r"white\s+border|gold\s+border|red\s+portrait|green\s+portrait|blue\s+back|red\s+back|"
    r"bat\s+off\s+shoulder|bat\s+on\s+shoulder|hands\s+at\s+chest|hands\s+on\s+knees|"
    r"eye\s+appeal|pack\s+fresh|draft\s+pick|silver\s+slugger|gold\s+glove|"
    r"white\s+sox|red\s+sox|blue\s+jays|green\s+bay|orlando\s+magic|maple\s+leafs|"
    r"new\s+york|los\s+angeles|san\s+francisco|san\s+diego|san\s+antonio|san\s+jose|"
    r"st\.?\s+louis|kansas\s+city|tampa\s+bay|las\s+vegas|new\s+orleans|oklahoma\s+city|"
    r"golden\s+state"
    r")\b",
    re.I,
)

GENERIC_STOPWORDS: frozenset[str] = frozenset(
    {
        # Sports / leagues
        "baseball", "basketball", "football", "hockey", "soccer", "golf",
        "boxing", "tennis", "racing", "wrestling", "sports", "sport",
        "mlb", "nba", "nfl", "nhl", "ncaa", "mls", "ufc", "wwe", "wnba", "usa",
        # Card & grading jargon
        "card", "cards", "rookie", "rc", "hof", "mvp", "sp", "ssp", "var",
        "variation", "error", "err", "corrected", "cor", "high", "low",
        "number", "numbers", "series", "short", "print", "base", "insert",
        "parallel", "refractor", "xfractor", "superfractor", "prizm", "holo",
        "chrome", "traded", "update", "sticker", "stickers", "mini", "tiffany",
        "glossy", "foil", "auto", "autograph", "autographed", "signed",
        "patch", "relic", "jersey", "mem", "memorabilia", "numbered", "serial",
        "pop", "none", "higher", "rare", "vintage", "classic", "edition",
        "limited", "first", "1st", "2nd", "3rd", "year", "psa", "mint", "gem",
        "nm", "mt", "ex", "vg", "good", "gd", "poor", "pr", "nmmt", "exmt",
        "vgex", "graded", "slab", "vault", "pwcc", "centered", "centering",
        "clean", "nice", "beautiful", "superb", "stunning", "fresh", "pack",
        "authentic", "auth", "prospect", "prospects", "premier", "showcase",
        "ultra", "universe", "legacy", "debut", "record", "breaker", "action",
        "in", "the", "of", "and", "for", "with", "on", "at", "by", "to", "from",
        "no", "vs", "jr", "sr", "ii", "iii", "iv", "mr", "dr", "co", "inc",
        "gum", "caramel", "tobacco", "cereal", "border", "back", "front",
        "blank", "hyper", "disco", "mojo", "shimmer", "sapphire", "atomic",
        "sepia", "cosmic", "portrait", "batting", "pitching", "fielding",
        "throwing", "passing", "shooting", "dunking", "pose", "type",
        # Unambiguous brand / vintage tobacco back tokens
        "topps", "bowman", "fleer", "donruss", "panini", "goudey", "parkhurst",
        "opc", "skybox", "hoops", "optic", "mosaic", "pinnacle", "pacific",
        "bazooka", "kelloggs", "hostess", "exhibit", "exhibits", "chicle",
        "delong", "spx", "t206", "t205", "t202", "t201", "e121", "e90", "e92",
        "r319", "v353", "piedmont", "sovereign", "tolstoi", "hindu", "cycle",
        "epdg", "lenox", "uzit", "drum", "factory", "subjects",
        # Generic card descriptors
        "team", "checklist", "leaders", "leader", "league", "world", "super",
        "bowl", "stanley", "cup", "champion", "champions", "championship",
        "award", "winner", "combo", "multi",
    }
)

TEAM_CITY_STOPWORDS: frozenset[str] = frozenset(
    {
        # Cities / states
        "chicago", "boston", "detroit", "cincinnati", "cleveland", "pittsburgh",
        "baltimore", "brooklyn", "milwaukee", "minnesota", "oakland", "seattle",
        "texas", "houston", "atlanta", "miami", "toronto", "montreal",
        "edmonton", "calgary", "vancouver", "winnipeg", "ottawa", "colorado",
        "denver", "dallas", "phoenix", "utah", "portland", "sacramento",
        "orlando", "charlotte", "indiana", "memphis", "washington", "buffalo",
        "carolina", "jacksonville", "tennessee", "arizona", "florida",
        "california", "anaheim", "philadelphia", "ny", "la", "sf", "kc", "stl",
        "phila",
        # MLB / NBA / NFL / NHL teams
        "yankees", "dodgers", "giants", "cubs", "sox", "braves", "cardinals",
        "tigers", "phillies", "pirates", "reds", "indians", "guardians",
        "orioles", "mets", "astros", "rangers", "mariners", "padres",
        "athletics", "twins", "royals", "angels", "brewers", "expos", "jays",
        "rockies", "marlins", "diamondbacks", "nationals", "rays", "senators",
        "bulls", "lakers", "celtics", "knicks", "heat", "spurs", "warriors",
        "sixers", "76ers", "pistons", "rockets", "mavericks", "suns", "bucks",
        "hawks", "pacers", "nets", "raptors", "nuggets", "jazz", "blazers",
        "clippers", "grizzlies", "pelicans", "hornets", "thunder", "wizards",
        "cavaliers", "timberwolves", "supersonics", "sonics",
        "cowboys", "packers", "bears", "49ers", "steelers", "patriots",
        "raiders", "chiefs", "broncos", "dolphins", "eagles", "vikings", "rams",
        "chargers", "colts", "saints", "seahawks", "ravens", "bengals",
        "browns", "bills", "jets", "lions", "falcons", "panthers", "buccaneers",
        "titans", "jaguars", "texans", "commanders", "redskins", "oilers",
        "canadiens", "bruins", "blackhawks", "penguins", "flyers", "capitals",
        "islanders", "devils", "flames", "canucks", "avalanche", "sharks",
        "ducks", "blues", "sabres", "hurricanes", "lightning", "predators",
        "coyotes", "wild", "kraken", "knights", "nordiques", "whalers",
    }
)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CardRecord:
    """Normalized record for one PSA-graded card scan from any supported source."""

    id: str
    source: str
    grade: int | float
    title: str
    psa_cert: str
    front_path: str
    back_path: str | None
    already_cropped: bool
    front_pixels: int = 0
    sport_hint: str | None = None

    @property
    def uid(self) -> tuple[str, str]:
        return (self.source, self.id)

    def to_output_dict(self) -> dict[str, Any]:
        """Serialize to the exact 8-key schema required in comparison_pairs.jsonl."""
        return {
            "id": self.id,
            "source": self.source,
            "grade": self.grade,
            "title": self.title,
            "psa_cert": self.psa_cert,
            "front_path": self.front_path,
            "back_path": self.back_path,
            "already_cropped": self.already_cropped,
        }


# ---------------------------------------------------------------------------
# Parsing & normalization helpers
# ---------------------------------------------------------------------------


def clean_title(raw: Any) -> str:
    """Decode HTML entities, normalize unicode accents/dashes, and collapse whitespace."""
    if not raw:
        return ""
    text = html.unescape(str(raw))
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'")
    return re.sub(r"\s+", " ", text).strip()


def has_psa_qualifier(title: Any) -> bool:
    """Return True if a title/item_name carries a PSA qualifier, AUTH/AUTHENTIC, ALTERED, or TRIMMED."""
    cleaned = clean_title(title)
    if not cleaned:
        return False
    return PSA_QUALIFIER_RE.search(cleaned) is not None


def normalize_grade(raw: Any, *, include_half: bool = False) -> int | float | None:
    """Parse PSA grade into int 1..10 (or float half-grade when include_half=True)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
    else:
        s = str(raw).strip()
        if not s:
            return None
        try:
            val = float(s)
        except ValueError:
            return None

    if val < 1.0 - 1e-9 or val > 10.0 + 1e-9:
        return None

    rounded = round(val)
    if abs(val - rounded) < 1e-6:
        return int(rounded)

    if include_half:
        doubled = round(val * 2.0)
        if abs(val * 2.0 - doubled) < 1e-6:
            return doubled / 2.0
    return None


def format_grade_number(val: int | float) -> int | float:
    """Return int when val is whole, else rounded float (1 decimal)."""
    rounded = round(float(val))
    if abs(float(val) - rounded) < 1e-6:
        return int(rounded)
    return round(float(val), 1)


def normalize_cert(raw: Any) -> str:
    """Normalize PSA cert string for display/storage; empty string when absent."""
    if raw is None:
        return ""
    s = str(raw).strip().lstrip("#").strip()
    if not s or s.lower() in {"none", "null", "n/a", "na", "0"}:
        return ""
    return s


def cert_dedup_key(cert: str) -> str:
    """Canonical cert key for cross-source deduplication (strips leading zeros on numeric certs)."""
    c = normalize_cert(cert)
    if not c:
        return ""
    if c.isdigit():
        return c.lstrip("0") or "0"
    return c.lower()


def extract_year(title: str) -> str | None:
    """Extract canonical issue year (normalizing single-season YYYY-YY to YYYY)."""
    for m in YEAR_RANGE_RE.finditer(title):
        start = int(m.group(1))
        if not (1880 <= start <= 2030):
            continue
        end_raw = m.group(2)
        if len(end_raw) == 2:
            century = (start // 100) * 100
            end = century + int(end_raw)
            if end < start:
                end += 100
        elif len(end_raw) == 4:
            end = int(end_raw)
        else:
            continue

        span = end - start
        if span == 1:
            # Single-season sports issue like 1986-87 Fleer or 1979-80 O-Pee-Chee -> 1986, 1979
            return str(start)
        if 2 <= span <= 5:
            # Multi-year vintage issue like 1909-11 T206
            return f"{start}-{end % 100:02d}"

    for m in SINGLE_YEAR_RE.finditer(title):
        yr = int(m.group(1))
        if 1880 <= yr <= 2030:
            return str(yr)
    return None


def _match_brand_subset(title: str) -> tuple[str | None, re.Pattern[str] | None]:
    """Match normalized brand/subset and return (brand_subset, matched_pattern)."""
    work = PSA_GRADE_PHRASE_RE.sub(" ", title)
    brand: str | None = None
    matched_pat: re.Pattern[str] | None = None
    for canonical, pat in BRAND_PATTERNS:
        if pat.search(work):
            brand = canonical
            matched_pat = pat
            break

    if brand is None:
        return None, None

    # Promote base brands when subset qualifier appears elsewhere in the title
    if brand == "topps":
        if re.search(r"\bchrome\b", work, re.I):
            brand = "topps chrome"
        elif re.search(r"\btraded\b", work, re.I):
            brand = "topps traded"
        elif re.search(r"\btiffany\b", work, re.I):
            brand = "topps tiffany"
        elif re.search(r"\bheritage\b", work, re.I):
            brand = "topps heritage"
        elif re.search(r"\bupdate\b", work, re.I):
            brand = "topps update"
    elif brand == "bowman":
        if re.search(r"\bchrome\b", work, re.I):
            brand = "bowman chrome"
        elif re.search(r"\bdraft\b", work, re.I):
            brand = "bowman draft"
    elif brand == "fleer":
        if re.search(r"\bstickers?\b", work, re.I):
            brand = "fleer sticker"
        elif re.search(r"\bglossy\b", work, re.I):
            brand = "fleer glossy"
        elif re.search(r"\bupdate\b", work, re.I):
            brand = "fleer update"

    # Append unambiguous parallel/variant tag so base cards never merge with refractors/parallels
    for parallel_name, p_pat in PARALLEL_PATTERNS:
        if p_pat.search(work):
            if parallel_name == "silver prizm" and brand == "prizm":
                return "prizm silver", matched_pat
            if parallel_name.endswith(" prizm") and brand == "prizm":
                color = parallel_name[: -len(" prizm")]
                return f"prizm {color}", matched_pat
            if parallel_name not in brand:
                return f"{brand} {parallel_name}", matched_pat
            return brand, matched_pat

    if brand in {"prizm", "select", "mosaic"} and re.search(
        r"\bsilver\b(?!\s+slugger)", work, re.I
    ):
        return f"{brand} silver", matched_pat

    return brand, matched_pat


def extract_brand_subset(title: str) -> str | None:
    """Extract normalized brand/subset string, keeping distinct subsets & parallels separate."""
    brand, _ = _match_brand_subset(title)
    return brand


def extract_card_num(title: str) -> str:
    """Extract normalized card number (lowercase, no hyphens/leading zeros), or '' if absent."""
    for m in CARD_NUM_RE.finditer(title):
        prefix = title[: m.start()]
        suffix = title[m.end() :]
        if CARD_NUM_BAD_PREFIX_RE.search(prefix):
            continue
        if CARD_NUM_BAD_SUFFIX_RE.search(suffix):
            continue
        raw = m.group(1).replace("-", "").lower()
        # Strip leading zeros before digits (e.g. "057" -> "57", "00" -> "0", "01t" -> "1t")
        norm = re.sub(r"^0+(?=\d)", "", raw)
        return norm
    return ""


def extract_sport_hint(title: str, explicit_sport: Any = None) -> str | None:
    """Return normalized sport name if clearly stated in metadata or title, else None."""
    if explicit_sport:
        low = str(explicit_sport).strip().lower()
        if low and low not in {"sports", "sport", "other", "misc", "miscellaneous", "multi-sport"}:
            for sport_name, pat in SPORT_PATTERNS:
                if pat.search(low):
                    return sport_name
    for sport_name, pat in SPORT_PATTERNS:
        if pat.search(title):
            return sport_name
    return None


def extract_subject_tokens(
    title: str,
    *,
    brand_pattern: re.Pattern[str] | None = None,
) -> set[str]:
    """Extract significant lowercase player/subject name tokens from a card title."""
    text = PSA_GRADE_PHRASE_RE.sub(" ", title)
    if brand_pattern is not None:
        text = brand_pattern.sub(" ", text, count=1)
    for _, p_pat in PARALLEL_PATTERNS:
        text = p_pat.sub(" ", text)
    text = CARD_NUM_RE.sub(" ", text)
    text = YEAR_RANGE_RE.sub(" ", text)
    text = SINGLE_YEAR_RE.sub(" ", text)
    text = NON_SUBJECT_PHRASES_RE.sub(" ", text)
    # Strip apostrophes so "O'Neal" and "ONeal" both normalize to "oneal"
    text = text.replace("'", "")
    raw_tokens = re.findall(r"[A-Za-z]{2,}", text.lower())

    strict = {t for t in raw_tokens if t not in GENERIC_STOPWORDS and t not in TEAM_CITY_STOPWORDS}
    if strict:
        return strict
    # Fallback for team cards (e.g., "1956 Topps #251 New York Yankees Team")
    return {t for t in raw_tokens if t not in GENERIC_STOPWORDS}


def parse_card_identity(
    title: str,
    explicit_sport: Any = None,
) -> tuple[str, str, str, set[str], str | None] | None:
    """Parse ``(year, brand_subset, card_num, subject_tokens, sport_hint)`` from a title.

    Returns ``None`` if year or brand_subset cannot be determined, or if a
    numbered brand has no card number, or if no subject tokens exist.
    """
    cleaned = clean_title(title)
    if not cleaned:
        return None
    year = extract_year(cleaned)
    brand_subset, matched_pat = _match_brand_subset(cleaned)
    if not year or not brand_subset:
        return None

    card_num = extract_card_num(cleaned)
    if not card_num and brand_subset not in UNNUMBERED_BRANDS:
        return None

    tokens = extract_subject_tokens(cleaned, brand_pattern=matched_pat)
    if not tokens:
        return None

    sport_hint = extract_sport_hint(cleaned, explicit_sport=explicit_sport)
    return (year, brand_subset, card_num, tokens, sport_hint)


# ---------------------------------------------------------------------------
# Manifest loading & deduplication
# ---------------------------------------------------------------------------


def _resolve_path(base_dir: Path, rel_path: Any) -> Path | None:
    if not rel_path or not isinstance(rel_path, str):
        return None
    s = rel_path.strip()
    if not s:
        return None
    p = Path(s).expanduser()
    if not p.is_absolute():
        p = base_dir / p
    return p.resolve()


def _pixels_from_size(size_val: Any) -> int:
    if isinstance(size_val, (list, tuple)) and len(size_val) >= 2:
        try:
            w, h = int(size_val[0]), int(size_val[1])
            return max(0, w * h)
        except (TypeError, ValueError):
            return 0
    return 0


def _parse_manifest_row(
    row: dict[str, Any],
    *,
    source: str,
    base_dir: Path,
    already_cropped: bool,
    include_half: bool,
    allow_missing_files: bool,
) -> tuple[CardRecord | None, str | None]:
    """Parse one manifest JSON object into a CardRecord, or (None, skip_reason)."""
    grade = normalize_grade(row.get("grade"), include_half=include_half)
    if grade is None:
        return None, "invalid_or_half_grade"

    cid = str(row.get("id") or row.get("key") or "").strip()
    if not cid:
        return None, "missing_id"

    if source == "cc":
        title = clean_title(row.get("item_name") or row.get("title") or "")
        paths = row.get("paths") if isinstance(row.get("paths"), dict) else {}
        front_rel = paths.get("front")
        back_rel = paths.get("back")
        front_pixels = (
            _pixels_from_size(row.get("orig_front_size"))
            or _pixels_from_size(row.get("crop_front_size"))
            or _pixels_from_size(row.get("saved_front_size"))
        )
        explicit_sport = row.get("sport")
    elif source == "fc":
        title = clean_title(row.get("title") or "")
        front_obj = row.get("front") if isinstance(row.get("front"), dict) else {}
        back_obj = row.get("back") if isinstance(row.get("back"), dict) else {}
        front_rel = front_obj.get("path")
        back_rel = back_obj.get("path")
        try:
            fw = int(front_obj.get("width") or 0)
            fh = int(front_obj.get("height") or 0)
            front_pixels = max(0, fw * fh)
        except (TypeError, ValueError):
            front_pixels = 0
        explicit_sport = row.get("category") or row.get("sport")
    else:
        # rea, hs, cs
        title = clean_title(row.get("title") or "")
        paths = row.get("paths") if isinstance(row.get("paths"), dict) else {}
        front_rel = paths.get("front")
        back_rel = paths.get("back")
        front_pixels = _pixels_from_size(row.get("front_size"))
        explicit_sport = row.get("sport")

    if not title:
        return None, "missing_title"

    if (
        has_psa_qualifier(title)
        or has_psa_qualifier(row.get("item_name"))
        or has_psa_qualifier(row.get("title"))
    ):
        return None, "psa_qualifier"

    front_p = _resolve_path(base_dir, front_rel)
    if front_p is None:
        return None, "missing_front_path"
    if not allow_missing_files and not front_p.is_file():
        return None, "missing_front_file"

    back_p = _resolve_path(base_dir, back_rel)
    if back_p is not None and not allow_missing_files and not back_p.is_file():
        back_p = None

    cert = normalize_cert(row.get("psa_cert"))
    sport_hint = extract_sport_hint(title, explicit_sport=explicit_sport)

    rec = CardRecord(
        id=cid,
        source=source,
        grade=grade,
        title=title,
        psa_cert=cert,
        front_path=str(front_p),
        back_path=str(back_p) if back_p is not None else None,
        already_cropped=already_cropped,
        front_pixels=front_pixels,
        sport_hint=sport_hint,
    )
    return rec, None


def load_all_sources(
    datasets_root: Path,
    *,
    include_half: bool = False,
    allow_missing_files: bool = False,
) -> tuple[list[CardRecord], dict[str, Any]]:
    """Scan all present dataset manifests under ``datasets_root``."""
    root = datasets_root.expanduser().resolve()
    records: list[CardRecord] = []
    sources_scanned: list[str] = []
    records_by_source: Counter[str] = Counter()
    skips: Counter[str] = Counter()

    for source_code, subdir, manifest_name, already_cropped in SOURCE_SPECS:
        base_dir = root / subdir
        manifest_path = base_dir / manifest_name
        if not manifest_path.is_file():
            continue
        sources_scanned.append(source_code)
        with manifest_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    skips["malformed_json"] += 1
                    continue
                if not isinstance(row, dict):
                    skips["non_object_row"] += 1
                    continue
                rec, skip_reason = _parse_manifest_row(
                    row,
                    source=source_code,
                    base_dir=base_dir,
                    already_cropped=already_cropped,
                    include_half=include_half,
                    allow_missing_files=allow_missing_files,
                )
                if rec is None:
                    skips[skip_reason or "skipped"] += 1
                    continue
                records.append(rec)
                records_by_source[source_code] += 1

    stats = {
        "datasets_root": str(root),
        "sources_scanned": sources_scanned,
        "total_records_loaded": len(records),
        "records_by_source": dict(sorted(records_by_source.items())),
        "load_skips": dict(sorted(skips.items())),
    }
    return records, stats


def card_quality_key(card: CardRecord) -> tuple[Any, ...]:
    """Ascending sort key (smaller = higher quality) for dedup and representative picking."""
    return (
        -card.front_pixels,
        0 if card.back_path is not None else 1,
        SOURCE_PRIORITY.get(card.source, 99),
        0 if card.already_cropped else 1,
        card.id,
    )


def anchor_rank_key(card: CardRecord) -> tuple[Any, ...]:
    """Ascending sort key (smaller = better anchor): highest grade, unwatermarked, res, back, source."""
    return (
        0 if float(card.grade) >= 8.0 else 1,
        -float(card.grade),
        1 if card.source in WATERMARKED_SOURCES else 0,
        -card.front_pixels,
        0 if card.back_path is not None else 1,
        ANCHOR_SOURCE_PRIORITY.get(card.source, 99),
        card.id,
    )


def select_anchor(cards: list[CardRecord]) -> CardRecord:
    """Select the mint reference anchor for a card ladder.

    Keeps the highest grade first, ranking unwatermarked sources
    (``source != "hs"``) strictly ahead of watermarked sources at the same
    grade (tie-breaking unwatermarked sources via ``ANCHOR_SOURCE_PRIORITY``:
    ``fc`` > ``cc`` > ``rea`` > ``cs`` > ``hs``). If the top grade only has
    watermarked (``hs``) copies and an unwatermarked copy exists at
    ``grade >= 8`` within 1 grade of the top grade, selects that unwatermarked
    ``>= 8`` copy so mint references stay watermark-free.
    """
    best = min(cards, key=anchor_rank_key)
    if best.source in WATERMARKED_SOURCES:
        top_grade = float(best.grade)
        unwatermarked_near_top = [
            c
            for c in cards
            if c.source not in WATERMARKED_SOURCES
            and float(c.grade) >= 8.0 - 1e-9
            and (top_grade - float(c.grade)) <= 1.0 + 1e-9
        ]
        if unwatermarked_near_top:
            return min(unwatermarked_near_top, key=anchor_rank_key)
    return best


def deduplicate_records(records: list[CardRecord]) -> tuple[list[CardRecord], dict[str, int]]:
    """Deduplicate by (source, id) and across sources by exact normalized ``psa_cert``.

    Preference order for duplicates:
      1. Highest front image resolution (``front_pixels``)
      2. Front+back over front-only
      3. Deterministic source & id tie-break
    """
    # 1. Deduplicate exact (source, id)
    by_uid: dict[tuple[str, str], CardRecord] = {}
    dup_uid_count = 0
    for rec in records:
        prev = by_uid.get(rec.uid)
        if prev is None:
            by_uid[rec.uid] = rec
        else:
            dup_uid_count += 1
            if card_quality_key(rec) < card_quality_key(prev):
                by_uid[rec.uid] = rec

    # 2. Deduplicate exact psa_cert across sources
    by_cert: dict[str, CardRecord] = {}
    no_cert: list[CardRecord] = []
    dup_cert_count = 0
    for rec in by_uid.values():
        ckey = cert_dedup_key(rec.psa_cert)
        if not ckey:
            no_cert.append(rec)
            continue
        prev = by_cert.get(ckey)
        if prev is None:
            by_cert[ckey] = rec
        else:
            dup_cert_count += 1
            if card_quality_key(rec) < card_quality_key(prev):
                by_cert[ckey] = rec

    deduped = list(by_cert.values()) + no_cert
    deduped.sort(key=lambda c: (c.source, c.id))
    return deduped, {
        "duplicate_ids_removed": dup_uid_count,
        "duplicate_certs_removed": dup_cert_count,
        "records_after_dedup": len(deduped),
    }


# ---------------------------------------------------------------------------
# Subject clustering, ladder building & pair generation
# ---------------------------------------------------------------------------


@dataclass
class _SubjectCluster:
    anchor_tokens: set[str]
    token_counts: Counter[str]
    sport: str | None
    items: list[tuple[CardRecord, set[str]]]


def cluster_bucket(
    entries: list[tuple[CardRecord, set[str]]],
    *,
    unnumbered: bool = False,
) -> list[list[tuple[CardRecord, set[str]]]]:
    """Split a ``(year, brand_subset, card_num)`` bucket into player-verified clusters.

    Prevents cards from different sports/subsets/players sharing ``(year, brand, #)``
    from colliding by requiring significant non-stopword subject token overlap and
    non-conflicting explicit sport hints.
    """
    # Sort deterministically so highest-grade / cleanest records anchor clusters first
    ordered = sorted(entries, key=lambda pair: anchor_rank_key(pair[0]))
    clusters: list[_SubjectCluster] = []

    for rec, tokens in ordered:
        best_idx = -1
        best_score: tuple[int, float, int] = (0, 0.0, 0)

        for idx, cl in enumerate(clusters):
            # Never merge two cards with explicitly conflicting sports
            if rec.sport_hint and cl.sport and rec.sport_hint != cl.sport:
                continue

            overlap = len(tokens & cl.anchor_tokens)
            min_required = (
                min(2, len(tokens), len(cl.anchor_tokens)) if unnumbered else 1
            )
            if overlap < min_required:
                continue

            union = len(tokens | cl.anchor_tokens) or 1
            jaccard = overlap / union
            score = (overlap, jaccard, len(cl.items))
            if score > best_score:
                best_score = score
                best_idx = idx

        if best_idx >= 0:
            cl = clusters[best_idx]
            cl.items.append((rec, tokens))
            cl.token_counts.update(tokens)
            if cl.sport is None and rec.sport_hint is not None:
                cl.sport = rec.sport_hint
        else:
            clusters.append(
                _SubjectCluster(
                    anchor_tokens=set(tokens),
                    token_counts=Counter(tokens),
                    sport=rec.sport_hint,
                    items=[(rec, tokens)],
                )
            )

    return [cl.items for cl in clusters]


def assign_split(card_key: str) -> str:
    """Deterministically assign ``train`` (80%), ``val`` (10%), or ``test`` (10%) by card_key."""
    digest = hashlib.sha1(card_key.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:8], "big") % 100
    if bucket < 80:
        return "train"
    if bucket < 90:
        return "val"
    return "test"


def _sanitize_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", text.lower())
    slug = re.sub(r"_+", "_", slug).strip("_")
    return slug or "id"


def _grade_slug(grade: int | float) -> str:
    g = format_grade_number(grade)
    if isinstance(g, int):
        return str(g)
    return str(g).replace(".", "p")


def _make_pair_id(
    card_key: str,
    ref: CardRecord,
    target: CardRecord,
    seen: set[str],
) -> str:
    raw = (
        f"{_sanitize_id(card_key)}"
        f"__{ref.source}_{_sanitize_id(ref.id)}_g{_grade_slug(ref.grade)}"
        f"__vs__"
        f"{target.source}_{_sanitize_id(target.id)}_g{_grade_slug(target.grade)}"
    )
    if len(raw) > 160:
        h = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        raw = f"{raw[:148]}__{h}"
    candidate = raw
    suffix = 2
    while candidate in seen:
        candidate = f"{raw}_{suffix}"
        suffix += 1
    seen.add(candidate)
    return candidate


def _choose_subject_tag(
    cluster_items: list[tuple[CardRecord, set[str]]],
    other_clusters: list[list[tuple[CardRecord, set[str]]]],
) -> str:
    """Choose a concise distinguishing subject token slug when a bucket splits into >=2 ladders."""
    counts: Counter[str] = Counter()
    for _, toks in cluster_items:
        counts.update(toks)
    other_toks: set[str] = set()
    for other in other_clusters:
        for _, toks in other:
            other_toks.update(toks)

    distinctive = [t for t, _ in counts.most_common() if t not in other_toks]
    chosen = distinctive[:2] if distinctive else [t for t, _ in counts.most_common(2)]
    return " ".join(sorted(chosen)) if chosen else "alt"


def _generate_pairs_for_ladder(
    *,
    card_key: str,
    split: str,
    anchor: CardRecord,
    by_grade: dict[int | float, list[CardRecord]],
    max_per_grade: int,
    max_pairs_per_card: int,
    seen_pair_ids: set[str],
) -> list[dict[str, Any]]:
    """Generate prioritized ``vs_anchor`` and ``step`` (2..4 grade delta) pairs for one ladder."""
    if max_pairs_per_card <= 0 or max_per_grade <= 0:
        return []

    anchor_grade = float(anchor.grade)
    lower_grades = sorted(g for g in by_grade if float(g) < anchor_grade)
    reps_by_grade: dict[int | float, list[CardRecord]] = {
        g: [c for c in by_grade[g] if c.uid != anchor.uid][:max_per_grade]
        for g in lower_grades
    }

    # 1. vs_anchor candidates: round-robin across lower grades (widest delta first per round)
    vs_anchor_cands: list[tuple[CardRecord, CardRecord]] = []
    for slot in range(max_per_grade):
        for g in lower_grades:
            reps = reps_by_grade.get(g) or []
            if slot < len(reps):
                vs_anchor_cands.append((anchor, reps[slot]))

    # 2. step candidates: non-anchor pairs separated by 2..4 grades (mid-vs-mid coverage)
    step_grade_pairs: list[tuple[int | float, int | float]] = []
    for i, g_lo in enumerate(lower_grades):
        for g_hi in lower_grades[i + 1 :]:
            delta = float(g_hi) - float(g_lo)
            if 2.0 - 1e-9 <= delta <= 4.0 + 1e-9:
                step_grade_pairs.append((g_hi, g_lo))

    # Prioritize larger steps (4 -> 3 -> 2) and lower starting grades for wide coverage
    step_grade_pairs.sort(
        key=lambda gp: (-(float(gp[0]) - float(gp[1])), float(gp[1]), float(gp[0]))
    )

    step_cands: list[tuple[CardRecord, CardRecord]] = []
    for slot in range(max_per_grade):
        for g_hi, g_lo in step_grade_pairs:
            hi_reps = reps_by_grade.get(g_hi) or []
            lo_reps = reps_by_grade.get(g_lo) or []
            if slot < len(hi_reps) and slot < len(lo_reps):
                step_cands.append((hi_reps[slot], lo_reps[slot]))

    # Budget allocation under max_pairs_per_card
    if len(vs_anchor_cands) + len(step_cands) <= max_pairs_per_card:
        selected: list[tuple[str, CardRecord, CardRecord]] = [
            ("vs_anchor", r, t) for r, t in vs_anchor_cands
        ] + [("step", r, t) for r, t in step_cands]
    else:
        step_quota = min(len(step_cands), max_pairs_per_card // 3)
        anchor_quota = min(len(vs_anchor_cands), max_pairs_per_card - step_quota)
        remaining = max_pairs_per_card - anchor_quota - step_quota
        if remaining > 0:
            extra_step = min(remaining, len(step_cands) - step_quota)
            step_quota += extra_step
        selected = [("vs_anchor", r, t) for r, t in vs_anchor_cands[:anchor_quota]] + [
            ("step", r, t) for r, t in step_cands[:step_quota]
        ]

    pairs: list[dict[str, Any]] = []
    emitted_uids: set[tuple[tuple[str, str], tuple[str, str]]] = set()
    for pair_type, ref, target in selected:
        key_pair = (ref.uid, target.uid)
        if key_pair in emitted_uids or ref.uid == target.uid:
            continue
        emitted_uids.add(key_pair)
        delta = format_grade_number(float(ref.grade) - float(target.grade))
        pairs.append(
            {
                "pair_id": _make_pair_id(card_key, ref, target, seen_pair_ids),
                "card_key": card_key,
                "split": split,
                "pair_type": pair_type,
                "grade_delta": delta,
                "ref": ref.to_output_dict(),
                "target": target.to_output_dict(),
            }
        )
    return pairs


def build_ladders_and_pairs(
    records: list[CardRecord],
    *,
    min_grades: int = 2,
    min_span: float = 1,
    max_per_grade: int = 3,
    max_pairs_per_card: int = 24,
    top_ladders: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Group records into verified card ladders and generate comparison pairs."""
    buckets: dict[tuple[str, str, str], list[tuple[CardRecord, set[str]]]] = defaultdict(list)
    unparsed_count = 0

    for rec in records:
        if has_psa_qualifier(rec.title):
            unparsed_count += 1
            continue
        parsed = parse_card_identity(rec.title, explicit_sport=rec.sport_hint)
        if parsed is None:
            unparsed_count += 1
            continue
        year, brand_subset, card_num, tokens, _ = parsed
        buckets[(year, brand_subset, card_num)].append((rec, tokens))

    raw_ladders: list[dict[str, Any]] = []
    used_card_keys: set[str] = set()

    for (year, brand_subset, card_num), entries in sorted(buckets.items()):
        unnumbered = card_num == ""
        clusters = cluster_bucket(entries, unnumbered=unnumbered)

        qualifying: list[tuple[list[tuple[CardRecord, set[str]]], list[int | float], float]] = []
        for cl_items in clusters:
            grades = sorted({c.grade for c, _ in cl_items})
            if len(grades) < min_grades:
                continue
            span = float(grades[-1]) - float(grades[0])
            if span + 1e-9 < float(min_span):
                continue
            qualifying.append((cl_items, grades, span))

        for idx, (cl_items, grades, span) in enumerate(qualifying):
            if card_num:
                base_key = f"{year} {brand_subset} #{card_num}"
                if len(qualifying) == 1 and base_key not in used_card_keys:
                    card_key = base_key
                else:
                    others = [q[0] for j, q in enumerate(qualifying) if j != idx]
                    tag = _choose_subject_tag(cl_items, others)
                    card_key = f"{base_key} ({tag})"
            else:
                others = [q[0] for j, q in enumerate(qualifying) if j != idx]
                tag = _choose_subject_tag(cl_items, others)
                card_key = f"{year} {brand_subset} {tag}"

            if card_key in used_card_keys:
                n = 2
                while f"{card_key} ({n})" in used_card_keys:
                    n += 1
                card_key = f"{card_key} ({n})"
            used_card_keys.add(card_key)

            cards = [c for c, _ in cl_items]
            anchor = select_anchor(cards)
            by_grade_map: dict[int | float, list[CardRecord]] = defaultdict(list)
            for c in cards:
                by_grade_map[c.grade].append(c)
            for g in by_grade_map:
                by_grade_map[g].sort(key=card_quality_key)

            tok_counts: Counter[str] = Counter()
            for _, toks in cl_items:
                tok_counts.update(toks)
            top_tokens = [t for t, _ in tok_counts.most_common(6)]

            raw_ladders.append(
                {
                    "card_key": card_key,
                    "year": year,
                    "brand_subset": brand_subset,
                    "card_num": card_num,
                    "split": assign_split(card_key),
                    "subject_tokens": top_tokens,
                    "num_cards": len(cards),
                    "num_grades": len(grades),
                    "min_grade": format_grade_number(grades[0]),
                    "max_grade": format_grade_number(grades[-1]),
                    "grade_span": format_grade_number(span),
                    "grades": [format_grade_number(g) for g in grades],
                    "_anchor": anchor,
                    "_by_grade": by_grade_map,
                }
            )

    # Sort widest, richest ladders first (prioritizing wide-span ladders & >=8 anchors)
    raw_ladders.sort(
        key=lambda ld: (
            -float(ld["grade_span"]),
            -int(ld["num_grades"]),
            0 if float(ld["_anchor"].grade) >= 8.0 else 1,
            -int(ld["num_cards"]),
            ld["card_key"],
        )
    )

    if top_ladders is not None and top_ladders > 0:
        raw_ladders = raw_ladders[:top_ladders]

    ladders_out: list[dict[str, Any]] = []
    all_pairs: list[dict[str, Any]] = []
    seen_pair_ids: set[str] = set()

    for ld in raw_ladders:
        anchor: CardRecord = ld.pop("_anchor")
        by_grade_map = ld.pop("_by_grade")
        pairs = _generate_pairs_for_ladder(
            card_key=ld["card_key"],
            split=ld["split"],
            anchor=anchor,
            by_grade=by_grade_map,
            max_per_grade=max_per_grade,
            max_pairs_per_card=max_pairs_per_card,
            seen_pair_ids=seen_pair_ids,
        )
        all_pairs.extend(pairs)
        ld["num_pairs"] = len(pairs)
        ld["anchor"] = anchor.to_output_dict()
        ld["by_grade"] = {
            str(format_grade_number(g)): [c.to_output_dict() for c in by_grade_map[g]]
            for g in sorted(by_grade_map.keys())
        }
        ladders_out.append(ld)

    build_stats = {
        "unparsed_titles_skipped": unparsed_count,
        "total_buckets": len(buckets),
        "total_ladders": len(ladders_out),
        "total_pairs": len(all_pairs),
    }
    return ladders_out, all_pairs, build_stats


# ---------------------------------------------------------------------------
# Output writing & CLI
# ---------------------------------------------------------------------------


def _write_atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run_pipeline(
    *,
    datasets_root: Path,
    out_dir: Path,
    min_grades: int = 2,
    min_span: float = 1,
    max_per_grade: int = 3,
    max_pairs_per_card: int = 24,
    top_ladders: int | None = None,
    include_half: bool = False,
    allow_missing_files: bool = False,
) -> dict[str, Any]:
    """Execute full ladder indexing + pair generation and write outputs to ``out_dir``."""
    records, load_stats = load_all_sources(
        datasets_root,
        include_half=include_half,
        allow_missing_files=allow_missing_files,
    )
    deduped, dedup_stats = deduplicate_records(records)
    ladders, pairs, build_stats = build_ladders_and_pairs(
        deduped,
        min_grades=min_grades,
        min_span=min_span,
        max_per_grade=max_per_grade,
        max_pairs_per_card=max_pairs_per_card,
        top_ladders=top_ladders,
    )

    pairs_by_type = Counter(p["pair_type"] for p in pairs)
    pairs_by_split = Counter(p["split"] for p in pairs)
    ladders_by_split = Counter(ld["split"] for ld in ladders)

    summary: dict[str, Any] = {
        **load_stats,
        **dedup_stats,
        **build_stats,
        "pairs_by_type": dict(sorted(pairs_by_type.items())),
        "pairs_by_split": dict(sorted(pairs_by_split.items())),
        "ladders_by_split": dict(sorted(ladders_by_split.items())),
        "params": {
            "min_grades": min_grades,
            "min_span": format_grade_number(min_span),
            "max_per_grade": max_per_grade,
            "max_pairs_per_card": max_pairs_per_card,
            "top_ladders": top_ladders,
            "include_half": include_half,
            "allow_missing_files": allow_missing_files,
        },
    }

    out_path = out_dir.expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    index_payload = {"summary": summary, "ladders": ladders}
    _write_atomic_text(
        out_path / "ladder_index.json",
        json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n",
    )

    pairs_lines = "\n".join(json.dumps(p, ensure_ascii=False) for p in pairs)
    if pairs_lines:
        pairs_lines += "\n"
    _write_atomic_text(out_path / "comparison_pairs.jsonl", pairs_lines)

    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Index cross-source sports PSA card ladders and emit same-card comparison pairs."
    )
    parser.add_argument(
        "--datasets-root",
        type=Path,
        default=Path("~/card-grading/datasets"),
        help="Root directory containing all_sports_psa, external/*, and fanatics_collect.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory for ladder_index.json and comparison_pairs.jsonl "
        "(default: <datasets-root>/ladder_index).",
    )
    parser.add_argument(
        "--min-grades",
        type=int,
        default=2,
        help="Minimum distinct PSA grades required to keep a card ladder (default: 2).",
    )
    parser.add_argument(
        "--min-span",
        type=float,
        default=1,
        help="Minimum grade span (max_grade - min_grade) required (default: 1).",
    )
    parser.add_argument(
        "--max-per-grade",
        type=int,
        default=3,
        help="Maximum cards per lower grade paired against the anchor / in steps (default: 3).",
    )
    parser.add_argument(
        "--max-pairs-per-card",
        type=int,
        default=24,
        help="Maximum comparison pairs emitted per card ladder (default: 24).",
    )
    parser.add_argument(
        "--top-ladders",
        type=int,
        default=None,
        help="Optional cap limiting outputs to the top N widest ladders for pilot runs.",
    )
    parser.add_argument(
        "--include-half",
        action="store_true",
        help="Include PSA half-grades (e.g., 1.5..8.5) instead of whole numbers 1..10 only.",
    )
    parser.add_argument(
        "--allow-missing-files",
        action="store_true",
        help="Do not skip rows whose front_path does not exist on disk (useful for tests).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    datasets_root = args.datasets_root.expanduser()
    out_dir = args.out_dir if args.out_dir is not None else (datasets_root / "ladder_index")

    summary = run_pipeline(
        datasets_root=datasets_root,
        out_dir=out_dir,
        min_grades=args.min_grades,
        min_span=args.min_span,
        max_per_grade=args.max_per_grade,
        max_pairs_per_card=args.max_pairs_per_card,
        top_ladders=args.top_ladders,
        include_half=args.include_half,
        allow_missing_files=args.allow_missing_files,
    )
    print(
        f"[card_ladder_index] sources={summary['sources_scanned']} "
        f"loaded={summary['total_records_loaded']} deduped={summary['records_after_dedup']} "
        f"ladders={summary['total_ladders']} pairs={summary['total_pairs']} "
        f"splits={summary['pairs_by_split']} -> {out_dir.expanduser().resolve()}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
