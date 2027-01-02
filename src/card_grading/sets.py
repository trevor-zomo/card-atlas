"""The sets that the cards of a library belong to: what a set holds, what the library has of it and what is missing.

USAGE:
    card-grading-sets --library ./my_cards
    card-grading-sets --library ./my_cards --missing 1981 Fleer
    card-grading-sets --library ./my_cards --add 1981 Fleer --list fleer81.txt --source "sportscardspro.com"
    card-grading-sets --library ./my_cards --sport football --add 1976 Topps --list football76.txt --source "My list"

The first lists every set that the library has cards of: how many of its cards are there, how
many are missing and how many are there more than once. ``--missing`` lists the cards of one set
that are still missing (with ``--output``, as a CSV file to take along).

The checklist in ``prices.db`` has one row per card number. Its CSV export looks like this:

    year,brand,card_number,player,source,as_of
    1981,FLEER,650,REGGIE JACKSON,sportscardspro.com 1981 Fleer price list,2026-11-18

``--add`` fills it for one set from a list of all its cards with their prices, one card (or
variation of a card) per line, as a price list of the set gives them:

    Reggie Jackson #650|1.86|31.00|166.71
    Graig Nettles [Craig on Back] #87|11.42|149.98|920.68
    Fernando Valenzuela #140 [RC]|3.28|61.00|668.81

that is: the name, in square brackets what tells a variation apart, the card number, ``[RC]`` for
a rookie card, and the prices ungraded, as a grade 9 and as a PSA 10 (empty when not known). The
same list replaces the set's lines in the price guide (see ``card-grading-prices``). To include
lower grades and per-card sources, append ``|psa8|psa7|psa6|price source`` after the PSA 10.
Optional grades 5 through 1 follow the source in descending order. Leave unknown prices blank.
With ``--fill-prices``, a partial list fills empty prices on existing, uniquely matched printings.
The original checklist, prices, source and date stay in place. Added quotes carry their own source and date.
Use ``--sport football``, ``--sport basketball`` or ``--sport hockey`` to keep each sport under its own maker label.
Repeat ``--add YEAR MAKER --list FILE`` for multiple sets of one sport. Give one shared ``--source`` or one per list.

The checklist is also what the cards that were read are held against: a card number that the set
gives to another player was misread, and a name that was read a letter off is put right.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import difflib
import operator
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from card_grading import (
    capture,
    catalogue,
    duplicates,
    identify,
    identify_media,
    identity_drafts,
    pricedb,
    prices,
    scans,
)
from card_grading.capture import CATALOGUE_FILE, catalogue_lock, read_catalogue
from card_grading.loads import load_key

CHECKLIST_FILE = pricedb.CHECKLIST_FILE
CHECKLIST_COLUMNS = pricedb.CHECKLIST_COLUMNS
# Between the names of a card number that has several: variations that show different players.
# (Not " / ": the title of a card with several players has that between their names.)
NAMES_SEPARATOR = pricedb.NAMES_SEPARATOR
# A set of cards of the mini size is held under its maker's name with this after it ("TOPPS MINI"),
# which ends the maker's name as the sets are found by ("toppsmini")
MINI_BRAND, MINI_SET = " MINI", "mini"
# A line of a set's list: a name and the card number, with remarks in square brackets before or
# after the number: what tells a variation apart, and RC for a rookie card. (One list has "/8"
# behind a number, which says nothing.)
LIST_LINE = pricedb.LIST_LINE
ROOKIE_REMARK = pricedb.ROOKIE_REMARK
# A PSA 10 price is only kept beside a grade 9 price, and when it is at most this many times that:
# the PSA 10 price of a card that seldom sells is one sale to a collector who needed it for a set
MAX_PSA10_FACTOR = pricedb.MAX_PSA10_FACTOR
# Words in the title of a card that shows no one player: the model reads a name on such a card
# (the first of a checklist, one of three players), which the set's list cannot agree with
NO_PLAYER_WORDS = {"CHECKLIST", "LEADERS", "LEADER", "TEAM", "ROOKIE", "ROOKIES", "STARS", "FUTURE", "RECORD",
                   "SERIES", "WORLD", "PLAYOFFS", "PLAYOFF", "GAME", "HIGHLIGHTS", "HIGHLIGHT", "THREAT",
                   "CHAMPIONSHIP", "CHAMPIONSHIPS", "CHAMPIONS", "PROSPECTS", "MVP", "MVPS", "MVP'S", "ALL",
                   "INFIELDERS", "OUTFIELDERS", "CATCHERS", "PITCHERS", "RELIEVERS", "MANAGERS"}
NAMES_IN_NOTE = re.compile(r"front \((.*?)\) and back \((.*?)\)")
NOTE_NAME_DIFFERS = "the name differs between"
# What a phone or a Mac says of its own reading. It picks the card from these same lists, so that they
# always agree with it: its caution stays until someone has looked at the card
NOTE_READ_ON_DEVICE = "Read on "
# Under the same card number, a name that differs from the set's in one word only is still that
# name when the two words are this much alike ("RUELLE" for "RUHLE")
MIN_WORD_LIKENESS = 0.7


class SetError(Exception):
    """The list of a set could not be read or written; the message says why."""


class Checklist:
    """What the sets hold: every card by its key (year, maker, card number), and the cards of every set."""

    def __init__(self, entries: list[dict]):
        self.cards = {prices._key(entry): entry for entry in entries}
        self.sets: dict[tuple[str, str], list[dict]] = {}
        # the cards of all sets that bear a number: to find the set of a card whose year or maker was not read
        self.numbered: dict[str, list[dict]] = {}
        for key, entry in self.cards.items():
            self.sets.setdefault(key[:2], []).append(entry)
            self.numbered.setdefault(key[2], []).append(entry)

    def knows(self, name: str) -> bool:
        """Whether any set has a card under this very name."""
        return any(entry["player"] == name for entry in self.cards.values())


def load_checklist(library: Path) -> Checklist | pricedb.SqliteChecklist:
    """The checklist of a library (backed by ``prices.db`` when available); empty when it has none."""
    if not any((library / name).is_file() for name in (CHECKLIST_FILE, pricedb.DB_FILE, prices.GUIDE_FILE)):
        return Checklist([])
    try:
        return pricedb.SqliteChecklist(library)
    except pricedb.PriceDbError as error:
        raise SetError(str(error)) from error


@lru_cache(maxsize=4096)
def _number_order(number: str) -> tuple:
    """Sort key that puts card 9 before card 10, and 98T after 98."""
    digits = re.search(r"\d+", number)
    return (int(digits.group()) if digits else 0, number)


def parse_list(lines: list[str]) -> list[dict]:
    """Parse raw, 9, 10, then optional 8, 7, 6, source and grades 5 down to 1.

    Lines without a card number (a complete set, a box) are left out.
    """
    def amount(text: str) -> str:
        return pricedb.parse_amount(text, allow_zero=False)

    cards = []
    for line in lines:
        title, *amounts = (part.strip() for part in line.split("|"))
        match = LIST_LINE.match(title)
        if not match:
            continue
        fields = amounts + [""] * 12
        ungraded, grade9, psa10, psa8, psa7, psa6 = map(amount, fields[:6])
        lower = {prices.GRADED_FIELDS[g]: amount(fields[12 - g]) for g in range(1, 6)}
        if psa10 and (not grade9 or float(psa10) > MAX_PSA10_FACTOR * float(grade9)):
            psa10 = ""
        remarks = [" ".join(remark.upper().split()) for remark in re.findall(r"\[([^\]]*)\]",
                                                                             match["before"] + match["after"])]
        cards.append({"card_number": match["number"].upper(), "name": " ".join(match["name"].upper().split()),
                      "variation": ", ".join(remark for remark in remarks if remark and remark != ROOKIE_REMARK),
                      "rookie": ROOKIE_REMARK in remarks, "price_ungraded": ungraded, "price_psa9": grade9,
                      "price_psa10": psa10, "price_psa8": psa8, "price_psa7": psa7, "price_psa6": psa6,
                      "source": fields[6], **lower})
    return cards


def left_out(lines: list[str]) -> list[str]:
    """The lines of a set's list that ``parse_list`` leaves out: those without a card number."""
    return [line for line in lines if line.strip() and not LIST_LINE.match(line.split("|")[0].strip())]


def _lines_of(path: Path, columns: list[str]) -> list[dict]:
    """The lines of a library's checklist or price guide, by the names in its first line.

    Every reader of these files takes a space after a comma as no part of a name. A file without the
    columns that a card is found by would be written back without what its lines say: that is an error.
    """
    if not path.is_file():
        return []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
            lines = list(reader)
    except UnicodeDecodeError as error:
        raise SetError(f"{path} cannot be read ({error}): save it as CSV in UTF-8") from error
    missing = [column for column in prices.GUIDE_KEY_COLUMNS if column not in reader.fieldnames]
    if missing and reader.fieldnames:
        raise SetError(f"{path} has no column {', '.join(missing)}: its first line has to be {','.join(columns)}")
    return lines


def add_set(library: Path, year: str, brand: str, lines: list[str], source: str = "",
            as_of: str | None = None) -> tuple[int, int]:
    """Put the list of a set into the library's checklist and price guide, in place of what they had of the set.

    Returns the number of cards of the set, and the number of lines (cards and variations) that
    have a price.
    """
    return add_sets(library, [(year, brand, lines, source)], as_of)[0]


