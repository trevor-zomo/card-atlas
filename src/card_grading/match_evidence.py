"""Independent evidence for a set, a reader's two faces, and the selected physical copy."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from PIL import Image

from card_grading import duplicates, identify, prices, scanner_evidence, scans, sets


@lru_cache(maxsize=16384)
def _face_size(path: Path, stamp: tuple, dpi: float) -> str:
    with Image.open(path) as image:
        return scans.calibrated_size(image, dpi)


def scan_size(library: Path, row: dict) -> str:
    """Require calibrated copies of both faces. Camera JPEG print density cannot establish size."""
    if row.get("capture_source") == "photo":
        return ""
    try:
        dpi = float(row.get("dpi") or 0)
        if not 200 <= dpi <= 2400:
            return ""
        sizes = []
        for key in ("front_file", "back_file"):
            path = (library / (row.get(key) or "")).resolve()
            if not path.is_relative_to(library.resolve()) or not (stamp := scanner_evidence.file_stamp(path)):
                return ""
            sizes.append(_face_size(path, stamp, dpi))
    except (OSError, RuntimeError, ValueError, TypeError, Image.DecompressionBombError):
        return ""
    if not all(sizes):
        return ""
    if sizes[0] != sizes[1] or row.get("card_size") and row["card_size"] != sizes[0]:
        return "conflict"
    return sizes[0]


def player_conflict(first: dict, other: dict) -> bool:
    """Detect contradictory names without taking a surname, abbreviation or roster as proof of a match."""
    if first.get("player") == other.get("player"):
        return False

    def names(row):
        title = (row.get("player") or "").partition("[")[0].partition("(")[0].rsplit(":", 1)[-1]
        result = []
        for part in title.split("/"):
            words = identify._words(part)
            if not words or sets.NO_PLAYER_WORDS.intersection(words) or identify.is_team_card(part):
                continue
            suffix = words.pop() if words[-1] in identify.NAME_SUFFIXES else ""
            if len(words) >= 2:
                result.append((words[0], words[-1].replace("'", ""), suffix, "".join(words).replace("'", "")))
        return result

    def compatible(a, b):
        given, surname, suffix, full = a
        name, family, generation, spelled = b
        if suffix and generation and suffix != generation:
            return False
        if full == spelled:
            return True
        if surname != family:
            return False
        # A missing middle initial or a familiar ending (Willy/Willie) is inconclusive.
        if min(len(given), len(name)) == 1:
            return given[0] == name[0]
        return given.removesuffix("IE").removesuffix("Y") == name.removesuffix("IE").removesuffix("Y")

    a, b = names(first), names(other)
    return bool(a and b and not any(compatible(x, y) for x in a for y in b))


def copy_conflict(library: Path, members: list[dict]) -> str:
    """Check all known identities and calibrated pairs, including when the first is an unscaled photo."""
    if any(player_conflict(a, b) for a, b in combinations(members, 2)):
        return "The scans name different players. Confirm the full name on each copy before linking."
    sizes = {scan_size(library, row) for row in members} - {""}
    if "conflict" in sizes or len(sizes) > 1:
        return "The measured card sizes disagree. Check both faces and the physical copy before linking."
    return ""


def box_hint(rows: list[dict], row: dict) -> dict:
    """A hint may order suggestions, never fill a field by itself."""
    counts = Counter((r.get("year"), r.get("brand")) for r in rows
                     if duplicates.original(r) and r.get("card_code") and r.get("batch") == row.get("batch")
                     and r.get("year") and r.get("brand") and r["card_id"] != row["card_id"])
    if not counts:
        return {}
    (year, brand), count = counts.most_common(1)[0]
    if count < sets.LOAD_SET_MIN_CARDS or count < sets.LOAD_SET_SHARE * counts.total():
        return {}
    return {"year": year, "brand": brand, "count": count, "total": counts.total()}


def _listed_twins(row: dict, checklist) -> dict:
    year, brand, number = prices._key(row)
    base = brand.removesuffix(sets.MINI_SET)
    if not (year and base and number and row.get("player")):
        return {}
    twins = {}
    for size, key in ((scans.STANDARD, base), (scans.MINI, base + sets.MINI_SET)):
        entry = checklist.cards.get((year, key, number))
        if not entry or identify._words(entry["player"]) != identify._words(row["player"]):
            return {}
        twins[size] = entry["brand"]
    return twins


def apply_device(library: Path, row: dict, proof: dict, note: str) -> str:
    """Resolve a corroborated sport or physical size before the card gets a code and price."""
    if not proof:
        return note
    row.update(read_front=proof["front"], read_back=proof["back"], read_number=proof["number"],
               read_warning=proof["warning"], read_size="")
    if not proof["twin"]:
        if identify.paired_name(row) and (brand := sets.sport_match(row, sets.load_checklist(library))):
            row["brand"] = brand
        return note
    row["read_warning"] = row["read_warning"] or "The same checklist comes in two sizes. Check the card size."
    if (not proof["sure"] or proof["warning"] or face_conflict(row)
            or identify._words(row["read_front"]) != identify._words(row["player"])
            or row["read_number"] != row["card_number"]):
        return note
    size = scan_size(library, row)
    if size in (scans.MINI, scans.STANDARD):
        twins = _listed_twins(row, sets.load_checklist(library))
        if size in twins:
            row.update(brand=twins[size], read_size=size, read_warning="")
            return ""
    return note


def face_conflict(row: dict) -> str:
    front, back = (identify._words(row.get("read_" + face) or "") for face in ("front", "back"))
    if front and back and front != back:
        return "The reader found different names. One may be a team name or print credit."
    if row.get("read_number") and row["read_number"] != (row.get("card_number") or ""):
        return "The number read from the back differs from the suggestion. Check the printed number."
    if front and front != identify._words(row.get("player") or ""):
        return "The name read from the front differs from the suggestion. Check the spelling and number."
    return ""


def blocker(library: Path, scan: dict, original: dict) -> str:
    """No box or visual similarity can override a conflict between the actual readings."""
    warning = face_conflict(scan) or scan.get("read_warning")
    if warning:
        return warning
    if scan.get("read_source") and not (scan.get("read_front") and scan.get("read_number")):
        return "The reader needs a name on the front and a printed number on the back. Check both sides."
    size, before = (scan_size(library, r) for r in (scan, original))
    if "conflict" in (before, size) or (size and before and before != size):
        return "The measured card sizes disagree. Check that each front and back belong together."
    mini = (scan.get("brand") or "").upper().endswith(sets.MINI_BRAND)
    twins = _listed_twins(scan, sets.load_checklist(library))
    if mini or twins:
        expected = scans.MINI if mini else scans.STANDARD
        if size != expected or before != expected:
            return "The scans cannot confirm the same card size. Compare both cards before linking."
    if scan.get("read_size") and scan["read_size"] != size:
        return "The measured size changed. Check the set again."
    return ""


def facts(row: dict) -> list[str]:
    """Short reasons for the comparison screen, independent of the match decision."""
    facts = []
    if row.get("read_front"):
        facts.append("Front name · " + row["read_front"].title())
    if row.get("read_back") and identify._words(row["read_back"]) != identify._words(row.get("read_front") or ""):
        facts.append("Back name · " + row["read_back"].title())
    if row.get("read_number"):
        facts.append("Back number · #" + row["read_number"])
    if row.get("read_size"):
        facts.append("Both scans measure " + row["read_size"] + " size")
    return facts
