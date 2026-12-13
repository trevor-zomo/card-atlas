"""Conservative edition identities and a bounded library of train-only comparisons."""

from __future__ import annotations

import base64
import hashlib
import re
from collections import Counter, defaultdict
from itertools import combinations

import numpy as np
from v6_groups import normalized, thumb

tag_pattern = re.compile(
    r"\b(gold(?:[ -]+(?:foil|vinyl|winner|wave|refractor|rainbow))?|silver|refractor|x[- ]?fractor|chrome|"
    r"glossy|mini|tiffany|o[- ]?pee[- ]?chee|1st edition|first edition|foil|sepia|(?:red|white|gr[ae]y|black|"
    r"yellow|blue|green|purple)[ -]back|no name|corrected|error|variation|short print|traded|stickers?|prizm|"
    r"optic|rainbow|die[- ]cut|limited edition|holo|superfractor|atomic|cracked ice|reprint|sapphire|"
    r"black and white|black gold|finest|photographer.s proof|golden mirror|update|heritage|factory set|"
    r"complete set|hyper pink|(?:red|blue|green|purple|pink|black|white|orange|yellow) (?:wave|vinyl|shimmer|"
    r"prizm|pulsar|parallel|sparkle|foil|ice|refractor|shimmer)|starquest[- ](?:red|blue|gold|green)|"
    r"without coating|with coating|no coating|no signature|canvas|die cut|aqua|mojo|pulsar|orange|purple|pink|"
    r"venezuela(?:n)?|canadian|desert shield|precious metal gems|pmg[- ](?:red|green|blue)|(?:red|green|"
    r"blue) pmg|red|green|blue|rubies|ruby|french|spanish|italian|portuguese|german|japanese|korean|"
    r"members? only|(?:first|1st) day issue|electric court|platinum|perforated|obscured|shock|"
    r"(?:name in |letters in |background in )(?:white|yellow|black|orange)|yellow|bronze|"
    r"opening day|no foil|no trade|no copyright|missing foil|no trademark|atomic|edition of|"
    r"proof|no period|prototype|embossed|peel off|artists? proof|super glossy|micro|stamped|"
    r"missing name|blank back|wrong back|no number|flip stock|matte|star ruby|high gloss)\b",
    re.I,
)


def tokens(text):
    text = text.upper().replace("FIRST DAY ISSUE", "1ST DAY ISSUE")
    text = re.sub(
        r"\b(?:MBA (?:GOLD|SILVER)(?: DIAMOND)?|GOLD MEDALIST|GOLD GLOVE|GOLD MEDAL|GOLD CUP|GOLDEN BOOT|"
        r"PURPLE HEART)\b",
        "",
        text.upper(),
    )
    text = re.sub(
        r"\b(?:RED SOX|BLUE JAYS|RED WINGS|RED STOCKINGS|GREEN BAY|BLUE DEVILS|RED BIRDS|BLUE CHIP|RED RAIDERS)\b",
        "",
        text,
    )
    text = re.sub(r"\bSTICKERS\b", "STICKER", text.replace("—", "-").replace("–", "-"))
    return {
        re.sub("[^a-z0-9]", "", w.lower()).replace("grey", "gray").replace("1stedition", "firstedition")
        for w in tag_pattern.findall(text)
    }


POSE = re.compile(
    r"\b(?:portrait|bat off|bat on|batting|pitching|throwing|running|fielding|"
    r"horizontal|white cap|no cap|dark cap|red background|green background|glove|"
    r"left facing|right facing|hands up|hands down|no trees|trees|with bat|leaning)\b",
    re.I,
)
AD = re.compile(
    r"^T206(?:PIEDMONT|SWEETCAPORAL|SCAPORAL|POLARBEAR|SOVEREIGN|OLDMILL|"
    r"ELPRINCDEGALES|TOLSTOI|CYCLE|HINDU|CAROLINABRIGHTS|BROADLEAF|AMERICANBEAUTY|"
    r"LEN0X|LENOX|DRUM|UZIT|TYCOBB|PALAISROYAL|BROWNHINDU)[A-Z0-9]*$"
)
EDITION = re.compile(
    r"\b(?:black|white|teal|pearl|checkerboard|choice|select|laser|waves?|shimmer|"
    r"disco|refractors?|international|metallic|satin|spectrum|mega box|negative|pulsars?|"
    r"mosaic|holofoil|sepia|exclusive|sparkle|rainbow|diecut|parallel|die cut|retail|"
    r"die-cuts?|optic|lithograph|shadowless|short print|factory|overprint|printing|"
    r"variation|tiffany|no period|w/o coating|uncorrected|missing|prototypes?|sample|"
    r"\d+(?:st|nd|rd|th) edition|limited print|golden|ultraviolet|galactic|camo)\b",
    re.I,
)


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def edition(r, ocr):
    title = r["item_name"]
    holder = " ".join(ocr.splitlines()[:3])
    marker = tokens(title) | tokens(holder)
    # Additional parallel terms from the holder only, where marketing
    # embellishments in listings cannot introduce a false match.
    if r["year"] >= 1980:
        marker.update(
            re.sub(r"[^a-z0-9]", "", s.lower()).replace("1stedition", "firstedition") for s in EDITION.findall(holder)
        )
    if r.get("variation"):
        marker.add("detail=" + r["variation"])
    if r.get("card_material") in ("foil", "glossy", "chrome_or_prismatic"):
        marker.add("material=" + r["card_material"])
    back = None
    if r["set_name"] == "t206" and r["sport"] == "Baseball" and r["year"] == 1909:
        first = ocr.splitlines()[0] if ocr else ""
        code = re.sub("[^A-Z0-9]", "", first.upper())
        if AD.fullmatch(code) and len((r["subject"] or "").split()) >= 2:
            back = code
            marker.add("back=" + code)
            marker.update("pose=" + p.lower() for p in POSE.findall(holder + " " + title))
            for factory in re.findall(r"\b(?:factory|fact\.?|fac\.?)\s*#?\s*(\d+)\b", title, re.I):
                marker.add("factory=" + factory)
    return sorted(marker), back


