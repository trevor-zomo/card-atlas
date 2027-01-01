"""A single pass through the rollers cannot supply two positions of one physical card.

The historical position can rule out a link. A different pass, an exact file match,
an empty receipt or the same position can never authorize one.
"""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from http import HTTPStatus
from pathlib import Path

from card_grading import acquisition_positions, duplicates
from card_grading.app_settings import ApiError

UNKNOWN = ("The original feeder positions cannot be verified. "
           "Check the saved load and its original files before linking.")
REVIEW = "Review the conflicting feeder positions and separate the saved copies first."
OWNER_REVIEW = "The original copy details are inconsistent. Check the saved catalogue and Activity before separating."


def owner_fields():
    """Fields which move as a unit when a physical copy is confirmed."""
    from card_grading.storage import COLUMNS

    return (("own_grade",), ("value",), ("rarity",), ("category",), ("triage",), ("kept_apart",), COLUMNS)


def _valid_transfer(row):
    raw = row.get(duplicates.MOVED_COLUMN)
    if not raw:
        return True
    try:
        target, moved = json.loads(raw)
        if (row.get("duplicate") != duplicates.RESCAN or not target or target != row.get("same_as")
                or not isinstance(moved, list)):
            return False
        allowed = {frozenset(fields) for fields in owner_fields()}
        for item in moved:
            if not isinstance(item, dict) or not all(isinstance(value, str) for value in item.values()):
                return False
            allowed.remove(frozenset(item))
    except (KeyError, ValueError, TypeError, RecursionError):
        return False
    return True


class Positions:
    """One operation's confirmed groups, including every donor, even a non-measuring capture."""

    def __init__(self, library: Path, rows: list[dict], selected: Iterable[str] | None = None,
                 *, proposed: Iterable[tuple[str, str]] = ()):
        edges = defaultdict(set)
        for row in rows:
            if row.get("duplicate") == duplicates.RESCAN and row.get("same_as"):
                a, b = row["card_id"], row["same_as"]
                edges[a].add(b)
                edges[b].add(a)
        for a, b in proposed:
            edges[a].add(b)
            edges[b].add(a)
        self.members = {}
        components = []
        subjects = edges if selected is None else selected
        for first in subjects:
            if first in self.members:
                continue
            group, waiting = set(), [first]
            while waiting:
                current = waiting.pop()
                if current not in group:
                    group.add(current)
                    waiting.extend(edges.get(current, ()))
            for cid in group:
                self.members[cid] = group
            if len(group) > 1:
                components.append(group)
        self.positions = (acquisition_positions.resolve(library, (r for r in rows if r["card_id"] in self.members))
                          if self.members else {})
        self.blocked = {}
        for group in components:
            if reason := self._problem(group):
                self.blocked.update(dict.fromkeys(group, reason))

    def _problem(self, group: set[str]) -> str:
        seen = {}
        uncertain = False
        for cid in sorted(group):
            position = self.positions.get(cid)
            if position is None or position.uncertain:
                uncertain = True
                continue
            for feed in sorted(position.feed_ids):
                previous, number = seen.setdefault(feed, (cid, position.ordinal))
                if number != position.ordinal:
                    return (f"{previous} was in position {number} and {cid} in position {position.ordinal} "
                            "of the same feeder pass. Keep those cards separate.")
        return UNKNOWN if uncertain else ""

    def pairing(self, a: str, b: str) -> str:
        if a not in self.members or b not in self.members or a == b:
            return UNKNOWN
        return self._problem(self.members[a] | self.members[b])

    def distinct(self, cid: str) -> list[str]:
        """Return one maximum set of proven, distinct slots. Never guess a match across passes."""
        feeds = defaultdict(dict)
        for member in sorted(self.members[cid]):
            position = self.positions.get(member)
            if position and not position.uncertain:
                for feed in position.feed_ids:
                    feeds[feed].setdefault(position.ordinal, member)
        if not feeds:
            return []
        # A tie affects only which observations illustrate the lower bound.
        # The unassigned captures need confirmation against these separate originals.
        slots = min(feeds.values(), key=lambda members: (-len(members), sorted(members.values())))
        return [slots[n] for n in sorted(slots)] if len(slots) > 1 else []


