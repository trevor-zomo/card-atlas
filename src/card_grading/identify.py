"""Read what is printed on the cards of a library and give every card a code that says what it is.

USAGE:
    card-grading-identify --library ./my_cards

The front and back of every card that has not been identified yet are shown to a vision-language
model, which reads the player, team, position, card number, year and maker off the card. They are
added to the catalogue (``cards.csv``) together with a code such as ``1981-FLEER-371-NICOSIA``.

The model is reached through an OpenAI-compatible server (``--url``), such as vLLM serving
Qwen3-VL on a machine of your own:

    vllm serve Qwen/Qwen3-VL-8B-Instruct --served-model-name card-reader --limit-mm-per-prompt '{"image": 2}'

It does not matter which way round a card was scanned. The model misreads text that is sideways or
upside down (it takes a batting average for the card number, for example), so it is first shown
each side turned each way and asked which one is the right way up. The card is read from that
one, and its images in the library are turned the right way up.

Cards that match the library's watchlist (``watchlist.csv``: a list of cards and players that are
worth a closer look) are reported as alerts and marked in the ``alert`` column. A first watchlist
of well-known players is written when the library has none; it is yours to edit.

Cards on which the model could not read something, or read different surnames on the front and
the back, get no code; the ``identify_note`` column says what needs a look.
"""

from __future__ import annotations

import argparse
import base64
import csv
import io
import itertools
import json
import re
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from card_grading import duplicates
from card_grading.capture import CATALOGUE_FILE, keep_original, write_catalogue

DEFAULT_URL = "http://localhost:8001"
DEFAULT_MODEL = "card-reader"
# cards that are sent at the same time, for every server
DEFAULT_WORKERS = 16
# The images are enlarged before they are read: at their own size (300 dpi) the model misreads
# small print now and then, such as the copyright year (1987 or 1991 for 1981) and a letter of a name
READ_SCALE = 1.5
# ... but not beyond this length of their longer side, about that of an enlarged card at 300 dpi: a card
# that was scanned at 600 dpi would otherwise take more of the model's context than an 8k model has
READ_MAX_SIDE = 1600
REQUEST_TIMEOUT_SECONDS = 300

# the columns that are added to the catalogue
IDENTITY_COLUMNS = ["card_code", "year", "brand", "card_number", "player", "team", "player_position",
                    "identify_note"]

# The watchlist: every line is a rule, and a card matches when it agrees with every field that
# the rule fills in. The player matches when the card's name holds every word of the rule's.
WATCHLIST_FILE = "watchlist.csv"
WATCHLIST_COLUMNS = ["year", "brand", "card_number", "player", "reason"]
ALERT_COLUMN = "alert"
STARTER_REASON = "well-known player: check what this card sells for"
# Players whose cards are often worth more than a common card. Being on the list says nothing
# about what a particular card is worth: that depends on the year, the set and the condition.
STARTER_PLAYERS = [
    "Hank Aaron", "Johnny Bench", "Wade Boggs", "Barry Bonds", "George Brett", "Jose Canseco", "Rod Carew",
    "Steve Carlton", "Gary Carter", "Roger Clemens", "Roberto Clemente", "Andre Dawson", "Dennis Eckersley",
    "Carlton Fisk", "Kirk Gibson", "Ken Griffey", "Tony Gwynn", "Rickey Henderson", "Bo Jackson",
    "Reggie Jackson", "Derek Jeter", "Randy Johnson", "Sandy Koufax", "Greg Maddux", "Mickey Mantle",
    "Don Mattingly", "Willie Mays", "Willie McCovey", "Mark McGwire", "Paul Molitor", "Joe Morgan",
    "Dale Murphy", "Eddie Murray", "Jim Palmer", "Dave Parker", "Gaylord Perry", "Kirby Puckett", "Tim Raines",
    "Jim Rice", "Cal Ripken", "Pete Rose", "Nolan Ryan",
    "Ryne Sandberg", "Mike Schmidt", "Tom Seaver", "Ted Simmons", "Ozzie Smith", "Willie Stargell", "Frank Thomas",
    "Alan Trammell", "Fernando Valenzuela", "Dave Winfield", "Carl Yastrzemski", "Robin Yount",
]

