"""Fill in what the identified cards of a library sell for, ungraded and graded, from its price guide.

USAGE:
    card-grading-prices --library ./my_cards

The prices come from the library's own price guide, which costs nothing: ``price_guide.csv``, a
list of the cards of a set that are worth something, which you fill from what is published about
the set (a "most valuable cards" list, sold listings):

    year,brand,card_number,player,price_ungraded,price_psa9,price_psa10,source,as_of
    1981,FLEER,650,REGGIE JACKSON,2,19,147,oldsportscards.com top 20,2026-11-12

A price that is not known stays empty. A card of a set that the guide covers but does not list
is taken to be a common card; a card of a set that the guide does not cover is reported, so that
you know which sets still need a look. The command starts a guide with only its header when the
library has none.

The catalogue gets, per card:

- ``price_ungraded``, ``price_psa9``, ``price_psa10``: prices in dollars
- ``price_product``: where the prices are from, so that a wrong match can be seen
- ``price_note``: why a card has no prices
- ``priced_at``: the day the guide was applied

Prices that were typed into the app are left alone. With the prices, a card is worth sending in
for grading when a PSA 10 of it sells for clearly more than the ungraded card plus the grading
fee (see ``grading_gain``).
"""

from __future__ import annotations

import argparse
import csv
import datetime
import re
from pathlib import Path

from card_grading.capture import CATALOGUE_FILE, write_catalogue

PRICE_FIELDS = ["price_ungraded", "price_psa9", "price_psa10"]
PRICE_COLUMNS = [*PRICE_FIELDS, "price_product", "price_note", "priced_at"]

GUIDE_FILE = "price_guide.csv"
GUIDE_COLUMNS = ["year", "brand", "card_number", "player", *PRICE_FIELDS, "source", "as_of"]
# what ``price_product`` says of prices that were typed into the app
BY_HAND = "entered by hand"

NOTE_NO_PRICES = "the card is listed, but without prices"
NOTE_COMMON = "not among the cards of its set that the price guide lists: a common card"
NOTE_NO_GUIDE = "the price guide does not cover this set yet"


class PriceError(Exception):
    """The prices could not be filled in; the message says why."""


def _key(row: dict) -> tuple[str, str, str]:
    """What a card is found in the guide by: its year, maker and card number."""
    return ((row.get("year") or "").strip(), "".join(re.findall(r"[a-z0-9]+", (row.get("brand") or "").lower())),
            (row.get("card_number") or "").strip().lstrip("#").lower())


def load_guide(library: Path) -> list[dict]:
    """The rows of the library's price guide. A library without one gets a guide with only its header."""
    path = library / GUIDE_FILE
    if not path.is_file():
        with open(path, "w", newline="") as f:
            csv.DictWriter(f, fieldnames=GUIDE_COLUMNS).writeheader()
    with open(path, newline="") as f:
        return [{column: (row.get(column) or "").strip() for column in GUIDE_COLUMNS} for row in csv.DictReader(f)]


def _amount(text: str) -> str:
    try:
        return f"{float(text.replace(',', '').lstrip('$')):.2f}" if text else ""
    except ValueError:
        return ""


def guide_prices(row: dict, guide: list[dict]) -> dict:
    """The price columns of a card, from a price guide."""
    result = dict.fromkeys(PRICE_COLUMNS, "") | {"priced_at": datetime.date.today().isoformat()}
    year, brand, _ = _key(row)
    listed = [entry for entry in guide if _key(entry) == _key(row)]
    if not listed:
        covered = any(_key(entry)[:2] == (year, brand) for entry in guide)
        return result | {"price_note": NOTE_COMMON if covered else NOTE_NO_GUIDE}
    # a card number that is listed more than once has variations that a scan is not told apart by:
    # the one that sells for the least is taken
    entry = min(listed, key=lambda entry: float(_amount(entry["price_psa10"]) or 0))
    result |= {column: _amount(entry[column]) for column in PRICE_FIELDS}
    source = ", ".join(part for part in (entry["source"], entry["as_of"]) if part)
    result["price_product"] = f"price guide: {entry['player'] or row.get('player', '')} #{entry['card_number']}" + (
        f" ({source})" if source else "")
    if len(listed) > 1:
        result["price_note"] = f"{len(listed)} variations of this card are listed: the prices are of the cheapest"
    elif not any(result[column] for column in PRICE_FIELDS):
        result["price_note"] = NOTE_NO_PRICES
    return result


