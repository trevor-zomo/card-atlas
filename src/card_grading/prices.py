"""Fill in what the identified cards of a library sell for, ungraded and graded, from its price guide.

USAGE:
    card-grading-prices --library ./my_cards

The local price guide and checklists live in prices.db. Use card-grading-sets to add a set or
fill missing prices from a partial list. An existing price_guide.csv imports once on first use.
Use card-grading-storage to export or explicitly replace the local lists.

Unknown prices stay empty. A price missing from a list does not establish a card's rarity.
The command reports sets for which the guide has no entries.

A card is looked up by its year, maker and card number. When the card was read with certainty
(it has a code), the player that the guide names for that number has to be the card's: a card
number that was misread would otherwise get the prices of another card.

The catalogue gets, per card:

- ``price_ungraded`` and ``price_psa1`` through ``price_psa10``: prices in dollars
- ``price_product``: where the prices are from, so that a wrong match can be seen
- ``price_note``: why a card has no prices
- ``priced_at``: the day the guide was applied

Prices that were typed into the app are left alone. With the prices, a card is worth sending in
for grading when it sells for clearly more in the grade that it is judged by than ungraded plus
the grading fee (see ``judged_grade`` and ``grading_gain``): a PSA 9 at most (an 8 for a card of
before 1980), and less when the centring of its front rules that out. What a higher grade would
earn is a long shot (``long_shot_gain``).
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import re
import sqlite3
from functools import cached_property, lru_cache
from pathlib import Path
from typing import NamedTuple

from card_grading import catalogue, duplicates, identify, identity_drafts, miscut, pricedb, protection, scan_backing
from card_grading.capture import CATALOGUE_FILE, catalogue_exists, catalogue_lock, pair_flagged, read_catalogue
from card_grading.identify import STARTER_REASON, _nearly_equal, _surname, _words, paired_name
from card_grading.pricedb import printing_label

PRICE_FIELDS = pricedb.PRICE_FIELDS
# the graded prices, the highest grade first
GRADED_FIELDS = pricedb.GRADED_FIELDS
# ``price_dearest``: what the dearest variation of the card sells for ungraded, when the card has variations
PRICE_COLUMNS = pricedb.PRICE_COLUMNS

GUIDE_FILE = pricedb.GUIDE_FILE
PENDING_FILE = ".pending-prices"
GUIDE_COLUMNS = pricedb.GUIDE_COLUMNS
GUIDE_KEY_COLUMNS = pricedb.GUIDE_KEY_COLUMNS
# what ``price_product`` says of prices that were typed into the app
BY_HAND = pricedb.BY_HAND

# How far off centre the front of a card may be for a grade, by PSA's standards: the larger share
# of the more off-centre direction (``centering_worst``; 60 is 60/40). Below a 5 centring hardly decides.
CENTRING_LIMITS = {10: 60, 9: 65, 8: 70, 7: 75, 6: 80, 5: 85}
LOWEST_CENTRING_GRADE = 4
# The grade that grading a card is judged by is a 9 at most: what tells a 10 from a 9 (gloss, hairline
# scratches, the faintest wear of a corner) does not show on a scan, and few cards of these years are a 10.
# A card of before 1980 is judged as an 8 at most: few cards of that age come back a 9
MAX_JUDGED_GRADE = 9
MAX_JUDGED_GRADE_OLDER = 8
OLDER_BEFORE_YEAR = 1980

NOTE_PRODUCT = "Check the sport and series before choosing the set."
NOTE_NO_PRICES = "the card is listed, but without prices"
NOTE_NOT_LISTED = "not among the cards of its set that the price guide lists"
NOTE_NO_GUIDE = "the price guide does not cover this set yet"
NOTE_BY_NUMBER = "looked up by its card number alone: the card's name was not read with certainty"
NOTE_COMPARISON = "Comparison only. Confirm the complete title and printing before using this price."
CHECK_QUOTE = "Confirm the player and printing, then refresh the local price or enter your own."
STALE_QUOTE = "The guide listing has changed or is no longer available. Refresh the price or enter your own."
PAIR_QUOTE = "Confirm that the two images belong to this card before using the guide price."
NEEDS_RAW = "Add the ungraded price before comparing gains."


class PriceError(Exception):
    """The prices could not be filled in; the message says why."""


def _key(row: dict) -> tuple[str, str, str]:
    """What a card is found in the guide by: its year, maker and card number."""
    return pricedb.card_key(row)


def load_guide(library: Path) -> list[dict]:
    """Return the local guide, including blank prices, variations and provenance."""
    if not catalogue.csv_mirror():
        try:
            return next((list(rows) for name, _, rows in pricedb.local_lists(library) if name == GUIDE_FILE), [])
        except pricedb.PriceDbError as error:
            raise PriceError(str(error)) from error
    try:
        pricedb.check_list_mirrors(library)
    except pricedb.PriceDbError as error:
        raise PriceError(str(error)) from error
    path = library / GUIDE_FILE
    if not path.is_file():
        with catalogue_lock(library):
            if not path.is_file():
                temporary = path.with_name(path.name + ".tmp")
                with open(temporary, "w", newline="") as f:
                    csv.DictWriter(f, fieldnames=GUIDE_COLUMNS).writeheader()
                temporary.replace(path)
    try:
        return list(pricedb.guide_rows(path))
    except pricedb.PriceDbError as error:
        raise PriceError(str(error)) from error


class GuideQuote(NamedTuple):
    """Only known prices for one matched printing, before catalogue-specific annotations."""

    entry: dict
    amounts: dict[str, str]
    dearest: dict | None
    omitted: str


class PriceGuide:
    """A price guide, with its cards by their key and the sets (year and maker) that it covers."""

    def __init__(self, entries: list[dict]):
        self.cards: dict[tuple[str, str, str], list[dict]] = {}
        for entry in entries:
            self.cards.setdefault(_key(entry), []).append(entry)
        self.sets = {key[:2] for key in self.cards}
        self._multiples: dict[tuple[str, str], float | None] = {}

    def checklist_quote(self, set_key: tuple[str, str], number: str, player: str) -> GuideQuote | None:
        """Use the first printed name with a price-guide match, as for a confirmed identity."""
        key = (*set_key, pricedb.number_key(*set_key, number))
        listed = self.cards.get(key)
        if listed:
            for name in player.split(pricedb.NAMES_SEPARATOR):
                # A checklist name is a literal title. Never infer it from a surname or a photo credit.
                title, label = printing_label(name)
                matches = [entry for entry in listed if pricedb.guide_label(entry)[0] == title]
                if label:
                    matches = _named(matches, name)
                if matches and not _needs_printing(name, matches, listed):
                    quote = _quote(self, set_key, matches)
                    # Format 1 drops the source. It cannot convey the catalogue-only
                    # confirmation for a numbered publication or resolve an ambiguous credit.
                    if not _transferable_credit(quote.entry):
                        return None
                    if len(matches) == 1 and pricedb.NAMES_SEPARATOR in player and not label:
                        # Preserve the format-1 comparison for explicitly listed alternate names.
                        names = [printing_label(alias)[0] for alias in player.split(pricedb.NAMES_SEPARATOR)]
                        variants = [e for e in listed if pricedb.guide_label(e)[0] in names]
                        if quote.amounts:
                            quote = quote._replace(dearest=_dearest(variants, quote.entry))
                    return quote
        return None

    def grade9_multiple(self, set_key: tuple[str, str]) -> float | None:
        """What a card of a set usually sells for in grade 9, as a multiple of ungraded (as the database has it)."""
        if set_key not in self._multiples:
            self._multiples[set_key] = pricedb.grade9_multiple(
                [entry for key, listed in self.cards.items() if key[:2] == set_key for entry in listed])
        return self._multiples[set_key]


def _amount(text: str) -> str:
    """An amount of the guide or the catalogue as the catalogue writes it, or nothing when it is none."""
    return pricedb.parse_amount(text)


def display_amount(text: str) -> str:
    """Emit legacy dollars and decimal commas as numeric text without changing the stored entry."""
    if not text or re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", text):
        return text
    return _amount(text)


def _same_player(card: str, listed: str) -> bool:
    """Whether the player of a card can be the one that an entry of the guide names.

    A letter may be misread ("SEAVR"), a name may be spaced differently ("DE CINCES"), and an
    entry may name a variation or several players: the surname of the one has to be among the
    words of the other. An empty name says nothing.
    """
    if card == listed:
        return True
    ours, theirs = _words(card), _words(listed)
    if not ours or not theirs or _nearly_equal("".join(ours), "".join(theirs)):
        return True

    def among(surname: str, words: list[str]) -> bool:
        # (a surname is letters only: "MVPS" for "MVP'S", which is among the words as "MVP'S")
        return any(_nearly_equal(surname, re.sub(r"[^A-Z]", "", word)) for word in words)
    return among(_surname(card), theirs) or among(_surname(listed), ours)


def _cheapest(listed: list[dict]) -> dict:
    """The entry that sells for the least, among the entries of one card number.

    They are compared in the highest grade that all of them have a price for.
    """
    if len(listed) == 1:
        return listed[0]
    for column in (*GRADED_FIELDS.values(), "price_ungraded"):
        if all(_amount(entry.get(column) or "") for entry in listed):
            return min(listed, key=lambda entry: float(_amount(entry.get(column) or "")))
    return min(listed, key=lambda entry: max(float(_amount(entry.get(column) or "") or 0) for column in PRICE_FIELDS))


def _named(listed: list[dict], player: str) -> list[dict]:
    if len(listed) == 1 and player == listed[0]["player"]:
        return listed
    if "(" in player or "[" in player:
        # A named printing or literal parenthetical title cannot borrow a different edition's ladder.
        label = printing_label(player)
        return [entry for entry in listed if pricedb.guide_label(entry) == label]
    return [entry for entry in listed if _same_player(player, entry["player"])]


def _base(entry: dict) -> bool:
    return pricedb.guide_label(entry)[1] in ("", "(ROOKIE CARD)", "(RC)")


def _needs_printing(player: str, matches: list[dict], listed: list[dict], *, compare: bool = True) -> bool:
    """A lone price for a special printing does not establish that it is the card in hand."""
    if printing_label(player)[1] or any(map(_base, matches)):
        return False
    if len(matches) > 1:
        # A legacy comparative estimate explicitly shows the cheapest and the dearest options.
        return not compare
    name, label = pricedb.guide_label(matches[0])
    # A sole subset title describes the numbered card. Never choose among competing printings this way.
    if len(listed) == 1 and pricedb.subset_caption(name, label.removesuffix(" (ROOKIE CARD)")):
        return False
    # The printed region can itself be part of a normalized card number.
    year, maker, number = _key(matches[0])
    if number and not number[0].isdigit() and pricedb.set_number(
            year, maker, number[1:], label.strip("()")).lower() == number:
        return False
    # Alternate spellings and photo credits describe another named listing at this number.
    # The full name above, never a name in the credit, has to identify the card.
    credit = _words(label.removeprefix("(PHOTO ").removesuffix(" PHOTO)"))
    for other in listed:
        alternate = pricedb.guide_label(other)[0]
        if alternate == name or not alternate or not name or not pricedb.has_price(other):
            continue
        if label.startswith("(PHOTO ") or label.endswith(" PHOTO)"):
            if credit == alternate:
                return False
        elif len(credit) == 1 and credit[0][0] == name[0][0] and credit + name[1:] == alternate:
            return False
    return True


def _match_printing(row: dict, listed: list[dict]) -> tuple[list[dict], str]:
    """Return eligible variations and any identity warning for this card number."""
    player = row.get("player") or ""
    printed = paired_name(row)
    legacy = not (row.get("read_source") or row.get(identify.READ_BY_COLUMN))
    number_only = not printed and not row.get("card_code")
    name, qualification = printing_label(player)
    # Modern reader rows can omit read_by. Never let a fragment or a common surname
    # select a different title at the same number, even before a code has been assigned.
    named_read = bool(row.get(identify.READ_BY_COLUMN) or row.get("read_source") == "reader"
                      or row.get("read_source") and row.get("front_file") and row.get("back_file"))
    if qualification:
        matches = _named(listed, player)
    elif named_read and not name:
        return [], "Enter the full player or title before pricing."
    elif number_only and not named_read:
        matches = listed
    elif printed or named_read or len(name) >= 2:
        # A full confirmed name must agree, even when a surname or photo credit matches.
        matches = [entry for entry in listed if pricedb.guide_label(entry)[0] == name]
        if not matches and legacy and not printed and len(listed) == 1:
            # Older catalogues omit the reader. Tolerate spacing and an isolated surname typo
            # only when there is a single listing and the given name agrees.
            known = pricedb.guide_label(listed[0])[0]
            if known and name[0] == known[0] and ("".join(name) == "".join(known) or
                    len(name) == len(known) == 2 and _nearly_equal(name[1], known[1])):
                matches = listed
    else:
        matches = _named(listed, player)
    if matches:
        if _needs_printing(player, matches, listed, compare=legacy and not printed):
            return [], "Check the printing before pricing. The guide lists " + " or ".join(
                dict.fromkeys(entry["player"] for entry in matches)) + "."
        return matches, NOTE_BY_NUMBER if number_only else ""
    if qualification:
        return [], "The guide has no match for this full title. Check the sport, set and printing before pricing."
    if printed:
        return [], "The guide lists a different player at this number. Check the sport and set before pricing."
    others = " or ".join(dict.fromkeys(entry["player"] for entry in listed))
    return [], (f"the price guide has {others} as #{listed[0]['card_number']} of this set, not {row.get('player')}: "
                "the card number or the name was misread, so no prices were filled in")


def _transferable_credit(entry: dict) -> bool:
    """Check the full label before offering a source-free price or alternate amount."""
    source = ", ".join(part for part in (entry.get("source"), entry.get("as_of")) if part)
    return _source_credit(entry["brand"], f" ({source})" if source else "")


def _dearest(variants: list[dict], entry: dict) -> dict | None:
    """A conflicting printing's price cannot supply an alternate valuation."""
    credible = (e for e in variants if _transferable_credit(e))
    other = max(credible, key=lambda e: _price(e, "price_ungraded"), default=None)
    if other and _price(other, "price_ungraded") > _price(entry, "price_ungraded"):
        return other
    return None


