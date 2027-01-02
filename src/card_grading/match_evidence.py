"""Independent evidence for a set, a reader's two faces, and the selected physical copy."""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from PIL import Image

from card_grading import duplicates, identify, pricedb, prices, scanner_evidence, scans, sets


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


def identity_conflict(first: dict, other: dict) -> str:
    """A shared code or similar design cannot reconcile two contradictory printings."""
    if player_conflict(first, other):
        return "The scans name different players. Confirm the full name on each copy before linking."
    if any(a and b and a != b for a, b in zip(prices._key(first), prices._key(other), strict=True)):
        return "The year, set or number differs. Check both copies before linking."
    # Omitted labels are inconclusive. Compare two explicit printings with the same
    # bracket and rookie normalization the guide uses for imported grade ladders.
    a, b = (pricedb._printing(row)[1] if row.get("player") else "" for row in (first, other))
    if a and b and a != b:
        return "The scans name different printings. Check the precise edition of each copy before linking."
    return ""


def copy_conflict(library: Path, members: list[dict]) -> str:
    """Check all known identities and calibrated pairs, including when the first is an unscaled photo."""
    for a, b in combinations(members, 2):
        if conflict := identity_conflict(a, b):
            return conflict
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


def size_listings(row: dict, checklist) -> dict[str, str]:
    """An alternate size can veto an assignment even when its title is spelled differently.

    Only a matching checklist title can confirm the measured edition. An empty brand
    means that the edition is known but the checklist cannot confirm it.
    """
    year, brand, number = prices._key(row)
    base = brand.removesuffix(sets.MINI_SET)
    if not (year and base and number and row.get("player")):
        return {}
    title, printing = pricedb.printing_label(row["player"])
    twins = {}
    named_in_guide = False
    for size, maker in ((scans.MINI, base + sets.MINI_SET), (scans.STANDARD, base)):
        entry = checklist.cards.get((year, maker, number))
        if entry:
            matches = any(name == title and label in ("", printing)
                          for name, label in map(pricedb.printing_label, entry["player"].split(sets.NAMES_SEPARATOR)))
            twins[size] = entry["brand"] if matches else ""
        elif size == scans.STANDARD and brand == base and twins.get(scans.MINI):
            # The publisher on a measured Mini can be bare even when only its Mini checklist is available.
            twins[size] = ""
        else:
            if not isinstance(checklist, pricedb.SqliteChecklist):
                return {}
            alternatives = [other for other in checklist.price_only_products(year, number)
                            if prices._key(other)[1] == maker]
            if not alternatives:
                return {}
            named_in_guide |= any(identify._words(other["player"]) == title for other in alternatives)
            twins[size] = ""
    # A bare maker may refer to a different sport that also uses this number.
    return twins if any(twins.values()) or named_in_guide else {}


def size_choice(row: dict, checklist) -> dict:
    """Independently check both working images when local printings differ only in size."""
    automatic = row.get("read_source") in ("reader", "device") or (
        row.get("read_by") and row.get("front_file") and row.get("back_file"))
    if not automatic or row.get("read_by") == identify.BY_HAND or pair_hold(row):
        return {}
    library = getattr(checklist, "library", None)
    twins = size_listings(row, checklist)
    if twins:
        size = scan_size(library, row) if library else ""
        if (twins.get(size) and identify._printed(row, "read_number")
                and identify._words(row.get("read_front") or "") == identify._words(row["player"])):
            return {"brand": twins[size], "read_size": size}
        warning = SIZE_UNCONFIRMED
    else:
        # A partial guide can list just the wrong edition. The initial size can
        # come from one face alone, so it cannot rule out a conflict with the back.
        if not library or not row.get("dpi") or row.get("capture_source") == "photo" or not row.get("read_number"):
            return {}
        expected = scans.MINI if prices._key(row)[1].endswith(sets.MINI_SET) else scans.STANDARD
        size = scan_size(library, row)
        if not size or size == expected:
            return {}
        warning = SIZE_MISMATCH
    if size == "conflict":
        warning = SIZE_WARNING
    return {"card_code": "", "read_size": "", "read_warning": warning, "identify_note": warning}


def apply_device(library: Path, row: dict, proof: dict, note: str) -> str:
    """Resolve a corroborated sport or physical size before the card gets a code and price."""
    if not proof:
        return note
    row.update(read_front=proof["front"], read_back=proof["back"], read_number=proof["number"],
               read_warning=proof["warning"], read_size="", read_listed="")
    checklist = sets.load_checklist(library)
    twins = size_listings(row, checklist)
    if not proof["twin"] and not twins:
        if identify.paired_name(row) and (brand := sets.sport_match(row, checklist)):
            row["brand"] = brand
        return note
    # A failed size check must survive refresh even if the device sent another caveat.
    row["read_warning"] = SIZE_UNCONFIRMED
    if (not proof["sure"] or proof["warning"] or face_conflict(row)
            or identify._words(row["read_front"]) != identify._words(row["player"])
            or row["read_number"] != row["card_number"]):
        return note
    size = scan_size(library, row)
    if twins.get(size):
        row.update(brand=twins[size], read_size=size, read_warning="")
        return ""
    return note


