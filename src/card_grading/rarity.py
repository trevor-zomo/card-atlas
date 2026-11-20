"""Rare-card & pro-grader intelligence: scarcity tags, variation hints, and opportunity scoring.

Surfaces vintage short prints, notable rookies, Hall of Famers, known variations/errors,
low-pop grade multipliers, and pre-1980 grading opportunities that lack a PSA 8 comp in the
local price guide.
"""

from __future__ import annotations

import re

from card_grading import identify, pricedb, prices

TAG_HIGH_SERIES_SP = "High Series SP"
TAG_ROOKIE = "Rookie"
TAG_HOF = "Hall of Fame"
TAG_ICON = "All-Time Icon"
TAG_VARIATION = "Variation / Error"
TAG_VINTAGE_MINI = "Vintage Mini"
TAG_CHECKLIST = "Checklist"
TAG_TEAM_CARD = "Team Card"
TAG_LOW_POP = "Low-Pop Multiplier"

# Vintage Topps high-series short print ranges (inclusive card numbers)
HIGH_SERIES_RANGES: dict[tuple[str, str], tuple[int, int]] = {
    ("1968", "topps"): (534, 598),
    ("1969", "topps"): (590, 664),
    ("1970", "topps"): (634, 720),
    ("1971", "topps"): (644, 752),
    ("1972", "topps"): (657, 787),
    ("1973", "topps"): (529, 660),
}

# Curated notable vintage rookies: (year, brand_key, card_number)
NOTABLE_ROOKIES: frozenset[tuple[str, str, str]] = frozenset({
    # 1968-1974 Topps icons
    ("1968", "topps", "177"),  # Nolan Ryan
    ("1968", "topps", "247"),  # Johnny Bench
    ("1969", "topps", "260"),  # Reggie Jackson
    ("1969", "topps", "597"),  # Rollie Fingers
    ("1970", "topps", "189"),  # Thurman Munson
    ("1971", "topps", "14"),   # Dave Concepcion
    ("1971", "topps", "26"),   # Bert Blyleven
    ("1971", "topps", "117"),  # Ted Simmons
    ("1971", "topps", "193"),  # Bob Grich
    ("1971", "topps", "233"),  # Larry Bowa
    ("1971", "topps", "341"),  # Steve Garvey
    ("1971", "topps", "709"),  # Rookie Outfielders (Dusty Baker / Don Baylor)
    ("1972", "topps", "79"),   # Carlton Fisk
    ("1973", "topps", "615"),  # Mike Schmidt
    ("1974", "topps", "456"),  # Dave Winfield
    # 1975 Topps & 1975 Topps Mini
    ("1975", "topps", "223"),      # Robin Yount
    ("1975", "topps", "228"),      # George Brett
    ("1975", "topps", "616"),      # Rookie Outfielders (Jim Rice)
    ("1975", "topps", "620"),      # Rookie Catchers-Outfielders (Gary Carter)
    ("1975", "topps", "622"),      # Rookie Outfielders (Fred Lynn)
    ("1975", "topps", "623"),      # Rookie Infielders (Keith Hernandez)
    ("1975", "toppsmini", "223"),  # Robin Yount
    ("1975", "toppsmini", "228"),  # George Brett
    ("1975", "toppsmini", "616"),  # Rookie Outfielders (Jim Rice)
    ("1975", "toppsmini", "620"),  # Rookie Catchers-Outfielders (Gary Carter)
    ("1975", "toppsmini", "622"),  # Rookie Outfielders (Fred Lynn)
    ("1975", "toppsmini", "623"),  # Rookie Infielders (Keith Hernandez)
    # 1976-1980 Topps
    ("1976", "topps", "98"),   # Dennis Eckersley
    ("1977", "topps", "473"),  # Andre Dawson
    ("1977", "topps", "476"),  # Dale Murphy
    ("1978", "topps", "36"),   # Eddie Murray
    ("1978", "topps", "707"),  # Paul Molitor / Alan Trammell
    ("1979", "topps", "116"),  # Ozzie Smith
    ("1980", "topps", "482"),  # Rickey Henderson
    # 1981 Fleer / Topps / Donruss
    ("1981", "fleer", "131"),  # Mike Scioscia
    ("1981", "fleer", "140"),  # Fernando Valenzuela
    ("1981", "fleer", "302"),  # Dodgers Future Stars (Valenzuela / Scioscia)
    ("1981", "fleer", "335"),  # Jeff Reardon
    ("1981", "fleer", "346"),  # Harold Baines
    ("1981", "fleer", "418"),  # Danny Ainge
    ("1981", "fleer", "421"),  # Lloyd Moseby
    ("1981", "fleer", "481"),  # Kirk Gibson
    ("1981", "topps", "302"),  # Dodgers Future Stars (Valenzuela / Scioscia)
    ("1981", "topps", "315"),  # Kirk Gibson
    ("1981", "topps", "347"),  # Harold Baines
    ("1981", "topps", "479"),  # Tim Raines
    ("1981", "donruss", "538"),  # Tim Raines
    # 1982-1985 classics
    ("1982", "topps", "21"),
    ("1982", "fleer", "176"),
    ("1982", "donruss", "405"),
    ("1983", "topps", "83"),   # Ryne Sandberg
    ("1983", "topps", "482"),  # Tony Gwynn
    ("1983", "topps", "498"),  # Wade Boggs
    ("1985", "topps", "536"),  # Kirby Puckett
})