# The two sides are read in separate questions: read together, a name that the model misreads on
# one side turns up in its answer for the other side too, and the two can no longer be compared.
FRONT_FIELDS = ["player", "team", "position"]
FRONT_PROMPT = (
    "This is the front of a trading card. Read it and answer in JSON. player: the player's name. team: the "
    "team name. position: the position. Copy everything letter by letter as it is printed. Use an empty "
    "string for anything you cannot read; do not guess."
)
BACK_FIELDS = ["player", "team", "card_number", "year", "brand"]
BACK_PROMPT = (
    "This is the back of a trading card. Read it and answer in JSON. player: the player's name. team: the "
    "team name. card_number: the number of the card (not a batting average or another statistic). year: the "
    "copyright year printed in small type. brand: the name of the card maker in the copyright line, without "
    "its place or anything else. Copy everything letter by letter as it is printed. Use an empty string for "
    "anything you cannot read; do not guess."
)
UPRIGHT_PROMPT = (
    "These two images show the same card back, turned two different ways. In which image is the text the "
    "right way up, so that it reads normally from left to right?"
)
FRONT_UPRIGHT_PROMPT = (
    "These two images show the same trading card, turned two different ways. In which image is the card the "
    "right way up, so that its text reads normally from left to right?"
)
UPRIGHT_SCHEMA = {"type": "object", "properties": {"upright": {"type": "string", "enum": ["first", "second"]}},
                  "required": ["upright"]}
# the ways an image can be turned (degrees, counter-clockwise), and the size at which they are compared
ROTATIONS = (0, 180, 270, 90)
COMPARISON_SIZE = 800
# the size at which two ways are compared once more when the model's two answers about them differ
TIEBREAK_SIZE = 1200
# words of a copyright line that are not part of the maker's name
COMPANY_WORDS = {"CORP", "CORPORATION", "INC", "CO", "COMPANY", "LTD", "CHEWING", "GUM"}
CODE_FIELDS = ("year", "brand", "card_number", "player")
NAME_SUFFIXES = {"JR", "SR", "II", "III", "IV"}


class IdentifyError(Exception):
    """The cards could not be identified."""


