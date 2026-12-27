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
  ``prices.guide_lookup``): of the cheapest variation, without a grade 9 price that is one freak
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

from card_grading import pricedb, prices, sets

# the shape of the export: a phone that knows another one asks again
FORMAT = 1
# from this size of ``prices.db`` on (bytes) the export is about a second's work or more (see ``guide_export``)
APART_BYTES = 10_000_000
# the prices of a card, as the export names them
PRICES = {"ungraded": "price_ungraded", "psa8": "price_psa8", "psa9": "price_psa9", "psa10": "price_psa10"}
# what the guide says of a variation behind a name, in brackets: "GRAIG NETTLES (CRAIG ON BACK)"
REMARKS = re.compile(r"\s*\([^)]*\)")


def signature(library: Path) -> tuple:
    """Track CSV edits and committed imports. A SQLite checkpoint moves the same
    rows from the write-ahead log into the database without changing the guide.
    """
    return (pricedb._file_sig(library / pricedb.CHECKLIST_FILE),
            pricedb._file_sig(library / pricedb.GUIDE_FILE), pricedb.revision(library))


def _card(year: str, brand: str, number: str, player: str, guide: prices._Guide) -> dict:
    """A card of a set as the export has it: its number, its name and what it sells for."""
    found: dict = {}
    dearest = None
    for name in player.split(sets.NAMES_SEPARATOR):
        # as a card that was read with certainty is priced: the name has to be the one that the guide has
        found, dearest = prices.guide_lookup(
            {"year": year, "brand": brand, "card_number": number, "player": name, "card_code": "listed"}, guide)
        if found["price_product"]:
            break
    card = {"number": number, "player": player}
    card |= {name: found[column] for name, column in PRICES.items() if found.get(column)}
    if dearest is not None and found.get("price_dearest"):
        card |= {"dearest": found["price_dearest"], "dearest_name": dearest["player"]}
    return card


def _export(library: Path) -> dict:
    """The lists of the library's sets with their prices, as the phone keeps them (see the module's text)."""
    checklist, lines = pricedb.all_lines(library, sync=False)
    guide = prices._Guide(lines)
    held: dict[tuple[str, str], dict] = {}
    for entry in checklist:
        key = prices._key(entry)
        of_set = held.setdefault(key[:2], {"year": entry["year"], "brand": entry["brand"].upper(), "cards": {}})
        of_set["cards"][key[2]] = (entry["card_number"], entry["player"])
    listed = set(held)
    for key, entries in guide.cards.items():   # a set without a list: the cards that the guide names
        if all(key) and key[:2] not in listed:
            of_set = held.setdefault(key[:2], {"year": entries[0]["year"], "brand": entries[0]["brand"].upper(),
                                               "cards": {}})
            of_set["cards"].setdefault(key[2], (entries[0]["card_number"],
                                                REMARKS.sub("", entries[0]["player"]).strip()))

    exported = []
    for set_key, of_set in sorted(held.items()):
        brand = of_set["brand"]
        other = brand[:-len(sets.MINI_BRAND)] if brand.endswith(sets.MINI_BRAND) else brand + sets.MINI_BRAND
        twin = other if (set_key[0], prices._key({"brand": other})[1]) in held else ""
        cards = [_card(of_set["year"], brand, number, player, guide)
                 for number, player in sorted(of_set["cards"].values(), key=lambda card: sets._number_order(card[0]))]
        exported.append({"year": of_set["year"], "brand": brand, "twin": twin, "cards": cards})
    content = json.dumps({"format": FORMAT, "sets": exported}, sort_keys=True, separators=(",", ":"))
    return {"format": FORMAT, "version": hashlib.sha256(content.encode()).hexdigest()[:16],
            "made_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "cards": sum(len(of_set["cards"]) for of_set in exported), "sets": exported}


def guide_export(library: Path, sync: bool = True) -> dict:
    """``_export``, by a process of its own when the price lists are large.

    Complete lists take ten seconds. Python computes in one thread at a time, so that the app would keep every page
    and picture waiting meanwhile. Without that process, the export is made here.

    Changed CSV files are taken in first, which needs the library's lock. The rest does without it: a request may hold
    it and wait for the export, and both would wait for ever. The app has taken them in by then (``sync=False``).
    """
    if sync:
        pricedb.ensure_synced(library)
    if (db := library / pricedb.DB_FILE).is_file() and db.stat().st_size >= APART_BYTES:
        code = ("import json, pathlib, sys; from card_grading import offline; "
                "sys.stdout.write(json.dumps(offline._export(pathlib.Path(sys.argv[1]))))")
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            made = subprocess.run([sys.executable, "-c", code, str(library)], capture_output=True, check=True,
                                  timeout=600, env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)})
            return json.loads(made.stdout)
    return _export(library)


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