# Multi-player / title cards featuring Hall of Famers where the card title may not list the player name
HOF_MULTI_PLAYER_CARDS: frozenset[tuple[str, str, str]] = frozenset({
    ("1975", "topps", "616"),      # Jim Rice RC
    ("1975", "toppsmini", "616"),  # Jim Rice RC
    ("1975", "topps", "620"),      # Gary Carter RC
    ("1975", "toppsmini", "620"),  # Gary Carter RC
    ("1978", "topps", "707"),      # Paul Molitor / Alan Trammell RC
    ("1981", "fleer", "645"),      # Triple Threat (Mike Schmidt / Pete Rose / Larry Bowa)
})

# Canonical Hall of Fame player/manager names (uppercase, punctuation stripped)
HOF_PLAYERS: frozenset[str] = frozenset({
    "HANK AARON", "HENRY AARON", "WILLIE MAYS", "ROBERTO CLEMENTE", "NOLAN RYAN",
    "CARL YASTRZEMSKI", "GEORGE BRETT", "ROBIN YOUNT", "MIKE SCHMIDT", "JOHNNY BENCH",
    "TOM SEAVER", "REGGIE JACKSON", "JOE MORGAN", "STEVE CARLTON", "JIM PALMER",
    "BROOKS ROBINSON", "FRANK ROBINSON", "AL KALINE", "ERNIE BANKS", "WILLIE STARGELL",
    "ROD CAREW", "LOU BROCK", "ROLLIE FINGERS", "DENNIS ECKERSLEY", "DAVE WINFIELD",
    "EDDIE MURRAY", "RICKEY HENDERSON", "OZZIE SMITH", "PAUL MOLITOR", "GARY CARTER",
    "JIM RICE", "BERT BLYLEVEN", "TED SIMMONS", "FERGIE JENKINS", "FERGUSON JENKINS",
    "CATFISH HUNTER", "JIM HUNTER", "GAYLORD PERRY", "PHIL NIEKRO", "BOB GIBSON",
    "HARMON KILLEBREW", "JUAN MARICHAL", "BILLY WILLIAMS", "LUIS APARICIO", "TONY PEREZ",
    "ORLANDO CEPEDA", "RON SANTO", "CARLTON FISK", "GOOSE GOSSAGE", "RICH GOSSAGE",
    "BRUCE SUTTER", "ALAN TRAMMELL", "JACK MORRIS", "HAROLD BAINES", "LEE SMITH",
    "TIM RAINES", "ANDRE DAWSON", "WADE BOGGS", "TONY GWYNN", "RYNE SANDBERG",
    "CAL RIPKEN", "CAL RIPKEN JR", "KIRBY PUCKETT",
    # Additional classic vintage Hall of Famers
    "WILLIE MCCOVEY", "DON SUTTON", "HOYT WILHELM", "WHITEY FORD", "MICKEY MANTLE",
    "SANDY KOUFAX", "DON DRYSDALE", "EDDIE MATHEWS", "WARREN SPAHN", "YOGI BERRA",
    "STAN MUSIAL", "TED WILLIAMS", "JACKIE ROBINSON", "JOE TORRE", "TONY LA RUSSA",
    "BOBBY COX", "EARL WEAVER", "SPARKY ANDERSON", "TOMMY LASORDA", "DICK WILLIAMS",
    "WALTER ALSTON", "LEO DUROCHER", "DAVE PARKER", "DICK ALLEN", "MINNIE MINOSO",
    "GIL HODGES", "TONY OLIVA", "JIM KAAT", "KEN GRIFFEY JR", "GREG MADDUX",
    "RANDY JOHNSON", "PEDRO MARTINEZ", "FRANK THOMAS", "DEREK JETER", "MARIANO RIVERA",
    "CHIPPER JONES", "VLADIMIR GUERRERO", "IVAN RODRIGUEZ", "JOHN SMOLTZ", "TOM GLAVINE",
    "CRAIG BIGGIO", "JEFF BAGWELL", "LARRY WALKER", "SCOTT ROLEN", "TODD HELTON",
    "ADRIAN BELTRE", "ICHIRO SUZUKI",
})

