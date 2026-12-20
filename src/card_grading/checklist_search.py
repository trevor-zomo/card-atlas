"""Search the local offline guide and rank matches without touching the catalogue."""

from __future__ import annotations

import heapq
import json
import threading
from collections import defaultdict
from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

from card_grading import identify, miscut, pricedb, sets

Key = tuple[str, str, str, str]  # normalized year, maker, number, full name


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


class Index:
    """One compact listing per printing. Only materialize card dictionaries for the matches we return."""

    def __init__(self, data: bytes):
        self.by_key: dict[Key, _Listing] = {}
        self.by_number: dict[str, list[Key]] = defaultdict(list)
        self.by_name: dict[str, list[Key]] = defaultdict(list)
        self.by_last: dict[str, list[Key]] = defaultdict(list)
        for entry in json.loads(data)["sets"]:
            year, brand = entry["year"], entry["brand"]
            year_key, maker, _ = pricedb.card_key(entry)
            label = name_key(f"{year} {brand}")
            for card in entry["cards"]:
                number = card["number"]
                number_key = pricedb.number_key(year_key, maker, number)
                for name in card["player"].split(sets.NAMES_SEPARATOR):
                    player = name_key(name)
                    if not player:
                        continue
                    key = (year_key, maker, number_key, player)
                    text = f"{player} {label} {name_key(number)}"
                    self.by_key[key] = _Listing(year, brand, number, name, card.get("ungraded") or "", text)
                    self.by_name[player].append(key)
                    self.by_last[player.rsplit(" ", 1)[-1]].append(key)
                    self.by_number[number_key].append(key)

    def __contains__(self, key: Key) -> bool:
        return key in self.by_key

    def get(self, key: Key | None) -> dict | None:
        listing = self.by_key.get(key) if key is not None else None
        return listing.card() if listing else None

    def search(self, query: str, normalized: str) -> Iterator[Key]:
        """A #number narrows the search, but the remaining words still have to match."""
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

        first, *rest = terms
        for key, listing in self.by_key.items():
            if first in listing.text and (not rest or all(term in listing.text for term in rest)):
                yield key

    def suggested(self, numbers: set[str], names: set[str], listed: dict) -> set[Key]:
        """Unrecognized OCR text must not add empty buckets to a shared index."""
        keys = set(listed)
        for value in numbers:
            keys.update(self.by_number.get(value, ()))
        for name in names:
            keys.update(self.by_name.get(name, ()))
            if " " in name:
                keys.update(self.by_last.get(name.rsplit(" ", 1)[-1], ()))
        return keys


# Concurrent identity requests can arrive together when the guide first loads.
# Keep just the current guide and avoid building two copies on a cache miss.
_index_lock = threading.Lock()


@lru_cache(maxsize=1)
def _cached_index(data: bytes) -> Index:
    return Index(data)


def index(data: bytes) -> Index:
    with _index_lock:
        return _cached_index(data)


def _ranked(index: Index, row: dict, record: dict, hint: dict, size: str,
            query: str) -> Iterator[tuple[int, Key, list[str]]]:
    """A name and a printed number outweigh box context. Break equal scores by checklist key."""
    reading = record.get("reading") or row
    front = name_key(reading.get("read_front") or "")
    back = name_key(reading.get("read_back") or "")
    number = (reading.get("read_number") or "").strip().lstrip("#").lower()
    player = name_key(reading.get("player") or "")
    names = {front, back, *(name_key(s) for s in sets._names_read(row)), player} - {""}
    year, maker, read_number = pricedb.card_key(reading)
    numbers = {number, pricedb.card_key(row)[2], read_number} - {""}
    context = pricedb.card_key(hint)[:2]
    listed = {checklist_key(s): i for i, s in enumerate(record.get("suggestions") or [])}
    is_list = player == "CHECKLIST" and not query
    printed = " ".join(identify.paired_name(reading)) if not query else ""
    query_name, query_number = name_key(query), query.lower().lstrip("#")
    possible = index.search(query, query_name) if query else index.suggested(numbers, names, listed)
    for key in possible:
        other_year, other_maker, other_number, other_player = key
        # A different sport can share the year, maker and number. Restrict
        # automatic suggestions when the two scans corroborate a full name.
        if printed and (other_player != printed or other_number != number):
            continue
        if not query and key not in index:
            continue
        if is_list and ("CHECKLIST" not in other_player.split() or (listed and key not in listed)):
            # A previously saved name may be the first athlete printed in the list.
            continue
        points, reasons = 0, []
        if other_player == front:
            points += 52
            reasons.append("Name on front")
        if other_player == back:
            points += 17
            reasons.append("Name on back")
        if other_player in names and other_player not in (front, back) and not is_list:
            points += 38
            reasons.append("Name matches")
        if other_number == number:
            points += 52
            reasons.append("Number on back")
        elif other_number in numbers:
            points += 29
            reasons.append("Number matches")
        if key in listed:
            points += [29, 13, 9, 5, 3][min(listed[key], 4)]
            reasons.append("Checklist series" if is_list else "Reader suggestion")
        if not query and not points:
            if any(sets._same_card_name(name, other_player) for name in names):
                points += 15
                reasons.append("Similar name")
            else:
                continue
        if year == other_year:
            points += 12
            reasons.append("Year matches")
        if maker and maker.removesuffix("mini") == other_maker.removesuffix("mini"):
            points += 6
            reasons.append("Maker matches")
        if key[:2] == context:
            points += 10
            reasons.append("Common set in this box")
        if size in ("mini", "standard"):
            if other_maker.endswith("mini") != (size == "mini"):
                points -= 40
                reasons.append("Size differs")
            elif size == "mini" or (other_year, other_maker + "mini", other_number, other_player) in index:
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
    best = heapq.nsmallest(16 if query else 4, _ranked(index, row, record, hint, size, query))
    matches = []
    for _, key, reasons in best:
        card = index.by_key[key].card()
        if miscut.held(row):
            card["ungraded"] = ""
        card["reasons"] = reasons or ["Checklist search"]
        matches.append(card)
    return matches