def _set_rows(year: str, brand: str, lines: list[str], source: str, as_of: str) -> tuple[list[dict], list[dict]]:
    """Build both lists for a set before changing any files."""
    cards = parse_list(lines)
    if not cards:
        raise SetError("The list holds no line with a card number, such as: Reggie Jackson #650|1.86|31.00|166.71")
    brand = brand.upper()
    of_this_set = prices._key({"year": year, "brand": brand})[:2]
    if not re.match(r"\d{4}\b", year):
        raise SetError(f"{year} is not a year: the year of the set comes first, and then its maker")

    # one line per card number; the names of a number that shows different players are all kept
    names: dict[str, list[str]] = {}
    for card in cards:
        try:
            card["card_number"] = pricedb.import_number(*of_this_set, card)
        except pricedb.PriceDbError as error:
            raise SetError(str(error)) from error
        known = names.setdefault(card["card_number"], [])
        if card["name"] not in known:
            known.append(card["name"])
    checklist = [{"year": year, "brand": brand, "card_number": number, "player": NAMES_SEPARATOR.join(known),
                  "source": source, "as_of": as_of}
                 for number, known in sorted(names.items(), key=lambda item: _number_order(item[0]))]
    listed = [{"year": year, "brand": brand, "card_number": card["card_number"],
               "player": card["name"] + (f" ({card['variation']})" if card["variation"] else "")
               + (" (ROOKIE CARD)" if card["rookie"] else ""),
               **{key: card[key] for key in prices.PRICE_FIELDS}, "source": card["source"] or source, "as_of": as_of}
              for card in cards]
    return checklist, pricedb.guide_printings(listed)


def _check_list_mirrors(library: Path) -> None:
    try:
        pricedb.check_list_mirrors(library)
    except pricedb.PriceDbError as error:
        raise SetError(str(error)) from error


def add_sets(library: Path, listings: Iterable[tuple[str, str, list[str], str]],
             as_of: str | None = None) -> list[tuple[int, int]]:
    """Validate the full batch before updating the checklist and prices together."""
    as_of = as_of or datetime.date.today().isoformat()
    replacing = set()
    checklist, priced, counts = [], [], []
    for year, brand, lines, source in listings:
        key = prices._key({"year": year, "brand": brand})[:2]
        if key in replacing:
            raise SetError(f"More than one list for {year} {brand}. Combine its lines in one file.")
        replacing.add(key)
        cards, entries = _set_rows(year, brand, lines, source, as_of)
        counts.append((len(cards), sum(map(pricedb.has_price, entries))))
        checklist.extend(cards)
        priced.extend(entries)
    if not counts:
        return []

    if not catalogue.csv_mirror():
        try:
            priced.sort(key=lambda row: _number_order(row["card_number"]))
            pricedb.replace_sets(library, replacing, checklist, priced)
        except pricedb.PriceDbError as error:
            raise SetError(str(error)) from error
        return counts

    library.mkdir(parents=True, exist_ok=True)
    with catalogue_lock(library), tempfile.TemporaryDirectory(dir=library) as folder:
        _check_list_mirrors(library)
        staging = Path(folder)
        for file, columns, new in ((CHECKLIST_FILE, CHECKLIST_COLUMNS, checklist),
                                   (prices.GUIDE_FILE, prices.GUIDE_COLUMNS, priced)):
            path = library / file
            kept = []
            if before := _lines_of(path, columns):
                kept = [row for row in before if prices._key(row)[:2] not in replacing]
                if file == prices.GUIDE_FILE:
                    # A short list can coexist with previously collected lower grades.
                    # A different player or variation at the same number must never inherit them.
                    previous = {(prices._key(row), (row.get("player") or "").strip().upper()): row for row in before
                                if prices._key(row)[:2] in replacing}
                    for row in new:
                        earlier = previous.get((prices._key(row), row["player"]))
                        if not earlier:
                            continue
                        pricedb.keep_lower_prices(row, earlier)
            rows = sorted(kept + new, key=lambda row: (row.get("year") or "", (row.get("brand") or "").upper(),
                                                       _number_order(row.get("card_number") or "")))
            staged = staging / file
            with staged.open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=columns, restval="", extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            if path.is_file():
                # Neither widen a private library's permissions nor override a stricter umask.
                staged.chmod(staged.stat().st_mode & path.stat().st_mode & 0o777)
        _replace_lists(library, staging)
    return counts


def fill_prices(library: Path, listings: Iterable[tuple[str, str, list[str], str]]) -> int:
    """Apply a partial price list without replacing a checklist, a quote or a different printing."""
    today = datetime.date.today().isoformat()
    path = library / prices.GUIDE_FILE
    if not path.is_file() and (catalogue.csv_mirror() or not (library / pricedb.DB_FILE).is_file()):
        raise SetError("Import the complete set before filling prices from a partial list.")

    def printing(row):
        return prices._key(row), row["player"].strip().upper()

    additions = {}
    for year, brand, lines, source in listings:
        _, entries = _set_rows(year, brand, lines, source, today)
        entries = [entry for entry in entries if pricedb.has_price(entry)]
        if not entries or any(line.strip() for line in left_out(lines)):
            raise SetError(f"Check the card numbers and prices in the partial list for {year} {brand}.")
        for entry in entries:
            key = printing(entry)
            if not entry["source"] or key in additions:
                raise SetError("Give each printing once with its price source.")
            additions[key] = entry

    if not catalogue.csv_mirror():
        try:
            return pricedb.fill_quotes(library, additions, today)
        except pricedb.PriceDbError as error:
            raise SetError(str(error)) from error

    with catalogue_lock(library), tempfile.TemporaryDirectory(dir=library) as folder:
        _check_list_mirrors(library)
        staged = Path(folder) / path.name
        seen = set()
        count = 0
        with (path.open(newline="", encoding="utf-8-sig") as original,
              staged.open("w", newline="", encoding="utf-8") as out):
            rows = csv.DictReader(original)
            fields = rows.fieldnames or []
            if not set(prices.GUIDE_KEY_COLUMNS + ["player"]) <= set(fields):
                raise SetError("The price guide needs a year, maker, number and player for every printing.")
            writer = csv.DictWriter(out, fieldnames=list(dict.fromkeys([*fields, *prices.GUIDE_COLUMNS])))
            writer.writeheader()
            for row in rows:
                key = printing(row)
                if addition := additions.get(key):
                    if key in seen:
                        raise SetError(f"More than one printing matches {row['player']} #{row['card_number']}.")
                    seen.add(key)
                    labels = []
                    for field in prices.PRICE_FIELDS:
                        if addition[field] and not (row.get(field) or "").strip():
                            row[field] = addition[field]
                            labels.append(pricedb.PRICE_LABELS[field])
                    if labels:
                        detail = f"{', '.join(labels)} ({addition['source']}, {today})"
                        row["source"] = " · ".join(filter(None, [row.get("source"), detail]))
                        count += len(labels)
                writer.writerow(row)
        if missing := additions.keys() - seen:
            (_, _, number), name = min(missing)
            raise SetError(f"No exact guide entry for {name} #{number}. Check the sport, set and printing.")
        if count:
            staged.chmod(staged.stat().st_mode & path.stat().st_mode & 0o777)
            staged.replace(path)
        return count


def _replace_lists(library: Path, staging: Path) -> None:
    """Keep a failed price-guide replacement from leaving a mismatched checklist."""
    checklist = library / CHECKLIST_FILE
    previous = staging / "previous.csv"
    if checklist.is_file():
        shutil.copy2(checklist, previous)
    new_checklist = staging / CHECKLIST_FILE
    new_guide = staging / prices.GUIDE_FILE
    try:
        new_checklist.replace(checklist)
        new_guide.replace(library / prices.GUIDE_FILE)
    except BaseException:
        # A signal may arrive just after either rename has completed.
        if not new_checklist.exists() and new_guide.exists():
            if previous.exists():
                previous.replace(checklist)
            else:
                checklist.unlink()
        raise


def _names_read(row: dict) -> list[str]:
    """The names that were read on a card: the one in the catalogue, and those of its two sides when they differed."""
    found = NAMES_IN_NOTE.search(row.get("identify_note") or "")
    return [name for name in (row.get("player") or "", *(found.groups() if found else ())) if name.strip()]


def _same_card_name(read: str, listed: str) -> bool:
    """Whether a name that was read is the name that the set has under the same card number."""
    if prices._same_player(read, listed):
        return True
    ours, theirs = identify._words(read), identify._words(listed)
    different = [(a, b) for a, b in zip(ours, theirs, strict=False) if a != b]
    return (len(ours) == len(theirs) > 1 and len(different) == 1
            and difflib.SequenceMatcher(None, *different[0]).ratio() >= MIN_WORD_LIKENESS)


# the numbers that a checklist holds, in its title ("CHECKLIST 459-506")
CHECKLIST_RANGE = re.compile(r"(\d+)\s*-\s*(\d+)")
# Each side of a checklist lists about half of them, and its first line is what is read: the numbers of the
# two names are at least this part of all of them apart, and the lower one is among the first few
CHECKLIST_APART = 0.25
CHECKLIST_FIRST_LINES = 3
# Cards that lie next to each other in a stack that is in order are at most about this far apart in number
BESIDE = 3


def _lists(entry: dict) -> range:
    """The numbers that a checklist holds, as its title gives them; none for any other card."""
    span = CHECKLIST_RANGE.search(entry["player"]) if "CHECKLIST" in identify._words(entry["player"]) else None
    return range(int(span[1]), int(span[2]) + 1) if span else range(0)


def _has_position(row: dict) -> bool:
    """Whether the position of a player was read on the front of a card."""
    return identify.position_name(row.get("player_position") or "") not in ("", identify.POSITIONS["MGR"])


def _shows_manager(row: dict, names: list[str]) -> bool:
    """Whether the front of a card names a manager, as that of a team's own card does."""
    return (identify.position_name(row.get("player_position") or "") == identify.POSITIONS["MGR"]
            or any({"MGR", "MANAGER"} & set(identify._words(name)) for name in names))