ICON_PLAYERS: frozenset[str] = frozenset({"PETE ROSE"})

# Curated documented error/variation cards with exact visual inspection hints
KNOWN_VARIATIONS: dict[tuple[str, str, str], str] = {
    ("1981", "fleer", "5"): "Check front photo: Mike Schmidt portrait vs batting variation",
    ("1981", "fleer", "6"): "Check back: 'P.O.Y. 1066' typo error vs corrected '1966'",
    ("1981", "fleer", "7"): "Check front: 'Game Saver' vs 'Pitcher' label variation",
    ("1981", "fleer", "24"): "Check back: 'Ken Saucier' name error vs corrected 'Kevin Saucier'",
    ("1981", "fleer", "28"): "Check front photo: George Brett portrait vs batting variation",
    ("1981", "fleer", "29"): "Check front photo: Willie Wilson portrait vs batting variation",
    ("1981", "fleer", "32"): "Check front photo: Amos Otis portrait vs batting variation",
    ("1981", "fleer", "41"): "Check front: dark blue 'Royals' letters vs lighter blue letters",
    ("1981", "fleer", "79"): "Check front photo: Reggie Jackson portrait vs batting variation",
    ("1981", "fleer", "87"): "Check back: 'Craig' spelling error vs corrected 'Graig'",
    ("1981", "fleer", "114"): "Check back: small pointing finger beside card number vs no finger",
    ("1981", "fleer", "120"): "Check back: first name printed as 'Robert' vs 'Bob'",
    ("1981", "fleer", "126"): "Check back: small pointing finger beside card number vs no finger",
    ("1981", "fleer", "177"): "Check front: small pointing finger error vs corrected no finger",
    ("1981", "fleer", "215"): "Check back: small pointing finger error vs corrected no finger",
    ("1981", "fleer", "216"): "Check front: 'Slugger' vs 'Outfield' label variation",
    ("1981", "fleer", "251"): "Check back: small pointing finger error vs corrected no finger",
    ("1981", "fleer", "342"): "Check front: small pointing finger error vs corrected no finger",
    ("1981", "fleer", "362"): "Check back: '1071 Waterbury' typo error vs corrected '1971'",
    ("1981", "fleer", "382"): "Check front photo: reversed negative (backwards 'P' on cap) vs corrected",
    ("1981", "fleer", "419"): "Check back: team listed as 'Pirates' vs 'Blue Jays'",
    ("1981", "fleer", "436"): "Check front: 'Darrel' spelling error vs corrected 'Darrell'",
    ("1981", "fleer", "480"): "Check front: 'Pitcher' error vs corrected 'Shortstop'",
    ("1981", "fleer", "493"): "Check front photo: reversed negative (batting righty) vs corrected (batting lefty)",
    ("1981", "fleer", "506"): "Check name spelling: 'Willie' vs 'Willy' Montanez",
    ("1981", "fleer", "514"): "Check front photo: Billy Travers wrong-photo error vs Jerry Augustine",
    ("1981", "fleer", "544"): "Check front photo: Jeff Little wrong-photo error vs Mark Littell",
    ("1981", "fleer", "547"): "Check front photo: Don Hood vs Pete Vuckovich wrong-photo variation",
    ("1981", "fleer", "645"): "Check back: card number printed on back vs unnumbered error variation",
    ("1981", "fleer", "652"): "Check checklist text: missing #483 error (and inspect for pencil/pen marks)",
    ("1981", "fleer", "660"): "Check back: '1066' typo error vs '1966' and front 'Lefty' variation",
    ("1971", "topps", "42"): "Check front photo: stadium light tower airbrushed out vs visible variation",
    ("1989", "fleer", "616"): "Check bat knob on front: uncensored 'FF' error vs black-box/white-out correction",
    ("1990", "topps", "414"): "Check front nameplate: No Name on Front (NNOF) error vs standard",
}