def _quote(guide: PriceGuide | pricedb.SqliteGuide, set_key: tuple[str, str], listed: list[dict]) -> GuideQuote:
    """Use one printing and the same outlier rule for the catalogue and the phone."""
    # A lower price on a parallel is not evidence of that printing.
    entry = listed[0] if len(listed) == 1 else _cheapest([line for line in listed if _base(line)] or listed)
    amounts = {column: amount for column in PRICE_FIELDS
               if (value := entry.get(column)) and (amount := _amount(value)) and float(amount) > 0}
    dearest = _dearest(listed, entry) if amounts and len(listed) > 1 else None

    omitted = ""
    if "price_psa9" in amounts and "price_ungraded" in amounts:
        ungraded, grade9 = _price(amounts, "price_ungraded"), _price(amounts, "price_psa9")
        usual = guide.grade9_multiple(set_key) if ungraded > 0 and grade9 > 0 else None
        if usual and grade9 / ungraded > pricedb.MAX_GRADE9_FACTOR * usual:
            omitted = (f"the guide's grade 9 price of ${grade9:,.2f} is left out"
                       + (f", and its PSA 10 price of ${_price(amounts, 'price_psa10'):,.2f} with it"
                          if "price_psa10" in amounts else "")
                       + f": it is {grade9 / ungraded:,.0f} times the ungraded price (${ungraded:,.2f}), where a card "
                         f"of this set sells for {usual:,.0f} times in the middle")
            del amounts["price_psa9"]
            amounts.pop("price_psa10", None)
    return GuideQuote(entry, amounts, dearest, omitted)


def _identity_issue(row: dict) -> bool:
    """A stored code and a product warning cannot be overruled by recomputing the price signature."""
    if any(NOTE_PRODUCT.casefold() in (row.get(field) or "").casefold()
           for field in ("identify_note", "read_warning")):
        return True
    if not row.get("card_id"):
        return False
    fields = [row.get(key) for key in identify.CODE_FIELDS]
    if not all(isinstance(v, str) and v.strip() for v in fields):
        return True
    code = row.get("card_code") or ""
    if not isinstance(code, str):
        return True
    # Early catalogue codes kept the apostrophe in titles such as 1963 MVP'S.
    prefix, split, title = code.rpartition("-")
    normalized = prefix + split + title.replace("'", "").replace("’", "")
    return not split or normalized != identify.card_code(*fields)


def _resolved_printing(row: dict, chosen: dict, matches: list[dict], listed: list[dict]) -> bool:
    """A plausible search result is insufficient to fund a submission."""
    player = row.get("player") or ""
    name, label = printing_label(player)
    if not name or not (row.get("card_code") or "").strip() or not all(_key(row)) or _identity_issue(row):
        return False
    if _needs_printing(player, matches, listed, compare=False):
        return False
    title, printing = pricedb.guide_label(chosen)
    if label:
        return len(matches) == 1 and (name, label) == (title, printing)
    # e.g. "De Cinces" and "Decinces" can describe the same printed title.
    if name != title and not (title and name[0] == title[0] and "".join(name) == "".join(title)):
        return False
    return len(matches) == 1 or sum(_base(entry) for entry in matches) == 1 and _base(chosen)


_BOUND_FIELDS = (*identify.CODE_FIELDS, "card_code", "price_product", "price_note", "price_dearest", *PRICE_FIELDS)