def _card_named(name: str, cards: list[dict]) -> dict | None:
    """The card of a set that has a name that was read, word for word or but for a letter; None when none has.

    The words may come in another order and with the position after them, as the back of a
    team's card lists its players ("ALOMAR, SANDY/2B").
    """
    words = [word for word in identify._words(name) if word not in identify.POSITIONS]

    def is_name(listed: str) -> bool:
        theirs = identify._words(listed)
        return bool(words) and (sorted(words) == sorted(theirs)
                                or identify._nearly_equal("".join(words), "".join(theirs)))
    return next((entry for entry in cards if any(is_name(listed) for listed in entry["player"].split(NAMES_SEPARATOR))),
                None)


def _digit_off(row: dict, names: list[str], entry: dict, cards: list[dict]) -> dict | None:
    """The set's card of a player who was read on a card, when its number is one digit off the one that was read.

    That number was misread then, though the card that has it does not contradict the name: it shows no
    one player ("CHECKLIST 110-168"), or one of the same surname (Mike Ryan for Nolan Ryan). None when
    the title of that card holds the name in full, or when that card is a checklist that lists the player.
    """
    title = identify._words(entry["player"])
    for name in dict.fromkeys(names):
        if all(any(identify._nearly_equal(word, titled) for titled in title) for word in identify._words(name)):
            continue
        card = _card_named(name, [entry, *cards])   # (a star may have two cards of a set, one after the other)
        if card is None or card is entry:
            continue
        number, was_read = prices._key(card)[2], prices._key(entry)[2]
        if number.isdigit() and int(number) in _lists(entry) and not _has_position(row):
            continue
        # (with a text before them, as single digits are too short to be compared by themselves)
        if identify._nearly_equal("number" + number, "number" + was_read):
            return card
    return None


def _listing(row: dict, names: list[str], cards: list[dict]) -> dict | None:
    """The card of a set that lists other cards of it, when what was read on a card are lines of such a list.

    The model reads the first line of a list as the card's own number and player, and they agree
    with the set's list as the lines of a list do: so a 1981 Fleer checklist passed for Dave
    Winfield, the first player on its back. Two cards list cards:

    - a team's own card: its front names the team, as the set's list names that card ("CHICAGO
      CUBS"), or the team's manager, and its back lists the team's players. It is the set's
      card of that team.
    - a checklist: the two sides name two cards of the set. It is the set's one checklist whose
      numbers ("CHECKLIST 459-506") hold both, as the first lines of its two halves.

    The front of one card with the back of another names two cards of the set as well, when the backs
    of a stack slipped by one. Those lie next to each other as a rule, and the front of a player's
    card names a position.
    """
    named = [entry for entry in (_card_named(name, cards) for name in dict.fromkeys(names)) if entry is not None]
    numbers = {int(number) for number in (prices._key(entry)[2] for entry in named) if number.isdigit()}

    def unless_beside(team: dict) -> dict | None:
        """The card of a team, unless what was read besides is a card next to it: its back is of that one then."""
        number = prices._key(team)[2]
        return None if number.isdigit() and any(0 < abs(int(number) - other) <= BESIDE for other in numbers) else team

    manager = _shows_manager(row, names)
    of_team = next((entry for entry in named if identify.is_team_card(entry["player"])), None)
    differing = NAMES_IN_NOTE.search(row.get("identify_note") or "")
    front = differing[1] if differing else row.get("player") or ""
    if of_team is not None and (manager or not _has_position(row) or _card_named(front, cards) is of_team):
        return unless_beside(of_team)
    club = identify.team_name(row.get("team") or "")
    if manager and club in identify.CLUBS:
        teams = [entry for entry in cards
                 if identify.is_team_card(entry["player"]) and identify.club_of(entry["player"]) == club]
        if len(teams) == 1:
            return unless_beside(teams[0])
    if len(numbers) < 2:
        return None
    holding = [entry for entry in cards if all(number in _lists(entry) for number in numbers)]
    if len(holding) != 1:
        return None
    listed, lowest = _lists(holding[0]), min(numbers)
    two_halves = max(numbers) - lowest >= CHECKLIST_APART * len(listed)
    first_line = lowest < listed.start + CHECKLIST_FIRST_LINES
    return holding[0] if two_halves and (first_line or not _has_position(row)) else None


def _is_mini(row: dict) -> bool:
    return row.get(capture.SIZE_COLUMN) == scans.MINI


def _mini_set(row: dict, checklist: Checklist) -> str | None:
    """The maker under which the checklist holds the mini set of a card of the mini size, when it holds one.

    The 1975 Topps Mini is the 1975 Topps set at nine tenths of the size: the same cards, numbers
    and print, so that only the size of a card tells which of the two sets it is of.
    """
    year, brand, _ = prices._key(row)
    if not _is_mini(row) or not brand or brand.endswith(MINI_SET) or (year, brand + MINI_SET) not in checklist.sets:
        return None
    return (row.get("brand") or "").strip().upper() + MINI_BRAND


# the makers that a card names by their initials
MAKER_INITIALS = {"tcg": "topps"}
# what the lists put behind the maker, and a card does not print ("TOPPS FOOTBALL", "TOPPS MINI")
KIND_OF_SET = re.compile(r"(?<=.)(football|basketball|hockey|mini)$")


def _of_initials(maker: str) -> str:
    """The maker whose initials a name begins with ("T.C.G. PRTD. IN U.S.A." is Topps); empty for any other name."""
    return next((name for initials, name in MAKER_INITIALS.items() if maker.startswith(initials)), "")


def _in_full(maker: str) -> str:
    """The name of a maker, also when it was read by its initials."""
    return _of_initials(maker) or maker


def _makers(entry: dict) -> tuple[str, str]:
    """The maker of a card that is listed or known, as the lists name it and as the card prints it."""
    maker = prices._key(entry)[1]
    return maker, KIND_OF_SET.sub("", maker)


def _listed_maker(row: dict, checklist: Checklist) -> str:
    """The maker that was read on a card, when it is one that the lists have a card of this number by: not
    initials, nor a name that was misread. Empty for any other."""
    _, maker, number = prices._key(row)
    return maker if any(maker in _makers(entry) for entry in checklist.numbered.get(number, [])) else ""


def _listed_like(row: dict, checklist: Checklist, maker: str) -> list[dict]:
    """The cards of the lists that have the number, the size and (but for a letter) a name that were read on a card.
    Those of one maker, or of all when that is empty."""
    names = ["".join(identify._words(name)) for name in _names_read(row)]
    return [entry for entry in checklist.numbered.get(prices._key(row)[2], [])
            if prices._key(entry)[1].endswith(MINI_SET) == _is_mini(row)   # a set of minis: cards of that size
            and maker in ("", *_makers(entry))
            and any(identify._nearly_equal(name, "".join(identify._words(listed)))
                    for name in names for listed in entry["player"].split(NAMES_SEPARATOR))]


def _of_a_near_year(row: dict, checklist: Checklist) -> dict | None:
    """The card that was read in a set of its maker whose year is next to the one that was read, or one digit off.

    That year may have been misread then: a back also prints the years of the player's seasons.
    """
    year, maker, _ = prices._key(row)
    if not maker or not re.fullmatch(r"\d{4}", year):
        return None
    return next((entry for entry in _listed_like(row, checklist, maker) if re.fullmatch(r"\d{4}", entry["year"])
                 and (abs(int(entry["year"]) - int(year)) == 1
                      or sum(a != b for a, b in zip(entry["year"], year, strict=True)) == 1)), None)


def is_less(read: dict, known: dict) -> bool:
    """Whether a reading gives less of a card than is known of it, and nothing that is not known."""
    year, maker, number = prices._key(read)
    of_year, _, of_number = prices._key(known)
    players = [name for name in (known.get("player") or "").split(NAMES_SEPARATOR) if name]
    return (any(known.get(field) and not read.get(field) for field in identify.CODE_FIELDS)
            and year in ("", of_year) and number in ("", of_number)
            and _in_full(maker) in ("", *map(_in_full, _makers(known)))
            and all(any(_same_card_name(name, player) for player in players) for name in _names_read(read)))


def _set_of(row: dict, checklist: Checklist) -> dict | None:
    """The card of the one set in which the number that was read belongs to the player that was read.

    For a card whose year or maker was not read, or was read as a set that the checklist does
    not hold: older cards do not print the year, and name the maker by its initials. A year that
    was read narrows the sets down, and so does a maker. A card of which both were read is of a
    set of that year and maker, under another sport ("O-PEE-CHEE HOCKEY"), or of one that the
    lists lack: not of the one that they have such a card of (the O-Pee-Chee cards have the numbers
    and names of the Topps set). That takes a maker that they have a card of this number by, of
    whatever year: any other counts as misread. Few sets have minis: the size of a card says more
    than the year and the maker that were read.
    """
    year, maker, _ = prices._key(row)
    mini = _is_mini(row)
    listed_maker = _listed_maker(row, checklist)
    cards = _listed_like(row, checklist, "" if mini else listed_maker or _of_initials(maker))
    of_that_year = [entry for entry in cards if entry["year"] == year]
    if not of_that_year and listed_maker and year and not mini:
        return None
    cards = of_that_year or cards
    return cards[0] if len(cards) == 1 else None


def _unlisted_read(row: dict, checklist: Checklist) -> bool:
    """The same year, maker and number can belong to a card in another sport."""
    name = identify.paired_name(row)
    if not name or not all(key := prices._key(row)):
        return False
    entry = checklist.cards.get(key)
    return not entry or all(identify._words(title) != name for title in entry["player"].split(NAMES_SEPARATOR))