def _data_url(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


_turn_lock = threading.Lock()
_turns: dict[str, itertools.cycle] = {}


def _next_server(url: str) -> str:
    """One of the servers of ``url`` (several are separated by commas), each in its turn."""
    with _turn_lock:
        if url not in _turns:
            _turns[url] = itertools.cycle([part.strip().rstrip("/") for part in url.split(",") if part.strip()])
        return next(_turns[url])


def _ask(images: list[Image.Image], prompt: str, schema: dict, url: str, model: str) -> dict:
    """The model's answer, in the form of ``schema``, to a question about some images.

    ``url`` may name several servers, separated by commas: the questions are spread over them.
    """
    body = {
        "model": model, "temperature": 0, "max_tokens": 300,
        "messages": [{"role": "user", "content": [
            *({"type": "image_url", "image_url": {"url": _data_url(image)}} for image in images),
            {"type": "text", "text": prompt}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
    }
    request = urllib.request.Request(_next_server(url) + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        answer = json.load(response)
    return json.loads(answer["choices"][0]["message"]["content"])


def upright_rotation(image: Image.Image, prompt: str, url: str, model: str) -> int:
    """By how many degrees (counter-clockwise) an image has to be turned to be the right way up.

    Asked about one image, the model calls any text upright; shown two ways of turning the same
    image, it picks the right one. So the ways are compared in pairs and the winner stays on.
    About one answer in a hundred is wrong, and mostly not when the two are shown in the other
    order: so every pair is shown in both orders, and once more, larger, when the answers differ.
    """
    def turned(rotation: int, size: int = COMPARISON_SIZE) -> Image.Image:
        small = image.copy()
        small.thumbnail((size, size))
        return small.rotate(rotation, expand=True)

    def second_is_upright(first: Image.Image, second: Image.Image) -> bool:
        return _ask([first, second], prompt, UPRIGHT_SCHEMA, url, model)["upright"] == "second"

    best = ROTATIONS[0]
    for rotation in ROTATIONS[1:]:
        better = second_is_upright(turned(best), turned(rotation))
        if better == second_is_upright(turned(rotation), turned(best)):   # the answers differ
            better = second_is_upright(turned(best, TIEBREAK_SIZE), turned(rotation, TIEBREAK_SIZE))
        if better:
            best = rotation
    return best


def _turn_file(library: Path, file: str, rotation: int) -> Image.Image:
    """Turn an image file of the library (degrees, counter-clockwise). Returns the turned image.

    The image as it was scanned is kept (see ``capture.keep_original``).
    """
    keep_original(library, file)
    path = library / file
    with Image.open(path) as image:
        dpi = image.info.get("dpi")
        turned = image.rotate(rotation, expand=True)
    turned.save(path, quality=95, **({"dpi": dpi} if dpi else {}))
    return turned


def _schema(fields: list[str]) -> dict:
    return {"type": "object", "properties": {field: {"type": "string"} for field in fields}, "required": fields}


def read_card(front: Image.Image, back: Image.Image | None, url: str, model: str) -> tuple[dict, dict]:
    """What the model reads on the front and on the (upright) back of a card."""
    def enlarged(image: Image.Image) -> Image.Image:
        scale = min(READ_SCALE, READ_MAX_SIDE / max(image.size))
        return image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)

    return (_ask([enlarged(front)], FRONT_PROMPT, _schema(FRONT_FIELDS), url, model),
            _ask([enlarged(back)], BACK_PROMPT, _schema(BACK_FIELDS), url, model) if back is not None else {})


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Z0-9']+", text.upper().replace(".", ""))


def _title(text: str) -> str:
    """Title case, except for abbreviations such as DH."""
    return " ".join(word.upper() if len(word) <= 2 else word.capitalize() for word in text.split())


def _surname(player: str) -> str:
    name = [word for word in _words(player) if word not in NAME_SUFFIXES]
    return re.sub(r"[^A-Z]", "", name[-1]) if name else ""


def card_code(year: str, brand: str, number: str, player: str) -> str:
    """A code such as ``1981-FLEER-371-NICOSIA``, or an empty string when a part of it is missing."""
    parts = [year, "".join(_words(brand)), number, _surname(player)]
    return "-".join(parts) if all(parts) else ""


def identity(front: dict, back: dict) -> dict:
    """Tidy what the model read on the two sides into the catalogue's identity columns."""
    def text(reading: dict, field: str) -> str:
        return " ".join(str(reading.get(field) or "").split())

    front_player, back_player = text(front, "player").upper(), text(back, "player").upper()
    year = re.search(r"(18|19|20)\d\d", text(back, "year"))
    number = re.fullmatch(r"(?:No\.?|#)?\s*([A-Za-z]{0,3}-?\d+[A-Za-z]?)", text(back, "card_number"))
    # the maker's name ends where "Corp.", a comma or the year begins: "FLEER CORP., PHILA. PA" is FLEER
    brand_words = _words(re.split(r"[,(]", text(back, "brand"))[0])
    end = next((i for i, word in enumerate(brand_words) if word in COMPANY_WORDS or word.isdigit()), len(brand_words))
    # the name with more words is the fuller one ("JERRY MUMPHREY" rather than "MUMPHREY")
    player = max(front_player, back_player, key=lambda name: len(_words(name)))
    row = {
        "year": year.group() if year else "",
        "brand": " ".join(brand_words[:end]),
        "card_number": number.group(1).upper() if number else "",
        "player": player,
        # the front often has the team in a script that is misread ("Meto" for Mets); the back has it in plain type
        # (as "PADRES-OUTFIELD": team names hold no dash, so the team ends at one)
        "team": _title(re.split(r"\s*[-\u2013\u2014]", text(back, "team"))[0] or text(front, "team")),
        # not "position": that column is the card's place in its batch
        "player_position": _title(text(front, "position")),
    }

    # problems that leave the card without a code: the code would be passed on as if it were certain.
    # What the code does not hold (team and position, which special cards often lack) is only remarked on.
    missing = [(name, f"no {name.replace('_', ' ')} could be read") for name, value in row.items() if not value]
    problems = [text for name, text in missing if name in CODE_FIELDS]
    remarks = [text for name, text in missing if name not in CODE_FIELDS]
    if front_player and back_player and _words(front_player) != _words(back_player):
        difference = f"the name differs between front ({front_player}) and back ({back_player})"
        (remarks if _surname(front_player) == _surname(back_player) else problems).append(difference)
    row["card_code"] = "" if problems else card_code(row["year"], row["brand"], row["card_number"], row["player"])
    row["identify_note"] = "; ".join(problems + remarks)
    return row


def load_watchlist(library: Path) -> list[dict]:
    """The rules of the library's watchlist. A library without one gets the starter list."""
    path = library / WATCHLIST_FILE
    if not path.is_file():
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=WATCHLIST_COLUMNS, restval="")
            writer.writeheader()
            writer.writerows({"player": player.upper(), "reason": STARTER_REASON} for player in STARTER_PLAYERS)
    with open(path, newline="") as f:
        rules = [{column: " ".join((rule.get(column) or "").split()) for column in WATCHLIST_COLUMNS}
                 for rule in csv.DictReader(f)]
    # a rule that fills nothing in would match every card
    return [rule for rule in rules if any(rule[column] for column in WATCHLIST_COLUMNS[:-1])]


def _nearly_equal(a: str, b: str) -> bool:
    """Whether two words are the same, or (when they are long enough) one letter apart."""
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def alert_for(row: dict, rules: list[dict]) -> str:
    """Why a card of the catalogue is on the watchlist, or an empty string when it is not."""
    names = _words(row.get("player") or "")

    def matches(rule: dict) -> bool:
        exact = all(not rule[column] or "".join(_words(rule[column])) == "".join(_words(row.get(column) or ""))
                    for column in ("year", "brand", "card_number"))
        # a name may be misread by a letter ("SEAVR"): better an alert too many than a missed one
        return exact and all(any(_nearly_equal(word, name) for name in names) for word in _words(rule["player"]))

    reasons = [rule["reason"] or "on the watchlist" for rule in rules if matches(rule)]
    return "; ".join(dict.fromkeys(reasons))


def _identify_row(row: dict, library: Path, url: str, model: str, back_rotation: int | None,
                  turn_images: bool = True) -> dict:
    if not row.get("front_file"):
        return dict.fromkeys(IDENTITY_COLUMNS, "") | {"identify_note": "no front image"}
    with Image.open(library / row["front_file"]) as front:
        front.load()
    back = None
    if row.get("back_file"):
        with Image.open(library / row["back_file"]) as back:
            back.load()
    try:
        rotation = upright_rotation(front, FRONT_UPRIGHT_PROMPT, url, model)
        if rotation:
            front = (_turn_file(library, row["front_file"], rotation) if turn_images
                     else front.rotate(rotation, expand=True))
        if back is not None and back_rotation is not None:
            back = back.rotate(back_rotation, expand=True)
        elif back is not None:
            rotation = upright_rotation(back, UPRIGHT_PROMPT, url, model)
            if rotation:
                back = (_turn_file(library, row["back_file"], rotation) if turn_images
                        else back.rotate(rotation, expand=True))
        readings = read_card(front, back, url, model)
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return dict.fromkeys(IDENTITY_COLUMNS, "") | {"identify_note": "the model's answer could not be understood"}
    return identity(*readings)


def identify_library(library: Path, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, batch: str | None = None,
                     redo: bool = False, workers: int | None = None,
                     back_rotation: int | None = None, turn_images: bool = True) -> tuple[list[dict], list[dict]]:
    """Identify the cards of a library and write the result to its catalogue.

    Returns the rows that were read, and the rows (of the batch, when one is given) that match the
    watchlist. The watchlist is applied to every identified card, also those of earlier runs, so
    that a change to it shows the next time.

    The model finds the way each image has to be turned to be the right way up, and with
    ``turn_images`` the images in the library are turned that way. ``back_rotation`` skips that
    for the backs: every back is turned by that many degrees (counter-clockwise) to be read, and
    its image is left as it is.
    """
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_path.is_file():
        raise IdentifyError(f"{catalogue_path} does not exist: scan or import cards first")
    with open(catalogue_path, newline="") as f:
        reader = csv.DictReader(f)
        columns, rows = list(reader.fieldnames or []), list(reader)

    todo = [row for row in rows
            if (batch is None or row["batch"] == batch)
            and (redo or not (row.get("card_code") or row.get("identify_note")))]
    if workers is None:
        workers = DEFAULT_WORKERS * max(1, len([part for part in url.split(",") if part.strip()]))
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = list(pool.map(lambda row: _identify_row(row, library, url, model, back_rotation, turn_images),
                                    todo))
    except urllib.error.HTTPError as error:
        raise IdentifyError(f"The model server at {url} answered with an error: {error.code} "
                            f"{error.read().decode(errors='replace')[:300]}") from error
    except (urllib.error.URLError, OSError) as error:
        raise IdentifyError(f"The model server at {url} could not be reached ({error}). "
                            "Start it, or point --url at it.") from error
    for row, result in zip(todo, results, strict=True):
        row.update(result)

    rules = load_watchlist(library)
    alerts_before = [row.get(ALERT_COLUMN) or "" for row in rows]
    for row in rows:
        row[ALERT_COLUMN] = alert_for(row, rules) if row.get("player") else ""
    alerts = [row for row in rows if row[ALERT_COLUMN] and (batch is None or row["batch"] == batch)]

    same_before = [row.get(duplicates.SAME_AS_COLUMN) or "" for row in rows]
    duplicates.mark_same_codes(rows)

    if (todo or alerts_before != [row[ALERT_COLUMN] for row in rows]
            or same_before != [row.get(duplicates.SAME_AS_COLUMN) or "" for row in rows]):
        added = [*IDENTITY_COLUMNS, ALERT_COLUMN, duplicates.SAME_AS_COLUMN, duplicates.DUPLICATE_COLUMN]
        columns += [column for column in added if column not in columns]
        write_catalogue(catalogue_path, columns, rows)
    return todo, alerts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Read what is printed on the cards of a library")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("-b", "--batch", default=None, help="Only identify the cards of this batch")
    parser.add_argument("--url", default=DEFAULT_URL,
                        help="Address of the OpenAI-compatible server of the vision model (default: %(default)s); "
                             "several servers, separated by commas, share the work")
    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help="Name under which the server offers the model (default: %(default)s)")
    parser.add_argument("--back_rotation", type=int, choices=(0, 90, 180, 270), default=None,
                        help="Turn every back by this many degrees (counter-clockwise) to read it, instead of "
                             "letting the model find the way each back has to be turned; the images of the "
                             "backs are then left as they are")
    parser.add_argument("--keep_images", action="store_true",
                        help="Do not turn the images in the library the right way up")
    parser.add_argument("--redo", action="store_true", help="Also identify cards that were identified before")
    parser.add_argument("--workers", type=int, default=None,
                        help=f"Number of cards that are sent to the model at the same time (default: "
                             f"{DEFAULT_WORKERS} for every server)")
    args = parser.parse_args(argv)

    try:
        rows, alerts = identify_library(args.library, args.url, args.model, args.batch, args.redo, args.workers,
                                        args.back_rotation, not args.keep_images)
    except IdentifyError as error:
        raise SystemExit(str(error)) from error

    if not rows:
        print("No cards left to identify (use --redo to identify cards again)")
    else:
        to_review = [row for row in rows if not row["card_code"]]
        print(f"{len(rows) - len(to_review)} of {len(rows)} card(s) identified, "
              f"for example {next((row['card_code'] for row in rows if row['card_code']), 'none')}")
        if to_review:
            print(f"{len(to_review)} need a look (see the identify_note column of {args.library / CATALOGUE_FILE}), "
                  f"for example {to_review[0]['card_id']}: {to_review[0]['identify_note']}")

    new = {row["card_id"] for row in rows}
    for row in alerts:
        print(f"ALERT{'' if row['card_id'] in new else ' (seen before)'}: {row['card_id']}  "
              f"{row['card_code'] or row['player']}  -  {row[ALERT_COLUMN]}")
    print(f"{len(alerts)} card(s) on the watchlist ({args.library / WATCHLIST_FILE})")


if __name__ == "__main__":
    main()
