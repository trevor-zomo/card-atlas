"""Search the local offline guide and rank matches without touching the catalogue."""

from __future__ import annotations

import hashlib
import heapq
import json
import threading
from collections import defaultdict
from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

from card_grading import guide_cache, identify, miscut, pricedb, sets

Key = tuple[str, str, str, str]  # normalized year, maker, number, full name
_MAX_RESULTS = 16


def name_key(value: str) -> str:
    return " ".join(identify._words(value))


def checklist_key(card: dict) -> Key:
    return (*pricedb.card_key(card), name_key(card["player"]))


class _Listing(NamedTuple):
    year: str
    brand: str
    number: str
    player: str
    ungraded: str
    text: str

    def card(self) -> dict:
        return {"year": self.year, "brand": self.brand, "card_number": self.number,
                "player": self.player, "ungraded": self.ungraded}


def _normalize(data: bytes) -> Iterator[tuple]:
    # Numbers and players recur across sets. Drop the cache when this build finishes.
    normalize = lru_cache(maxsize=8192)(name_key)
    for entry in json.loads(data)["sets"]:
        year, brand = entry["year"], entry["brand"]
        year_key, maker, _ = pricedb.card_key(entry)
        label = name_key(f"{year} {brand}")
        listings = []
        for card in entry["cards"]:
            number = card["number"]
            number_key = pricedb.number_key(year_key, maker, number)
            printed = normalize(number)
            names = card["player"].split(sets.NAMES_SEPARATOR)
            # The export has one amount per number. A shared number needs a fresh, named lookup.
            raw = (card.get("ungraded") or "") if len(names) == 1 else ""
            for name in names:
                player = normalize(name)
                if not player:
                    continue
                listings.append((number, number_key, name, player, raw, f"{player} {label} {printed}"))
        yield year, brand, year_key, maker, listings


def _listings(data: bytes) -> Iterator:
    """Persist normalized keys per set. Never mix two guides or deserialize executable objects."""
    if not isinstance(data, guide_cache.Guide):
        yield from _normalize(data)
        return
    key = hashlib.sha256(data).hexdigest()
    cached = guide_cache.read(data.index_path, key)
    if cached and cached[1] == str(guide_cache.SCHEMA):
        # Decode by set to keep the memory overhead bounded on large guides.
        for group in cached[0].splitlines():
            yield json.loads(group)
        return
    packed = bytearray()
    for group in _normalize(data):
        yield group
        packed.extend(json.dumps(group, separators=(",", ":")).encode())
        packed.append(10)
    guide_cache.write(data.index_path, key, str(guide_cache.SCHEMA), packed)


class Index:
    """One compact listing per printing. Only materialize card dictionaries for the matches we return."""

    def __init__(self, data: bytes):
        self.by_key: dict[Key, _Listing] = {}
        self.by_number: dict[str, list[Key]] = defaultdict(list)
        self.by_name: dict[str, list[Key]] = defaultdict(list)
        self.by_last: dict[str, list[Key]] = defaultdict(list)
        for year, brand, year_key, maker, listings in _listings(data):
            for number, number_key, name, player, raw, text in listings:
                key = (year_key, maker, number_key, player)
                self.by_key[key] = _Listing(year, brand, number, name, raw, text)
                self.by_name[player].append(key)
                self.by_last[player.rsplit(" ", 1)[-1]].append(key)
                self.by_number[number_key].append(key)

        # Sort once in the same order that breaks ties in _ranked. Keep just
        # references to keys and text so searching needn't look up every card.
        grouped: dict[tuple[str, str], list[Key]] = defaultdict(list)
        for key in self.by_key:
            grouped[key[:2]].append(key)
        self._per_set = []
        for keys in grouped.values():
            keys.sort()
            self._per_set.append((keys, [self.by_key[key].text for key in keys]))

    def __contains__(self, key: Key) -> bool:
        return key in self.by_key

    def get(self, key: Key | None) -> dict | None:
        listing = self.by_key.get(key) if key is not None else None
        return listing.card() if listing else None

    def search(self, query: str, normalized: str, *, reading: _Reading | None = None) -> Iterator[Key]:
        """Match all terms. With a reading, skip ties that cannot reach the top results."""
        terms = sorted(set(normalized.split()), key=len, reverse=True)
        if not terms:
            return
        exact = {q[1:].lower() for q in query.split() if q.startswith("#") and len(q) > 1}
        if exact:
            keys = {key for number in exact for key in self.by_number.get(number, ())}
            for key in keys:
                if all(term in self.by_key[key].text for term in terms):
                    yield key
            return

        # Check every card with individual evidence, even at the end of a set.
        # Year, maker, box and size contribute equal points to the remaining
        # cards within a set, so only the earliest matching ties can win.
        promoted = reading.promoted(self, normalized, query.lower().lstrip("#")) if reading else set()
        for key in promoted:
            if all(term in self.by_key[key].text for term in terms):
                yield key
        first, *rest = terms
        for keys, texts in self._per_set:
            count = 0
            for key, text in zip(keys, texts, strict=True):
                if first in text and (not rest or all(term in text for term in rest)) and key not in promoted:
                    yield key
                    count += 1
                    if reading and count == _MAX_RESULTS:
                        break


# Concurrent identity requests can arrive together when the guide first loads.
# Keep just the current guide and avoid building two copies on a cache miss.
_index_lock = threading.Lock()


@lru_cache(maxsize=1)
def _cached_index(data: bytes) -> Index:
    return Index(data)


