"""Find the cards of a library that look like a card that is already in it.

A card that goes through the feeder twice becomes two cards of the catalogue. Two columns keep
track of that:

- ``same_as``: the earliest card of the catalogue that this card looks the same as. It is found
  from a fingerprint of the front when a card is added, and from the card's code once it has been
  identified (which is the more reliable of the two).
- ``duplicate``: what you decided about it: ``rescan`` (the same piece of cardboard, scanned
  again) or ``copy`` (another copy of the same card). Empty until you decide.

Whether a look-alike is a rescan or a second copy cannot be seen from a scan: two copies of one
card differ by less than two scans of one copy do.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from itertools import combinations
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading.loads import load_key

FINGERPRINT_COLUMN = "fingerprint"
SAME_AS_COLUMN = "same_as"
DUPLICATE_COLUMN = "duplicate"
DUPLICATE_COLUMNS = [FINGERPRINT_COLUMN, SAME_AS_COLUMN, DUPLICATE_COLUMN]
RESCAN, COPY = "rescan", "copy"
# What moved to the first scan when this one was linked to it: that scan's ID, and the values (see ``take_back``)
MOVED_COLUMN = "rescan_moved"
SECOND_LOOK_COLUMN = "second_look"
SECOND_LOOK_WAITING, SECOND_LOOK_REVIEW, SECOND_LOOK_NONE = "yes", "review", "none"


def _moved_target(row: dict) -> str:
    """Return the original card ID still holding transferred owner fields from a suspended link."""
    raw = row.get(MOVED_COLUMN)
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return ""
    if isinstance(parsed, list) and len(parsed) == 2 and isinstance(parsed[0], str):
        return parsed[0].strip()
    return ""


def copy_groups(rows: list[dict]) -> dict[str, set[str]]:
    """Connected physical-copy groups across confirmed rescans and suspended owner transfers.

    Hints (undecided look-alikes, confirmed separate copies, and pending targets/suggestions
    without a suspended owner transfer) are never linked.
    """
    edges: dict[str, set[str]] = {}
    for row in rows:
        cid = (row.get("card_id") or "").strip()
        if not cid:
            continue
        if row.get(DUPLICATE_COLUMN) == RESCAN:
            target = (row.get(SAME_AS_COLUMN) or "").strip()
            if target and target != cid:
                edges.setdefault(cid, set()).add(target)
                edges.setdefault(target, set()).add(cid)
        if target := _moved_target(row):
            if target != cid:
                edges.setdefault(cid, set()).add(target)
                edges.setdefault(target, set()).add(cid)
    groups: dict[str, set[str]] = {}
    for start in edges:
        if start in groups:
            continue
        group, pending = set(), [start]
        while pending:
            current = pending.pop()
            if current not in group:
                group.add(current)
                pending.extend(edges.get(current, ()))
        for member in group:
            groups[member] = group
    return groups


def linked_owners(rows: list[dict], card_ids: set[str]) -> set[str]:
    """Expand ``card_ids`` across confirmed rescans and suspended owner transfers."""
    if not card_ids:
        return set()
    groups = copy_groups(rows)
    if not groups:
        return set(card_ids)
    present = {cid for row in rows if (cid := (row.get("card_id") or "").strip())}
    expanded = set(card_ids)
    for cid in card_ids:
        if group := groups.get(cid):
            expanded.update(member for member in group if member in present)
    return expanded


def pending(row: dict) -> bool:
    return row.get(SECOND_LOOK_COLUMN) in (SECOND_LOOK_WAITING, SECOND_LOOK_REVIEW)


def original(row: dict) -> bool:
    return row.get(DUPLICATE_COLUMN) != RESCAN and not pending(row)


def _comparison_files(row: dict) -> bool:
    """Only ordinary archived pairs with receipts for both displayed images."""
    if (row.get("recovery_position") or row.get("capture_source") == "photo"
            or not (row.get("source_digest") or row.get("folder_originals") == "yes"
                    or row.get("scan_pairing") == "direct")):
        return False
    for side in ("front", "back"):
        crop = row.get(side + "_crop_sha256")
        if (not row.get(side + "_original") or not row.get(side + "_file")
                or not isinstance(crop, str) or not re.fullmatch("[0-9a-f]{64}", crop)):
            return False
    return row["front_crop_sha256"] != row["back_crop_sha256"]


def file_comparisons(rows: list[dict], *, holds: dict[str, str]) -> dict[str, str]:
    """For display only, name the first scan with the same two original files.

    Pass the whole catalogue in order and its current, full evidence_checks.holds result,
    which checks both archived pages and working files. Never persist these hints or use
    them as link targets. Replaying the same files cannot confirm a physical copy.
    """
    from card_grading import match_evidence

    seen, excluded = {}, set(holds)
    for row in rows:
        cid, target = row["card_id"], row.get(SAME_AS_COLUMN)
        if not cid or cid in seen:
            return {}
        if row.get(DUPLICATE_COLUMN) or pending(row):
            excluded.update((cid, target, row.get("rescan_target"), row.get("rescan_suggestion")))
        if row.get("protection") or (target and (target not in seen or seen[target].get(SAME_AS_COLUMN))):
            excluded.add(cid)
        seen[cid] = row

    first, hints = {}, {}
    for row in rows:
        cid, target = row["card_id"], row.get(SAME_AS_COLUMN)
        pair = row.get("front_input_sha256"), row.get("back_input_sha256")
        if pair[0] == pair[1] or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in pair):
            continue
        # Never substitute another member when the earliest recorded pair is ineligible.
        earlier = first.setdefault(pair, row)
        if (earlier is row or not target or {cid, target, earlier["card_id"]} & excluded
                or (earlier.get(SAME_AS_COLUMN) or earlier["card_id"]) != target):
            continue
        if (not _comparison_files(row) or not _comparison_files(earlier)
                or any(row[key] != earlier[key] for key in ("front_crop_sha256", "back_crop_sha256"))):
            continue
        group = (seen[target], earlier, row)
        if (len({scan.get("card_code") or "" for scan in group}) == 1
                and not any(match_evidence.identity_conflict(a, b) for a, b in combinations(group, 2))):
            hints[cid] = earlier["card_id"]
    return hints


def waiting_targets(rows: list[dict], saved: Iterable[dict] = ()) -> set[str]:
    """Defer only a specific, unchanged original. A suggested match can be a different copy."""
    targets = {(row.get("rescan_target"), row.get("rescan_stamp")) for row in rows if pending(row)}
    targets.update((meta.get("rescan_target"), meta.get("rescan_stamp")) for meta in saved)
    return {row["card_id"] for row in rows if row.get("scanned_at")
            and (row["card_id"], row["scanned_at"]) in targets}


def hold(row: dict, reason: str) -> None:
    """An unresolved second scan is never a duplicate suggestion that bulk actions can accept."""
    row.update(second_look=SECOND_LOOK_REVIEW, same_as="", duplicate="", rescan_reason=reason)


def take_back(rows: list[dict], gone: Iterable[dict] = ()) -> None:
    """Scans that are linked no longer get back what moved to the first scan with the link.

    What was put on the first scan since stays there. One that is deleted (``gone``) leaves the card's own grade,
    value, place and so on as they are now to the scan that stays. While a link is only in question (see ``hold``),
    the card keeps them: on a scan that waits for an answer they would count nowhere.
    """
    ended = [row for row in rows if row.get(MOVED_COLUMN) and row.get(DUPLICATE_COLUMN) != RESCAN]
    if not ended:
        return
    first, deleted = ({row["card_id"]: row for row in scans} for scans in (rows, gone))
    for row in ended:
        try:
            target, moved = json.loads(row[MOVED_COLUMN])
        except (ValueError, TypeError):   # somebody changed it in cards.csv
            target, moved = "", []
        if pending(row) and target in first:
            continue
        row[MOVED_COLUMN] = ""
        for values in moved:
            if target in deleted:
                values = {field: deleted[target].get(field) or "" for field in values}
            elif target in first and all((first[target].get(field) or "") == value for field, value in values.items()):
                first[target].update(dict.fromkeys(values, ""))
            if not any(row.get(field) for field in values):
                row.update(values)


# A fingerprint has a bit for every pair of neighbours in a grid of FINGERPRINT_SIZE rows: whether
# the right one is the lighter of the two
FINGERPRINT_SIZE = 16
FINGERPRINT_BITS = FINGERPRINT_SIZE * FINGERPRINT_SIZE
# the share of each side that is left out: the border is the same on every card of a set, and a
# card that went through crooked has backing in its corners
FINGERPRINT_MARGIN = 0.1
# Fingerprints that differ in at most this many bits are of the same card. In a library of 191
# cards of one set, scans of the same card differed in 0 to 63 bits (but for one pair: 88) and
# scans of different cards in 89 or more
MAX_DISTANCE = 70
# an image with less contrast than this (the standard deviation of its grid) shows no picture to
# tell it by, and gets no fingerprint
MIN_CONTRAST = 8


def fingerprint(image: Image.Image) -> str:
    """A fingerprint of the picture on a card: 64 hexadecimal digits, or nothing for a blank image.

    It is the same for an image that lies on its side as for one that stands; an image that is
    upside down has another one (see ``distance``).
    """
    grey = image.convert("L")
    if grey.width > grey.height:
        grey = grey.rotate(90, expand=True)
    margin_x, margin_y = round(grey.width * FINGERPRINT_MARGIN), round(grey.height * FINGERPRINT_MARGIN)
    grey = grey.crop((margin_x, margin_y, grey.width - margin_x, grey.height - margin_y))
    cells = np.asarray(grey.resize((FINGERPRINT_SIZE + 1, FINGERPRINT_SIZE), Image.Resampling.LANCZOS), dtype=int)
    if cells.std() < MIN_CONTRAST:
        return ""
    bits = (cells[:, 1:] > cells[:, :-1]).ravel()
    return f"{int(''.join('1' if bit else '0' for bit in bits), 2):0{FINGERPRINT_BITS // 4}x}"


def _upside_down(print_: str) -> str:
    """The fingerprint of the same image turned by 180 degrees."""
    bits = f"{int(print_, 16):0{FINGERPRINT_BITS}b}"
    # turned, the grid is read from its end, and the lighter neighbour is at the other side
    return f"{int(''.join('0' if bit == '1' else '1' for bit in reversed(bits)), 2):0{FINGERPRINT_BITS // 4}x}"


def distance(first: str, second: str) -> int:
    """In how many bits two fingerprints differ, whichever way up the two images are."""
    return min(bin(int(first, 16) ^ int(other, 16)).count("1") for other in (second, _upside_down(second)))


# the number of bits that are set in every byte
_BITS_SET = np.array([bin(byte).count("1") for byte in range(256)], dtype=np.uint16)


def _as_bytes(print_: str) -> np.ndarray:
    return np.frombuffer(bytes.fromhex(print_), dtype=np.uint8)


def _is_fingerprint(text: str | None) -> bool:
    return bool(text) and len(text) == FINGERPRINT_BITS // 4 and all(c in "0123456789abcdef" for c in text)


def mark_look_alikes(library: Path, rows: list[dict], again: bool = False, *,
                     prepared: dict[str, str] | None = None) -> int:
    """Give every row that has none a fingerprint, and note which earlier card it looks like.

    The rows are those of the whole catalogue, in its order. Rows that have a fingerprint already
    are left as they are, unless ``again`` says that fingerprints have changed: then every row
    that you have not decided about is compared once more. Returns the number of rows that were
    found to look like an earlier one. An importer can provide new front fingerprints by card
    ID, including empty ones for blank scans. Those cards still need their first comparison.
    """
    # the fingerprints of the rows so far, as bytes: a library of thousands of cards is compared at once
    known = np.zeros((len(rows), FINGERPRINT_BITS // 8), dtype=np.uint8)
    known_rows: list[dict] = []
    found = 0
    for row in rows:
        print_ = row.get(FINGERPRINT_COLUMN)
        new = not _is_fingerprint(print_)
        if new and prepared is not None and row["card_id"] in prepared:
            print_ = row[FINGERPRINT_COLUMN] = prepared[row["card_id"]]
        elif new and row.get("front_file") and (library / row["front_file"]).is_file():
            try:
                with Image.open(library / row["front_file"]) as image:
                    print_ = row[FINGERPRINT_COLUMN] = fingerprint(image)
            except OSError:
                print_ = ""   # an image that cannot be read gets no fingerprint, and does not stop the others
        if again and not row.get(DUPLICATE_COLUMN):
            row[SAME_AS_COLUMN] = ""
        if pending(row):
            continue
        if print_ and (new or again) and not row.get(SAME_AS_COLUMN) and known_rows:
            earlier = known[:len(known_rows)]
            # either way up: turning this image is the same as turning the other one
            distances = np.minimum(*(_BITS_SET[earlier ^ _as_bytes(way)].sum(axis=1)
                                     for way in (print_, _upside_down(print_))))
            nearest = int(distances.argmin())
            if distances[nearest] <= MAX_DISTANCE:
                match = known_rows[nearest]
                row[SAME_AS_COLUMN] = (match["card_id"] if match.get(DUPLICATE_COLUMN) == COPY
                                       else match.get(SAME_AS_COLUMN) or match["card_id"])
                found += 1
        if _is_fingerprint(print_):
            known[len(known_rows)] = _as_bytes(print_)
            known_rows.append(row)
    return found


def mark_same_codes(rows: list[dict]) -> set[str]:
    """Note which earlier card every identified row is the same card as, from the cards' codes.

    What a card's code says goes before what its fingerprint said: a card that was read as another
    card than the one it looks like is no longer a look-alike. Cards that could not be read keep
    what their fingerprint said. Return the IDs of scans separated from a confirmed group so
    callers can replace measurements that depended on a different physical card.
    """
    from card_grading import match_evidence

    codes = {row["card_id"]: row.get("card_code") or "" for row in rows}
    originals = {row["card_id"]: row for row in rows if original(row)}
    detached = set()
    first: dict[str, str] = {}
    for row in rows:
        if pending(row):
            continue
        code = codes[row["card_id"]]
        if row.get(DUPLICATE_COLUMN) == RESCAN:
            # Correcting an identity must never silently transfer a rescan to another physical copy.
            target = row.get(SAME_AS_COLUMN)
            if (target not in originals or codes.get(target) != code
                    or match_evidence.identity_conflict(originals[target], row)):
                row.update(rescan_target=target or "", rescan_stamp=originals.get(target, {}).get("scanned_at") or "",
                           rescan_code=codes.get(target) or "")
                hold(row, "The card identity changed. Check both scans before linking them again.")
                detached.add(row["card_id"])
                if target in originals:
                    detached.add(target)
            continue
        if not code:
            continue
        earliest = first.setdefault(code, row["card_id"])
        if earliest != row["card_id"]:
            # what was decided of a card stays when it names a card of the same code: a second scan
            # is of one particular copy, which need not be the earliest (see ``join_second_looks``)
            if not (row.get(DUPLICATE_COLUMN) and codes.get(row.get(SAME_AS_COLUMN) or "") == code):
                row[SAME_AS_COLUMN] = earliest
        elif row.get(SAME_AS_COLUMN) and codes.get(row[SAME_AS_COLUMN]):
            row[SAME_AS_COLUMN] = ""
        if not row.get(SAME_AS_COLUMN):
            row[DUPLICATE_COLUMN] = ""
    take_back(rows)
    return detached


# A second look: cards that are in the catalogue already and go through the scanner once more, the
# other way round, so that the scans show what the first ones did not. Which card of the catalogue
# a scan is of is told by its code; of several copies, by where the copy lay in its load when the
# whole load went through again in order, or else by how far apart the borders of the two scans
# are (millimetres): no further than the first of these, and this much nearer than the next copy
ORDERED_LOADS = 4            # so many cards without a copy, in one order, say that a load went through in order
SAME_PLACE = 3               # how many places off a copy may lie from where the order puts it
SAME_BORDERS_MM = (0.12, 0.08)


def join_second_looks(marked: list[dict], rows: list[dict], apart=None) -> dict[str, tuple[str, bool]]:
    """For the cards of a second look, in the order they were scanned: the card of the catalogue that
    each is a second scan of, and whether that is beyond doubt. Cards without one are left out.

    ``marked`` are rows of ``rows``, with a code. ``apart(row, earlier)`` says how far apart the
    borders of two scans are (millimetres), or None when that cannot be told.
    """
    theirs = {row["card_id"] for row in marked}
    # a card may be looked at more than twice (it went in the same way round the second time), but
    # two cards of one second look are two cards: no copy is given both
    taken: set[str] = set()
    firsts: dict[str, list[dict]] = {}
    for row in rows:
        if row["card_id"] not in theirs and row.get("card_code") and original(row):
            firsts.setdefault(row["card_code"], []).append(row)

    def place(row: dict) -> int:
        return int(row["position"]) if str(row.get("position") or "").isdigit() else 0

    def free(row: dict) -> list[dict]:
        return [earlier for earlier in firsts.get(row["card_code"], []) if earlier["card_id"] not in taken]

    joined: dict[str, tuple[str, bool]] = {}
    # the cards of which the catalogue holds one copy: no doubt about those, and they say in which
    # order the load went through
    anchors = []
    for index, row in enumerate(marked):
        if len(firsts.get(row["card_code"], [])) == 1 and free(row):
            earlier = free(row)[0]
            joined[row["card_id"]] = (earlier["card_id"], True)
            taken.add(earlier["card_id"])
            anchors.append((index, earlier))
    loads = [load_key(earlier) for _, earlier in anchors]
    load = max(set(loads), key=loads.count) if loads else None
    ordered = [(index, place(earlier)) for index, earlier in anchors
               if load_key(earlier) == load]
    steps = [second[1] - first[1] for first, second in zip(ordered, ordered[1:], strict=False)]
    in_order = len(ordered) >= ORDERED_LOADS and (all(step > 0 for step in steps) or all(step < 0 for step in steps))

    for index, row in enumerate(marked):
        candidates = free(row)
        if row["card_id"] in joined or not candidates:
            continue
        found, sure = None, False
        if len(candidates) == 1:
            found, sure = candidates[0], True
        if found is None and in_order:
            # where the order puts this card in the earlier load: between the cards before and after it
            before = [anchor for anchor in ordered if anchor[0] < index][-1:]
            after = [anchor for anchor in ordered if anchor[0] > index][:1]
            if before and after:
                share = (index - before[0][0]) / (after[0][0] - before[0][0])
                expected = before[0][1] + share * (after[0][1] - before[0][1])
            else:
                near = (before or after)[0]
                expected = near[1] + (index - near[0]) * (1 if steps[0] > 0 else -1)
            there = sorted((abs(place(earlier) - expected), earlier["card_id"], earlier) for earlier in candidates
                           if load_key(earlier) == load)
            # (copies often lie next to each other in a box: the nearest is the one, when it is nearer than the next)
            if there and there[0][0] <= SAME_PLACE and (len(there) == 1 or there[1][0] >= there[0][0] + 1):
                found, sure = there[0][2], True
        if found is None and apart is not None:
            far = sorted((distance, earlier["card_id"], earlier) for earlier in candidates
                         if (distance := apart(row, earlier)) is not None)
            if far:
                found = far[0][2]
                near, margin = SAME_BORDERS_MM
                sure = far[0][0] <= near and (len(far) == 1 or far[1][0] >= far[0][0] + margin)
        if found is None:
            found = candidates[0]
        joined[row["card_id"]] = (found["card_id"], sure)
        taken.add(found["card_id"])
    return joined
