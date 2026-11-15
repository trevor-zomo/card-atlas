"""Read what is printed on the cards of a library and give every card a code that says what it is.

USAGE:
    card-grading-identify --library ./my_cards

The front and back of every card that has not been identified yet are shown to a vision-language
model, which reads the player, team, position, card number, year and maker off the card. They are
added to the catalogue (``cards.csv``) together with a code such as ``1981-FLEER-371-NICOSIA``.

The model is reached through an OpenAI-compatible server (``--url``), such as vLLM serving
Qwen3-VL on a machine of your own:

    vllm serve Qwen/Qwen3-VL-8B-Instruct --served-model-name card-reader --limit-mm-per-prompt '{"image": 2}'

The back of a card is often printed sideways, and the model misreads sideways text (it takes a
batting average for the card number, for example). So the model is first shown the back turned
each way and asked which one is the right way up, and reads the card from that one.

Cards on which the model could not read something, or read different surnames on the front and
the back, get no code; the ``identify_note`` column says what needs a look.
"""

from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from card_grading.capture import CATALOGUE_FILE

DEFAULT_URL = "http://localhost:8001"
DEFAULT_MODEL = "card-reader"
DEFAULT_WORKERS = 8
REQUEST_TIMEOUT_SECONDS = 300

# the columns that are added to the catalogue
IDENTITY_COLUMNS = ["card_code", "year", "brand", "card_number", "player", "team", "player_position",
                    "identify_note"]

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
UPRIGHT_SCHEMA = {"type": "object", "properties": {"upright": {"type": "string", "enum": ["first", "second"]}},
                  "required": ["upright"]}
# the ways a back can be turned (degrees, counter-clockwise), and the size at which they are compared
BACK_ROTATIONS = (0, 180, 270, 90)
COMPARISON_SIZE = 800
# words of a copyright line that are not part of the maker's name
COMPANY_WORDS = {"CORP", "CORPORATION", "INC", "CO", "COMPANY", "LTD", "CHEWING", "GUM"}
NAME_SUFFIXES = {"JR", "SR", "II", "III", "IV"}


class IdentifyError(Exception):
    """The cards could not be identified."""