def index(data: bytes) -> Index:
    with _index_lock:
        return _cached_index(data)


class _Reading:
    """Normalize the evidence once per request, keeping the two faces distinct."""

    def __init__(self, row: dict, record: dict, *, automatic: bool):
        reading = record.get("reading") or row
        self.front = name_key(reading.get("read_front") or "")
        self.back = name_key(reading.get("read_back") or "")
        self.number = (reading.get("read_number") or "").strip().lstrip("#").lower()
        player = name_key(reading.get("player") or "")
        self.names = {self.front, self.back, *(name_key(s) for s in sets._names_read(row)), player} - {""}
        self.year, maker, read_number = pricedb.card_key(reading)
        self.maker = maker.removesuffix(sets.MINI_SET) if maker else None
        self.numbers = {self.number, pricedb.card_key(row)[2], read_number} - {""}
        self.listed = {checklist_key(s): i for i, s in enumerate(record.get("suggestions") or [])}
        self.is_list = automatic and player == "CHECKLIST"
        self.printed = " ".join(identify.paired_name(reading)) if automatic else ""

    def suggestions(self, index: Index) -> set[Key]:
        """Only automatic matches must agree with corroborated text on both scans."""
        if self.printed:
            # A different sport can share the year, maker and number. Only in the set that was read
            # may it be the player's own card, with a digit of its number misread.
            of_set = self.year, sets._in_full(self.maker or "")
            return {key for key in index.by_name.get(self.printed, ()) if key[2] == self.number or (
                (key[0], key[1].removesuffix(sets.MINI_SET)) == of_set and sets.a_digit_apart(key[2], self.number))}

        # A saved suggestion may belong to a set that has since been removed.
        keys = {key for key in self.listed if key in index}
        for value in self.numbers:
            keys.update(index.by_number.get(value, ()))
        for name in self.names:
            keys.update(index.by_name.get(name, ()))
            if " " in name:
                keys.update(index.by_last.get(name.rsplit(" ", 1)[-1], ()))
        if self.is_list:
            # A previously saved name may be the first athlete printed in the list.
            return {key for key in keys if "CHECKLIST" in key[3].split() and (not self.listed or key in self.listed)}
        return keys

    def promoted(self, index: Index, query_name: str, query_number: str) -> set[Key]:
        """All keys eligible for a card-specific bonus from score or an exact manual match."""
        keys = {key for key in self.listed if key in index}
        for name in self.names | {query_name}:
            keys.update(index.by_name.get(name, ()))
        for number in self.numbers | {self.number, query_number}:
            keys.update(index.by_number.get(number, ()))
        return keys

    def score(self, key: Key) -> tuple[int, list[str]]:
        """Score the card itself before considering the set, box or size."""
        _, _, number, player = key
        points, reasons = 0, []
        if player == self.front:
            points += 52
            reasons.append("Name on front")
        if player == self.back:
            points += 17
            reasons.append("Name on back")
        if player in self.names and player not in (self.front, self.back) and not self.is_list:
            points += 38
            reasons.append("Name matches")
        if number == self.number:
            points += 52
            reasons.append("Number on back")
        elif number in self.numbers:
            points += 29
            reasons.append("Number matches")
        if key in self.listed:
            points += (29, 13, 9, 5, 3)[min(self.listed[key], 4)]
            reasons.append("Checklist series" if self.is_list else "Reader suggestion")
        return points, reasons


def _ranked(index: Index, row: dict, record: dict, hint: dict, size: str,
            query: str) -> Iterator[tuple[int, Key, list[str]]]:
    """A name and a printed number outweigh box context. Break equal scores by checklist key."""
    reading = _Reading(row, record, automatic=not query)
    context = pricedb.card_key(hint)[:2]
    query_name, query_number = name_key(query), query.lower().lstrip("#")
    possible = index.search(query, query_name, reading=reading) if query else reading.suggestions(index)
    for key in possible:
        other_year, other_maker, other_number, other_player = key
        points, reasons = reading.score(key)
        if not query and not points:
            if not any(sets._same_card_name(name, other_player) for name in reading.names):
                continue
            points += 15
            reasons.append("Similar name")
        if reading.year == other_year:
            points += 12
            reasons.append("Year matches")
        if reading.maker is not None and reading.maker == other_maker.removesuffix(sets.MINI_SET):
            points += 6
            reasons.append("Maker matches")
        if key[:2] == context:
            points += 10
            reasons.append("Common set in this box")
        if size in ("mini", "standard"):
            if other_maker.endswith(sets.MINI_SET) != (size == "mini"):
                points -= 40
                reasons.append("Size differs")
            elif size == "mini" or (other_year, other_maker + sets.MINI_SET, other_number, other_player) in index:
                points += 16 if size == "mini" else 0
                reasons.append("Measured size matches")
        if query:
            if other_player == query_name:
                points += 100
            if other_number == query_number:
                points += 60
        yield -points, key, reasons


def candidates(index: Index, row: dict, record: dict, hint: dict, size: str, query: str) -> list[dict]:
    """Keep a bounded number of results, even for a search that matches the entire checklist."""
    best = heapq.nsmallest(_MAX_RESULTS if query else 4, _ranked(index, row, record, hint, size, query))
    matches = []
    for _, key, reasons in best:
        card = index.by_key[key].card()
        if miscut.held(row):
            card["ungraded"] = ""
        card["reasons"] = reasons or ["Checklist search"]
        matches.append(card)
    return matches
