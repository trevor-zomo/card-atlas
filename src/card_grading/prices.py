"""Look up what the identified cards of a library sell for, ungraded and graded.

USAGE:
    export PRICECHARTING_TOKEN=...   # from a PriceCharting / SportsCardsPro subscription with API access
    card-grading-prices --library ./my_cards

Every identified card is looked up once per distinct card (two copies cost one call) through the
PriceCharting API (https://www.pricecharting.com/api-documentation), which also holds the prices
of SportsCardsPro. The catalogue gets, per card:

- ``price_ungraded``, ``price_psa9``, ``price_psa10``: recent prices in dollars
- ``price_product``: the product the prices are of, so that a wrong match can be seen
- ``price_note``: why a card has no prices
- ``priced_at``: the day of the lookup; cards are looked up again after ``--max_age`` days

With those, a card is worth sending in for grading when a PSA 10 of it sells for clearly more
than the ungraded card plus the grading fee (see ``grading_gain``).

The API allows one call per second and is for your own use: its terms do not allow passing the
prices on to others.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from card_grading.capture import CATALOGUE_FILE, write_catalogue

API_URL = "https://www.pricecharting.com/api/product"
TOKEN_VARIABLE = "PRICECHARTING_TOKEN"
REQUEST_TIMEOUT_SECONDS = 30
SECONDS_BETWEEN_CALLS = 1.1
DEFAULT_MAX_AGE_DAYS = 30

# the catalogue's columns, and the field of the API that each price comes from (in cents)
PRICE_FIELDS = {"price_ungraded": "loose-price", "price_psa9": "graded-price", "price_psa10": "manual-only-price"}
PRICE_COLUMNS = [*PRICE_FIELDS, "price_product", "price_note", "priced_at"]

NOTE_NO_MATCH = "no such card was found"
NOTE_NO_PRICES = "the card was found, but has no prices"


class PriceError(Exception):
    """The prices could not be looked up; the message says why."""


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def query_for(row: dict) -> str:
    """What a card is searched by, for example ``1981 Fleer Reggie Jackson #650``."""
    number = f"#{row['card_number']}" if row.get("card_number") else ""
    return " ".join(part for part in (row.get("year"), (row.get("brand") or "").title(),
                                      (row.get("player") or "").title(), number) if part)


def is_match(row: dict, product: dict) -> bool:
    """Whether a product that the search came back with is the card that was searched for.

    The search always answers with its best match, also when that is another card: the year and
    the maker have to be in the name of the product's set, the card number in the product's name,
    and the player's last name in either.
    """
    set_name, name = product.get("console-name") or "", product.get("product-name") or ""
    set_words, name_words = _words(set_name), _words(name)
    numbers = re.findall(r"#\s*([A-Za-z0-9-]+)", name)
    player = _words(row.get("player") or "")
    return (bool(row.get("year")) and row["year"] in set_words
            and all(word in set_words for word in _words(row.get("brand") or "x"))
            and (not row.get("card_number") or row["card_number"].lower() in [number.lower() for number in numbers])
            and bool(player) and player[-1] in name_words + set_words)


def _dollars(cents: object) -> str:
    return f"{int(cents) / 100:.2f}" if isinstance(cents, int | float) and cents > 0 else ""


def fetch_product(query: str, token: str) -> dict | None:
    """The API's best match for a search, or ``None`` when it has none."""
    url = f"{API_URL}?{urllib.parse.urlencode({'t': token, 'q': query})}"
    try:
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error).get("error-message") or ""
        except ValueError:
            message = ""
        if error.code == 404 or "no product" in message.lower():
            return None
        raise PriceError(f"The price service answered with an error: {error.code} {message}".strip()) from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise PriceError(f"The price service could not be reached ({error})") from error
    return answer if answer.get("status") == "success" else None


def prices_for(row: dict, token: str, fetch=fetch_product) -> dict:
    """The price columns of a card."""
    product = fetch(query_for(row), token)
    result = dict.fromkeys(PRICE_COLUMNS, "") | {"priced_at": datetime.date.today().isoformat()}
    if product is None or not is_match(row, product):
        return result | {"price_note": NOTE_NO_MATCH}
    result |= {column: _dollars(product.get(field)) for column, field in PRICE_FIELDS.items()}
    result["price_product"] = f"{product.get('product-name', '')} ({product.get('console-name', '')})"
    if not any(result[column] for column in PRICE_FIELDS):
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


def _is_due(row: dict, max_age_days: int, today: datetime.date) -> bool:
    try:
        return (today - datetime.date.fromisoformat(row.get("priced_at") or "")).days >= max_age_days
    except ValueError:
        return True


def price_library(library: Path, token: str | None = None, redo: bool = False,
                  max_age_days: int = DEFAULT_MAX_AGE_DAYS, fetch=fetch_product, pause: float = SECONDS_BETWEEN_CALLS,
                  say=lambda line: None) -> tuple[int, int]:
    """Look up the prices of the identified cards of a library and write them to its catalogue.

    Returns the number of distinct cards that were looked up, and how many of them have prices.
    When the service fails part of the way, what was looked up until then is kept and the error
    is raised.
    """
    token = token or os.environ.get(TOKEN_VARIABLE)
    if not token:
        raise PriceError(f"Set {TOKEN_VARIABLE} to the API token of a PriceCharting subscription")
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_path.is_file():
        raise PriceError(f"{catalogue_path} does not exist: scan or import cards first")
    with open(catalogue_path, newline="") as f:
        reader = csv.DictReader(f)
        columns, rows = list(reader.fieldnames or []), list(reader)

    today = datetime.date.today()
    by_code: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("card_code"):
            by_code.setdefault(row["card_code"], []).append(row)
    todo = [same for same in by_code.values() if redo or any(_is_due(row, max_age_days, today) for row in same)]

    found, failure = 0, None
    looked_up = 0
    for number, same in enumerate(todo):
        if number:
            time.sleep(pause)
        try:
            result = prices_for(same[0], token, fetch)
        except PriceError as error:
            failure = error
            break
        looked_up += 1
        found += bool(result["price_product"])
        for row in same:
            row.update(result)
        say(f"{same[0]['card_code']}: " + (result["price_note"] or " / ".join(
            f"{name} ${result[column] or '?'}" for name, column in
            (("ungraded", "price_ungraded"), ("PSA 9", "price_psa9"), ("PSA 10", "price_psa10")))))

    if looked_up:
        columns += [column for column in PRICE_COLUMNS if column not in columns]
        write_catalogue(catalogue_path, columns, rows)
    if failure:
        raise PriceError(f"{failure} (after {looked_up} of {len(todo)} cards; those are saved)")
    return looked_up, found


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Look up what the identified cards of a library sell for")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--redo", action="store_true", help="Also look up the cards that have recent prices")
    parser.add_argument("--max_age", type=int, default=DEFAULT_MAX_AGE_DAYS,
                        help="Look a card up again when its prices are this many days old (default: %(default)s)")
    parser.add_argument("--fee", type=float, default=25.0,
                        help="What grading one card costs, for the list of cards worth grading (default: %(default)s)")
    parser.add_argument("--min_gain", type=float, default=50.0,
                        help="List the cards that would earn at least this much as a PSA 10 (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        looked_up, found = price_library(args.library, redo=args.redo, max_age_days=args.max_age, say=print)
    except PriceError as error:
        raise SystemExit(str(error)) from error
    print(f"{looked_up} card(s) looked up, {found} with prices")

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