def _phrase_pattern(names: frozenset[str]) -> re.Pattern[str]:
    joined = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![A-Z0-9])(?:{joined})(?![A-Z0-9])")


_HOF_PATTERN = _phrase_pattern(HOF_PLAYERS)
_ICON_PATTERN = _phrase_pattern(ICON_PLAYERS)
_ROOKIE_TEXT_PATTERN = re.compile(r"\bROOKIES?\b|\[RC\]", re.IGNORECASE)
_NUM_PREFIX_PATTERN = re.compile(r"^(\d+)[A-Z]?$")


def _normalize_text(text: str) -> str:
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", (text or "").upper()).split())


def _card_parts(row: dict) -> tuple[str, int | None, str, str, int | None]:
    """Return ``(year, year_int, brand_key, card_number_upper, card_num_int)``."""
    year, brand_key, num_key = pricedb.card_key(row)
    year_int = int(year) if year.isdigit() else None
    card_num = num_key.upper()
    num_match = _NUM_PREFIX_PATTERN.match(card_num)
    card_num_int = int(num_match.group(1)) if num_match else None
    return year, year_int, brand_key, card_num, card_num_int


def _canonical_topps_brand(brand_key: str) -> str:
    return "topps" if brand_key in ("topps", "tcg", "toppschewinggum") else brand_key


def _price(row: dict, column: str) -> float:
    return float(pricedb.parse_amount(row.get(column) or "") or 0)


def _float_or_none(value: object) -> float | None:
    try:
        text = str(value or "").strip()
        return float(text) if text else None
    except ValueError:
        return None


def _is_checklist(row: dict) -> bool:
    player_words = set(_normalize_text(row.get("player") or "").split())
    cat_words = set(_normalize_text(row.get("category") or "").split())
    return "CHECKLIST" in player_words or "CHECKLIST" in cat_words


def _is_team_card(row: dict) -> bool:
    player = (row.get("player") or "").strip()
    if not player:
        return False
    if identify.is_team_card(player):
        return True
    words = set(_normalize_text(player).split())
    return "TEAM" in words and "LEADERS" not in words and "CHECKLIST" not in words


