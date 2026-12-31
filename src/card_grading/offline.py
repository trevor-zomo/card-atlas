"""What the phone keeps for when it cannot reach the Mac: the lists of the library's sets, with their prices.

USAGE:
    python -m card_grading.offline --library ./my_cards --output guide.json

The app hands this out at ``/api/guide``, and the phone keeps it to name and price a card at a
card show. It holds every card of every set that the library has a list of (``checklist.csv``),
by set and in the order of the card numbers:

    {"format": 1, "version": "5f0c...", "made_at": "2026-11-21T10:15:00", "cards": 11235,
     "sets": [{"year": "1981", "brand": "FLEER", "twin": "",
               "cards": [{"number": "87", "player": "GRAIG NETTLES", "ungraded": "11.42", "psa9": "149.98",
                          "psa10": "920.68", "dearest": "23.00", "dearest_name": "GRAIG NETTLES (CRAIG ON BACK)"}]}]}

- The prices are the ones that the library gives a card of that number and name (see
  ``prices.PriceGuide.checklist_quote``): of the cheapest variation, without a grade 9 price that is one freak
  sale. A price that is not known is left out. ``dearest`` and ``dearest_name`` say what the
  dearest variation of the card sells for ungraded, and which one that is.
- ``twin`` names the maker under which the same year has the set in its other size ("TOPPS MINI"
  for 1975 Topps, and "TOPPS" for 1975 Topps Mini): the two share their cards, numbers and print,
  and a photo does not show the size.
- ``version`` changes when a card, a name or a price of the export does, and only then: the phone
  asks for the export again when the app's state names another version than the one it keeps.

A set that the price guide has lines of and the checklist does not hold is there with the cards
that the guide names.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal, overload

from card_grading import pricedb, prices, sets

# the shape of the export: a phone that knows another one asks again
FORMAT = 1
# from this size of ``prices.db`` on (bytes) the export is about a second's work or more (see ``guide_export``)
APART_BYTES = 10_000_000
# the prices of a card, as the export names them
PRICES = {field: field.removeprefix("price_") for field in prices.PRICE_FIELDS}
# what the guide says of a variation behind a name, in brackets: "GRAIG NETTLES (CRAIG ON BACK)"
REMARKS = re.compile(r"\s*\([^)]*\)")
# Only publish a known asking condition. The source field itself can contain private notes.
SPORTLOTS_ASK = re.compile(r"^Raw Sportlots (EX/NM|NM|EX|VG|Good)(?=\s|$)")


def signature(library: Path) -> tuple:
    """Track CSV edits and committed imports. A SQLite checkpoint moves the same
    rows from the write-ahead log into the database without changing the guide.
    """
    return (pricedb._file_sig(library / pricedb.CHECKLIST_FILE),
            pricedb._file_sig(library / pricedb.GUIDE_FILE), pricedb.revision(library))


def _card(set_key: tuple[str, str], number: str, player: str, guide: prices.PriceGuide) -> dict:
    """Export only the fields the phone needs. Keep source notes private."""
    card = {"number": number, "player": player}
    quote = guide.checklist_quote(set_key, number, player)
    if quote is None:
        return card
    for column, amount in quote.amounts.items():
        card[PRICES[column]] = amount
    if "ungraded" in card and (ask := SPORTLOTS_ASK.match(quote.entry.get("source") or "")):
        card["ask_condition"] = ask[1]
    if quote.dearest is not None:
        card["dearest"] = pricedb.parse_amount(quote.dearest["price_ungraded"])
        card["dearest_name"] = quote.dearest["player"]
    return card


def _export(library: Path) -> dict:
    """The lists of the library's sets with their prices, as the phone keeps them (see the module's text)."""
    made_at = datetime.datetime.now()
    held: dict[tuple[str, str], dict] = {}
    for checklist, lines in pricedb.set_lines(library, sync=False):
        guide = prices.PriceGuide(lines)
        if not checklist:   # a set without a list: the first variation at each number names the card
            checklist = [entries[0] | {"player": REMARKS.sub("", entries[0]["player"]).strip()}
                         for key, entries in guide.cards.items() if all(key)]
        if not checklist:
            continue
        year, brand = checklist[0]["year"], checklist[0]["brand"].upper()
        set_key = pricedb.card_key(checklist[0])[:2]
        cards = [_card(set_key, entry["card_number"], entry["player"], guide)
                 for entry in sorted(checklist, key=lambda row: sets._number_order(row["card_number"]))]
        held[set_key] = {"year": year, "brand": brand, "twin": "", "cards": cards}

    for set_key, of_set in held.items():
        brand = of_set["brand"]
        other = brand[:-len(sets.MINI_BRAND)] if brand.endswith(sets.MINI_BRAND) else brand + sets.MINI_BRAND
        if (set_key[0], pricedb.card_key({"brand": other})[1]) in held:
            of_set["twin"] = other
    exported = list(held.values())
    content = json.dumps({"format": FORMAT, "sets": exported}, sort_keys=True, separators=(",", ":"))
    return {"format": FORMAT, "version": hashlib.sha256(content.encode()).hexdigest()[:16],
            "made_at": made_at.isoformat(timespec="seconds"),
            "cards": sum(len(of_set["cards"]) for of_set in exported), "sets": exported}


def _encoded(export: dict) -> tuple[bytes, str]:
    return json.dumps(export, separators=(",", ":")).encode(), export["version"]


def _transfer_digest(version: str, data: bytes) -> str:
    digest = hashlib.sha256(version.encode("ascii"))
    digest.update(data)
    return digest.hexdigest()


def _emit_guide(library: Path) -> None:
    """Send the exact HTTP payload so a large export never has to be rebuilt on the server thread."""
    data, version = _encoded(_export(library))
    digest = _transfer_digest(version, data)
    sys.stdout.buffer.write(f"{version} {digest}\n".encode("ascii"))
    sys.stdout.buffer.write(data)


def _worker_guide(library: Path) -> tuple[bytes, str]:
    code = ("import pathlib, sys; from card_grading import offline; "
            "offline._emit_guide(pathlib.Path(sys.argv[1]))")
    made = subprocess.run([sys.executable, "-c", code, str(library)], capture_output=True, check=True,
                          timeout=600, env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)})
    header, _, data = made.stdout.partition(b"\n")
    version, digest = header.decode("ascii").split(" ")
    if not re.fullmatch(r"[0-9a-f]{16}", version) or _transfer_digest(version, data) != digest:
        raise ValueError("Incomplete guide from worker")
    return data, version


@overload
def guide_export(library: Path, sync: bool = True, *, encoded: Literal[False] = False) -> dict: ...


@overload
def guide_export(library: Path, sync: bool = True, *, encoded: Literal[True]) -> tuple[bytes, str]: ...


def guide_export(library: Path, sync: bool = True, *, encoded: bool = False) -> dict | tuple[bytes, str]:
    """``_export``, by a process of its own when the price lists are large.

    Large lists can take several seconds. Keep page and picture requests responsive while they are built.
    With encoded=True return the compact JSON and its version. Other callers get the usual dictionary.

    Changed CSV files are taken in first, which needs the library's lock. The rest does without it: a request may hold
    it and wait for the export, and both would wait for ever. The app has taken them in by then (``sync=False``).
    """
    if sync:
        pricedb.ensure_synced(library)
    if (db := library / pricedb.DB_FILE).is_file() and db.stat().st_size >= APART_BYTES:
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            data, version = _worker_guide(library)
            return (data, version) if encoded else json.loads(data)
    result = _export(library)
    return _encoded(result) if encoded else result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write the set lists and prices of a library as the phone keeps them")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("-o", "--output", type=Path, required=True, help="File to write the export to (JSON)")
    args = parser.parse_args(argv)
    try:
        export = guide_export(args.library)
    except (pricedb.PriceDbError, prices.PriceError) as error:
        raise SystemExit(str(error)) from error
    args.output.write_text(json.dumps(export, separators=(",", ":")))
    print(f"{export['cards']} cards of {len(export['sets'])} set(s) written to {args.output} "
          f"(version {export['version']})")


if __name__ == "__main__":
    main()