def a_digit_apart(number: str, was_read: str) -> bool:
    """Whether a card number was read with one digit wrong, missing or too many. (A letter behind a number is none:
    it tells the cards apart that share it.)"""
    # (with a text before them, as single digits are too short to be compared by themselves)
    return (number.isdigit() and was_read.isdigit()
            and identify._nearly_equal("number" + number, "number" + was_read))


def _own_card(row: dict, checklist: Checklist) -> dict | None:
    """The card of the lists that both faces of a card name, when they have it but for what is easily misread.

    That is a letter of the name (when no card of the set has the very name), a digit of the number, or the
    maker, which older cards name by its initials. The size of a mini says more than its year and maker.
    """
    year, maker, number = prices._key(row)
    of_set = _set_of(row, checklist) if _is_mini(row) or _of_initials(maker) else None
    cards = checklist.sets.get(prices._key(of_set)[:2] if of_set else (year, _in_full(maker))) or []
    name = "".join(identify._words(row["player"]))

    def named(alike) -> dict[str, dict]:
        return {prices._key(entry)[2]: entry for entry in cards if any(
            alike(name, "".join(identify._words(listed))) for listed in entry["player"].split(NAMES_SEPARATOR))}

    own = named(operator.eq) or named(identify._nearly_equal)
    return own.get(number) or next((entry for listed, entry in own.items() if a_digit_apart(listed, number)), None)


def _as_both_faces_say(row: dict, remarks: list[str], checklist: Checklist) -> dict | None:
    """What becomes of a card that both faces name alike, and that the lists do not have as it was read.

    It may be of another sport, whose set has the same year, maker and number. No card of a list settles it
    then, not even a team's at that number: it keeps what was read, for review. The player's own card does
    (see ``_own_card``): it was misread then, and gets no code when that was its number, or its year (see
    ``_of_a_near_year``). None when the rules of ``check_identity`` hold for it as for any other card.
    """
    year, maker, number = prices._key(row)
    own, near = _own_card(row, checklist), _of_a_near_year(row, checklist)
    if own is not None and prices._key(own)[2] == number:
        return None
    of_set = (year, _in_full(maker)) if own is None else prices._key(own)[:2]
    if of_set not in checklist.sets and (_of_initials(maker) or _listed_maker(row, checklist)):
        return {} if near is None else None     # (nothing speaks against a set that the lists lack)
    if own is None and near is None:
        return {"identify_note": row.get("identify_note") or
                "Both faces agree on the player. Check the sport and set against the printed number."}
    there = checklist.cards.get((*of_set, number))
    problem = f"the set has {there['player'] if there else 'nobody'} as #{row['card_number']}" + (
        f" and {own['player']} as #{own['card_number']}: the number or the name was misread" if own is not None else
        f", and {near['player']} is #{near['card_number']} of {near['year']} {near['brand']}: "
        "the year may have been misread")
    return {"card_code": "", "identify_note": "; ".join([problem, *remarks])}


def weaker_printing(known: dict, proposal: dict) -> bool:
    """A reread of the same numbered card that omits a saved printing adds no evidence."""
    if not known.get("card_code"):
        return False
    year, maker, number = prices._key(known)
    new_year, new_maker, new_number = prices._key(proposal)
    if (year, number) != (new_year, new_number):
        return False
    name, label = prices.printing_label(known.get("player") or "")
    new_name, new_label = prices.printing_label(proposal.get("player") or "")
    if not name or name != new_name:
        return False
    if maker == new_maker:
        return bool(label and not new_label)
    # Even a partial checklist cannot make a publisher-only reread more precise
    # than the original series. Match whole words so SP never becomes SPx.
    words = (known.get("brand") or "").lower().split()
    if words and words[-1] in pricedb.SPORTS:
        sport = words.pop()
        new_maker = new_maker.removesuffix(sport)
    return any(_in_full(new_maker) == pricedb._brand_key(" ".join(words[:i])) for i in range(1, len(words)))


def chosen_set(row: dict) -> bool:
    """A hand correction protects the text. Only a chosen set resolves competing series."""
    return row.get(identify.READ_BY_COLUMN) == identify.BY_HAND and not row.get("inherited_set")


def product_warning(row: dict, checklist: Checklist | pricedb.SqliteChecklist) -> str:
    """A publisher and a sport can identify several series with the same printed name and number.

    Compare complete words so SP never matches SPx. Size twins have their own measurement check.
    A collector's explicit set choice takes precedence. Prices and box contents are not evidence.
    """
    year, maker, number = prices._key(row)
    if not year or not number or _is_mini(row) or maker.endswith(MINI_SET) or chosen_set(row):
        return ""
    name = identify._words(row.get("player") or "")
    if not name:
        return ""
    # The set importer moves bracketed printing names to the guide. A printing by
    # itself cannot decide between two series that both list the underlying card.
    title, label = prices.printing_label(row.get("player") or "")
    sport = next((s for s in pricedb.SPORTS if maker.endswith(s)), "")
    publisher = _in_full(maker.removesuffix(sport))
    publisher = {"opc": "opeechee", "hoops": "nbahoops"}.get(publisher, publisher)
    products = set()
    # Consult other known products only to rule out an ambiguous match. A quote is not a checklist.
    if isinstance(checklist, pricedb.SqliteChecklist):
        entries = checklist.numbered_in_year(year, number) + checklist.price_only_products(year, number)
    else:
        entries = checklist.numbered.get(number, ())
    for entry in entries:
        if entry["year"] != year or entry["brand"].upper().endswith(MINI_BRAND):
            continue
        aliases = [identify._words(alias) for alias in entry["player"].split(NAMES_SEPARATOR)]
        if name not in aliases and not (label and title in aliases):
            continue
        brand = entry["brand"].strip().upper()
        words = brand.lower().split()
        if not words:
            continue
        category = words[-1] if words[-1] in pricedb.SPORTS else "baseball"
        if sport and sport != category:
            continue
        if publisher and not any(pricedb._brand_key(" ".join(words[:i])) == publisher
                                 for i in range(1, len(words) + 1)):
            continue
        products.add(brand)
    if len(products) > 1:
        return prices.NOTE_PRODUCT + " " + " or ".join(map(_brand_label, sorted(products))) + "."
    return ""


def sport_match(row: dict, checklist: Checklist | pricedb.SqliteChecklist) -> str:
    """Qualify a bare maker only if both faces and the number select one sport."""
    year, maker, number = prices._key(row)
    if (not year or not maker or not number or maker.endswith((*pricedb.SPORTS, MINI_SET)) or _is_mini(row)
            or row.get(identify.READ_BY_COLUMN) == identify.BY_HAND or not _unlisted_read(row, checklist)
            or product_warning(row, checklist)):
        return ""
    printed = identify.paired_name(row)
    matches = []
    for sport in pricedb.QUALIFIED_SPORTS:
        brand = pricedb.sport_brand(maker, sport)
        entry = checklist.cards.get(prices._key({"year": year, "brand": brand, "card_number": number}))
        if entry and any(identify._words(name) == printed for name in entry["player"].split(NAMES_SEPARATOR)):
            matches.append(entry["brand"])
    return matches[0] if len(matches) == 1 else ""