def scarcity_tags(row: dict) -> list[str]:
    """Collector scarcity & significance tags for a card row."""
    year, year_int, brand_key, card_num, card_num_int = _card_parts(row)
    topps_brand = _canonical_topps_brand(brand_key)
    tags: list[str] = []

    # 1. High Series SP
    sp_range = HIGH_SERIES_RANGES.get((year, topps_brand))
    if sp_range is not None and card_num_int is not None and sp_range[0] <= card_num_int <= sp_range[1]:
        tags.append(TAG_HIGH_SERIES_SP)

    # 2. Rookie
    key_tuple = (year, topps_brand, card_num)
    exact_tuple = (year, brand_key, card_num)
    rookie_text = " ".join(
        str(row.get(col) or "") for col in ("player", "note", "category", "rarity", "price_product")
    )
    if exact_tuple in NOTABLE_ROOKIES or key_tuple in NOTABLE_ROOKIES or _ROOKIE_TEXT_PATTERN.search(rookie_text):
        tags.append(TAG_ROOKIE)

    # 3. Hall of Fame / All-Time Icon
    norm_player = _normalize_text(row.get("player") or "")
    if (norm_player and _HOF_PATTERN.search(norm_player)) or exact_tuple in HOF_MULTI_PLAYER_CARDS or (
        key_tuple in HOF_MULTI_PLAYER_CARDS
    ):
        tags.append(TAG_HOF)
    if norm_player and _ICON_PATTERN.search(norm_player):
        tags.append(TAG_ICON)

    # 4. Variation / Error
    dearest_text = (row.get("price_dearest") or "").strip()
    price_note_lower = (row.get("price_note") or "").lower()
    if (
        bool(dearest_text)
        or "variations of this card" in price_note_lower
        or exact_tuple in KNOWN_VARIATIONS
        or key_tuple in KNOWN_VARIATIONS
    ):
        tags.append(TAG_VARIATION)

    # 5. Vintage Mini
    card_size = (row.get("card_size") or "").strip().lower()
    if card_size == "mini" or (year_int is not None and year_int < 1990 and "mini" in brand_key):
        tags.append(TAG_VINTAGE_MINI)

    # 6. Checklist / Team Card
    if _is_checklist(row):
        tags.append(TAG_CHECKLIST)
    elif _is_team_card(row):
        tags.append(TAG_TEAM_CARD)

    # 7. Low-Pop Multiplier
    psa9 = _price(row, "price_psa9")
    raw = _price(row, "price_ungraded")
    if psa9 >= 100.0 and (psa9 / max(raw, 1.0)) >= 25.0:
        tags.append(TAG_LOW_POP)

    return tags


def variation_hint(row: dict) -> str:
    """Visual inspection hint for known variations/errors, generic price variations, or checklists."""
    year, _, brand_key, card_num, _ = _card_parts(row)
    topps_brand = _canonical_topps_brand(brand_key)
    for lookup in ((year, brand_key, card_num), (year, topps_brand, card_num)):
        if lookup in KNOWN_VARIATIONS:
            return KNOWN_VARIATIONS[lookup]

    dearest = _price(row, "price_dearest")
    if dearest > 0:
        formatted = f"${dearest:,.0f}" if dearest >= 100 and dearest.is_integer() else f"${dearest:,.2f}"
        return f"A variation of this card sells for up to {formatted} — compare front/back text & photo closely"

    if "variations of this card" in (row.get("price_note") or "").lower():
        return "Multiple variations of this card exist — compare front/back text & photo closely"

    if _is_checklist(row):
        return "Inspect for pencil/pen marks — unmarked vintage checklists command a large premium"

    return ""


def _resolve_upside(
    row: dict,
    judged: tuple[int, float] | None,
    judged_gain: float | None,
    shot: tuple[int, float] | None,
    missing_psa8: bool,
    psa9: float,
    min_gain: float,
) -> tuple[str, str]:
    """Choose the primary graded upside target ``(grade_str, price_str)`` to surface for a card."""
    if judged is not None and judged_gain is not None and judged_gain >= min_gain:
        return str(judged[0]), f"{judged[1]:.2f}"
    if shot is not None:
        return str(shot[0]), f"{shot[1]:.2f}"
    if missing_psa8 and psa9 > 0:
        return "9", f"{psa9:.2f}"
    if judged is not None:
        return str(judged[0]), f"{judged[1]:.2f}"
    best = prices.best_grade(row)
    if best is not None:
        return str(best[0]), f"{best[1]:.2f}"
    return "", ""