# FaceEvidence is also staged for review when Swift deliberately withholds the player.
# Some clients keep only the note. These warnings survive even when OCR found no names.
FRONT_UNCONFIRMED = "The front does not confirm this identity. Check the scan pair."
CLUB_UNCONFIRMED = "Check the club on both faces and the number beside Team Records."
TEAM_HEADING = "Check the club heading and printed number before linking team cards."
SIZE_WARNING = "The two faces give different measurements. Check the card size."
SIZE_MISMATCH = "The measured size does not match this edition. Check the card size."
SIZE_UNCONFIRMED = "The same checklist comes in two sizes. Check the card size."
SET_UNCONFIRMED = "The printed name and number do not establish this set. Check both faces."
CLUB_CONFLICT = "The clubs on the two faces disagree. Check the scan pair."
DIFFERENT_NAMES = "The reader found different names. One may be a team name or print credit."
WRONG_NUMBER = "The number read from the back differs from the suggestion. Check the printed number."
WRONG_FRONT = "The name read from the front differs from the suggestion. Check the spelling and number."
WRONG_BACK = "The name read from the back differs from the suggestion. Check the spelling and number."
REPEATED_FACE = "Both pictures appear to show the same side. Check the front and back."
PAIR_DISPUTED = "The reader flagged a disagreement. Compare the front and back before confirming."
SPORT_CONFLICT = "The printed position does not match the sport. Check the set and both faces."
SIZE_WARNINGS = {SIZE_WARNING, SIZE_MISMATCH, SIZE_UNCONFIRMED}
PAIR_WARNINGS = {
    REPEATED_FACE, PAIR_DISPUTED, SPORT_CONFLICT,
    FRONT_UNCONFIRMED, SET_UNCONFIRMED, CLUB_CONFLICT, DIFFERENT_NAMES, WRONG_NUMBER, WRONG_FRONT, WRONG_BACK,
    SIZE_WARNING, SIZE_MISMATCH,
    CLUB_UNCONFIRMED,
    "Different names appear on the two faces. Check the scan pair.",
    "Different card numbers appear on this card. Check both faces.",
    "Different publishers appear on this card. Check both faces and the set.",
    "Different publisher dates appear on this card. Check the issue year.",
    "The names on the front and back differ. Check both images.",
}


def _team_heading(row: dict) -> bool:
    """A team photograph can have a club heading and no individual player name."""
    title = row.get("player") or ""
    return bool(row.get("read_warning") == TEAM_HEADING and not row.get("read_back")
                and row.get("read_number") and row["read_number"] == row.get("card_number")
                and identify.is_team_card(title)
                and identify._words(identify.club_of(title)) == identify._words(row.get("team") or ""))


def device_conflict(row: dict, proof: dict, note: str = "") -> str:
    """Check a device suggestion before tidying its club, turning scans or assigning a code."""
    if not proof:
        # Legacy clients do not send independent readings. Never infer a pair from them.
        return face_conflict({"identify_note": note})
    observed = row | {"read_front": proof.get("front"), "read_back": proof.get("back"),
                      "read_number": proof.get("number"), "read_warning": proof.get("warning"),
                      "identify_note": note, "read_source": "device"}
    if conflict := face_conflict(observed):
        return conflict
    if any(row.get(k) and not identify._printed(row, k) for k in identify.CODE_FIELDS):
        return SET_UNCONFIRMED
    if (not identify._words(identify._printed(observed, "read_front")) and _team_heading(observed)
            and (proof.get("sure") is not True or proof.get("twin") is not False)):
        return FRONT_UNCONFIRMED
    return ""


def local_pair_warning(reading: dict) -> str:
    """Retain explicit disputes from the local reader, including its separate number check."""
    if reading["read_by"] == "Mac":
        for note in (reading["evidence"]["warning"], reading["identify_note"]):
            if note.strip() in PAIR_WARNINGS:
                return note.strip()
    return ""