@lru_cache(maxsize=8192)
def _price_digest(fields: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _binding(row: dict) -> str:
    """Detect edits and stale automatic listings without parsing a human-readable source label."""
    return _price_digest(tuple(str(row.get(field) or "") for field in _BOUND_FIELDS))


# These are literal checklist/guide differences. A plain rookie or IN ACTION label
# already works on older clients. Only verify the additional cases on this path.
_SINGLE_CAPTIONS = {"(ALL TIME ALL STAR)", "(BOYHOOD PHOTO)", "(HIGHLIGHT)", "(TURN BACK THE CLOCK)",
                    "(ALL STAR ROOKIE)", "(ALL STAR ROOKIE) (ROOKIE CARD)"}
_OUTLIER_CAPTIONS = {"(ROOKIE CARD)", "(IN ACTION)", "(ALL TIME ALL STAR)"}
_AUTHORITY_FIELDS = ("card_id", "price_binding", *_BOUND_FIELDS)


def _caption_candidate(row: dict) -> bool:
    """Only inspect captions on the few saved quotes that require them."""
    product = row.get("price_product")
    if not isinstance(product, str) or not row.get("price_binding") or row["price_binding"] == "review":
        return False
    title = product.partition(" #")[0]
    prefix = f"price guide: {row.get('player')} "
    if not title.startswith(prefix):
        return False
    label = title[len(prefix):]
    return label in _SINGLE_CAPTIONS or bool(row.get("price_note") and label in _OUTLIER_CAPTIONS)


def _caption_role(row: dict, fresh: dict, guide: pricedb.SqliteGuide, checklist: pricedb.SqliteChecklist) -> str:
    """Confirm the exact, current selection. Never infer the role from a saved warning or title."""
    if (not all(isinstance(row.get(k), str) for k in _AUTHORITY_FIELDS) or row.get("read_warning")
            or not row["price_ungraded"] or row.get("unread") or row.get("price_unconfirmed")
            or row["card_code"] != identify.card_code(*(row[k] for k in identify.CODE_FIELDS))):
        return ""
    name, key = row["player"], _key(row)
    check = checklist.cards.get(key)
    if (not check or any(check[k] != row[k] for k in identify.CODE_FIELDS)
            or re.search(r"[#|()\[\]\r\n]", name) or not re.fullmatch("[0-9]+", row["card_number"])):
        return ""
    lines = guide.cards.get(key, [])
    if not lines or any(not line["player"].startswith(name + " (")
                        or any(line[k] != row[k] for k in ("year", "brand", "card_number")) for line in lines):
        return ""
    # Compare the full current quote, including intentionally blank rungs and exact notices.
    if any(fresh[k] != row[k] for k in PRICE_COLUMNS if k != "priced_at"):
        return ""
    entry, _, _, omitted = _quote(guide, key[:2], lines)
    credit = ", ".join(part for part in (entry["source"], entry["as_of"]) if part)
    if not entry["source"].strip() or not re.fullmatch(
            r"[^()#\[\]\r\n]+(?:\([^()#\[\]\r\n]+\)[^()#\[\]\r\n]*)?", credit):
        return ""
    label = entry["player"][len(name) + 1:]
    if len(lines) == 1:
        if omitted and label in _OUTLIER_CAPTIONS and row["price_note"] == omitted:
            return "single_outlier_omitted"
        if not row["price_note"] and label in _SINGLE_CAPTIONS:
            return "single_caption"
    elif not omitted and label == "(ROOKIE CARD)" and sum(map(_base, lines)) == 1:
        labels = (line["player"][len(name) + 1:] for line in lines)
        if all("PHOTO" not in item and re.fullmatch(r"\([A-Z]+(?: [A-Z]+)*\)(?: \(ROOKIE CARD\))?", item)
               for item in labels):
            return "unique_base"
    return ""


def _raw_hold(row: dict) -> bool:
    """A partial product warning or malformed review signal must not release a raw receipt."""
    return (any(row.get(k, "") != "" for k in ("price_note", "price_dearest", "read_warning", "miscut"))
            or any(row.get(k, False) is not False for k in ("unread", "price_unconfirmed", "submission_eligible"))
            or NOTE_PRODUCT.rstrip(".").casefold() in (row.get("identify_note") or "").casefold())


class _RawCredit(NamedTuple):
    """In-memory decision for one raw projection. A decoded receipt has no local authority."""

    fields: tuple[str, ...]
    source: str
    date: str

    def matches(self, row: dict) -> bool:
        return not _raw_hold(row) and self.fields == tuple(row.get(k) for k in _AUTHORITY_FIELDS)


class PriceIssues(dict[str, str]):
    """Warnings only for mapping callers. Guide evidence belongs to this single projection.

    Only a completed local recheck can populate the extra evidence. Copying this as a plain dictionary
    drops it. Bind it to one card and exact quote, and return fresh lists so callers cannot change a later view.
    """

    def __init__(self, warnings: dict[str, str], captions: dict[str, tuple[str, ...]],
                 raw: dict[str, tuple[dict, _RawCredit]] | None = None):
        super().__init__(warnings)
        self._captions = captions
        self._raw = raw or {}

    def project(self, row: dict) -> dict:
        entry = self._raw.get(row.get("card_id"))
        if not entry:
            return row
        original, receipt = entry
        if original != row:
            return row | {"price_binding": "review", "price_note": CHECK_QUOTE}
        fields = dict(zip(_AUTHORITY_FIELDS, receipt.fields, strict=True))
        return row | fields | {"price_authority": receipt}

    def authority(self, view: dict) -> dict | None:
        cid = view.get("card_id")
        if (cid in self or view.get("price_unconfirmed") is not False or view.get("unread") is not False
                or view.get("read_warning")):
            return None
        if entry := self._raw.get(cid):
            receipt = entry[1]
            if not receipt.matches(view) or view.get("submission_eligible") is not False:
                return None
            fields = ("caption-v1", "exact_raw", *receipt.fields, receipt.source, receipt.date)
        else:
            fields = self._captions.get(cid)
            if not fields or fields[2:] != tuple(view.get(k) for k in _AUTHORITY_FIELDS):
                return None
        return {"role": fields[1], "fields": list(fields)}


def guide_prices(row: dict, guide: list[dict] | PriceGuide | pricedb.SqliteGuide) -> dict:
    """The price columns of a card, from a price guide."""
    return guide_lookup(row, guide)[0]


def guide_lookup(row: dict, guide: list[dict] | PriceGuide | pricedb.SqliteGuide, *,
                 priced_at: str | None = None, include_source: bool = False) -> tuple[dict, dict | None]:
    """The price columns of a card from a price guide, and the guide's line of its dearest variation.

    The line is ``None`` unless the card has variations of which one sells for more ungraded than
    the one whose prices are taken (see ``price_dearest``): it says which variation that is. Callers
    may also request the source of the chosen price without parsing the display description.
    """
    result = dict.fromkeys(PRICE_COLUMNS, "") | {"priced_at": priced_at or datetime.date.today().isoformat()}
    from card_grading import match_evidence

    if miscut.held(row):
        return result | {"price_note": miscut.PRICE_NOTE}, None
    if (row.get("read_warning") or (row.get("front_file") and row.get("back_file"))) and (
            conflict := match_evidence.pair_hold(row)):
        if conflict == match_evidence.SET_UNCONFIRMED:
            conflict += " Verify the sport and series before pricing."
        return result | {"price_note": conflict}, None
    if any(NOTE_PRODUCT in (row.get(field) or "") for field in ("identify_note", "read_warning")):
        return result | {"price_note": row.get("identify_note") or NOTE_PRODUCT}, None
    guide = guide if isinstance(guide, (PriceGuide, pricedb.SqliteGuide)) else PriceGuide(guide)
    key = _key(row)
    listed = guide.cards.get(key, [])
    if not listed:
        return result | {"price_note": NOTE_NOT_LISTED if key[:2] in guide.sets else NOTE_NO_GUIDE}, None

    candidates = listed
    listed, identity_note = _match_printing(row, listed)
    if not listed:
        return result | {"price_note": identity_note}, None

    entry, amounts, dearest, omitted = _quote(guide, key[:2], listed)
    if not amounts:
        return result | {"price_note": "; ".join(filter(None, (NOTE_NO_PRICES, identity_note)))}, None
    result.update(amounts)
    if include_source:
        result["source"] = entry["source"]
    source = ", ".join(part for part in (entry["source"], entry["as_of"]) if part)
    result["price_product"] = f"price guide: {entry['player'] or row.get('player', '')} #{entry['card_number']}" + (
        f" ({source})" if source else "")
    notes = []
    if len(listed) > 1:
        choice = "base card" if _base(entry) else "cheapest"
        notes.append(f"{len(listed)} variations of this card are listed. Prices are for the {choice}")
        if dearest is not None:
            result["price_dearest"] = _amount(dearest["price_ungraded"])
            notes.append(f"the dearest is {dearest['player']}, ${result['price_dearest']} ungraded")
    if identity_note:
        notes.append(identity_note)
    if omitted:
        notes.append(omitted)
    resolved = _resolved_printing(row, entry, listed, candidates)
    if not _credit_matches(entry["brand"], entry["source"]):
        resolved = False
        notes.append(CHECK_QUOTE)
    elif not resolved and not identity_note and row.get("card_code"):
        notes.append(NOTE_COMPARISON)
    result["price_note"] = "; ".join(notes)
    result["price_binding"] = _binding(row | result) if resolved else "review"
    return result, dearest


def quote_identity(row: dict) -> tuple:
    """A code contains only the surname. The complete title and matching evidence also select the quote."""
    return (*(row.get(k) or "" for k in (*identify.CODE_FIELDS, "card_code")),
            bool(paired_name(row)), bool(row.get("read_source")), bool(row.get(identify.READ_BY_COLUMN)))


def forget_prices(row: dict) -> None:
    """Empty the prices of a card that were looked up: they are of the card that it was taken for.

    Prices that were typed into the app stay.
    """
    if row.get("price_product") != BY_HAND:
        row.update(dict.fromkeys(PRICE_COLUMNS, ""))
    elif row.get("price_dearest"):
        # An alternate printing is always guide metadata, never a hand-entered amount.
        row["price_dearest"] = ""


def set_cut(row: dict, status: str, library: Path, *, refresh_prices: bool = True) -> None:
    """Change one copy’s cut review without losing the owner’s grade or prices."""
    was_held = miscut.held(row)
    row["miscut"] = status
    if was_held != miscut.held(row):
        row[SCAN_GRADE_COLUMN] = str(scan_grade(row) or "")
        forget_prices(row)
        if refresh_prices:
            price_row(row, library)


_PRICE_SPORTS = frozenset((*pricedb.SPORTS, "soccer", "racing", "golf", "wrestling", "ufc", "mma"))
_AMOUNT_AS_SOURCE = re.compile(
    r"[+-]?(?:(?:(?:us|ca|au)?\$|usd|cad|aud|eur|gbp|€|£)\s*[+-]?\s*[0-9][0-9.,]*"
    r"|[0-9]*[.,][0-9]+|[0-9][0-9.,]*\s*(?:usd|cad|aud|eur|gbp))")


@lru_cache(maxsize=1024)
def _credit_matches(brand: str, source: str) -> bool:
    """A list credit is optional. Hold a misplaced price or an explicitly conflicting publication."""
    # Short replacements and --fill-prices carry earlier grades and credits alongside the new list.
    source = re.sub(r", [0-9]{4}-[0-9]{2}-[0-9]{2}$", "", source)
    separator = r"(?:^|; )PSA [0-9/]+: |(?:^| · )(?:ungraded|PSA [0-9]+)(?:, PSA [0-9]+)* \("
    parts = re.split(separator, source, flags=re.I)
    # Bare makers denote baseball. A year, publisher or volume can surround the sport in a credit.
    printed = _PRICE_SPORTS.intersection(re.findall("[a-z0-9]+", brand.lower())) or {"baseball"}
    for part in parts:
        label = re.sub(r", [0-9]{4}-[0-9]{2}-[0-9]{2}\)$", "", part).strip().lower()
        if _AMOUNT_AS_SOURCE.fullmatch(label):
            return False
        stated = _PRICE_SPORTS.intersection(re.findall("[a-z0-9]+", label))
        if stated and (len(stated) != 1 or printed != stated):
            return False
    return True


@lru_cache(maxsize=1024)
def _source_credit(brand: str, suffix: str) -> bool:
    """Only one complete source follows the number. A catalogue reference belongs inside it."""
    return not suffix or bool(suffix[2:-1].strip() and _credit_matches(brand, suffix[2:-1]) and re.fullmatch(
        r" \((?:(?:[^()#\r\n]|\([^()#\r\n]+\))+|catalog(?:ue)? #[0-9]+)\)", suffix, re.I))


def _guide_suffix(row: dict, product: str) -> bool:
    # A digest can cover a malformed label. Parse past a literal numbered title
    # such as TEAM CARD #1 before looking for the listing's own number.
    label = product.casefold()
    if not label.startswith("price guide:"):
        # A restored catalogue may have no current database to recheck an old adapter response.
        console, sep, listing = product.removeprefix("PriceCharting API: ").partition(" — ")
        return bool(product.startswith("PriceCharting API: ") and sep and pricedb.is_api_match(
            row, {"console-name": console, "product-name": listing}))
    title = f"price guide: {row.get('player')} #".casefold()
    tail = label[len(title):] if label.startswith(title) else label.partition(" #")[2]
    number = tail.partition(" (")[0]
    printed = row.get("card_number")
    if isinstance(printed, str) and printed.isdecimal() and number != printed:
        return False
    return bool(re.fullmatch(r"[^#()\s]+", number)) and _source_credit(row.get("brand", ""), tail[len(number):])


def _legacy_match(row: dict, product: str) -> bool:
    """A legacy guide label can corroborate an exact title and number, never infer a printing."""
    year, maker, number, player = (row.get(k) or "" for k in ("year", "brand", "card_number", "player"))
    if not all(isinstance(value, str) and value.strip() for value in (year, maker, number, player, product)):
        return False
    if _identity_issue(row):
        return False
    prefix = f"price guide: {player} #{number}".casefold()
    product = product.casefold()
    return product.startswith(prefix) and _source_credit(maker, product[len(prefix):])


def unconfirmed_price(row: dict) -> bool:
    """Never treat a stored comparison or a quote for a previous identity as a current price."""
    product = row.get("price_product") or ""
    binding = row.get("price_binding") or ""
    note = row.get("price_note") or ""
    if (NOTE_BY_NUMBER in note or NOTE_COMPARISON in note or "prices are for the cheapest" in note.casefold()
            or NOTE_PRODUCT in note):
        return True
    if product == BY_HAND:
        return bool(binding)
    if row.get("price_unconfirmed") is True:
        return True
    if row.get("card_id"):
        if not product.strip():
            return bool(binding or any(row.get(k) for k in (*PRICE_FIELDS, "price_dearest")))
        if _identity_issue(row):
            return True
    if isinstance(credit := row.get("price_authority"), _RawCredit):
        return not credit.matches(row)
    if binding:
        return binding == "review" or binding != _binding(row) or not _guide_suffix(row, product)
    return bool(row.get("card_id") and product and not _legacy_match(row, product))


def _price(row: dict, column: str) -> float:
    if column != "value" and ((miscut.held(row) and row.get("price_product") != BY_HAND)
                              or unconfirmed_price(row)):
        return 0
    return float(_amount(row.get(column) or "") or 0)


def display_grades(row: dict) -> list[int]:
    """Keep the usual 6–10 ladder compact. Include lower quotes and the collector's or AI's exact grade."""
    selected = {own_grade(row), ai_grade(row)}
    return [g for g in reversed(GRADED_FIELDS) if g >= 6 or g in selected or _price(row, GRADED_FIELDS[g]) > 0]


def best_grade(row: dict) -> tuple[int, float] | None:
    """The highest grade that a card (or an entry of the guide) has a price for, and that price."""
    for grade, column in GRADED_FIELDS.items():
        if (amount := _price(row, column)) > 0:
            return grade, amount
    return None


def centring_grade(row: dict) -> int | None:
    """The highest grade that the centring of a card's front allows; ``None`` when it was not measured."""
    if miscut.held(row) or protection.held(row) or pair_flagged(row) or scan_backing.unverified(row):
        return None
    if duplicates.pending(row) or scan_backing.review_advice(row):
        return None
    try:
        worst = float(row.get("centering_worst") or "")
    except (TypeError, ValueError, OverflowError):
        return None
    if not 50 <= worst <= 100:
        return None
    return next((grade for grade, limit in CENTRING_LIMITS.items() if worst <= limit), LOWEST_CENTRING_GRADE)


def raw_worth(row: dict) -> float:
    """What a card is worth as it is: the value that you gave it, which may be nothing, else its ungraded price."""
    return _price(row, "value" if _amount(row.get("value") or "") else "price_ungraded")


def max_judged_grade(row: dict) -> int:
    """The highest grade that a card of its year is judged by (see ``MAX_JUDGED_GRADE``)."""
    year = (row.get("year") or "").strip()
    return MAX_JUDGED_GRADE_OLDER if year.isdigit() and int(year) < OLDER_BEFORE_YEAR else MAX_JUDGED_GRADE


def recorded_condition(row: dict) -> int | None:
    """The highest grade that the corners and the border of a card allow, as its scans show them.

    See ``condition.assess``. ``None`` when they were not looked at.
    """
    if miscut.held(row) or protection.held(row) or pair_flagged(row) or scan_backing.unverified(row):
        return None
    if duplicates.pending(row) or scan_backing.review_advice(row):
        return None
    grade = str(row.get("condition_grade") or "").strip()
    return int(grade) if grade.isdecimal() and len(grade) <= 2 and 1 <= int(grade) <= 10 else None


def condition_grade(row: dict) -> int | None:
    """Keep visible damage. An unsupported clean reading cannot establish a perfect condition."""
    from card_grading import condition, confidence

    grade = recorded_condition(row)
    # A legacy summary can predate confirmation across tied feed edges.
    # Keep its stored observations and separate centering measurement, but
    # do not project a high condition limit without an observed front tip.
    # Older catalogues can predate the column itself. An omitted count on a
    # scan cannot be stronger evidence than an explicit blank or zero.
    if (grade and grade > condition.MAX_GRADE_FRONT_UNSEEN
            and ("corners_seen" in row or confidence.scan_record(row))
            and not confidence._count(row.get("corners_seen"))):
        return None
    if grade == 10 and confidence.scan_record(row) and confidence.ai_issue(row):
        return None
    return grade


# the catalogue's column for ``scan_grade``: filled in whenever a card's centring and condition are measured
SCAN_GRADE_COLUMN = "scan_grade"


def scan_grade(row: dict) -> int | None:
    """The highest grade that nothing seen on the scans of a card rules out: its centring, corners and border.

    ``None`` when the centring of the front was not measured, or no corner was: the centring is
    what most often decides the grade of an older card, and either alone would make too much of
    the card.
    """
    centring, condition = centring_grade(row), condition_grade(row)
    return None if centring is None or condition is None else min(centring, condition)


def own_grade(row: dict) -> int | None:
    """The owner's manual PSA grade override (1 to 10); ``None`` when not set."""
    text = str(row.get("own_grade") or "").strip()
    if text.isdecimal() and len(text) <= 2:
        value = int(text)
        if 1 <= value <= 10:
            return value
    return None


def ai_grade(row: dict) -> int | None:
    """The AI grader's most likely PSA grade (1 to 10); ``None`` when not graded."""
    from card_grading import confidence

    text = str(row.get("ai_grade") or "").strip()
    if not text.isdecimal() or len(text) > 2 or not 1 <= int(text) <= 10:
        return None
    if miscut.held(row) or protection.held(row) or pair_flagged(row) or scan_backing.advice(row):
        return None
    if scan_backing.review_advice(row):
        return None
    if confidence.scan_record(row):
        from card_grading import grader

        if not grader.current_estimate(row) or confidence.ai_issue(row) or (
                int(text) == 10 and not confidence.fine_scale(row)):
            return None
    return int(text)


def primary_grade(row: dict) -> int | None:
    """An owner grade, a current prediction or a supported scan ceiling for the headline."""
    from card_grading import confidence

    if (own := own_grade(row)) is not None:
        return own
    if (ai := ai_grade(row)) is not None:
        return ai
    # Keep a partial limit in scan_grade and the evidence review, off the headline.
    if confidence.scan_record(row) and confidence.ai_issue(row):
        return None
    return scan_grade(row)


def ruled_out_above(row: dict) -> int:
    """The highest grade that what was measured on a card's scans leaves open: 10 when nothing was.

    This is used as the fallback ceiling when a card has neither an owner grade nor an AI grade.
    """
    return min([grade for grade in (centring_grade(row), condition_grade(row)) if grade is not None], default=10)


def _grading_hold(row: dict) -> str:
    """Preserve raw and individual quotes while pausing automatic gains from unreliable images."""
    from card_grading import confidence

    if miscut.held(row):
        return miscut.PRICE_NOTE
    if protection.held(row):
        return protection.PAUSED
    if unconfirmed_price(row):
        return CHECK_QUOTE
    if issue := confidence.capture_issue(row):
        return issue.advice
    if row.get("card_id") and not confidence.has_capture(row):
        if row.get("price_product") != BY_HAND or not own_grade(row):
            return "Add both images or enter your own grade and prices for a manual comparison."
        return ""
    if confidence.scan_record(row):
        if own_grade(row):
            return confidence.owner_issue(row)
        if problem := confidence.projection_issue(row):
            return problem
        if row.get("ai_grade"):
            from card_grading import grader

            # An exact price at the model grade does not price the other outcomes.
            # Inspect the positive weights, even when their rounded sum appears complete.
            weights = grader.parse_probs(row.get("ai_probs"))
            possible = [g for g, weight in weights.items() if weight > 0]
            if possible and max(possible) > ruled_out_above(row):
                return "The model includes grades above the measured limit. Check the grade before estimating a gain."
            if missing := [str(g) for g in possible if not _price(row, GRADED_FIELDS[g])]:
                return "Check graded prices. The model includes unquoted grades (" + ", ".join(missing) + ")."
    return ""


def judged_grade(row: dict) -> tuple[int, float] | None:
    """The grade that grading a card is judged by, and the card's price in that grade.

    Uses the owner's manual grade first, then the AI grader's predicted grade; when neither is
    set yet, falls back to the scan ceiling (PSA 9 at most, or 8 before 1980, capped by what was
    measured on its scans). A recorded scan with an explicit grade needs an exact quote.
    """
    if _grading_hold(row):
        return None
    explicit = own_grade(row) or ai_grade(row)
    if explicit is not None:
        from card_grading import confidence

        if row.get("card_id") or confidence.has_capture(row):
            column = GRADED_FIELDS.get(explicit)
            return (explicit, amount) if column and (amount := _price(row, column)) else None
    reachable = explicit if explicit is not None else min(max_judged_grade(row), ruled_out_above(row))
    for grade, column in GRADED_FIELDS.items():
        if grade <= reachable and (amount := _price(row, column)) > 0:
            return grade, amount
    return None


def submission_hold(row: dict, judged: tuple[int, float] | None) -> str:
    """A possible grade in a price ladder cannot set the value of a physical submission."""
    from card_grading import confidence

    if reason := _grading_hold(row):
        return reason
    if confidence.has_capture(row):
        if issue := confidence.ai_issue(row):
            return issue.advice
    requested = own_grade(row) or ai_grade(row)
    if not requested:
        return "Choose an owner grade or a current estimate. A measured limit alone cannot price a submission."
    if confidence.has_capture(row) and requested > ruled_out_above(row):
        return f"Grade {requested} is above the measured limit."
    if not judged or judged[0] != requested:
        return f"Check the price at grade {requested}. A price for another grade cannot be used."
    if row.get("card_id") and not _price(row, "price_ungraded"):
        return NEEDS_RAW
    return ""


def submission_quote(row: dict) -> tuple[int, float] | None:
    """Use only a supported, selected grade with its own price."""
    judged = judged_grade(row)
    return None if submission_hold(row, judged) else judged


def long_shot(row: dict) -> tuple[int, float] | None:
    """The grade one step above the one a card is judged by that it may still reach, and its price.

    With an owner or AI grade, this is the grade immediately above it (e.g. PSA 9 for an AI 8)
    when priced. Without one, it is the lowest priced grade above ``max_judged_grade`` that the
    scan ceiling still allows. ``None`` when there is none.
    """
    if _grading_hold(row):
        return None
    explicit = own_grade(row) or ai_grade(row)
    if explicit is not None:
        next_grade = explicit + 1
        from card_grading import confidence

        if confidence.scan_record(row) and next_grade > ruled_out_above(row):
            return None
        column = GRADED_FIELDS.get(next_grade)
        if column and (amount := _price(row, column)) > 0:
            return next_grade, amount
        return None
    highest, allowed = max_judged_grade(row), ruled_out_above(row)
    for grade in range(highest + 1, allowed + 1):
        if (amount := _price(row, GRADED_FIELDS[grade])) > 0:
            return grade, amount
    return None


def _gain(quote: tuple[int, float] | None, raw: float, fee: float) -> float | None:
    return None if quote is None else round(quote[1] - raw - fee, 2)


class GradingOutlook:
    """Share the same prices and gains across one card view. Discard after any edit.

    These estimates support the collection's price ladder and set-aside alerts.
    The exact-grade comparison in card_review never falls back to a lower grade.
    """

    def __init__(self, row: dict, fee: float):
        self.row = row
        self.fee = fee
        self.raw = _price(row, "price_ungraded")
        self.worth = raw_worth(row)
        self.judged = judged_grade(row)
        self.shot = long_shot(row)
        # An incomplete quote can show the graded amount, but cannot establish a gain over raw.
        self.gain = _gain(self.judged, self.raw, fee) if self.raw else None
        self.long_gain = _gain(self.shot, self.raw, fee) if self.raw else None

    @cached_property
    def model_average(self) -> dict | None:
        from card_grading import grader

        if ai_grade(self.row) is None:
            return None
        return grader.expected_grading_ev(grader.parse_probs(self.row.get("ai_probs")), self.row, self.fee)

    def supports_advice(self, min_gain: float, *, higher=False) -> bool:
        """Keep a selected-grade comparison separate from recommending this physical copy."""
        from card_grading import confidence

        if not confidence.has_capture(self.row):
            # The owner's standalone comparison can meet a price filter.
            # An image-free submission remains a hypothetical comparison.
            if not self.row.get("card_id"):
                return True
            return bool(self.row.get("triage") != "submit" and own_grade(self.row)
                        and not submission_hold(self.row, self.judged))
        if submission_hold(self.row, self.judged):
            return False
        if own_grade(self.row):
            return True
        average = self.model_average
        if not average or not average["fully_quoted"] or average["above_limit"]:
            return False
        if higher:
            # A long shot only describes a higher grade that would be needed to meet the target.
            return self.gain is not None and self.gain < min_gain
        return average["expected_net"] > 0 and average["expected_net"] >= min_gain

    def note(self) -> str:
        """Explain a missing estimate when a card has prices."""
        row = self.row
        if hold := _grading_hold(row):
            return hold
        if self.judged is not None or not any(_price(row, column) > 0 for column in PRICE_FIELDS):
            return ""
        if best_grade(row) is None:
            return "the guide has only an ungraded price for this card"
        from card_grading import confidence

        if (explicit := own_grade(row) or ai_grade(row)) and (row.get("card_id") or confidence.has_capture(row)):
            return f"the guide has no quote at grade {explicit}. Other prices appear in the ladder"
        if (own := own_grade(row)) is not None:
            return f"your grade is PSA {own}, and the guide has no price for that grade or a lower one"
        if (ai := ai_grade(row)) is not None:
            return f"the AI grade is PSA {ai}, and the guide has no price for that grade or a lower one"
        highest, allowed = max_judged_grade(row), ruled_out_above(row)
        if allowed < highest and any(_price(row, GRADED_FIELDS[g]) > 0 for g in range(1, highest + 1)):
            return f"its scans allow a PSA {allowed} at most, and the guide has no price for that grade or a lower one"
        if highest == MAX_JUDGED_GRADE_OLDER:
            return f"the guide has no PSA {highest} price, the grade a card of before {OLDER_BEFORE_YEAR} is judged by"
        return f"the guide has no PSA {highest} price, the highest grade that a card is judged by"

    def set_aside(self, min_gain: float, keep_value: float) -> list[str]:
        """Explain the reasons to separate this copy from the rest of its box."""
        row = self.row
        reasons = []
        if miscut.held(row):
            reasons.append("possible miscut, check both faces" if row["miscut"] == miscut.REVIEW
                           else "marked as a miscut")
        worth = self.worth
        if worth >= keep_value > 0:
            reasons.append(f"sells for about ${worth:,.0f} as it is")
        gain = self.gain
        if self.judged and gain is not None and gain >= min_gain and self.supports_advice(min_gain):
            caveat = ""
            if primary_grade(row) is None:
                caveat = ", but its scan says nothing of its condition"
            elif row.get("front_file") and not (own_grade(row) or ai_grade(row)):
                caveat = ". The scan sets only a ceiling. Check the card in hand first."
            reasons.append(("could be " if caveat else "")
                           + f"worth grading: about ${gain:,.0f} after the fee as a PSA {self.judged[0]}"
                           + caveat)
        dearest = _price(row, "price_dearest")
        if row.get("price_binding") == "review" and NOTE_COMPARISON in (row.get("price_note") or ""):
            # A valuable possible variation is still a reason to keep this copy out of the feeder.
            dearest = float(_amount(row.get("price_dearest") or "") or 0)
        if dearest >= keep_value > 0 and dearest > worth:
            reasons.append(f"a variation of this card sells for ${dearest:,.0f}: see which one it is")
        alerts = [part for part in (row.get("alert") or "").split("; ") if part]
        named = [part for part in alerts if part != STARTER_REASON]
        if named:
            reasons.append("on the watchlist: " + "; ".join(named))
        elif alerts and not row.get("price_product"):
            reasons.append("a well-known player, and the price guide has no price for this card")
        return reasons


def _quoted_gain(row: dict, quote: tuple[int, float] | None, fee: float) -> float | None:
    """Only a standalone guide calculation may assume a zero basis."""
    from card_grading import confidence

    raw = _price(row, "price_ungraded")
    return _gain(quote, raw, fee) if raw or not (row.get("card_id") or confidence.scan_record(row)) else None


def grading_gain(row: dict, fee: float) -> float | None:
    """Estimated gain at the judged grade."""
    return _quoted_gain(row, judged_grade(row), fee)


def long_shot_gain(row: dict, fee: float) -> float | None:
    """What grading could earn at the higher grade returned by long_shot."""
    return _quoted_gain(row, long_shot(row), fee)


def grading_note(row: dict) -> str:
    """Explain why a price is missing at or below the judged grade."""
    return GradingOutlook(row, fee=0).note()


def set_aside_reasons(row: dict, fee: float = 25.0, min_gain: float = 50.0, keep_value: float = 5.0) -> list[str]:
    """Use the current value, judged gain, variations and watchlist. A long shot alone never qualifies."""
    return GradingOutlook(row, fee).set_aside(min_gain, keep_value)


def _listing_issue(row: dict, checklist: pricedb.SqliteChecklist) -> str:
    """A second edition, conflicting series or different title can invalidate a saved automatic quote."""
    from card_grading import match_evidence, sets

    size = match_evidence.size_choice(row, checklist)
    if size.get("read_warning") or (size and _key(row | size) != _key(row)):
        return size.get("read_warning") or match_evidence.SIZE_UNCONFIRMED
    if warning := sets.product_warning(row, checklist):
        return warning
    if sets.checklist_disagrees(row, checklist):
        return match_evidence.SET_UNCONFIRMED
    return ""


def _local_prices(row: dict, guide: pricedb.SqliteGuide, checklist: pricedb.SqliteChecklist) -> dict:
    """A price refresh must never select a different printing implicitly."""
    checklist.require_guide()
    warning = _listing_issue(row, checklist)
    if warning.startswith(NOTE_PRODUCT):
        row = row | {"card_code": "", "identify_note": warning}
    elif warning:
        row = row | {"read_warning": warning}
    return guide_prices(row, guide)


def _disputed_pair(row: dict) -> bool:
    """Use the same face checks when reading a guide quote and when refreshing one."""
    from card_grading import confidence, match_evidence

    return bool(pair_flagged(row) or match_evidence.pair_hold(row)
                or confidence.repeated_image(row) or scan_backing.moved_pair(row))


def _from_guide(row: dict) -> bool:
    """The owner can identify the set without supplying the price."""
    product = row.get("price_product")
    return isinstance(product, str) and product.startswith(("price guide: ", "PriceCharting API: "))


_ISSUE_SOURCE = re.compile(r"((?:[A-Z]+ )?(?:price guide|issue)) #([1-9][0-9]{0,5})(?: revised)?", re.I | re.ASCII)
_REGIONAL_SOURCE = re.compile(r"Regional sales \((?:North|East|South|West|Midwest)\) "
                              r"\((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\)(?: revised)?", re.I | re.ASCII)


def _publication(row: dict, source: str, guide: pricedb.SqliteGuide, checklist: pricedb.SqliteChecklist) -> bool:
    """A publication label cannot contradict the set or name another listed card."""
    if not (issue := _ISSUE_SOURCE.fullmatch(source)):
        return bool(_REGIONAL_SOURCE.fullmatch(source))
    title, number = issue.groups()
    if not _credit_matches(row["brand"], source):
        return False
    key = _key(row | {"card_number": number})
    entries = [checklist.cards.get(key, {}), *guide.cards.get(key, [])]
    return not any(name.partition(" (")[0].casefold() == title.casefold() for entry in entries
                   for name in entry.get("player", "").split(pricedb.NAMES_SEPARATOR))


def _printed_maker(row: dict) -> bool:
    """Match the maker punctuation the two clients can verify on a numbered receipt."""
    maker = re.sub("[‘’ʼ]", "'", row["brand"])
    if "'" not in maker:
        return True
    left, _, right = maker.partition("'")
    if not left or not right or not left[-1].isalpha() or not right[0].isalpha():
        return False
    if not all(c.isalpha() or c in "0123456789 .&-" for c in left + right):
        return False
    return bool(re.fullmatch(r"[0-9]{4}(?:-[0-9]{2})?-[A-Z0-9]*[A-Z]'[A-Z][A-Z0-9]*-[0-9]+-[A-Z]+",
                             row["card_code"]))


def _raw_credit(row: dict, fresh: dict, guide: pricedb.SqliteGuide,
                checklist: pricedb.SqliteChecklist) -> _RawCredit | None:
    """Verify the credit from structured fields, never by stripping a second number off a title.

    Early raw receipts could omit the whole source. A bound quote must match every current
    field before we can show even the raw amount. Neither path can release a graded price.
    """
    if (not fresh["price_ungraded"] or fresh["price_binding"] in ("", "review")
            or fresh["price_note"] or fresh["price_dearest"] or "price_authority" in row or _raw_hold(row)
            or not isinstance(row["card_id"], str) or not row["card_id"].strip() or _identity_issue(row)
            or row["card_code"] != identify.card_code(*(row[k] for k in identify.CODE_FIELDS))
            or not re.fullmatch(r"[0-9]+", row["card_number"])
            or not re.fullmatch(r"[A-Z][A-Z.'-]*(?: [A-Z][A-Z.'-]*)*", row["player"])
            or re.search(r"[^A-Z]'|'(?![A-Z])", row["player"]) or not _printed_maker(row)):
        return None
    key = _key(row)
    lines, check = guide.cards.get(key, []), checklist.cards.get(key)
    if (len(lines) != 1 or not check
            or any(check[k] != row[k] or lines[0][k] != row[k] for k in identify.CODE_FIELDS)):
        return None
    source, date = lines[0]["source"], lines[0]["as_of"]
    if not _publication(row, source, guide, checklist):
        return None
    if not re.fullmatch(r"[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}", date):
        return None
    try:
        if datetime.date.fromisoformat(date) > datetime.datetime.now(datetime.timezone.utc).date():
            return None
    except ValueError:
        return None
    title = f"price guide: {row['player']} #{row['card_number']}"
    for amount in (row.get("price_ungraded"), lines[0]["price_ungraded"]):
        if (not isinstance(amount, str) or not re.fullmatch(r"\$?[0-9]+(?:[.,][0-9]{1,2})?", amount)
                or _amount(amount) != fresh["price_ungraded"]):
            return None
    if row.get("price_binding", "") != "":
        if any(row.get(k) != fresh[k] for k in PRICE_COLUMNS if k != "priced_at"):
            return None
    elif (row["price_product"] not in (title, fresh["price_product"])
          or any(row.get(k, "") != "" for k in GRADED_FIELDS.values())):
        return None
    projected = row | dict.fromkeys((*GRADED_FIELDS.values(), "price_note", "price_dearest"), "")
    projected["price_ungraded"] = fresh["price_ungraded"]
    projected["price_binding"] = _binding(projected)
    return _RawCredit(tuple(projected[k] for k in _AUTHORITY_FIELDS), source, date)


def _same_quote(row: dict, fresh: dict, guide: pricedb.SqliteGuide) -> bool:
    """An old binding detects edits to a row. Only a current lookup detects a changed or withdrawn listing."""
    if fresh["price_binding"] in ("", "review"):
        return False
    note = fresh["price_note"]
    if row["price_product"].startswith("PriceCharting API: "):
        # The adapter writes a different label. Check the matching local cache, never contact the provider.
        console, sep, product = row["price_product"].removeprefix("PriceCharting API: ").partition(" — ")
        matches, _ = _match_printing(row, guide.cards.get(_key(row), []))
        if (not sep or len(matches) != 1 or matches[0]["source"] != "PriceCharting API"
                or matches[0]["as_of"] != row.get("priced_at")
                or not pricedb.is_api_match(row, {"console-name": console, "product-name": product})):
            return False
        # The adapter describes the same outlier rule in its own words.
        if note:
            note = pricedb._leave_out_freak_sale(guide.library, _key(row)[:2], matches[0].copy())
            if not note:
                return False
    elif row.get("price_binding"):
        return fresh["price_binding"] == row["price_binding"]
    elif (fresh["price_ungraded"] and _amount(row.get("price_ungraded") or "") == fresh["price_ungraded"]
          and not (note or row.get("price_note") or row.get("price_dearest") or fresh["price_dearest"])
          and not any(row.get(k) for k in GRADED_FIELDS.values())):
        # Early readers saved only the raw price, sometimes without the source.
        # Confirm it in isolation. Never supply a missing graded price or accept
        # a different credited source, variation or missing outlier notice.
        return (_exact_printing(row, fresh, guide)
                and row["price_product"] in (fresh["price_product"],
                                             f"price guide: {row['player']} #{row['card_number']}"))
    elif row["price_product"] != fresh["price_product"]:
        return False
    return ((row.get("price_note") or "") == note
            and all(_amount(row.get(k) or "") == fresh[k] for k in (*PRICE_FIELDS, "price_dearest")))


def _exact_printing(row: dict, fresh: dict, guide: pricedb.SqliteGuide) -> bool:
    """The current listing must be the sole exact printed title and number."""
    lines = guide.cards.get(_key(row), [])
    if (fresh["price_binding"] in ("", "review") or len(lines) != 1
            or any(lines[0][k] != row[k] for k in identify.CODE_FIELDS)):
        return False
    title = f"price guide: {row['player']} #{row['card_number']}"
    return all(product == title or (product.startswith(title) and re.fullmatch(
        r" \([^()#\r\n]+(?:\([^()#\r\n]+\)[^()#\r\n]*)?\)", product[len(title):]))
        for product in (row["price_product"], fresh["price_product"]))


def _can_restore_quote(row: dict, fresh: dict, guide: pricedb.SqliteGuide) -> bool:
    """Only Undo may replace a bound quote."""
    return bool(row.get("price_binding")) and _exact_printing(row, fresh, guide)


@lru_cache(maxsize=4)
def _set_multiples(library: Path, signature: tuple) -> dict:
    """Share only completed set medians for one revision. Recheck every individual listing and identity."""
    return {}


def _disputed_pairs(library: Path, rows: list[dict]) -> set[str]:
    """A suspended link can still carry owner data from the disputed scan."""
    from card_grading import activity, identify_media

    disputed = identify_media.disputed_pages(library, rows) | activity.shared_images(library, rows)
    disputed.update(row["card_id"] for row in rows if _disputed_pair(row))
    return duplicates.linked_owners(rows, disputed)


def price_issues(library: Path, rows: list[dict], *, holds: dict[str, str] | None = None,
                 replacements: dict[str, dict] | None = None,
                 catalogue_rows: list[dict] | None = None) -> dict[str, str]:
    """Recheck saved automatic quotes against the current local lists, independent of when they were restored.

    This projection does not change a row's edit version. A stale catalogue, undo or interrupted price import
    can each leave a perfectly bound price for a series the current evidence no longer establishes.
    Undo can request exact replacements. Never publish one until the guide revision has been checked again.
    For a selection, supply the full proposed catalogue or holds already checked against it.
    """
    from card_grading import offline, sets

    quoted = [r for r in rows if r.get("card_id") and r.get("price_product") and r["price_product"] != BY_HAND]
    if not quoted:
        return {}
    # Only an explicit selection settles the edition. An automatically sourced amount
    # still depends on having the correct physical front and back.
    inventory = rows if catalogue_rows is None else catalogue_rows
    disputed = (_disputed_pairs(library, inventory) if holds is None else
                duplicates.linked_owners(inventory, {cid for cid, reason in holds.items() if reason == "pair"}))
    withheld = {r["card_id"]: PAIR_QUOTE for r in quoted if r["card_id"] in disputed or _disputed_pair(r)}
    candidates = [r for r in quoted if r.get("card_code") and r["card_id"] not in withheld
                  and (not sets.chosen_set(r) or _from_guide(r))]
    if not candidates:
        return withheld
    try:
        before = offline.signature(library)
        if not pricedb.ensure_synced(library):
            if not any(before) and not any(offline.signature(library)):
                return withheld  # legacy catalogue without local reference files
            raise pricedb.PriceDbError("The local lists changed while checking prices.")
        signature = offline.signature(library)
        # The first import retires its input files from the signature. Only
        # active spreadsheet inputs can invalidate the saved snapshot.
        if not signature[2] or (signature[:2] != before[:2] and (catalogue.csv_mirror() or any(signature[:2]))):
            raise pricedb.PriceDbError("The local lists changed while checking prices.")
        medians = _set_multiples(library, signature)
        with pricedb.SqliteChecklist(library) as checklist, pricedb.SqliteGuide(library) as guide:
            checklist.require_guide()
            guide._cache_multiples.update(medians)
            issues, current, captions, raw = {}, {}, {}, {}
            for row in candidates:
                cid = row["card_id"]
                if issue := _listing_issue(row, checklist):
                    issues[cid] = issue
                elif _from_guide(row):
                    confirmed = not unconfirmed_price(row)
                    product = row["price_product"]
                    if not confirmed and not (product.startswith("price guide: ") and product.count("#") == 2):
                        continue
                    fresh = guide_prices(row, guide)
                    if confirmed and _same_quote(row, fresh, guide):
                        if _caption_candidate(row) and (role := _caption_role(row, fresh, guide, checklist)):
                            captions[cid] = ("caption-v1", role, *(row[k] for k in _AUTHORITY_FIELDS))
                    elif product.startswith("price guide: ") and (credit := _raw_credit(row, fresh, guide, checklist)):
                        # Plain titles and regional credits already have an unambiguous display grammar.
                        if not confirmed:
                            raw[cid] = (row.copy(), credit)
                    elif confirmed:
                        issues[cid] = STALE_QUOTE
                        if replacements is not None and _can_restore_quote(row, fresh, guide):
                            current[cid] = fresh
        if signature == offline.signature(library):
            medians.update(guide._cache_multiples)
            if replacements is not None:
                replacements.update(current)
            return PriceIssues(withheld | issues, captions, raw)
    except (OSError, sqlite3.Error, pricedb.PriceDbError):
        pass
    return withheld | {r["card_id"]: CHECK_QUOTE for r in candidates}


def checked_quote(row: dict, issues: dict[str, str]) -> dict:
    """Only for this view. Preserve the recorded quote and its evidence in the catalogue."""
    if isinstance(row.get("price_authority"), _RawCredit):
        row = row.copy()
        del row["price_authority"]
    if warning := issues.get(row.get("card_id")):
        return row | {"price_binding": "review", "price_note": warning}
    return issues.project(row) if isinstance(issues, PriceIssues) else row


def disputed_reading(record: dict) -> bool:
    """A staged pair or product conflict invalidates a previous automatic quote."""
    from card_grading import match_evidence

    reading = record.get("reading") or {}
    return bool(match_evidence.pair_hold(reading) or (reading.get("read_warning") or "").startswith(NOTE_PRODUCT))


def _review_hold(library: Path, row: dict, drafts: dict | None = None,
                 *, disputed_pages: set[str] | None = None, checked_pair: bool = False) -> bool:
    """Preserve ordinary pending prices, but retire guide amounts for a disputed pair."""
    if row.get("card_id"):
        if disputed_pages is None:
            # A linked pass or a retained original can be disputed even without working images.
            rows = read_catalogue(library / CATALOGUE_FILE)[1]
            # Single-row callers can be preparing a change that has not yet been saved.
            # Require both the committed evidence and the proposed ownership to be clear.
            cid = row["card_id"]
            saved = next((r for r in rows if r["card_id"] == cid), {})
            fields = ("front_file", "back_file", "front_original", "back_original",
                      "front_input_sha256", "back_input_sha256", "same_as", "duplicate", duplicates.MOVED_COLUMN)
            if (saved and checked_pair is True and row.get("read_by") == identify.BY_HAND
                    and all((saved.get(k) or "") == (row.get(k) or "") for k in fields)):
                # Identity confirmation and its quote commit together. Reflect
                # only the reviewed warning in this in-memory copy. Keep all
                # original paths, digests, ownership and other dispute checks.
                for key in ("read_by", "read_warning", "identify_note", "note", "capture_checks"):
                    saved[key] = row.get(key) or ""
            disputed_pages = _disputed_pairs(library, rows)
            if cid not in disputed_pages and any(k in row and row[k] != saved.get(k, "") for k in fields):
                proposed = [r for r in rows if r["card_id"] != cid]
                disputed_pages = _disputed_pairs(library, [*proposed, saved | row])
        if row.get("card_id") in disputed_pages:
            if row.get("price_product"):
                forget_prices(row)
            elif any(row.get(k) for k in (*PRICE_FIELDS, "price_dearest")):
                # Do not erase an older amount of unknown origin.
                row["price_binding"] = "review"
            return True

    if (row.get("read_by") != identify.BY_HAND and row.get("card_code")
            and (row.get("read_media_sha256") or row.get("read_source") == "device"
                 or row.get("read_source") == "reader" and (row.get("source_digest") or row.get("folder_originals")))):
        from card_grading import app_cards, reader_images
        if not app_cards.intact_sources(library, row) or reader_images.previous_pair_issue(library, row):
            forget_prices(row)
            return True

    # A disputed amount from a legacy catalogue might have been entered by hand.
    # Keep it off the current card and out of the totals without deleting the value during refresh.
    unattributed = not row.get("price_product") and row.get("price_binding") == "review"
    if (_disputed_pair(row)
            or any(NOTE_PRODUCT in (row.get(field) or "") for field in ("identify_note", "read_warning"))):
        if not unattributed:
            forget_prices(row)
        return True
    if row.get("card_code") or not row.get("card_id"):
        return False
    if drafts is None:
        drafts = identity_drafts.records(library, ids=[row["card_id"]])
    record = identity_drafts.current(library, row, drafts)
    if disputed_reading(record) and not unattributed:
        forget_prices(row)
    return bool(record)


def price_row(row: dict, library: Path, redo: bool = False, *, checked_pair: bool = False) -> bool:
    """Look up a single card in the library's local SQLite price guide and update ``row`` in place.

    Replace hand prices only on a successful explicit refresh. Returns whether ``row`` changed.
    """
    before = {col: row.get(col, "") for col in PRICE_COLUMNS}
    if _review_hold(library, row, checked_pair=checked_pair):
        return any(row.get(col, "") != before[col] for col in PRICE_COLUMNS)
    if row.get("price_product") == BY_HAND and (not redo or miscut.held(row)):
        return False
    key = _key(row)
    if miscut.held(row):
        row.update(guide_prices(row, []))
    elif not all(key):
        forget_prices(row)
    elif (library / GUIDE_FILE).is_file() or (library / pricedb.DB_FILE).is_file():
        try:
            with pricedb.SqliteGuide(library) as guide, pricedb.SqliteChecklist(library) as checklist:
                result = _local_prices(row, guide, checklist)
                if result["price_product"] or row.get("price_product") != BY_HAND:
                    row.update(result)
        except pricedb.PriceDbError:
            return False
    return any(row.get(col, "") != before[col] for col in PRICE_COLUMNS)


def price_library(library: Path, redo: bool = False, say=lambda line: None, *,
                  batch: str | None = None) -> tuple[int, int]:
    """Fill in the prices of the cards of a library from its price guide.

    Only cards in the requested box are eligible, including when replacing hand-entered prices.
    Every card whose year, maker and card number are known is looked up again, as the guide may
    have changed. Hand prices are only replaced with ``redo`` and a matching quote. Cards in review retain
    their prices until confirmation unless the scans disagree. A disputed pair loses earlier automatic quotes,
    as do other cards that can no longer be looked up.
    Returns the number of distinct cards that were looked up, and how many of them the guide has
    prices for.
    """
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_exists(library):
        raise PriceError(f"{library} has no catalogue: scan or import cards first")
    if not (library / GUIDE_FILE).is_file() and not (library / pricedb.DB_FILE).is_file():
        load_guide(library)
    try:
        guide = pricedb.SqliteGuide(library)
        checklist = pricedb.SqliteChecklist(library)
    except pricedb.PriceDbError as error:
        raise PriceError(str(error)) from error
    with guide, checklist, catalogue_lock(library):
        columns, rows = read_catalogue(catalogue_path)
        before = [dict(row) for row in rows]
        drafts = identity_drafts.records(library)
        disputed_pages = _disputed_pairs(library, rows)
        looked_up, found, uncovered = set(), set(), set()
        for row in rows:
            # A previous, disputed number can still be a valid key for a different player.
            if batch is not None and row.get("batch") != batch:
                continue
            if _review_hold(library, row, drafts, disputed_pages=disputed_pages):
                continue
            if row.get("price_product") == BY_HAND and (not redo or miscut.held(row)):
                continue
            key = _key(row)
            if miscut.held(row):
                row.update(guide_prices(row, []))
                continue
            if not all(key):
                if any(row.get(column) for column in PRICE_COLUMNS):
                    forget_prices(row)
                continue
            result = _local_prices(row, guide, checklist)
            if result["price_product"] or row.get("price_product") != BY_HAND:
                row.update(result)
            # Distinct named printings may share the same year, maker and printed number.
            title, label = printing_label(row.get("player") or "")
            printing = key, tuple(title), label
            looked_up.add(printing)
            if result["price_product"]:
                if printing not in found:
                    say(f"{row.get('card_code') or ' '.join(key)}: " + " / ".join(
                        f"{pricedb.PRICE_LABELS[col]} ${result[col]}" for col in PRICE_FIELDS if result[col]))
                found.add(printing)
            elif result["price_note"] == NOTE_NO_GUIDE:
                uncovered.add(f"{row.get('year')} {(row.get('brand') or '').title()}")
        if uncovered:
            guide_name = GUIDE_FILE if catalogue.csv_mirror() else pricedb.DB_FILE
            say(f"The price guide ({guide_name}) has no entries for {', '.join(sorted(uncovered))}")
        if rows != before:
            from card_grading import activity

            changed = {row["card_id"] for row, prior in zip(rows, before, strict=True) if row != prior}

            def verify_pairs() -> None:
                if changed & (_disputed_pairs(library, rows) ^ disputed_pages):
                    raise PriceError("The original scan pairs changed during pricing. Check the cards and try again.")

            activity.commit(library, "Updated prices", (columns + list(PRICE_COLUMNS), rows), kind="prices",
                            before_commit=verify_pairs)
    return len(looked_up), len(found)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Fill in what the identified cards of a library sell for")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--redo", action="store_true", help="Also replace the prices that were typed into the app")
    parser.add_argument("--import_csv", default=None,
                        help="Import a SportsCardsPro / PriceCharting CSV (file path or download URL) into prices.db")
    parser.add_argument("--year", default=None,
                        help="Set year (optional filter, or required if CSV has no console-name)")
    parser.add_argument("--brand", default=None,
                        help="Set maker (optional filter, or required if CSV has no console-name)")
    parser.add_argument("--source", default="", help="Label for --import_csv")
    parser.add_argument("--sport", default="baseball",
                        help="Category filter for bulk PriceCharting CSVs (default: %(default)s; 'all' for everything)")
    parser.add_argument("--api", action="store_true",
                        help="Fetch live prices from the PriceCharting / SportsCardsPro REST API into prices.db")
    parser.add_argument("--token", default=None,
                        help=f"PriceCharting API token for --api (default: {pricedb.TOKEN_VARIABLE} env var)")
    parser.add_argument("--all_cards", action="store_true",
                        help="With --api: refresh all identified cards, not just those missing prices or PSA 8")
    parser.add_argument("--db_stats", action="store_true",
                        help="Show sets and PSA 8 coverage in the library's SQLite price database and exit")
    parser.add_argument("--fee", type=float, default=25.0,
                        help="What grading one card costs, for the list of cards worth grading (default: %(default)s)")
    parser.add_argument("--min_gain", type=float, default=50.0,
                        help="List the cards that would earn at least this much (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        if args.import_csv:
            pricedb.import_pricecharting_csv(
                args.library, args.import_csv, year=args.year, brand=args.brand,
                source_label=args.source, sport=args.sport, say=print)
        if args.db_stats:
            summary = pricedb.stats(args.library)
            print(f"prices.db: {summary['guide_rows']} priced cards across {summary['sets']} set(s), "
                  f"{summary['checklist_rows']} checklist cards, {summary['psa8_rows']} with PSA 8")
            for item in pricedb.set_breakdown(args.library):
                print(f"  {item['year']} {item['brand'].title():<20s}  guide: {item['guide_rows']:4d}  "
                      f"PSA 8: {item['psa8_rows']:4d}  checklist: {item['checklist_rows']:4d}")
            return
        if args.import_csv and not catalogue_exists(args.library):
            return   # the lists of a new library: there is no card yet to look up
        if args.api:
            looked_up, found = pricedb.sync_from_api(
                args.library, token=args.token, only_missing=not args.all_cards, redo=args.redo, say=print)
            print(f"{looked_up} card(s) queried from PriceCharting API, {found} matched with prices")
        else:
            looked_up, found = price_library(args.library, redo=args.redo, say=print)
            print(f"{looked_up} card(s) looked up, {found} in the price guide")
    except (PriceError, pricedb.PriceDbError, OSError) as error:
        raise SystemExit(str(error)) from error

    from card_grading import app_cards, evidence_checks, specimens

    with catalogue_lock(args.library):
        _, catalogue_rows = read_catalogue(args.library / CATALOGUE_FILE)
        holds = evidence_checks.holds(args.library, catalogue_rows, grading=True)
        photos = app_cards.photo_groups(catalogue_rows)
        sent = specimens.sent_in(args.library, catalogue_rows)
        issues = price_issues(args.library, catalogue_rows, holds=holds)
        catalogue_rows = [checked_quote(row, issues) for row in catalogue_rows]
        rows = [app_cards.for_review(r | {"capture_source": "photo"} if r["card_id"] in photos else r,
                                     holds.get(r["card_id"], "")) for r in catalogue_rows
                if duplicates.original(r) and r["card_id"] not in sent]

    def listed(title: str, gain, grade) -> None:
        gains = [(gain(row), row) for row in rows if _price(row, "price_ungraded") > 0 and submission_quote(row)]
        worth = sorted(((earned, row) for earned, row in gains if earned is not None and earned >= args.min_gain),
                       key=lambda pair: -pair[0])
        if worth:
            print(f"\n{title} (fee ${args.fee:.0f}):")
        for earned, row in worth:
            print(f"  {row['card_id']}  {row.get('card_code') or row.get('player') or ''}  "
                  f"ungraded ${row.get('price_ungraded') or '?'}, PSA {grade(row)[0]} ${grade(row)[1]:.0f}: "
                  f"+${earned:.0f}")
            if ai_grade(row) and not own_grade(row):
                outcome = GradingOutlook(row, args.fee)
                average = outcome.model_average
                if not average or not average["fully_quoted"] or average["above_limit"]:
                    print("    Check the measured limit and all likely prices before using a model average.")
                else:
                    net = average["expected_net"]
                    basis = "your value" if _price(row, "value") else "raw"
                    status = ("meets the target" if outcome.supports_advice(args.min_gain) else
                              "below the target" if net < args.min_gain else "no positive return")
                    print(f"    Model average after the fee vs {basis} is {'−' if net < 0 else '+'}${abs(net):,.2f}, "
                          f"{status}.")

    listed("At the selected grade, before shipping", lambda row: grading_gain(row, args.fee), judged_grade)
    listed("Hypothetical gain at a higher grade, before shipping",
           lambda row: None if (earned := grading_gain(row, args.fee)) is not None and earned >= args.min_gain
           else long_shot_gain(row, args.fee),
           long_shot)


if __name__ == "__main__":
    main()