def opportunity_profile(row: dict, settings: dict | None = None) -> dict:
    """Compute a 0..100 pro-grader opportunity score, reason, and upside grade/price.

    Solves the pre-1980 blind spot where ``price_psa8`` is missing from the local price guide:
    sharp vintage cards with massive PSA 9 upside (e.g. 1975 Topps Mini ``looks 9`` with $1,495
    PSA 9) still surface near the top with actionable guidance to check PSA 8 comps.
    """
    cfg = settings or {}
    fee = float(cfg.get("fee", 25.0))
    min_gain = float(cfg.get("min_gain", 50.0))
    keep_value = float(cfg.get("keep_value", 5.0))

    raw = _price(row, "value") or _price(row, "price_ungraded")
    dearest = _price(row, "price_dearest")
    psa8 = _price(row, "price_psa8")
    psa9 = _price(row, "price_psa9")
    psa10 = _price(row, "price_psa10")
    has_identity = bool((row.get("card_code") or "").strip() or (row.get("player") or "").strip())
    has_any_price = any(_price(row, col) > 0 for col in prices.PRICE_FIELDS) or raw > 0 or dearest > 0

    if not has_identity and not has_any_price and not (row.get("alert") or "").strip():
        return {"opportunity_score": 0, "opportunity_reason": "", "upside_grade": "", "upside_price": ""}

    _, year_int, _, _, _ = _card_parts(row)
    tags = scarcity_tags(row)
    tag_set = set(tags)

    judged = prices.judged_grade(row)
    judged_gain = prices.grading_gain(row, fee)
    shot = prices.long_shot(row)
    shot_gain = prices.long_shot_gain(row, fee)
    scan_g = prices.scan_grade(row)
    cond_g = prices.condition_grade(row)
    cent_g = prices.centring_grade(row)
    cw = _float_or_none(row.get("centering_worst"))

    is_pre_1980 = year_int is not None and year_int < prices.OLDER_BEFORE_YEAR
    missing_psa8 = is_pre_1980 and psa8 <= 0 and (psa9 > 0 or psa10 > 0)

    upside_grade, upside_price = _resolve_upside(row, judged, judged_gain, shot, missing_psa8, psa9, min_gain)

    score = 0
    reasons: list[str] = []
    confirmed_grading = judged is not None and judged_gain is not None and judged_gain >= min_gain

    # 1. Confirmed net grading gain
    if confirmed_grading:
        score += 50
        if judged_gain >= 500:
            score += 15
        elif judged_gain >= 200:
            score += 12
        elif judged_gain >= 100:
            score += 8
        elif judged_gain >= min_gain * 1.5:
            score += 4

        if scan_g is not None and scan_g >= 8:
            score += 10
            reasons.append(f"+${judged_gain:,.0f} net as PSA {judged[0]} (looks {scan_g})")
        elif scan_g == 7:
            score += 5
            reasons.append(f"+${judged_gain:,.0f} net as PSA {judged[0]} (looks 7)")
        else:
            reasons.append(f"+${judged_gain:,.0f} net as PSA {judged[0]}")
    elif judged is not None and judged_gain is not None and judged_gain >= min_gain * 0.5:
        score += 20 + (5 if scan_g is not None and scan_g >= 8 else 0)
        reasons.append(f"+${judged_gain:,.0f} net as PSA {judged[0]}")

    # 2. Pre-1980 blind spot (missing PSA 8 comp with strong PSA 9 upside)
    if not confirmed_grading and missing_psa8 and psa9 > 0:
        if scan_g is not None and scan_g >= 8:
            if psa9 >= 1000:
                score += 62
            elif psa9 >= 500:
                score += 56
            elif psa9 >= 250:
                score += 48
            elif psa9 >= 125:
                score += 38
            elif psa9 >= 75:
                score += 26
            if scan_g >= 9 and psa9 >= 125:
                score += 6
            if psa9 >= 75:
                reasons.append(f"Sharp looks {scan_g} · PSA 9 ${psa9:,.0f} (fetch PSA 8 comp)")
        elif scan_g == 7:
            if psa9 >= 2000:
                score += 44
            elif psa9 >= 1000:
                score += 36
            elif psa9 >= 500:
                score += 28
            elif psa9 >= 200:
                score += 18
            if psa9 >= 200:
                reasons.append(f"Looks 7 · PSA 9 ${psa9:,.0f} (fetch PSA 7/8 comp)")
        elif scan_g is None:
            if (cent_g is None or cent_g >= 7) and (cond_g is None or cond_g >= 7):
                if psa9 >= 1500:
                    score += 42
                elif psa9 >= 500:
                    score += 34
                elif psa9 >= 200:
                    score += 24
                elif psa9 >= 100:
                    score += 14
                if psa9 >= 100:
                    reasons.append(f"PSA 9 ${psa9:,.0f} (assess & fetch PSA 8 comp)")
        else:
            # Worn scan (looks <= 6): still lightly flag monster vintage PSA 9s for human verification
            if scan_g == 6 and psa9 >= 1000:
                score += 20
                reasons.append(f"Looks 6 · PSA 9 ${psa9:,.0f} (fetch mid-grade comp)")
            elif scan_g == 6 and psa9 >= 500:
                score += 12
                reasons.append(f"Looks 6 · PSA 9 ${psa9:,.0f} (fetch mid-grade comp)")
            elif scan_g <= 5 and psa9 >= 1000:
                score += 8

    # 3. Post-1979 PSA 10 long shot upside when card looks sharp
    if (
        not confirmed_grading
        and not missing_psa8
        and shot is not None
        and shot_gain is not None
        and shot_gain >= min_gain
    ):
        if scan_g is not None and scan_g >= 9 and shot_gain >= 300:
            score += 32
            reasons.append(f"Sharp looks {scan_g} · PSA {shot[0]} long shot ${shot[1]:,.0f}")
        elif scan_g is not None and scan_g >= 8 and shot_gain >= 150:
            score += 24
            reasons.append(f"Sharp looks {scan_g} · PSA {shot[0]} long shot ${shot[1]:,.0f}")
        elif scan_g is not None and scan_g >= 8:
            score += 16
            reasons.append(f"Sharp looks {scan_g} · PSA {shot[0]} long shot ${shot[1]:,.0f}")
        elif scan_g is None and shot_gain >= 200:
            score += 12
            reasons.append(f"PSA {shot[0]} long shot ${shot[1]:,.0f}")

    # 4. Raw / ungraded value & variation value
    if keep_value > 0 and raw >= keep_value:
        score += 15
        if raw >= keep_value * 10:
            score += 9
        elif raw >= keep_value * 3:
            score += 5
        reasons.append(f"Raw ${raw:,.0f}")
    elif keep_value > 0 and dearest >= keep_value and dearest > raw:
        score += 12
        reasons.append(f"Variation up to ${dearest:,.2f}")

    # 5. Scarcity & collector significance bonuses
    if TAG_HIGH_SERIES_SP in tag_set:
        score += 16
    if TAG_ROOKIE in tag_set:
        score += 14
    if TAG_HOF in tag_set:
        score += 12
    if TAG_ICON in tag_set:
        score += 10
    if TAG_VARIATION in tag_set:
        score += 12
        if not any("Variation" in r for r in reasons):
            reasons.append(f"Variation up to ${dearest:,.2f}" if dearest > raw else "Known variation/error")
    if TAG_LOW_POP in tag_set:
        score += 6
    if TAG_VINTAGE_MINI in tag_set:
        score += 4

    alerts = [part for part in (row.get("alert") or "").split("; ") if part]
    if any(part != identify.STARTER_REASON for part in alerts):
        score += 10

    # 6. Sharp centering bonus (kept modest on worthless commons so they stay < 25)
    has_signal = score > 0
    if cw is not None and cw <= 60:
        score += 7 if (has_signal or (scan_g is not None and scan_g >= 8)) else 3
    elif cw is not None and cw <= 65 and scan_g is not None and scan_g >= 8:
        score += 3

    # Append top scarcity tags to reason while keeping it concise (at most 3 segments)
    for tag in (TAG_HIGH_SERIES_SP, TAG_ROOKIE, TAG_HOF, TAG_ICON):
        if tag in tag_set and len(reasons) < 3:
            reasons.append(tag)
    if not reasons and cw is not None and cw <= 60 and score > 0:
        reasons.append("Sharp centering")

    clamped = max(0, min(100, int(round(score))))
    return {
        "opportunity_score": clamped,
        "opportunity_reason": " · ".join(reasons[:3]) if clamped > 0 else "",
        "upside_grade": upside_grade,
        "upside_price": upside_price,
    }