def review_conflict(reading: dict) -> str:
    """Validate a dispute independently of the client's warning or a deliberately withheld identity."""
    proof = reading["evidence"]
    front, back, number = (identify._printed(proof, key) for key in ("front", "back", "number"))
    if not any(identify._words(value) for value in (front, back, number)):
        return ""
    player = identify._printed(reading, "player")
    # For a partial reading, only compare fields that were actually supplied.
    observed = reading | {"player": player or front or back, "card_number": reading["card_number"] or number,
                          "read_front": front, "read_back": back, "read_number": number, "identify_note": ""}
    if conflict := face_conflict(observed):
        return conflict
    # A back heading or printed number cannot establish an unreadable front.
    if not front and (back or number):
        warnings = (proof["warning"], reading["identify_note"])
        if FRONT_UNCONFIRMED in warnings or CLUB_UNCONFIRMED in warnings:
            return FRONT_UNCONFIRMED
        if proof["sure"] and not proof["twin"] and not back and proof["warning"] == TEAM_HEADING:
            return ""
        if number and (back or player):
            return FRONT_UNCONFIRMED
    return ""


def _family(name: str) -> str:
    """The surname on a card. A back may add the mother's in brackets ("ANTONIO NEMESIO TAYLOR (SANCHEZ)")."""
    return identify._surname(re.sub(r"\([^)]*\)?", " ", name))


def two_spellings(row: dict) -> bool:
    """Whether the faces give one surname with other first names ("DARRELL EVANS" and "DARRELL WAYNE EVANS").

    1975 Topps prints a player's full name on the back. That does not make them one player yet: brothers share
    a surname too. The list of the set decides it (see ``sets.full_name_on_back``).
    """
    front, back = (identify._printed(row, "read_" + face) for face in ("front", "back"))
    words = identify._words(front)
    return bool(len(words) > 1 and words != identify._words(back) and _family(front) == _family(back) != ""
                and identify.number_agrees(row) and not sets.NO_PLAYER_WORDS.intersection(words)
                and not identify.is_team_card(front))


def _one_player(row: dict) -> bool:
    """Whether the set's list has settled two spellings. Another name or number on the card needs a new answer."""
    listed = identify._words(row.get("read_listed") or "")
    return bool(listed and listed == identify._words(row.get("read_front") or "")
                == identify._words(row.get("player") or "") and two_spellings(row))


def face_conflict(row: dict) -> str:
    for field in ("read_warning", "identify_note"):
        warning = (row.get(field) or "").strip()
        if warning in PAIR_WARNINGS:
            return warning
    front, back = (identify._words(identify._printed(row, "read_" + face)) for face in ("front", "back"))
    settled = _one_player(row)
    if front and back and front != back and not settled:
        return DIFFERENT_NAMES
    if (row.get("read_number") and row["read_number"] != row.get("card_number")
            and prices._key(row | {"card_number": row["read_number"]})[2] != prices._key(row)[2]):
        return WRONG_NUMBER
    player = identify._words(row.get("player") or "")
    if (row.get("team") and identify.is_team_card(row.get("player") or "")
            and identify.club_of(row["player"]) != identify.team_name(row["team"])):
        return CLUB_CONFLICT
    if front and front != player:
        return WRONG_FRONT
    if back and back != player and not settled:
        return WRONG_BACK
    if (not front and row.get("read_source") in ("reader", "device")
            and row.get("front_file") and row.get("back_file") and (player or row.get("read_number"))
            and not _team_heading(row)):
        return FRONT_UNCONFIRMED
    return ""


def pair_hold(row: dict) -> str:
    """A later automated pass cannot dismiss an unresolved pairing or printing decision."""
    if row.get("read_by") == identify.BY_HAND:
        return ""
    if row.get("read_warning") == SIZE_UNCONFIRMED:
        return SIZE_UNCONFIRMED
    if (row.get("read_source") or row.get("read_front") or row.get("read_back") or row.get("read_number")
            or row.get("read_warning") or (row.get("identify_note") or "").strip() in PAIR_WARNINGS):
        return face_conflict(row)
    return ""


def reconciled(row: dict, listed: dict) -> dict:
    """A checklist can identify a set, but cannot overrule an independent face or printed number."""
    if row.get("read_source") not in ("device", "reader") or row.get("read_by") == identify.BY_HAND:
        return listed
    conflict = pair_hold(row) or pair_hold(row | listed)
    if not conflict and listed.get("card_code") == "" and row.get("read_number"):
        conflict = SET_UNCONFIRMED
    if not conflict:
        return listed
    # Retain the text as read. Substituting a listed player here would hide which face disagreed.
    return {"card_code": "", "read_warning": conflict,
            "identify_note": listed.get("identify_note") or row.get("identify_note") or conflict}


def weaker_read(known: dict, reading: dict) -> bool:
    """A missing face or number adds nothing to a known identity. Two disagreeing names need review."""
    if not known.get("card_code") or reading.get("read_source") not in ("reader", "device"):
        return False
    front, back = (identify._words(reading.get("read_" + side) or "") for side in ("front", "back"))
    if front and back and front != back:
        return False
    return (not front and not _team_heading(reading) or not reading.get("read_number")
            or bool((identify.paired_name(known) or _one_player(known)) and not back)
            or bool(pair_hold(reading)))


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
    twins = size_listings(scan, sets.load_checklist(library))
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