def check_identity(row: dict, checklist: Checklist) -> dict:
    """What the list of its set says of a card that was read: the columns of the row that it changes.

    - The card number is the set's card of the player that was read on either side: the card is
      that card, under the name that the set has for it. That settles a name that was read a
      letter off, or differently on the two sides. When the other side names someone else whom the
      lists know, the front and the back may be those of two cards: it gets no code.
    - The number belongs to a card that shows no one player (a checklist), or to the card of the
      team that was read on the card: the card is named as the set names it. When the player that
      was read is another card of the set, whose number is one digit off, it gets no code.
    - What was read are lines of a list that is printed on the card (a checklist, the back of a
      team's card): the card is the set's card that lists them (see ``_listing``), not the player
      of the line. When no such card is found, it gets no code.
    - The set has another player under that number, or no such number: keep a complete reading
      confirmed by both faces for review across sports (see ``_as_both_faces_say``). Otherwise the
      card gets no code.

    A card whose year or maker was not read is of the one set that has its player under its
    number (see ``_set_of``). Nothing changes for a card of a set that the checklist does not
    hold, or without a number. But when the maker has that very card in a set of a year that is
    easily taken for the one that was read (see ``_of_a_near_year``), it gets no code.
    """
    notes = [note for note in (row.get("identify_note") or "").split("; ") if note]
    # what was remarked on besides (no team could be read), and what the two sides read: kept for the next time
    unread = {f"no {field.replace('_', ' ')} could be read" for field in identify.CODE_FIELDS}
    remarks = [note for note in notes if note.startswith(NOTE_READ_ON_DEVICE)
               or (note.endswith("could be read") and note not in unread)]
    sides = [note for note in notes if note.startswith(NOTE_NAME_DIFFERS)]
    found = {}
    if warning := product_warning(row, checklist):
        return {"card_code": "", "identify_note": warning}
    if brand := sport_match(row, checklist):
        found["brand"] = brand
        row = row | found
    elif _unlisted_read(row, checklist) and (kept := _as_both_faces_say(row, remarks, checklist)) is not None:
        return kept
    if _is_mini(row) and not prices._key(row)[1].endswith(MINI_SET):
        # the size says more than a year that was read: few sets have minis. The card is of the mini set of
        # the set that was read or, when that has none, of the one mini set that has its player under its number
        mini = _mini_set(row, checklist)
        of_set = None if mini else _set_of(row, checklist)
        found = {"brand": mini} if mini else {"year": of_set["year"], "brand": of_set["brand"]} if of_set else {}
        row = row | found
    key = prices._key(row)
    if key[2] and key[:2] not in checklist.sets:
        of_set = _set_of(row, checklist)
        if of_set is None:
            near = _of_a_near_year(row, checklist)
            if near is None:
                return {}
            problem = (f"there is no list of {row['year']} {row['brand']}, and {near['player']} is "
                       f"#{near['card_number']} of {near['year']} {near['brand']}: the year may have been misread")
            return {"card_code": "", "identify_note": "; ".join([problem, *sides, *remarks])}
        found |= {"year": of_set["year"], "brand": of_set["brand"]}
        row = row | found
        key = prices._key(row)
    if key[:2] not in checklist.sets or not key[2]:
        return {}
    entry = checklist.cards.get(key)
    names = _names_read(row)
    cards = checklist.sets[key[:2]]

    def lists_cards() -> dict | None:
        """What changes when the card is one that lists other cards, of which a line was read (see ``_listing``)."""
        listing = _listing(row, names, cards)
        return None if listing is None else found | {
            "card_number": listing["card_number"], "player": listing["player"], "identify_note": "; ".join(remarks),
            "card_code": identify.card_code(row.get("year") or "", row.get("brand") or "",
                                            listing["card_number"], listing["player"])}

    if entry is None:
        problem = f"the set has no card #{row.get('card_number')}: the number was misread"
        return lists_cards() or found | {"card_code": "", "identify_note": "; ".join([problem, *sides, *remarks])}

    listed = entry["player"].split(NAMES_SEPARATOR)
    # the name as it was read goes before one that is merely like it ("WILLY" before "WILLIE")
    read_as = [identify._words(read) for read in names]
    agreed = next((name for name in listed if identify._words(name) in read_as), None) or next(
        (name for name in listed if any(_same_card_name(read, name) for read in names)), None)
    # The number and a name agree with the set's list, but another name was read too, or they do not agree
    # at all: the card may be one that lists other cards, of which a line was read
    apart = [name for name in dict.fromkeys(names) if not any(_same_card_name(name, known) for known in listed)]
    if apart and not NO_PLAYER_WORDS & set(identify._words(entry["player"])):
        listing = lists_cards()
        if listing is not None:
            return listing
        other = next((card for card in (_card_named(name, cards) for name in apart)
                      if card is not None and card is not entry), None)
        if agreed is not None and other is not None:
            problem = (f"the two sides name two cards of the set (#{entry['card_number']} {entry['player']} and "
                       f"#{other['card_number']} {other['player']}): the card may be one that lists others, or the "
                       "front and the back are of two cards")
            return found | {"card_code": "", "identify_note": "; ".join([problem, *sides, *remarks])}
        if agreed is not None and (_shows_manager(row, apart) or any(
                checklist.knows(name) and not identify.is_team_card(name) for name in apart)):
            return found | {"card_code": "", "identify_note": "; ".join([*sides, *remarks])}
    if (misread := _digit_off(row, names, entry, cards)) is not None:
        problem = (f"the set has {entry['player']} as #{entry['card_number']} and {misread['player']} as "
                   f"#{misread['card_number']}: the number or the name was misread")
        return found | {"card_code": "", "identify_note": "; ".join([problem, *sides, *remarks])}
    if agreed is None and (not names or NO_PLAYER_WORDS & set(identify._words(entry["player"]))):
        agreed = listed[0]
    team = identify._words(row.get("team") or "")
    if agreed is None and team and any(identify._words(name) == team for name in listed):
        agreed = listed[0]   # the card of a team: the set names it by the team, the card names its manager
    if agreed and row.get(identify.READ_BY_COLUMN) and len(names) == 1:
        # A set checklist often collapses multiple printings into one base name.
        # Keep a specified title and never let a shared surname replace a different given name.
        printed, printing = prices.printing_label(names[0])
        candidate, _ = prices.printing_label(agreed)
        if printing:
            agreed = names[0] if printed == candidate else None
        elif (min(len(printed), len(candidate)) >= 2 and "/" not in agreed and "/" not in names[0]
              and not NO_PLAYER_WORDS.intersection(printed + candidate)
              and (printed[0] != candidate[0] or identify.NAME_SUFFIXES.intersection(printed)
                   != identify.NAME_SUFFIXES.intersection(candidate))):
            agreed = None
    if agreed is None:
        problem = (f"the set has {entry['player']} as #{row.get('card_number')}, and the card was read as "
                   f"{' and '.join(dict.fromkeys(names))}: the number or the name was misread")
        return found | {"card_code": "", "identify_note": "; ".join([problem, *sides, *remarks])}
    return found | {"player": agreed, "identify_note": "; ".join(remarks),
                    "card_code": identify.card_code(row.get("year") or "", row.get("brand") or "",
                                                    row.get("card_number") or "", agreed)}


# A stack of cards is mostly of one set. A feeder load is taken to be of a set of the checklist when at least
# this share of its cards that have a code are of that set, and at least this many
LOAD_SET_SHARE = 0.8
LOAD_SET_MIN_CARDS = 5


def _load_sets(rows: list[dict], checklist: Checklist) -> dict[tuple[str, str], tuple[str, str]]:
    """Compute dominant feeder-load sets from already ownership-filtered rows."""
    from card_grading import match_evidence

    held = duplicates.linked_owners(rows, {r["card_id"] for r in rows if match_evidence.pair_hold(r)})
    counted: dict[tuple[str, str], dict[tuple[str, str], int]] = {}
    for row in rows:
        if (row.get("card_code") and prices._key(row)[:2] in checklist.sets and not _unlisted_read(row, checklist)
                and not product_warning(row, checklist)
                and not capture.pair_flagged(row) and row["card_id"] not in held):
            of_load = counted.setdefault(load_key(row), {})
            of_set = (row.get("year") or "", row.get("brand") or "")
            of_load[of_set] = of_load.get(of_set, 0) + 1
    found = {}
    for load, of_load in counted.items():
        of_set, cards = max(of_load.items(), key=lambda item: item[1])
        if cards >= LOAD_SET_MIN_CARDS and cards >= LOAD_SET_SHARE * sum(of_load.values()):
            found[load] = of_set
    return found


def load_sets(rows: list[dict], checklist: Checklist, *,
              library: Path | None = None) -> dict[tuple[str, str], tuple[str, str]]:
    """For every feeder load that is mostly of one set of the checklist: the year and the maker of that set."""
    root = library if library is not None else getattr(checklist, "library", None)
    probed = _probe_rows(rows)
    held = _held_for_check(root, probed, None, include_drafts=False)
    return _load_sets([row for row in probed if row["card_id"] not in held], checklist)


def _as_of_its_load(row: dict, result: dict, checklist: Checklist, of_load: tuple[str, str] | None) -> dict:
    """What the list of the set of its feeder load says of a card that the checklist could not place by itself.

    A card that shows no one player (rookie stars, league leaders, a team, a checklist) has no
    name to find its set by, and older cards print no year and name the maker by its initials:
    such a card gets no code, or the code of a set that there is none of. The stack that it went
    through the scanner with says which set it is of. That is only taken when the list of that
    set agrees with what was read (see ``check_identity``): a card of another set that strayed
    into the stack keeps what was read of it. One of which the year and the maker were read is
    only of the stack's set when that has this very player under its number. When both faces
    agree on that player, a stack only tells the year of a card: its set is of the maker and size.
    """
    now = row | result
    if (result.get("identify_note") or "").startswith(prices.NOTE_PRODUCT):
        return result
    if of_load is None or not now.get("card_number") or (
            now.get("card_code") and prices._key(now)[:2] in checklist.sets and not _unlisted_read(now, checklist)):
        return result
    year, brand = of_load
    if identify.paired_name(now) and (_in_full(prices._key(now)[1]) not in _makers({"brand": brand})
                                      or _is_mini(now) != brand.upper().endswith(MINI_BRAND)):
        return result
    placed = check_identity(row | {"year": year, "brand": brand}, checklist)
    if not placed.get("card_code"):
        return result
    if row.get("year") and _listed_maker(row, checklist) and not any(identify._nearly_equal(
            *("".join(identify._words(one)) for one in (name, placed["player"]))) for name in _names_read(row)):
        return result
    return {"year": year, "brand": brand} | placed


def checklist_disagrees(row: dict, checklist: Checklist | pricedb.SqliteChecklist) -> bool:
    """A complete scan cannot use a quote to overrule a different player at the exact checklist key."""
    if (row.get("read_source") not in ("reader", "device") or row.get(identify.READ_BY_COLUMN) == identify.BY_HAND
            or not row.get("front_file") or not row.get("back_file") or not row.get("player")):
        return False
    key = prices._key(row)
    entry = checklist.cards.get(key)
    name, printing = prices.printing_label(row["player"])

    def same_title(item):
        # A checklist often holds only the base name. The guide still has to match the printing.
        return any(name == title and label in ("", "(ROOKIE CARD)", "(RC)", printing)
                   for title, label in map(prices.printing_label, item["player"].split(NAMES_SEPARATOR)))

    if entry and not same_title(entry):
        return True
    # A suggested number cannot select among several copies of a printed title in one set.
    if identify._printed(row, "read_number") or not all(key):
        return False
    if entry and any(prices._key(other) != key and same_title(other)
                     for other in checklist.sets.get(key[:2], ())):
        return True
    return isinstance(checklist, pricedb.SqliteChecklist) and checklist.other_number(key, name, listed=bool(entry))