def _data_url(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _ask(images: list[Image.Image], prompt: str, schema: dict, url: str, model: str) -> dict:
    """The model's answer, in the form of ``schema``, to a question about some images."""
    body = {
        "model": model, "temperature": 0, "max_tokens": 300,
        "messages": [{"role": "user", "content": [
            *({"type": "image_url", "image_url": {"url": _data_url(image)}} for image in images),
            {"type": "text", "text": prompt}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
    }
    request = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        answer = json.load(response)
    return json.loads(answer["choices"][0]["message"]["content"])


def upright_back(back: Image.Image, url: str, model: str) -> Image.Image:
    """The back of a card, turned so that its text is the right way up.

    Asked about one image, the model calls any text upright; shown two ways of turning the same
    back, it picks the right one. So the ways are compared in pairs and the winner stays on.
    """
    small = back.copy()
    small.thumbnail((COMPARISON_SIZE, COMPARISON_SIZE))
    best = BACK_ROTATIONS[0]
    for rotation in BACK_ROTATIONS[1:]:
        pair = [small.rotate(best, expand=True), small.rotate(rotation, expand=True)]
        if _ask(pair, UPRIGHT_PROMPT, UPRIGHT_SCHEMA, url, model)["upright"] == "second":
            best = rotation
    return back.rotate(best, expand=True) if best else back


def _schema(fields: list[str]) -> dict:
    return {"type": "object", "properties": {field: {"type": "string"} for field in fields}, "required": fields}


def read_card(front: Image.Image, back: Image.Image | None, url: str, model: str) -> tuple[dict, dict]:
    """What the model reads on the front and on the (upright) back of a card."""
    return (_ask([front], FRONT_PROMPT, _schema(FRONT_FIELDS), url, model),
            _ask([back], BACK_PROMPT, _schema(BACK_FIELDS), url, model) if back is not None else {})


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

    # problems that leave the card without a code: the code would be passed on as if it were certain
    problems = [f"no {name.replace('_', ' ')} could be read" for name, value in row.items() if not value]
    remarks = []
    if front_player and back_player and _words(front_player) != _words(back_player):
        difference = f"the name differs between front ({front_player}) and back ({back_player})"
        (remarks if _surname(front_player) == _surname(back_player) else problems).append(difference)
    row["card_code"] = "" if problems else card_code(row["year"], row["brand"], row["card_number"], row["player"])
    row["identify_note"] = "; ".join(problems + remarks)
    return row


def _identify_row(row: dict, library: Path, url: str, model: str, back_rotation: int | None) -> dict:
    if not row.get("front_file"):
        return dict.fromkeys(IDENTITY_COLUMNS, "") | {"identify_note": "no front image"}
    with Image.open(library / row["front_file"]) as front:
        front.load()
    back = None
    if row.get("back_file"):
        with Image.open(library / row["back_file"]) as back:
            back.load()
    try:
        if back is not None:
            back = upright_back(back, url, model) if back_rotation is None else back.rotate(back_rotation, expand=True)
        readings = read_card(front, back, url, model)
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return dict.fromkeys(IDENTITY_COLUMNS, "") | {"identify_note": "the model's answer could not be understood"}
    return identity(*readings)


def identify_library(library: Path, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, batch: str | None = None,
                     redo: bool = False, workers: int = DEFAULT_WORKERS,
                     back_rotation: int | None = None) -> list[dict]:
    """Identify the cards of a library and write the result to its catalogue. Returns the rows that were read.

    ``back_rotation`` turns every back by that many degrees (counter-clockwise) before it is read;
    None lets the model find the way each back has to be turned.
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
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = list(pool.map(lambda row: _identify_row(row, library, url, model, back_rotation), todo))
    except urllib.error.HTTPError as error:
        raise IdentifyError(f"The model server at {url} answered with an error: {error.code} "
                            f"{error.read().decode(errors='replace')[:300]}") from error
    except (urllib.error.URLError, OSError) as error:
        raise IdentifyError(f"The model server at {url} could not be reached ({error}). "
                            "Start it, or point --url at it.") from error
    for row, result in zip(todo, results, strict=True):
        row.update(result)

    if todo:
        columns += [column for column in IDENTITY_COLUMNS if column not in columns]
        temporary = catalogue_path.with_suffix(".csv.tmp")
        with open(temporary, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns, restval="")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, catalogue_path)
    return todo


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Read what is printed on the cards of a library")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("-b", "--batch", default=None, help="Only identify the cards of this batch")
    parser.add_argument("--url", default=DEFAULT_URL,
                        help="Address of the OpenAI-compatible server of the vision model (default: %(default)s)")
    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help="Name under which the server offers the model (default: %(default)s)")
    parser.add_argument("--back_rotation", type=int, choices=(0, 90, 180, 270), default=None,
                        help="Turn every back by this many degrees (counter-clockwise) before it is read, instead "
                             "of letting the model find the way each back has to be turned")
    parser.add_argument("--redo", action="store_true", help="Also identify cards that were identified before")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="Number of cards that are sent to the model at the same time (default: %(default)s)")
    args = parser.parse_args(argv)

    try:
        rows = identify_library(args.library, args.url, args.model, args.batch, args.redo, args.workers,
                                args.back_rotation)
    except IdentifyError as error:
        raise SystemExit(str(error)) from error

    if not rows:
        print("No cards left to identify (use --redo to identify cards again)")
        return
    to_review = [row for row in rows if not row["card_code"]]
    print(f"{len(rows) - len(to_review)} of {len(rows)} card(s) identified, "
          f"for example {next((row['card_code'] for row in rows if row['card_code']), 'none')}")
    if to_review:
        print(f"{len(to_review)} need a look (see the identify_note column of {args.library / CATALOGUE_FILE}), "
              f"for example {to_review[0]['card_id']}: {to_review[0]['identify_note']}")


if __name__ == "__main__":
    main()