class Inventory:
    """Project a contradictory old group without editing the catalogue or committing a new link."""

    def __init__(self, library: Path, rows: list[dict], selected=None):
        self.rows = rows
        self.plans = {}
        self.blocked = {}
        self.invalid = set()
        if not any(r.get("duplicate") == duplicates.RESCAN and (selected is None or r["card_id"] in selected
                                                              or r.get("same_as") in selected) for r in rows):
            return
        check = Positions(library, rows, selected)
        self.blocked = check.blocked
        if not self.blocked:
            return
        affected = {}
        for cid in self.blocked:
            if cid in affected:
                continue
            group = sorted(check.members[cid])
            counted = check.distinct(cid)
            if not counted:
                # A missing receipt vetoes pooling, but cannot prove a second card exists.
                continue
            plan = dict(members=group, counted=counted, unassigned=[i for i in group if i not in counted])
            for member in group:
                affected[member] = plan
        if not affected:
            return
        copies = {r["card_id"]: dict(r) for r in rows if r["card_id"] in affected}
        if copies.keys() != affected.keys():
            return
        for cid, row in copies.items():
            if not _valid_transfer(row):
                self.invalid.update(affected[cid]["members"])
        for cid, row in copies.items():
            if cid in self.invalid:
                # An inconsistent transfer cannot select an arbitrary field or another group.
                # Show the stored owner details and withhold the repair until the record is checked.
                row[duplicates.MOVED_COLUMN] = ""
            row.update(duplicate="", same_as="", second_look="", rescan_target="", rescan_stamp="",
                       rescan_code="", rescan_reason="", rescan_suggestion="", rescan_run="")
        # Reuse the normal reversal of ownership. An edit made after a merge stays on its owner.
        duplicates.take_back(list(copies.values()))
        for cid, row in copies.items():
            plan = affected[cid]
            if cid in plan["unassigned"]:
                duplicates.hold(row, "Another pass contained multiple copies. Check both faces before linking.")
            elif cid != plan["counted"][0]:
                earlier = copies[plan["counted"][0]]
                if row.get("card_code") and row["card_code"] == earlier.get("card_code"):
                    row.update(duplicate=duplicates.COPY, same_as=earlier["card_id"])
        self.plans = affected
        self.rows = [copies.get(r["card_id"], r) for r in rows]

    def explain(self, view, saved):
        """Version all decisions against the stored rows, never the temporary projection."""
        from card_grading import activity

        cid = saved["card_id"]
        view.pop("position_review", None)
        view.pop("position_conflict", None)
        if cid in self.blocked:
            view["rescan_blocked"] = self.blocked[cid]
            view["feeder_hold"] = self.blocked[cid]
            view["edit_version"] = activity.version(saved)
            view["position_conflict"] = True
        if cid in self.plans:
            if cid in self.invalid:
                view["rescan_blocked"] += " " + OWNER_REVIEW
            else:
                view["position_review"] = self.plans[cid]


def check_change(library, rows, ids):
    """An ordinary edit must never assign projected owner data or silently remove evidence."""
    if ids:
        inventory = Inventory(library, rows, ids)
        if inventory.blocked:
            raise ApiError(REVIEW if inventory.plans else UNKNOWN, HTTPStatus.CONFLICT)


def check_spreadsheet(library, old, new, changes):
    """A spreadsheet can edit ordinary fields, but it cannot confirm a rescan or erase a feed.

    Use the saved rows from the same SQLite transaction. A projected recipient may hold another
    card's storage details. Looking only at the incoming sheet loses the very link we need to check.
    """
    from card_grading.catalogue import CatalogueChanged

    def preserve(cid, problem):
        raise CatalogueChanged(f"Check {cid} in cards.csv. {problem} Keep a copy of the spreadsheet, "
                               "restore the saved rows and review the card in CardAtlas. No edits were imported.")

    sources = {"load_id", "scanned_at", "source_digest", "manifest_sha256", "recovery_position", "capture_source",
               "folder_originals", "prior_pages", "image_revision", "dpi", "sides", "capture_checks", "scan_pairing"}
    sources.update(f"{side}_{field}" for side in ("front", "back")
                   for field in ("original", "file", "input_sha256", "crop_sha256", "backing", "backing_sha256"))
    for cid, delta in changes.items():
        before, after = old.get(cid, {}), new.get(cid, {})
        rescan = duplicates.RESCAN in (before.get("duplicate"), after.get("duplicate"))
        link_changed = rescan and (not before or not after or {"same_as", "duplicate"} & delta.keys())
        pending = duplicates.pending(before) or duplicates.pending(after)
        match_changed = pending and {"second_look", "rescan_target", "rescan_suggestion", "rescan_stamp",
                                     "rescan_code", "same_as", "duplicate"} & delta.keys()
        if link_changed or match_changed or duplicates.MOVED_COLUMN in delta:
            preserve(cid, "Review copy links and transferred details in the app.")
        if before.get("protection") and {
                "protection", "protected_input_sha256", "protected_pair_sha256"} & delta.keys():
            preserve(cid, "Check the protected image before changing its handling.")
        if before.get("inherited_set") and after and "inherited_set" in delta:
            preserve(cid, "Choose the set in Identify cards before changing this record.")
        if before and acquisition_positions.claims_position(before) and (not after or sources & delta.keys()):
            preserve(cid, "A saved feeder record is missing or its source changed.")
    if changes:
        # The structure is unchanged. An original may still have several unshown partners.
        for snapshot in (old, new):
            inventory = Inventory(library, list(snapshot.values()), set(changes))
            if inventory.blocked:
                cid = min(changes.keys() & inventory.blocked.keys())
                preserve(cid, inventory.blocked[cid])


def dispute(library: Path, members: list[dict]) -> str:
    """Recheck a measurement assembled from individual scans, even before a link is saved."""
    # Some older image-only comparisons have no catalogue IDs. Use distinct local keys
    # solely for this lookup, never for writes or evidence of a matching specimen.
    rows = [r if r.get("card_id") else r | {"card_id": f"@comparison/{i}"} for i, r in enumerate(members)]
    ids = {r["card_id"] for r in rows}
    if len(ids) != len(rows):
        return UNKNOWN
    return Positions(library, rows, ids)._problem(ids)


def require(library: Path, rows: list[dict], ids: set[str], *, proposed: Iterable[tuple[str, str]] = ()) -> None:
    """Check all simultaneous proposals as one change, before any copy can leave inventory."""
    if not ids:
        return
    check = Positions(library, rows, sorted(ids), proposed=proposed)
    if check.blocked:
        raise ApiError(next(iter(check.blocked.values())), HTTPStatus.CONFLICT)
