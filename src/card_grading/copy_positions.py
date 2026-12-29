"""A single pass through the rollers cannot supply two positions of one physical card.

The historical position can rule out a link. A different pass, an exact file match,
an empty receipt or the same position can never authorize one.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from http import HTTPStatus
from pathlib import Path

from card_grading import acquisition_positions, duplicates
from card_grading.app_settings import ApiError

UNKNOWN = ("The original feeder positions cannot be verified. "
           "Check the saved load and its original files before linking.")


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


def require(library: Path, rows: list[dict], ids: set[str], *, proposed: Iterable[tuple[str, str]] = ()) -> None:
    """Check all simultaneous proposals as one change, before any copy can leave inventory."""
    if not ids:
        return
    check = Positions(library, rows, sorted(ids), proposed=proposed)
    if check.blocked:
        raise ApiError(next(iter(check.blocked.values())), HTTPStatus.CONFLICT)