def identify(r, ocr):
    tags, back = edition(r, ocr)
    r["edition_terms"] = tags
    r["back_advertisement"] = back
    if back:
        r["design_family"] = f"1909 t206 {r['subject']}"
        r["design_corroborated"] = True
    r["card_design_id"] = None
    if r["design_family"] and r["subject"] and (r["card_number"] or back):
        details = [r["design_family"], r["sport"], r["set_name"], r["subject"], *tags]
        r["card_design_id"] = "v7_" + fingerprint("|".join(details))
    return r


def arrays(s):
    gray = [normalized(thumb(s, side)) for side in ("front", "back")]
    lab = [
        np.frombuffer(base64.b64decode(s["chroma"][side]), np.uint8).reshape(-1, 2).astype(np.float32)
        for side in ("front", "back")
    ]
    return gray, lab


def qualifies(a, b):
    if a["split"] != "train" or b["split"] != "train" or a["grade"] == b["grade"]:
        return False
    if not a["card_design_id"] or not a["subject"] or not (a["card_number"] or a.get("back_advertisement")):
        return False
    fields = (
        "card_design_id",
        "subject",
        "year",
        "set_name",
        "sport",
        "card_number",
        "edition_terms",
        "back_advertisement",
    )
    return all(a[k] == b[k] for k in fields) and bool(a["design_corroborated"] or b["design_corroborated"])


def compare(a, b, pixels):
    ga, ca = pixels[a["id"]]
    gb, cb = pixels[b["id"]]
    fr, bk = (float(x @ y) for x, y in zip(ga, gb, strict=True))
    tobacco = bool(a["back_advertisement"])
    strict = tobacco or not (a["design_corroborated"] and b["design_corroborated"])
    if fr < (0.90 if strict else 0.83) or bk < (0.85 if strict else 0.72):
        return None
    front, back = (float(np.linalg.norm(x - y, axis=1).mean()) for x, y in zip(ca, cb, strict=True))
    # Audit thresholds fixed before adding any v7 candidates.
    if front >= 18.14 or back >= 16.17:
        return None
    return dict(
        low_id=a["id"],
        high_id=b["id"],
        grade_low=a["grade"],
        grade_high=b["grade"],
        grade_delta=b["grade"] - a["grade"],
        issue_key=a["card_design_id"],
        source_low=a["source"],
        source_high=b["source"],
        front_similarity=round(fr, 5),
        back_similarity=round(bk, 5),
        front_chroma=round(front, 3),
        back_chroma=round(back, 3),
        match_rule="advertisement_and_artwork" if tobacco else "number_and_edition",
    )


def priority(p):
    return (
        p["grade_delta"],
        -min(p["front_similarity"], p["back_similarity"]),
        p["front_chroma"] + p["back_chroma"],
        p["low_id"],
        p["high_id"],
    )


def candidates(train, signatures, blocked):
    groups = defaultdict(list)
    for r in train:
        if r["card_design_id"]:
            groups[r["card_design_id"]].append(r)
    for _key, group in sorted(groups.items()):
        if len(group) < 2:
            continue
        pixels = {r["id"]: arrays(signatures[r["id"]]) for r in group}
        for left, right in combinations(group, 2):
            if abs(left["grade"] - right["grade"]) > 2 or not qualifies(left, right):
                continue
            a, b = sorted((left, right), key=lambda r: r["grade"])
            if (a["id"], b["id"]) in blocked:
                continue
            pair = compare(a, b, pixels)
            if pair:
                yield pair


def select(options, cap=8, per_design=64):
    # Store a diverse library, then restrict actual pair exposure by
    # the record, player and set budgets in the epoch schedule.
    per = Counter()
    designs = Counter()
    accepted = []
    mixed = defaultdict(list)
    options = sorted(options, key=priority)
    for p in options:
        mixed[p["source_low"], p["source_high"], p["grade_low"], p["grade_high"]].append(p)

    # Pair opposite cross-source directions at the same grade boundary.
    # Rejecting one direction must not leave a source as the preferred grade.
    def available(p):
        return per[p["low_id"]] < cap and per[p["high_id"]] < cap and designs[p["issue_key"]] < per_design

    def take(p):
        accepted.append(p)
        per.update((p["low_id"], p["high_id"]))
        designs[p["issue_key"]] += 1

    for delta in (1, 2):
        for key, group in sorted(mixed.items()):
            lo, hi, a, b = key
            if lo >= hi or b - a != delta:
                continue
            rev = iter(mixed.get((hi, lo, a, b), ()))
            for p in group:
                if not available(p):
                    continue
                q = next(
                    (
                        x
                        for x in rev
                        if available(x)
                        and (p["issue_key"] != x["issue_key"] or designs[p["issue_key"]] + 2 <= per_design)
                    ),
                    None,
                )
                if q is None:
                    break
                take(p)
                take(q)
        for p in options:
            if p["grade_delta"] == delta and p["source_low"] == p["source_high"] and available(p):
                take(p)
    return sorted(accepted, key=lambda p: fingerprint(p["low_id"] + "|" + p["high_id"]))
