"""Independent evidence for a set, a reader's two faces, and the selected physical copy."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from PIL import Image

from card_grading import duplicates, identify, prices, scans, sets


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
            if not path.is_relative_to(library.resolve()) or not path.is_file():
                return ""
            with Image.open(path) as image:
                stated = image.info.get("dpi")
                if not stated or any(abs(axis / dpi - 1) > 0.01 for axis in stated):
                    return ""
                # Each axis must fit. Use a tighter tolerance than general cropping because
                # these labels support automatic decisions between sets only 10% apart.
                sizes.append(scans.card_size(*sorted(image.size), dpi, tolerance=0.049))
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return ""
    if not all(sizes):
        return ""
    if sizes[0] != sizes[1] or row.get("card_size") and row["card_size"] != sizes[0]:
        return "conflict"
    return sizes[0]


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
        if identify.paired_name(row) and (brand := sets.football_match(row, sets.load_checklist(library))):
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