def _different_product(row: dict, listed: dict) -> bool:
    """Independent readings can expand a publisher's imprint, never silently change the year or product."""
    year, maker, _ = prices._key(row)
    chosen_year, chosen_maker, _ = prices._key(row | listed)
    if year and year != chosen_year:
        return True
    if not maker or maker == chosen_maker:
        return False
    publisher = _in_full(maker)
    publisher = {"opc": "opeechee", "hoops": "nbahoops"}.get(publisher, publisher)
    if publisher == chosen_maker or (_is_mini(row) and chosen_maker == publisher + MINI_SET):
        return False
    return not (identify.paired_name(row) and any(
        chosen_maker == publisher + sport for sport in pricedb.QUALIFIED_SPORTS))


def full_name_on_back(row: dict, checklist: Checklist) -> dict:
    """What settles the names of a card whose back gives the player's full name, as that of 1975 Topps does.

    "DARRELL EVANS" and "DARRELL WAYNE EVANS" are one player when the set has the very name of the front under
    the number on the back, and both sides give the same surname. So the front of one brother never goes with
    the back of the other, which has another number. ``check_identity`` has its say with both names first. A
    back that names another card of the set leaves the card to you, and so does one that the set has beside the
    front's name: those are two printings ("WILLY MONTANEZ", "WILLIE MONTANEZ"). Empty for any other card.
    """
    from card_grading import match_evidence

    if (row.get("read_source") != "reader" or row.get(identify.READ_BY_COLUMN) == identify.BY_HAND
            or not match_evidence.two_spellings(row)
            or match_evidence.pair_hold(row) not in ("", match_evidence.DIFFERENT_NAMES)):
        return {}
    front, back = (row["read_" + face].upper() for face in ("front", "back"))
    remarks = [note for note in (row.get("identify_note") or "").split("; ")
               if note and note not in match_evidence.PAIR_WARNINGS and not note.startswith(NOTE_NAME_DIFFERS)]
    both = "; ".join([f"{NOTE_NAME_DIFFERS} front ({front}) and back ({back})", *remarks])
    listed = check_identity(row | {"player": front, "identify_note": both}, checklist)
    key = prices._key(row | listed)
    entry = checklist.cards.get(key)
    if not listed.get("card_code") or "card_number" in listed or not entry:
        return {}
    names = {" ".join(identify._words(name)): name for name in entry["player"].split(NAMES_SEPARATOR)}
    name = names.get(" ".join(identify._words(front)))
    other = _card_named(back, checklist.sets[key[:2]])
    if (name is None or " ".join(identify._words(back)) in names
            or other is not None and prices._key(other) != key):
        return {}
    return {"player": name, "read_listed": name, "read_warning": "", "identify_note": listed["identify_note"]}


def awaits_list(row: dict) -> bool:
    """Whether a card is only on hold for two spellings of one name, which the list of its set may settle."""
    from card_grading import match_evidence

    return (row.get("read_source") == "reader" and duplicates.original(row) and match_evidence.two_spellings(row)
            and match_evidence.pair_hold(row) == match_evidence.DIFFERENT_NAMES)


def as_listed(row: dict, checklist: Checklist, of_load: tuple[str, str] | None = None) -> dict:
    """The columns of a card that was read which the lists change: that of its set, or that of its load's set."""
    from card_grading import match_evidence

    if named := full_name_on_back(row, checklist):
        listed = named | _of_its_size(row | named, checklist, of_load)
        if listed.get("card_code") or listed["read_warning"] in match_evidence.SIZE_WARNINGS:
            return listed
    return _of_its_size(row, checklist, of_load)


def _of_its_size(row: dict, checklist: Checklist, of_load: tuple[str, str] | None) -> dict:
    """The same, once the names on the two sides are settled: the size first, which tells two sets apart."""
    from card_grading import match_evidence

    size = match_evidence.size_choice(row, checklist)
    if size.get("read_warning"):
        return size
    return size | _as_listed(row | size, checklist, of_load)


def _as_listed(row: dict, checklist: Checklist, of_load: tuple[str, str] | None) -> dict:
    from card_grading import match_evidence

    listed = check_identity(row, checklist)
    if row.get("read_source") in ("reader", "device") and row.get(identify.READ_BY_COLUMN) != identify.BY_HAND:
        # A load can rank suggestions. It cannot settle a disputed year or choose among several sets.
        if _different_product(row, listed) or (
                row.get("read_source") == "device"
                and not (listed.get("identify_note") or "").startswith(prices.NOTE_PRODUCT)
                and checklist_disagrees(row | listed, checklist)):
            if match_evidence.pair_hold(row):
                return match_evidence.reconciled(row, listed)
            listed = {"card_code": "", "read_warning": match_evidence.SET_UNCONFIRMED,
                      "identify_note": match_evidence.SET_UNCONFIRMED}
    else:
        listed = _as_of_its_load(row, listed, checklist, of_load)
    if (row.get("read_source") == "reader" and "card_code" not in listed and _unlisted_read(row, checklist)
            and not match_evidence.pair_hold(row)):
        # With no list the two readings stand on their own. If the named set has another player,
        # leave the maker open to a better reading, even when both sides agreed on the name.
        return listed | {"card_code": ""} if prices._key(row) in checklist.cards else {}
    if (listed.get("identify_note") or "").startswith(prices.NOTE_PRODUCT) and not match_evidence.pair_hold(row):
        return listed
    return match_evidence.reconciled(row, listed)


_CHECK_ATTEMPTS = 3


class _CheckRetry(Exception):
    """Internal signal that ownership or the catalogue changed before committing checked rows."""


def _row_key(row: dict, index: int) -> str:
    return (row.get("card_id") or "").strip() or f"\0row/{index}"


def _lexical_shared_images(rows: list[dict]) -> set[str]:
    """Detect path-level image sharing when no library directory is available for inode checks."""
    seen: dict[str, tuple[str, str, str]] = {}
    repeated: dict[str, set[tuple[str, str, str]]] = {}
    for index, row in enumerate(rows):
        cid = _row_key(row, index)
        for side in ("front", "back"):
            for raw, role in ((row.get(side + "_file") or "", "image"),
                              (row.get(side + "_original") or "", "original")):
                if not raw:
                    continue
                name = Path(os.path.normpath(raw))
                if not name.parts or ".." in name.parts:
                    continue
                names = [(name, role)]
                if role == "image" and name.parts[0].casefold() == "images":
                    names.append((Path("originals", *name.parts[1:]), "kept"))
                for candidate, kind in names:
                    key = unicodedata.normalize("NFD", str(candidate)).casefold()
                    owner = (cid, side, kind)
                    first = seen.setdefault(key, owner)
                    if first != owner:
                        repeated.setdefault(key, {first}).add(owner)
    return {cid for group in repeated.values() if any(role != "original" for _, _, role in group)
            for cid, _, _ in group}


def _probe_rows(rows: list[dict]) -> list[dict]:
    """Ensure every row has a non-empty card_id key for read-only ownership checks."""
    if all((row.get("card_id") or "").strip() for row in rows):
        return rows
    return [row if (row.get("card_id") or "").strip() else row | {"card_id": _row_key(row, i)}
            for i, row in enumerate(rows)]