def grading_gain(row: dict, fee: float) -> float | None:
    """What grading a card earns when it comes back a PSA 10: its price then, less the ungraded price and the fee.

    ``None`` when the card has no PSA 10 price.
    """
    try:
        return float(row.get("price_psa10") or "") - float(row.get("price_ungraded") or 0) - fee
    except ValueError:
        return None


def price_library(library: Path, redo: bool = False, say=lambda line: None) -> tuple[int, int]:
    """Fill in the prices of the identified cards of a library from its price guide.

    Every card is looked up again, as the guide may have changed, but for the cards whose prices
    were typed into the app: those are only replaced with ``redo``. Returns the number of distinct
    cards that were looked up, and how many of them the guide has prices for.
    """
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_path.is_file():
        raise PriceError(f"{catalogue_path} does not exist: scan or import cards first")
    guide = load_guide(library)
    with open(catalogue_path, newline="") as f:
        reader = csv.DictReader(f)
        columns, rows = list(reader.fieldnames or []), list(reader)

    by_code: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("card_code") and (redo or row.get("price_product") != BY_HAND):
            by_code.setdefault(row["card_code"], []).append(row)

    found = 0
    uncovered = set()
    for code, same in by_code.items():
        result = guide_prices(same[0], guide)
        for row in same:
            row.update(result)
        if result["price_product"]:
            found += 1
            say(f"{code}: " + " / ".join(f"{name} ${result[column] or '?'}" for name, column in zip(
                ("ungraded", "PSA 9", "PSA 10"), PRICE_FIELDS, strict=True)))
        elif result["price_note"] == NOTE_NO_GUIDE:
            uncovered.add(f"{same[0].get('year')} {(same[0].get('brand') or '').title()}")
    if uncovered:
        say(f"The price guide ({GUIDE_FILE}) does not cover: {', '.join(sorted(uncovered))}")

    if by_code:
        columns += [column for column in PRICE_COLUMNS if column not in columns]
        write_catalogue(catalogue_path, columns, rows)
    return len(by_code), found


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Fill in what the identified cards of a library sell for")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--redo", action="store_true", help="Also replace the prices that were typed into the app")
    parser.add_argument("--fee", type=float, default=25.0,
                        help="What grading one card costs, for the list of cards worth grading (default: %(default)s)")
    parser.add_argument("--min_gain", type=float, default=50.0,
                        help="List the cards that would earn at least this much as a PSA 10 (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        looked_up, found = price_library(args.library, redo=args.redo, say=print)
    except PriceError as error:
        raise SystemExit(str(error)) from error
    print(f"{looked_up} card(s) looked up, {found} in the price guide")

    with open(args.library / CATALOGUE_FILE, newline="") as f:
        rows = list(csv.DictReader(f))
    worth = sorted(((grading_gain(row, args.fee), row) for row in rows if grading_gain(row, args.fee) is not None),
                   key=lambda pair: -pair[0])
    worth = [(gain, row) for gain, row in worth if gain >= args.min_gain]
    if worth:
        print(f"\nWorth grading if they are a PSA 10 (fee ${args.fee:.0f}):")
        for gain, row in worth:
            print(f"  {row['card_id']}  {row['card_code']}  ungraded ${row['price_ungraded'] or '?'}, "
                  f"PSA 10 ${row['price_psa10']}: +${gain:.0f}")


if __name__ == "__main__":
    main()