def _path_stamp(root: Path, rel: str) -> tuple:
    """Stat-only media state matching reader_images.file_state path boundaries without hashing bytes."""
    if not rel:
        return ("empty",)
    try:
        raw = Path(rel)
        if raw.is_absolute():
            if not raw.is_relative_to(root):
                return ("outside",)
            raw = raw.relative_to(root)
        if not raw.parts or ".." in raw.parts:
            return ("invalid",)
        path = root / raw
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return ("symlink",)
        if path.resolve() != path:
            return ("redirect",)
        if not stat.S_ISREG(info.st_mode):
            return ("other",)
        return ("file", info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
    except FileNotFoundError:
        return ("missing",)
    except (OSError, RuntimeError, ValueError):
        return ("error",)


def _media_paths_for(rows: list[dict], card_ids: set[str]) -> set[str]:
    from card_grading import reader_images

    paths: set[str] = set()
    for row in rows:
        if row["card_id"] in card_ids:
            paths.update(reader_images._row_media_paths(row))
    return paths


def _snapshot_media_stamps(root: Path, rows: list[dict], card_ids: set[str]) -> dict[str, tuple]:
    """Capture stat-only media stamps for ``card_ids`` without opening or hashing image bytes."""
    return {rel: _path_stamp(root, rel) for rel in _media_paths_for(rows, card_ids)}


def _stamps_match(root: Path, paths: Iterable[str], expected: dict[str, tuple]) -> bool:
    return all(rel in expected and _path_stamp(root, rel) == expected[rel] for rel in paths)


def _receipts_intact(root: Path, row: dict) -> bool:
    """Verify recorded crop/source/read-media receipts only for rows about to be written."""
    from card_grading import identify_media, reader_images

    has_receipt = (
        row.get("source_digest") or row.get("folder_originals") or row.get("manifest_sha256")
        or row.get("scan_pairing") == "direct" or row.get(reader_images.MEDIA)
        or any(row.get(side + "_" + field) for side in ("front", "back") for field in ("crop_sha256", "original"))
    )
    if not has_receipt:
        return True
    return identify_media.sources_intact(root, row) and reader_images.current(root, row)


def _stampable_ids(probed: list[dict], held: set[str], batch: str | None) -> set[str]:
    """Every non-held row in scope (for check, duplicate hints, or load donors), stamped without hashing."""
    return {
        row["card_id"] for row in probed
        if row["card_id"] not in held and (batch is None or row.get("batch") == batch)
    }


def _held_for_check(library: Path | None, rows: list[dict], batch: str | None, *,
                    include_drafts: bool = True) -> set[str]:
    """Do not write or infer a set from a disputed card or any of its recorded rescans."""
    from card_grading import activity, copy_positions

    probed = _probe_rows(rows)
    groups = duplicates.copy_groups(probed)
    counts = Counter(row["card_id"] for row in probed)
    held = {cid for cid, count in counts.items() if count > 1}
    held.update(row["card_id"] for row in probed if capture.pair_flagged(row))
    if library is None:
        held.update(row["card_id"] for row in probed if identify_media.repeated_image(row))
        held.update(_lexical_shared_images(probed))
    else:
        root = library.resolve()
        held.update(activity.shared_images(root, probed))
        held.update(identify_media.disputed_pages(root, probed))
        if groups:
            held.update(copy_positions.Positions(root, probed).blocked)
        if include_drafts:
            held.update(identity_drafts.held_ids(
                root, probed, settling={row["card_id"] for row in probed if awaits_list(row)}))
    if batch is not None:
        # A change affecting a linked card across boxes needs a library-wide check.
        held.update(r["card_id"] for r in probed if r["card_id"] in groups and r.get("batch") != batch)
    for cid in tuple(held):
        held.update(groups.get(cid, ()))
    return held


def _apply_check(row: dict, checklist: Checklist, rules: list[dict] | None,
                 of_loads: dict[tuple[str, str], tuple[str, str]]) -> dict | None:
    """Return an updated copy of ``row`` when the checklist, tidying or watchlist changes it; else None."""
    candidate = row.copy()
    result = as_listed(candidate, checklist, of_loads.get(load_key(candidate)))
    different = any((candidate.get(column) or "") != value for column, value in result.items())
    if different:
        if prices.quote_identity(candidate | result) != prices.quote_identity(candidate):
            prices.forget_prices(candidate)
        candidate.update(result)
    # ... and its team and position are put in the one form that they are kept in. After the check:
    # a team's own card is known by the team's name in full, as it was read
    tidied = identify.tidy(candidate)
    if rules is not None:
        # the watchlist may have changed, the card's name, or what is known of its prices
        alert = identify.alert_for(candidate, rules) if candidate.get("player") else ""
        if alert != (candidate.get(identify.ALERT_COLUMN) or ""):
            tidied[identify.ALERT_COLUMN] = alert
    candidate.update(tidied)
    return candidate if (different or tidied) else None


def _evaluate_rows(rows: list[dict], checklist: Checklist, rules: list[dict] | None,
                   held: set[str], batch: str | None, *,
                   root: Path | None = None) -> tuple[dict[int, dict], dict[str, tuple]]:
    from card_grading import reader_images

    of_loads = _load_sets([row for row in _probe_rows(rows) if row["card_id"] not in held], checklist)
    proposed: dict[int, dict] = {}
    observed_stamps: dict[str, tuple] = {}
    for index, row in enumerate(rows):
        if (batch is not None and row.get("batch") != batch) or _row_key(row, index) in held:
            continue
        if row.get(identify.READ_BY_COLUMN) == identify.BY_HAND or not (row.get("card_code")
                                                                         or row.get("identify_note")):
            continue
        row_stamps = (
            {rel: _path_stamp(root, rel) for rel in dict.fromkeys(reader_images._row_media_paths(row))}
            if root is not None else {}
        )
        if updated := _apply_check(row, checklist, rules, of_loads):
            proposed[index] = updated
            for rel, stamp in row_stamps.items():
                observed_stamps.setdefault(rel, stamp)
    return proposed, observed_stamps


def check_rows(rows: list[dict], checklist: Checklist, rules: list[dict] | None = None, *,
               library: Path | None = None, batch: str | None = None) -> int:
    """Hold the cards of a catalogue against the lists of their sets (see ``check_identity``), and put their
    team and position in one form (see ``identify.tidy``). Returns how many changed.

    Cards that you put right yourself are left alone. ``rules`` are those of the watchlist: a
    card that gets another name is held against them again. A card that the checklist cannot
    place by itself is held against the set of its feeder load (see ``_as_of_its_load``).
    """
    from card_grading import app_cards, catalogue, measurement_review

    root = library if library is not None else getattr(checklist, "library", None)
    resolved_root = root.resolve() if root is not None else None
    probed = _probe_rows(rows)
    held = _held_for_check(resolved_root, rows, batch)
    if resolved_root is not None:
        # The lists settle the names of some cards on hold. The others stay as they are for you to compare their sides
        held.update(duplicates.linked_owners(probed, {
            row["card_id"] for row in probed if row["card_id"] not in held and awaits_list(row)
            and not as_listed(row, checklist).get("card_code")}))
    outside = {_row_key(row, i) for i, row in enumerate(rows)
               if batch is not None and row.get("batch") != batch}
    for _ in range(_CHECK_ATTEMPTS):
        proposed, observed_stamps = _evaluate_rows(rows, checklist, rules, held, batch, root=resolved_root)
        if not proposed:
            return 0
        if resolved_root is not None:
            proposed_owners = duplicates.linked_owners(probed, {_row_key(rows[i], i) for i in proposed})
            if broken := {row["card_id"] for row in probed
                          if row["card_id"] in proposed_owners and not _receipts_intact(resolved_root, row)}:
                held.update(duplicates.linked_owners(probed, broken))
                continue
        # Recompute duplicate hints on disposable rows. Do not detach or refresh
        # any physical group whose original or supporting scans are on hold.
        immutable = held | outside
        staged = [proposed.get(i, row).copy() for i, row in enumerate(rows)]
        working = [row.copy() if _row_key(row, i) in immutable else row for i, row in enumerate(staged)]
        detached = duplicates.mark_same_codes(working) - immutable
        if detached and resolved_root is not None:
            detached_peers = duplicates.linked_owners(probed, detached)
            for rel, stamp in _snapshot_media_stamps(resolved_root, probed, detached_peers).items():
                observed_stamps.setdefault(rel, stamp)
            to_remeasure = app_cards.reconcile_measurement_groups(resolved_root, rows, staged, detached)
            if to_remeasure:
                # A correction can detach a later rescan from an original whose
                # first pass is still awaiting review. Do not silently remeasure it.
                keep = {old["card_id"] for old, new in zip(rows, staged, strict=True)
                        if old.get("card_id") in to_remeasure and duplicates.original(old)
                        and measurement_review.independent_review(resolved_root, old, new)}
                app_cards.remeasure_groups(resolved_root, staged, to_remeasure, preserve=keep, prior=rows)
        # A newly disputed donor, broken receipt on a mutated row, or replaced source photo
        # invalidates this pass. Recompute the entire proposal, including load inference and sizes.
        if resolved_root is not None:
            mutated = {_row_key(rows[i], i) for i, updated in enumerate(staged)
                       if _row_key(rows[i], i) not in immutable and updated != rows[i]}
            guarded_now = duplicates.linked_owners(probed, mutated)
            if broken := {row["card_id"] for row in probed
                          if row["card_id"] in guarded_now and not _receipts_intact(resolved_root, row)}:
                held.update(duplicates.linked_owners(probed, broken))
                continue
            if additional := _held_for_check(resolved_root, rows, batch) - held:
                held.update(additional)
                continue
            if observed_stamps and not _stamps_match(resolved_root, observed_stamps, observed_stamps):
                continue
        for i, updated in enumerate(staged):
            if _row_key(rows[i], i) not in immutable:
                rows[i].update(updated)
        return len(proposed)
    raise catalogue.CatalogueChanged("Scan ownership kept changing. Check the affected cards and try again.")


def check_library(library: Path, *, lock=None, batch: str | None = None,
                  extra_columns: Iterable[str] = ()) -> int:
    """Read and publish under the library lock, with slow list matching outside it."""
    from card_grading import catalogue, measurement_review, offline, reader_images

    path = library / CATALOGUE_FILE
    root = library.resolve()

    def locked():
        return lock if lock is not None else catalogue_lock(library)

    def attempt():
        with locked():
            catalogue.refresh_mirror(library)
            columns, snapshot = read_catalogue(path)
            revision = catalogue.revision(library)
            mirror = catalogue.mirror_revision(path)
            probed_snapshot = _probe_rows(snapshot)
            held = _held_for_check(root, snapshot, batch)
            rules = identify.load_watchlist(library)
            watch = catalogue._mirror_hash(library / identify.WATCHLIST_FILE)
            initial_stamps = _snapshot_media_stamps(root, probed_snapshot, _stampable_ids(probed_snapshot, held, batch))
        working = [row.copy() for row in snapshot]
        checklist = load_checklist(library)
        with checklist if hasattr(checklist, "__enter__") else contextlib.nullcontext():
            guide = offline.signature(library)
            count = check_rows(working, checklist, rules, library=library, batch=batch)
        if not count:
            return 0
        if len(working) != len(snapshot):
            raise _CheckRetry
        changed = {_row_key(before, i) for i, (before, after) in enumerate(zip(snapshot, working, strict=True))
                   if before != after}
        if not changed:
            return 0
        if changed & held:
            raise _CheckRetry

        probed_working = _probe_rows(working)
        guarded = duplicates.linked_owners(probed_snapshot, changed) | duplicates.linked_owners(probed_working, changed)
        # Include donors of loads where a card's year or brand changed (load-set inference).
        set_changed_loads = {
            load_key(before) for before, after in zip(snapshot, working, strict=True)
            if before != after
            and (before.get("year") != after.get("year") or before.get("brand") != after.get("brand"))
        }
        donor_ids = ({row["card_id"] for row in probed_snapshot
                      if row["card_id"] not in held and load_key(row) in set_changed_loads}
                     if set_changed_loads else set())
        stamped_paths = (
            _media_paths_for(probed_snapshot, guarded | donor_ids)
            | _media_paths_for(probed_working, guarded)
        )
        if stamped_paths and not _stamps_match(root, stamped_paths, initial_stamps):
            raise _CheckRetry
        # Hash only the changed cards and their copy-group peers (never unrelated catalogue photos).
        expected_files = reader_images.snapshot_files(root, probed_snapshot, guarded)
        for rel in _media_paths_for(probed_working, guarded):
            if rel not in expected_files:
                expected_files[rel] = reader_images.file_state(root, rel)
        if stamped_paths and not _stamps_match(root, stamped_paths, initial_stamps):
            raise _CheckRetry

        def prepare_commit(db):
            if catalogue._get_meta(db).get("revision", "") != revision:
                raise _CheckRetry
            measurement_review.update_requests(library, db, snapshot, working)

        def verify_files():
            if (catalogue.mirror_revision(path) != mirror or offline.signature(library) != guide
                    or catalogue._mirror_hash(library / identify.WATCHLIST_FILE) != watch):
                raise _CheckRetry
            if stamped_paths and not _stamps_match(root, stamped_paths, initial_stamps):
                raise _CheckRetry
            if expected_files and not reader_images.files_match(root, expected_files):
                raise _CheckRetry
            current = _held_for_check(root, snapshot, batch)
            if current - held or changed & (held | current):
                raise _CheckRetry
            if changed & _held_for_check(root, working, batch, include_drafts=False):
                raise _CheckRetry
            if any(not _receipts_intact(root, row) for row in probed_snapshot if row["card_id"] in guarded):
                raise _CheckRetry

        with locked():
            merged = list(dict.fromkeys([*columns, *extra_columns]))
            catalogue.commit_review(library, prepare_commit, (merged, working), before_commit=verify_files)
            return count

    for _ in range(_CHECK_ATTEMPTS):
        try:
            return attempt()
        except (_CheckRetry, catalogue.CatalogueChanged):
            continue
    raise catalogue.CatalogueChanged("The catalogue or scan ownership changed. Check the current cards and try again.")


def inventory(rows: list[dict], checklist: Checklist) -> list[dict]:
    """What a catalogue holds of every set that it has cards of, by year and maker.

    Per set: ``cards`` (how many the set has, or nothing when the checklist does not hold it),
    ``have`` (how many different ones of them are there), ``copies`` (cards in all, rescans left
    out), ``doubles`` (the numbers that are there more than once, with how often), ``missing``
    (the set's cards that are not there), ``unknown`` (cards whose number the set does not have)
    and ``value`` (what the cards sell for ungraded).
    """
    found: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = prices._key(row)
        if not all(key) or not duplicates.original(row):
            continue
        of_set = found.setdefault(key[:2], {"year": row["year"], "brand": row["brand"].upper(), "numbers": {},
                                            "copies": 0, "value": 0.0, "unknown": []})
        of_set["copies"] += 1
        of_set["value"] += prices.raw_worth(row)
        if key[:2] in checklist.sets and (key not in checklist.cards or _unlisted_read(row, checklist)):
            of_set["unknown"].append(row["card_id"])
        else:
            of_set["numbers"][key[2]] = of_set["numbers"].get(key[2], 0) + 1

    result = []
    for of_this_set, held in sorted(found.items()):
        numbers = held.pop("numbers")
        listed = checklist.sets.get(of_this_set)
        missing = sorted((entry for entry in listed or [] if prices._key(entry)[2] not in numbers),
                         key=lambda entry: _number_order(entry["card_number"]))
        result.append(held | {
            "cards": len(listed) if listed else "", "have": len(numbers), "value": round(held["value"], 2),
            "doubles": {number.upper(): count for number, count in sorted(numbers.items(),
                                                                          key=lambda item: _number_order(item[0]))
                        if count > 1},
            "missing": [{"card_number": entry["card_number"], "player": entry["player"]} for entry in missing]})
    return result


def _brand_label(brand: str) -> str:
    label = brand.title().replace("'S", "'s").replace("Skybox", "SkyBox").replace("Be A Player", "Be a Player")
    label = re.sub(r"\b(Nba|Nhl|Nfl|Mlb|Usfl|Ud|Sp|Spx\d+)\b", lambda m: m[0].upper(), label)
    return re.sub(r"\bSpx\b", "SPx", label)


def _import_lists(args: argparse.Namespace) -> None:
    """Read lists in command-line order. A missing or malformed later list must leave the earlier sets alone."""
    if len(args.list) != len(args.add):
        raise SetError("Each --add needs --list, a file with the cards of the set")
    if len(args.source) not in (0, 1, len(args.add)):
        raise SetError("Give one shared --source or one --source per list")
    sources = args.source if len(args.source) > 1 else (args.source or [""]) * len(args.add)
    skipped = []

    def listings():
        for (year, brand), path, source in zip(args.add, args.list, sources, strict=True):
            try:
                lines = path.read_text(encoding="utf-8-sig").splitlines()
            except UnicodeDecodeError as error:
                raise SetError(f"{path} cannot be read ({error}): save it in UTF-8") from error
            except OSError as error:
                raise SetError(f"Cannot read --list file {path}: {error.strerror}") from error
            skipped.append(left_out(lines))
            yield year, brand, lines, source

    if args.fill_prices:
        print(f"Filled {fill_prices(args.library, listings())} missing prices.")
        return
    counts = add_sets(args.library, listings())
    for (year, brand), (cards, priced), omitted in zip(args.add, counts, skipped, strict=True):
        label = _brand_label(brand)
        print(f"{year} {label}: {cards} cards in the checklist, {priced} lines with a price in the price guide")
        if omitted:
            print(f"{len(omitted)} line(s) without a card number were left out, for example: " + "; ".join(omitted[:3]))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="What a card library holds of every set, and what is missing")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--missing", nargs=2, metavar=("YEAR", "MAKER"), default=None,
                        help="List the cards of this set that the library does not have, e.g. --missing 1981 Fleer")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Write the missing cards to this CSV file")
    parser.add_argument("--add", nargs=2, metavar=("YEAR", "MAKER"), action="append", default=[],
                        help="Add a set to the checklist and price guide. Repeat with --list for more sets.")
    parser.add_argument("--list", type=Path, action="append", default=[], help="One file for each --add, in order")
    parser.add_argument("--source", action="append", default=[], help="One shared source or one for each --list")
    parser.add_argument("--fill-prices", action="store_true",
                        help="Use a partial --add list to fill only blank prices for exact printings.")
    parser.add_argument("--sport", choices=pricedb.SPORTS,
                        help="Keep sets separate by sport for --add and --missing. Use 1979 or 1979-80 for a season.")
    args = parser.parse_args(argv)
    if args.fill_prices and (not args.add or args.missing):
        parser.error("--fill-prices needs --add and --list")

    try:
        for selection in (*args.add, args.missing):
            if not selection:
                continue
            if args.sport or re.fullmatch(r"\d{4}[-–/]\d+", selection[0]):
                selection[0] = pricedb.season_year(selection[0])
                if not selection[0]:
                    raise SetError("Give a year or consecutive season, for example 1979 or 1979-80")
            if args.sport:
                selection[1] = pricedb.sport_brand(selection[1], args.sport)
                if not selection[1]:
                    raise SetError(f"Give the maker of the {args.sport} set, for example Topps")
        if args.add:
            _import_lists(args)
            if args.fill_prices:
                return
            changed = check_library(args.library)
            print(f"{changed} card(s) of the library were put right or marked from the set's list; look the prices "
                  "up again (card-grading-prices)")
            return
        if not args.library.is_dir():
            raise SetError(f"Not a folder: {args.library}")
        _, rows = read_catalogue(args.library / CATALOGUE_FILE)
        checklist = load_checklist(args.library)
        issues = prices.price_issues(args.library, rows)
        sets = inventory([prices.checked_quote(row, issues) for row in rows], checklist)
    except SetError as error:
        raise SystemExit(str(error)) from error
    except OSError as error:   # a library that cannot be read, for example
        raise SystemExit(str(error)) from error

    if args.missing:
        wanted = prices._key({"year": args.missing[0], "brand": args.missing[1]})[:2]
        of_set = next((held for held in sets if prices._key(held)[:2] == wanted), None)
        # A collector can take a want list to a show before owning the first card.
        if of_set is None and (listed := checklist.sets.get(wanted)):
            missing = [{"card_number": entry["card_number"], "player": entry["player"]}
                       for entry in sorted(listed, key=lambda entry: _number_order(entry["card_number"]))]
            of_set = {"cards": len(missing), "missing": missing}
        if of_set is None or of_set["cards"] == "":
            raise SystemExit(f"The library has no cards of {' '.join(args.missing)}, or no list of that set "
                             f"({args.library / pricedb.DB_FILE})")
        if args.output:
            with open(args.output, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["card_number", "player"])
                writer.writeheader()
                writer.writerows(of_set["missing"])
        else:
            for card in of_set["missing"]:
                print(f"#{card['card_number']}  {card['player']}")
        print(f"{len(of_set['missing'])} of {of_set['cards']} cards are missing"
              + (f", written to {args.output}" if args.output else ""))
        return
    if not sets:
        print("No identified cards yet")
    for held in sets:
        name = f"{held['year']} {_brand_label(held['brand'])}"
        if held["cards"] == "":
            print(f"{name}: {held['have']} different cards ({held['copies']} in all); no list of this set yet")
        else:
            print(f"{name}: {held['have']} of {held['cards']} cards ({len(held['missing'])} missing), "
                  f"{held['copies'] - held['have'] - len(held['unknown'])} more copies, "
                  f"worth about ${held['value']:.0f} ungraded"
                  + (f"; {len(held['unknown'])} with a number that the set does not have" if held["unknown"] else ""))


if __name__ == "__main__":
    main()
