"""Read what is printed on the cards of a library and give every card a code that says what it is.

USAGE:
    card-grading-identify --library ./my_cards

The front and back of every card that has not been identified yet are shown to a vision-language
model, which reads the player, team, position, card number, year and maker off the card. They are
added to the catalogue (``cards.db``) together with a code such as ``1981-FLEER-371-NICOSIA``.

The model is reached through an OpenAI-compatible server (``--url``), such as vLLM serving
Qwen2.5-VL on a machine of your own:

    vllm serve Qwen/Qwen2.5-VL-7B-Instruct --served-model-name card-reader --limit-mm-per-prompt '{"image": 2}'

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
import difflib
import hashlib
import io
import itertools
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from http import HTTPStatus
from http.client import HTTPException
from pathlib import Path

from PIL import Image

from card_grading import duplicates, identify_media, page_history, scanner_evidence
from card_grading.capture import (
    CATALOGUE_FILE,
    catalogue_exists,
    catalogue_lock,
    is_cut_off,
    pair_flagged,
    read_catalogue,
)
from card_grading.loads import load_key

DEFAULT_URL = "http://localhost:8001"
DEFAULT_MODEL = "card-reader"
# cards that are sent at the same time, for every server
DEFAULT_WORKERS = 4
# The images are enlarged before they are read: at their own size (300 dpi) the model misreads
# small print now and then, such as the copyright year (1987 or 1991 for 1981) and a letter of a name
READ_SCALE = 1.5
# ... but not beyond this length of their longer side, about that of an enlarged card at 300 dpi: a card
# that was scanned at 600 dpi would otherwise take more of the model's context than an 8k model has
READ_MAX_SIDE = 1600
# How long a server gets to answer a question. A question takes a few seconds, and three times that on a
# server that is busy; one that has taken the question and says nothing for this long will not answer it
# (a reader hung like that for twenty minutes while every card waited five minutes for it, twice)
REQUEST_TIMEOUT_SECONDS = 90
# How often every server is asked a question before the card is given up for this run, and the
# pause before the servers are asked once more: a link to a server may drop for a moment
ASK_ROUNDS = 2
RETRY_PAUSE_SECONDS = 2
# What was read is added to the catalogue every so many cards, so that a run that ends early
# (a server that goes away, the app being closed) keeps what it read
SAVE_EVERY = 25
# after so many cards in a row that no server would read, the run is ended: the servers are gone
MAX_UNREAD_IN_A_ROW = 8
# How long a server gets to say that it is there, when it is asked before a run (see ``check_reader``).
# A server that is gone would otherwise be found out by its questions, one timeout after another
READER_CHECK_SECONDS = 2.0
# ... and to answer a question of one word (see ``check_reader_answers``): a server may say that it is
# there, list its model, and answer no question
READER_ANSWER_SECONDS = 20.0

# The columns that are added to the catalogue. ``read_by`` says "hand" of a card whose year, maker,
# number or player you put right yourself: reading the cards again leaves such a card alone
READ_BY_COLUMN = "read_by"
BY_HAND = "hand"
IDENTITY_COLUMNS = ["card_code", "year", "brand", "card_number", "player", "team", "player_position",
                    "identify_note", READ_BY_COLUMN]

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
# The cards of a feeder load mostly lie the same way. The way is found in full for the first
# cards of a load; a later card is only asked whether it lies that way or the other way round
LOAD_SAMPLE = 3
# words of a copyright line that are not part of the maker's name
COMPANY_WORDS = {"CORP", "CORPORATION", "INC", "CO", "COMPANY", "LTD", "CHEWING", "GUM"}
CODE_FIELDS = ("year", "brand", "card_number", "player")
NAME_SUFFIXES = {"JR", "SR", "II", "III", "IV"}
# what the model may answer for a field that it cannot read, though it is asked for an empty string
NOTHING_READ = {"UNKNOWN", "N/A", "NONE", "NULL", "NOT VISIBLE", "NOT AVAILABLE"}


class IdentifyError(Exception):
    """The cards could not be identified."""


class _Unread(Exception):
    """No model server answered a question about a card: the card is left to be read another time."""


_SAVE_ATTEMPTS = 3
_SKIPPED_MEDIA = object()


def _data_url(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


_turn_lock = threading.Lock()
_turns: dict[str, itertools.cycle] = {}


def _servers(url: str) -> list[str]:
    """The servers of ``url``: several are separated by commas."""
    return [part.strip().rstrip("/") for part in url.split(",") if part.strip()]


def _check_server(server: str, model: str, timeout: float) -> tuple[bool, str]:
    """Whether one model server answers and offers ``model``, and what was found, in words."""
    if urllib.parse.urlsplit(server).scheme not in ("http", "https"):
        return False, f"{server}: the address must start with http:// or https://"
    try:
        with urllib.request.urlopen(server + "/v1/models", timeout=timeout) as response:
            listed = json.load(response)
        offered = [str(entry.get("id") or "") for entry in listed["data"]]
    except urllib.error.HTTPError as error:
        if error.code >= 500:   # what stands in front of the server answers that the server is not there
            return False, f"{server} answers with an error ({error.code})"
        # something is there, and does not list its models: the cards will show whether it reads them
        return True, f"{server} answers (it does not list its models: {error.code})"
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as error:
        reason = getattr(error, "reason", None) or error
        return False, f"{server} does not answer ({getattr(reason, 'strerror', None) or reason})"
    if model not in offered:
        return False, (f"{server} answers, but does not offer the model {model}"
                       + (f" (it offers {', '.join(offered)})" if offered else ""))
    return True, f"{server} answers"


def check_reader(url: str, model: str = DEFAULT_MODEL, timeout: float = READER_CHECK_SECONDS) -> tuple[bool, str]:
    """Whether the cards can be read now: whether a model server of ``url`` answers and offers ``model``.

    Returns that, and what was found of every server, in words. Every server is asked for the
    models that it offers, all at the same time, and gets ``timeout`` seconds to answer: this is
    what a job asks before it starts to read, so that a server that is gone costs a moment, not
    a timeout for every card. One server that answers is enough: the questions of the others
    are passed on to it (see ``_ask``).
    """
    servers = _servers(url)
    if not servers:
        return False, "no address of a card reader is set"
    with ThreadPoolExecutor(max_workers=len(servers)) as pool:
        found = list(pool.map(lambda server: _check_server(server, model, timeout), servers))
    return any(answers for answers, _ in found), "; ".join(detail for _, detail in found)


def _answers(server: str, model: str, timeout: float) -> tuple[bool, str]:
    """Whether one model server answers a question, and what was found, in words."""
    body = {"model": model, "temperature": 0, "max_tokens": 1, "messages": [{"role": "user", "content": "Say OK"}]}
    request = urllib.request.Request(server + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            json.load(response)["choices"][0]
    except urllib.error.HTTPError as error:
        return False, f"{server} answers a question with an error ({error.code})"
    except TimeoutError:
        return False, (f"{server} says that it is there, and does not answer a question within "
                       f"{timeout:.0f} seconds: its model may have stopped, and it may have to be started again")
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as error:
        reason = getattr(error, "reason", None) or error
        if isinstance(reason, TimeoutError):
            return False, (f"{server} says that it is there, and does not answer a question within "
                           f"{timeout:.0f} seconds: its model may have stopped, and it may have to be started again")
        return False, f"{server} does not answer a question ({getattr(reason, 'strerror', None) or reason})"
    return True, f"{server} answers"


def check_reader_answers(url: str, model: str = DEFAULT_MODEL,
                         timeout: float = READER_ANSWER_SECONDS) -> tuple[bool, str]:
    """Whether a model server of ``url`` answers a question, and what was found of every server, in words.

    A server can say that it is there and offer its model (see ``check_reader``) while the model
    behind it has stopped: it takes every question and answers none. This asks every server one
    word, all at the same time. One server that answers is enough.
    """
    servers = _servers(url)
    if not servers:
        return False, "no address of a card reader is set"
    with ThreadPoolExecutor(max_workers=len(servers)) as pool:
        found = list(pool.map(lambda server: _answers(server, model, timeout), servers))
    return any(answers for answers, _ in found), "; ".join(detail for _, detail in found)


def _next_server(url: str) -> str:
    """One of the servers of ``url``, each in its turn."""
    with _turn_lock:
        if url not in _turns:
            _turns[url] = itertools.cycle(_servers(url))
        return next(_turns[url])


def _ask(images: list[Image.Image], prompt: str, schema: dict, url: str, model: str) -> dict:
    """The model's answer, in the form of ``schema``, to a question about some images.

    ``url`` may name several servers, separated by commas: the questions are spread over them,
    and a server that does not answer has its question passed on to the next. Raises ``_Unread``
    when none of them answers.
    """
    body = {
        "model": model, "temperature": 0, "max_tokens": 300,
        "messages": [{"role": "user", "content": [
            *({"type": "image_url", "image_url": {"url": _data_url(image)}} for image in images),
            {"type": "text", "text": prompt}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
    }
    data = json.dumps(body).encode()
    servers = _servers(url)
    if not servers:
        raise IdentifyError("No model server was given")
    for server in servers:
        if urllib.parse.urlsplit(server).scheme not in ("http", "https"):
            raise IdentifyError(f"Model server address must start with http:// or https://: {server}")
    first = servers.index(_next_server(url))
    problem = ""
    for attempt in range(len(servers) * ASK_ROUNDS):
        if attempt and attempt % len(servers) == 0:
            time.sleep(RETRY_PAUSE_SECONDS)
        server = servers[(first + attempt) % len(servers)]
        request = urllib.request.Request(server + "/v1/chat/completions", data, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                content = json.load(response)["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as error:
            problem = (f"the model server at {server} answered with an error: {error.code} "
                       f"{error.read().decode(errors='replace')[:300]}")
            if 400 <= error.code < 500 and error.code not in (408, 429):
                break   # the question itself is refused: the next server would refuse it too
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as error:
            # no server there, an answer that was cut off on its way, or what answered is not a model
            # server (the page of a proxy, say)
            problem = f"the model server at {server} could not be reached ({error})"
        else:
            answer = json.loads(content)
            if not isinstance(answer, dict):
                raise TypeError("the model did not answer with a JSON object")
            return answer
    raise _Unread(problem)


def _turned(image: Image.Image, rotation: int, size: int = COMPARISON_SIZE) -> Image.Image:
    """A small copy of an image, turned (degrees, counter-clockwise)."""
    small = image.copy()
    small.thumbnail((size, size))
    return small.rotate(rotation, expand=True)


def _second_is_upright(image: Image.Image, prompt: str, url: str, model: str, first: int, second: int,
                       size: int = COMPARISON_SIZE) -> bool:
    """Whether the model takes the second of two ways of turning an image for the upright one."""
    answer = _ask([_turned(image, first, size), _turned(image, second, size)], prompt, UPRIGHT_SCHEMA, url, model)
    return answer["upright"] == "second"


def upright_rotation(image: Image.Image, prompt: str, url: str, model: str) -> int:
    """By how many degrees (counter-clockwise) an image has to be turned to be the right way up.

    Asked about one image, the model calls any text upright; shown two ways of turning the same
    image, it picks the right one. So the ways are compared in pairs and the winner stays on.
    About one answer in a hundred is wrong, and mostly not when the two are shown in the other
    order: so every pair is shown in both orders, and once more, larger, when the answers differ.
    """
    best = ROTATIONS[0]
    for rotation in ROTATIONS[1:]:
        better = _second_is_upright(image, prompt, url, model, best, rotation)
        if better == _second_is_upright(image, prompt, url, model, rotation, best):   # the answers differ
            better = _second_is_upright(image, prompt, url, model, best, rotation, TIEBREAK_SIZE)
        if better:
            best = rotation
    return best


def likely_rotation(image: Image.Image, prompt: str, url: str, model: str, likely: int) -> int | None:
    """Whether an image lies as most of its feeder load do (``likely`` degrees), or the other way round.

    One question settles the common case. An image that the model takes to lie the other way
    round is asked about once more, in the other order; ``None`` when the two answers differ.
    An image that lies neither way (on its side among upright ones) gets an answer all the same:
    that shows when the card is read.
    """
    other = (likely + 180) % 360
    if not _second_is_upright(image, prompt, url, model, likely, other):
        return likely
    return None if _second_is_upright(image, prompt, url, model, other, likely) else other


def _as_read(library: Path, row: dict, ways: dict[str, tuple[int, str]] | None) -> dict[str, int]:
    """How far to turn the images of a card, by the columns of their files: only those that are still as they were read.

    Reading takes a while, and the owner may turn or replace a photo meanwhile.
    """
    return {column: rotation for column, (rotation, seen) in (ways or {}).items()
            if row.get(column) and identify_media.file_state(library, row[column]) == ("ok", seen)}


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
    if not text.isascii():   # a phone types another apostrophe in O'NEILL, and PEREZ may be written with an accent
        letters = unicodedata.normalize("NFKD", re.sub("[\u2018\u2019\u02bc]", "'", text))
        text = "".join(letter for letter in letters if not unicodedata.combining(letter))
    return re.findall(r"[A-Z0-9']+", text.upper().replace(".", ""))


def number_agrees(row: dict) -> bool:
    """Whether a draft or saved identity has the number that was read on the back."""
    number = (row.get("read_number") or "").strip().lstrip("#").lower()
    return bool(number) and number == (row.get("card_number") or "").strip().lstrip("#").lower()


def paired_name(row: dict) -> list[str]:
    """The full name on both faces while a draft or saved identity agrees with the printed number."""
    if not number_agrees(row):
        return []
    name = _words(row.get("player") or "")
    if len(name) < 2 or any(_words(row.get(face) or "") != name for face in ("read_front", "read_back")):
        return []
    return name


def _title(text: str) -> str:
    """Title case, except for abbreviations such as DH."""
    return " ".join(word.upper() if len(word) <= 2 else word.capitalize() for word in text.split())


# The clubs of the major leagues in the years of these cards, by the name that a card's team is kept
# under. A card names its club in many ways ("CUBS", "Chicago Cubs"), and the model reads a letter
# wrong now and then ("Angles"): a name that is this like a club's, and liker than any other's, is it
CLUBS = ("Angels", "Astros", "A's", "Blue Jays", "Braves", "Brewers", "Cardinals", "Cubs", "Dodgers", "Expos",
         "Giants", "Indians", "Mariners", "Mets", "Orioles", "Padres", "Phillies", "Pilots", "Pirates", "Rangers",
         "Red Sox", "Reds", "Royals", "Senators", "Tigers", "Twins", "White Sox", "Yankees")
CLUB_ALIASES = {"ATHLETICS": "A's"}
MIN_CLUB_LIKENESS = 0.75
# the words of the places that those clubs are named after, and what else the title of a team's own card holds
CLUB_PLACES = {"ATLANTA", "BALTIMORE", "BOSTON", "CALIFORNIA", "CHICAGO", "CINCINNATI", "CLEVELAND", "DETROIT",
               "HOUSTON", "KANSAS", "CITY", "LOS", "ANGELES", "MILWAUKEE", "MINNESOTA", "MONTREAL", "NEW", "YORK",
               "OAKLAND", "PHILADELPHIA", "PITTSBURGH", "ST", "LOUIS", "SAN", "DIEGO", "FRANCISCO", "SEATTLE",
               "TEXAS", "TORONTO", "WASHINGTON", "TEAM", "CARD", "WORLD", "CHAMPIONS"}
# The positions, by the name that a card's position is kept under, and how cards write them: in
# full, by a number ("2nd Base") or by an abbreviation ("2B", "DH-OF"). The patterns are tried in
# this order on the text in capitals without full stops, and what they find becomes the abbreviation
POSITIONS = {"P": "Pitcher", "C": "Catcher", "1B": "First Base", "2B": "Second Base", "3B": "Third Base",
             "SS": "Shortstop", "OF": "Outfield", "DH": "Designated Hitter", "INF": "Infield", "MGR": "Manager",
             "COACH": "Coach"}
POSITION_PATTERNS = (
    (r"\b(1ST|FIRST)\s+BASE(MAN|MEN)?\b", "1B"), (r"\b(2ND|SECOND)\s+BASE(MAN|MEN)?\b", "2B"),
    (r"\b(3RD|THIRD)\s+BASE(MAN|MEN)?\b", "3B"), (r"\bSHORT\s?STOPS?\b", "SS"),
    (r"\b(OUTFIELD(ER|ERS)?|(LEFT|CENTER|RIGHT)\s+FIELD(ER)?|LF|CF|RF)\b", "OF"),
    (r"\b(INFIELD(ER|ERS)?|IF)\b", "INF"), (r"\bPITCHERS?\b", "P"), (r"\bCATCHERS?\b", "C"),
    (r"\bDES(IG)?(NATED)?\s+HITTERS?\b", "DH"), (r"\bMANAGERS?\b", "MGR"), (r"\bCOACH(ES)?\b", "COACH"))
# words that say nothing of the position ("Rookie Pitchers"); any other word beside the positions
# says that the text is none ("Home Run King", "Pitcher of the Year")
POSITION_FILLERS = {"ROOKIE", "ROOKIES", "AND"}
POSITIONS_SEPARATOR = " / "
# Full labels emitted by the device reader. Single letters like P and C
# are ambiguous across sports, so keep those abbreviations baseball-only.
OTHER_POSITIONS = {"Quarterback", "Running Back", "Wide Receiver", "Tight End", "Linebacker",
                   "Defensive End", "Defensive Tackle", "Cornerback", "Safety", "Punter", "Tackle", "Center",
                   "Point Guard", "Shooting Guard", "Small Forward", "Power Forward"}


def team_name(text: str) -> str:
    """The name that a card's team is kept under: the club's short name ("Cubs" for "Chicago Cubs", "A's" for
    "Athletics"); what is no club of the major leagues stays as it is written."""
    words = [word.replace("'", "") for word in _words(text)]
    clubs = {tuple(word.replace("'", "") for word in _words(club)): club for club in CLUBS}
    clubs |= {(alias,): club for alias, club in CLUB_ALIASES.items()}
    # the club is named somewhere in the text, as a rule at its end ("CHICAGO WHITE SOX"): two words before one
    for size in (2, 1):
        for start in range(len(words) - size, -1, -1):
            if tuple(words[start:start + size]) in clubs:
                return clubs[tuple(words[start:start + size])]
    likeness = sorted(((difflib.SequenceMatcher(None, "".join(words), "".join(name)).ratio(), club)
                       for name, club in clubs.items() if len(name) == len(words)), reverse=True)
    if likeness and likeness[0][0] >= MIN_CLUB_LIKENESS and (len(likeness) == 1 or likeness[0][0] > likeness[1][0]):
        return likeness[0][1]
    return _title(" ".join(text.split()))


def club_of(title: str) -> str:
    """The club that the title of a card names ("Cubs" for "CHICAGO CUBS", "DODGERS FUTURE STARS"), or nothing.

    A player's own card is not titled so: in the lists of the sets, every title that names a club
    is the card of a team or of several of its players.
    """
    club = team_name(title)
    return club if club in CLUBS else ""


def is_team_card(title: str) -> bool:
    """Whether a title is that of a team's own card: its club, and nothing but where it plays ("NEW YORK YANKEES")."""
    club = club_of(title)
    named = {word.replace("'", "") for word in _words(club)} | {"ATHLETICS"}
    return bool(club) and all(word.replace("'", "") in named | CLUB_PLACES for word in _words(title))


def position_name(text: str) -> str:
    """The name that a card's position is kept under: every position in full, with " / " between several
    ("Second Base / Third Base" for "2B-3B"). Empty for a text that is no position ("Home Run King")."""
    label = _title(" ".join(text.split()))
    if label in OTHER_POSITIONS:
        return label
    found = text.upper().replace(".", "")
    for pattern, short in POSITION_PATTERNS:
        found = re.sub(pattern, short, found)
    words = re.findall(r"[A-Z0-9]+", found)
    if not words or any(word not in POSITIONS and word not in POSITION_FILLERS for word in words):
        return ""
    return POSITIONS_SEPARATOR.join(dict.fromkeys(POSITIONS[word] for word in words if word in POSITIONS))


def tidy(row: dict) -> dict:
    """The team and the position of a card in the one form that they are kept in: the columns that change.

    For what the model read: what you typed in yourself is left as you typed it.
    """
    if row.get(READ_BY_COLUMN) == BY_HAND:
        return {}
    tidied = {"team": team_name(row.get("team") or ""),
              "player_position": position_name(row.get("player_position") or "")}
    # A card that shows no one player has no position, and its team is the one that its title names: what
    # the model reads on a checklist or on the back of a team's card is a line of the list that is printed there
    title = row.get("player") or ""
    if "CHECKLIST" in _words(title):
        tidied = {"team": "", "player_position": ""}
    elif club_of(title):
        tidied = {"team": club_of(title), "player_position": ""}
    return {column: value for column, value in tidied.items() if value != (row.get(column) or "")}


def _surname(player: str) -> str:
    """The last word of a name that is one: "JR" is none, nor are the numbers of "CHECKLIST 268-315"."""
    name = [re.sub(r"[^A-Z]", "", word) for word in _words(player) if word not in NAME_SUFFIXES]
    return next((word for word in reversed(name) if word), "")


def card_code(year: str, brand: str, number: str, player: str) -> str:
    """A code such as ``1981-FLEER-371-NICOSIA``, or an empty string when a part of it is missing."""
    parts = [year, "".join(_words(brand)), number, _surname(player)]
    return "-".join(parts) if all(parts) else ""


def _team_read(front: str, back: str) -> str:
    """The team of a card, from what its two sides say of it.

    A back that states the team does so in a heading: with the position after a dash
    ("PADRES-OUTFIELD": team names hold no dash, so the team ends at one) or with the club's name
    in full ("SAN DIEGO PADRES"). That goes before the front, where the team is often in a script
    that is misread ("Meto"). A back without such a heading has clubs only in its table of the
    player's seasons: a bare "ROYALS" from a back is a club that he played for once, and the
    club that the front names is his team (12 of 67 cards of 1975 Topps had a former club so).
    """
    heading = re.split(r"\s*[-\u2013\u2014]", back)[0]
    stated = heading != back.strip() or (club_of(heading) and len(_words(heading)) > len(_words(club_of(heading))))
    return heading if heading and (stated or not club_of(front)) else front or heading


def _printed(reading: dict, field: str) -> str:
    found = " ".join(str(reading.get(field) or "").split())
    return "" if found.upper().strip(".") in NOTHING_READ else found


def identity(front: dict, back: dict) -> dict:
    """Tidy what the model read on the two sides into the catalogue's identity columns."""
    text = _printed
    front_player, back_player = text(front, "player").upper(), text(back, "player").upper()
    year = re.search(r"(18|19|20)\d\d", text(back, "year"))
    number = re.fullmatch(r"(?:No\.?|#)?\s*([A-Za-z]{0,3}-?\d+[A-Za-z]?|\d{1,3}\.\d)", text(back, "card_number"))
    # the maker's name ends where "Corp.", a comma or the year begins: "FLEER CORP., PHILA. PA" is FLEER
    brand_words = _words(re.split(r"[,(]", text(back, "brand"))[0])
    if brand_words[:1] == ["THE"]:   # "THE TOPPS COMPANY, INC." is TOPPS
        del brand_words[0]
    end = next((i for i, word in enumerate(brand_words) if word in COMPANY_WORDS or word.isdigit()), len(brand_words))
    # the name with more words is the fuller one ("JERRY MUMPHREY" rather than "MUMPHREY")
    player = max(front_player, back_player, key=lambda name: len(_words(name)))
    row = {
        "year": year.group() if year else "",
        "brand": " ".join(brand_words[:end]),
        "card_number": number.group(1).upper() if number else "",
        "player": player,
        "team": _title(_team_read(text(front, "team"), text(back, "team"))),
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
    if not problems and not row["card_code"]:   # without a word here the card would count as not read yet, for ever
        problems.append(f"no code can be made of the name {row['player']}: enter it by hand")
    row["identify_note"] = "; ".join(problems + remarks)
    return row


def load_watchlist(library: Path) -> list[dict]:
    """The rules of the library's watchlist. A library without one gets the starter list."""
    path = library / WATCHLIST_FILE
    if not path.is_file():
        with catalogue_lock(library):
            if not path.is_file():
                temporary = path.with_name(path.name + ".tmp")
                with open(temporary, "w", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=WATCHLIST_COLUMNS, restval="")
                    writer.writeheader()
                    writer.writerows({"player": player.upper(), "reason": STARTER_REASON} for player in STARTER_PLAYERS)
                os.replace(temporary, path)
    # "utf-8-sig": a spreadsheet may save the list with a mark before its first column's name
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
        rules = [{column: " ".join((rule.get(column) or "").split()) for column in WATCHLIST_COLUMNS}
                 for rule in reader]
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
    if row.get("price_product"):
        # "check what this card sells for" is said of a well-known player's card until its prices are known
        reasons = [reason for reason in reasons if reason != STARTER_REASON]
    return "; ".join(dict.fromkeys(reasons))


def _identify_row(row: dict, library: Path, url: str, model: str, back_rotation: int | None,
                  turn_images: bool = True, likely: tuple[int, int] | None = None, verified=None,
                  found: dict | None = None, *, decoded: identify_media.Decoded | None = None
                  ) -> tuple[dict | None, dict[str, tuple[int, str]], str]:
    """What the model reads on a card: its identity columns, how its images have to be turned, and a problem.

    The images themselves are left as they are. The second value names, for each one that does not lie the right
    way up, the column of its file, the degrees to turn it by and the hash of the file that was read (see
    ``_as_read``): whoever saves the reading turns them with it.

    The columns are ``None`` when no model server answered: the problem says why, and the card is
    left to be read another time.

    ``likely`` is how the fronts and the backs of the card's feeder load mostly lie (degrees to
    turn them by): the card is then only asked whether it lies that way or the other way round
    (see ``likely_rotation``). When what is read that way does not hold (``verified`` says of
    the columns whether they do; by default, whether they give a code), or the front gave no
    name that agrees with the back's, the way is found in full and the card is read again.
    ``found`` is given the ways that the card's sides were turned, under its ``card_id``.
    """
    blank = dict.fromkeys(IDENTITY_COLUMNS, "")
    if not row.get("front_file"):
        return blank | {"identify_note": "no front image"}, {}, ""
    seen = decoded.digests if decoded is not None else {}
    if decoded is not None:
        decoded.before_seq = identify_media.activity_seq(library)

    def opened(column: str) -> Image.Image:
        if decoded is not None:
            state, data = identify_media.read_regular_bytes(library, row[column])
            if state == "invalid":
                raise identify_media.UnsafeMedia(row[column])
            if state == "missing":
                raise FileNotFoundError(library / row[column])
        else:
            data = (library / row[column]).read_bytes()
        seen[column] = hashlib.sha256(data).hexdigest()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return image

    try:
        front = opened("front_file")
        back = opened("back_file") if row.get("back_file") else None
    except OSError as error:   # that is the card's problem, not the model server's
        return blank | {"identify_note": f"an image of the card could not be opened ({error})"}, {}, ""
    if decoded is not None:
        decoded.after_seq = identify_media.activity_seq(library)

    def way(image: Image.Image, prompt: str, guess: int | None) -> tuple[int, bool]:
        """How far to turn an image, and whether that rests on the one question of ``likely_rotation``."""
        rotation = None if guess is None else likely_rotation(image, prompt, url, model, guess)
        return (upright_rotation(image, prompt, url, model), False) if rotation is None else (rotation, True)

    def read(front_way: int, back_way: int) -> tuple[dict, dict]:
        return read_card(front.rotate(front_way, expand=True) if front_way else front,
                         back.rotate(back_way, expand=True) if back is not None and back_way else back, url, model)

    def name_on_front(readings: tuple[dict, dict]) -> bool:
        """Whether the front gave a name, and the back (when it gave one) the same surname but for a letter."""
        on_front, on_back = (_surname(str(reading.get("player") or "")) for reading in readings)
        return bool(on_front) and (not on_back or _nearly_equal(on_front, on_back))

    front_way = back_way = 0
    try:
        front_way, front_guessed = way(front, FRONT_UPRIGHT_PROMPT, likely[0] if likely else None)
        back_guessed = False
        if back is not None and back_rotation is not None:
            back_way = back_rotation
        elif back is not None:
            back_way, back_guessed = way(back, UPRIGHT_PROMPT, likely[1] if likely else None)
        readings = read(front_way, back_way)
        result = blank | identity(*readings)
        holds = verified(result) if verified else bool(result["card_code"])
        # A side may lie otherwise than the two ways that were asked about (on its side): then it
        # cannot be read. The back gives most of the code; the front shows in its name
        again_front = front_guessed and not (holds and name_on_front(readings))
        again_back = back_guessed and not holds
        if again_front or again_back:
            if again_front:
                front_way = upright_rotation(front, FRONT_UPRIGHT_PROMPT, url, model)
            if again_back:
                back_way = upright_rotation(back, UPRIGHT_PROMPT, url, model)
            readings = read(front_way, back_way)
            result = blank | identity(*readings)
        # Keep independent readings for the ordinary pipeline too. A single combined player
        # loses information the checklist, price lookup and grading queue all need.
        from card_grading import match_evidence

        result.update(read_source="reader", read_front=_printed(readings[0], "player")[:200],
                      read_back=_printed(readings[1], "player")[:200],
                      read_number=result.get("card_number") or "", read_warning="", read_size="", read_listed="")
        front_club, back_club = (club_of(_printed(side, "team")) for side in readings)
        if (front_club and back_club and front_club != back_club
                and (not result["read_back"] or is_team_card(result["player"]))):
            result["read_warning"] = match_evidence.CLUB_CONFLICT
        result.update(match_evidence.reconciled(row | result, {}))
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return blank | {"identify_note": "the model's answer could not be understood"}, {}, ""
    except _Unread as error:
        return None, {}, str(error)
    except OSError as error:
        return None, {}, f"the model server at {url} could not be reached ({error})"

    ways = {}
    if turn_images:
        if front_way:
            ways["front_file"] = (front_way, seen["front_file"])
        if back is not None and back_rotation is None and back_way:
            ways["back_file"] = (back_way, seen["back_file"])
    if found is not None:
        found[row["card_id"]] = (front_way, back_way if back is not None and back_rotation is None else None)
    return result, ways, ""


def needs_read(row: dict, *, redo: bool = False) -> bool:
    """Even a partial hand entry belongs to the collector. Do not send or rotate its scans."""
    return (row.get(READ_BY_COLUMN) != BY_HAND and not pair_flagged(row)
            and (redo or not (row.get("card_code") or row.get("identify_note"))))


def identify_library(library: Path, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, batch: str | None = None,
                     redo: bool = False, workers: int | None = None,
                     back_rotation: int | None = None, turn_images: bool = True,
                     say=lambda line: None, stop=lambda: False,
                     progress=lambda done, total: None,
                     newest_first: bool = False) -> tuple[list[dict], list[dict]]:
    """Identify the cards of a library and write the result to its catalogue.

    Returns the rows that were read, and the rows (of the batch, when one is given) that match the
    watchlist. The watchlist is applied to every identified card, also those of earlier runs, so
    that a change to it shows the next time.

    The model finds the way each image has to be turned to be the right way up, and with
    ``turn_images`` the images in the library are turned that way. ``back_rotation`` skips that
    for the backs: every back is turned by that many degrees (counter-clockwise) to be read, and
    its image is left as it is.

    What is read is added to the catalogue as the run goes (to the catalogue as it is then: cards
    may be scanned and worked on meanwhile), so a run that ends early keeps what it read and the
    next run goes on where it stopped. A card that no server would read is left for the next run;
    when the servers are gone, the run ends with an ``IdentifyError``. Anything else that goes wrong
    with a card ends the run as well, with that error, after what the other cards gave has been
    saved. ``say`` is told how far the
    run is, and ``stop`` is asked now and then whether to end it. ``progress`` is told after every
    card how many of the cards have been through a reader. ``redo`` reads cards again,
    but not those that you put right yourself; a card of which less can be read this time keeps
    what is known of it. When nothing can, it counts as one that was not read. With ``newest_first``
    the cards of the feeder load that was scanned last are read first: those are the cards that
    someone is waiting for.

    The way that the cards lie is found in full for the first cards of every feeder load, and the
    others are only asked whether they lie as those do (see ``LOAD_SAMPLE`` and ``_identify_row``):
    that takes about a third of the questions.
    """
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_exists(library):
        raise IdentifyError(f"{library} has no catalogue: scan or import cards first")
    rules = load_watchlist(library)
    from card_grading import (
        activity,
        app_cards,
        catalogue,
        grader,
        identity_review,
        match_evidence,
        measurement_review,
        prices,
        reader_images,
        sets,
    )
    from card_grading.app_settings import ApiError

    with catalogue_lock(library):
        activity.recover(library)
        catalogue.refresh_mirror(library)
        _, rows = read_catalogue(catalogue_path)
    shared_peers, held = identify_media.holds(library, rows)
    announced_shared = False
    if any(r["card_id"] in shared_peers and (batch is None or r["batch"] == batch) for r in rows):
        say(activity.SHARED_SCAN)
        announced_shared = True
    todo = [row for row in rows
            if row["card_id"] not in held and (batch is None or row["batch"] == batch)
            and needs_read(row, redo=redo)]
    if newest_first:   # (the cards of a load stay in their order)
        todo.sort(key=lambda row: row.get("scanned_at") or "", reverse=True)

    def alert(row: dict) -> str:
        return alert_for(row, rules) if row.get("player") else ""

    # What was read holds when it gives a code, also once the list of its set has had its say
    # (which puts a letter right, and knows a number that belongs to another player)
    try:
        checklist = sets.load_checklist(library)
    except sets.SetError:
        checklist = sets.Checklist([])

    def verified(result: dict) -> bool:
        return bool((result | sets.check_identity(result, checklist))["card_code"])

    def keeps(row: dict, result: dict) -> bool:
        """Whether less was read of a card than is known of it: that changes neither what is known nor its photos.
        A card without a code takes what the lists can place all the same."""
        if match_evidence.weaker_read(row, result):
            return True
        if result and row.get("card_code"):
            proposed = row | result
            if sets.weaker_printing(row, proposed) or sets.product_warning(proposed, checklist):
                return True
        return sets.is_less(result, row) and (bool(row.get("card_code")) or not verified(result))

    # the first cards of every feeder load, whose way up is found in full, and the others
    first: list[dict] = []
    later: list[dict] = []
    sampled: dict[tuple[str, str], int] = {}
    for row in todo:
        sampled[load_key(row)] = sampled.get(load_key(row), 0) + 1
        (first if sampled[load_key(row)] <= LOAD_SAMPLE else later).append(row)
    ways: dict[str, tuple[int, int | None]] = {}   # how the sides of the cards that were read had to be turned
    restore = "The saved scan could not be opened unchanged. Restore the original images before identifying."
    changed_media: set[str] = set()

    def likely(row: dict) -> tuple[int, int] | None:
        """How the fronts and the backs of a card's load mostly lie, from its first cards."""
        found = [ways[other["card_id"]] for other in first if load_key(other) == load_key(row)
                 and other["card_id"] in ways]
        backs = [back for _, back in found if back is not None]
        if not found:
            return None
        return (max(set(front for front, _ in found), key=[front for front, _ in found].count),
                max(set(backs), key=backs.count) if backs else 0)

    def save(results: dict[str, tuple[dict | None, dict, identify_media.Observed | None]],
             last: bool = False) -> list[dict]:
        """Add what was read to the catalogue as it is now. Returns its rows."""
        nonlocal announced_shared

        def add() -> list[dict]:
            nonlocal announced_shared
            with catalogue_lock(library):
                activity.recover(library)
                catalogue.refresh_mirror(library)
                columns, current = read_catalogue(catalogue_path)
                mirror = catalogue.mirror_revision(catalogue_path)
                shared_now, held_now = identify_media.holds(library, current)
                immutable = held_now
                of_loads = sets._load_sets([row for row in current if row["card_id"] not in held_now], checklist)
                applied: dict[str, dict] = {}
                turns: dict[str, dict[str, int]] = {}
                turn_seen: dict[str, dict[str, str]] = {}
                expected_media: dict[str, dict[str, tuple[str, str]]] = {}
                expected_originals: dict[str, tuple[str, str]] = {}
                images: set[str] = set()
                seen_ids = {row["card_id"] for row in current}
                dropped_read: set[str] = {cid for cid in results if cid not in seen_ids}
                new_changed_media: set[str] = set()
                new_unread: list[str] = []
                saw_shared = False

                for row in current:
                    cid = row["card_id"]
                    if cid not in results:
                        continue
                    result, to_turn, observed = results[cid]
                    if cid in held_now or row.get(READ_BY_COLUMN) == BY_HAND:
                        dropped_read.add(cid)
                        if cid in shared_now:
                            saw_shared = True
                        continue
                    if result is not None and (pair_flagged(row) or not identify_media.sources_intact(library, row)):
                        if cid in read:
                            dropped_read.add(cid)
                            new_changed_media.add(cid)
                            new_unread.append(restore)
                        continue
                    still_valid, expected_by_path = identify_media.check_observed(library, row, observed)
                    if not still_valid:
                        dropped_read.add(cid)
                        continue
                    candidate_result = result
                    candidate_turn = to_turn or {}
                    if candidate_result and keeps(row, candidate_result):
                        continue   # (it may have been read on the phone meanwhile)
                    if candidate_result and (candidate_result.get("read_source") == "reader" or row.get("card_code")):
                        # Reconcile before rotating. A list can supply a maker or sport, but a different
                        # printed name or number is a physical check, even if the raw code looked complete.
                        listed = sets.as_listed(row | candidate_result, checklist, of_loads.get(load_key(row)))
                        if (candidate_result.get("read_source") == "reader"
                                or listed.get("card_code") == row["card_code"]):
                            candidate_result = candidate_result | listed
                        if match_evidence.weaker_read(row, candidate_result):
                            continue
                        if match_evidence.pair_hold(candidate_result):
                            candidate_turn = {}
                    if candidate_result:
                        applied[cid] = candidate_result
                    turn = _as_read(library, row, candidate_turn)
                    if turn:
                        turns[cid] = turn
                        turn_seen[cid] = {col: candidate_turn[col][1] for col in turn}
                        images |= activity.image_paths([row], [column.removesuffix("_file") for column in turn])
                    if cid in applied or cid in turns:
                        expected_media[cid] = expected_by_path
                        if observed is not None:
                            for orig_rel, ostate, odigest in observed.originals:
                                expected_originals[orig_rel] = (ostate, odigest)

                # The recovery journal itself commits before any rotation. A peer
                # can change during that write, before we begin remeasurement.
                by_id_now = {r["card_id"]: r for r in current}
                scopes = set(expected_media)
                for cid in expected_media:
                    if cur_row := by_id_now.get(cid):
                        scopes.update(identity_review.reader_scope(current, cur_row))
                related = duplicates.linked_owners(current, scopes) - set(expected_media)
                linked = [r for r in current if r["card_id"] in related]
                linked_versions = activity.image_versions(library, linked)
                linked_files = reader_images.snapshot_files(library, current, related)
                # Image versions cover the pages themselves. Check their
                # load receipts separately, before writing any recovery data.
                archives = tuple(r.copy() for r in linked if app_cards.intact_sources(library, r))
                with activity.media(library, images, keep=False, editing=current) as saved:
                    updated = add_to(
                        columns, current, applied, turns, turn_seen, expected_media, expected_originals,
                        linked_versions, linked_files, archives,
                        saved, immutable, changed_media | new_changed_media, mirror, last,
                    )
                read.difference_update(dropped_read)
                changed_media.update(new_changed_media)
                unread.extend(new_unread)
                if saw_shared and not announced_shared:
                    say(activity.SHARED_SCAN)
                    announced_shared = True
                return updated

        for attempt in range(_SAVE_ATTEMPTS):
            try:
                return add()
            except catalogue.CatalogueChanged:   # a spreadsheet saved cards.csv meanwhile: this goes on top of that
                if attempt + 1 == _SAVE_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")

    def add_to(
        columns: list[str],
        current: list[dict],
        applied: dict[str, dict],
        turns: dict[str, dict[str, int]],
        turn_seen: dict[str, dict[str, str]],
        expected_media: dict[str, dict[str, tuple[str, str]]],
        expected_originals: dict[str, tuple[str, str]],
        linked_versions: dict[str, str],
        linked_files: dict[str, tuple[str, str]],
        archives: tuple[dict, ...],
        saved: dict[str, str],
        immutable: set[str],
        changed_media_now: set[str],
        mirror: str,
        last: bool,
    ) -> list[dict]:
        """What ``save`` does under the library's lock, with ``turns``: how far to turn which images of which cards."""
        before = [dict(row) for row in current]
        approvals = app_cards.approved_turns(library, current, set(turns))
        shared_before = activity.shared_images(library, current)
        to_measure: set[str] = set()
        turned_digests: dict[str, str] = {}
        for row in current:
            cid = row["card_id"]
            if (cid in changed_media_now and cid not in immutable and row.get(READ_BY_COLUMN) != BY_HAND
                    and not row.get("identify_note")
                    and not any(row.get(k) for k in (*CODE_FIELDS, READ_BY_COLUMN))
                    and not identify_media.sources_intact(library, row)):
                row["identify_note"] = restore
            result = applied.get(cid)
            if result:
                conflict = match_evidence.pair_hold(result)
                if not conflict and (warning := sets.product_warning(row | result, checklist)):
                    result = result | {"card_code": "", "identify_note": warning}
                if conflict or prices.quote_identity(row | result) != prices.quote_identity(row):
                    prices.forget_prices(row)
                if conflict and duplicates.pending(row):
                    duplicates.hold(row, conflict)
                row.update(result)
                row[ALERT_COLUMN] = alert(row)
            if cid in turns:
                page_history.remember(library, row)
                try:
                    for column, rotation in turns[cid].items():
                        side = column.removesuffix("_file")
                        scanner_evidence.require_crop(library, row, side)
                        rel = row[column]
                        if kept_rel := identify_media.kept_original_rel(rel):
                            exp_kept = expected_media[cid].get(kept_rel)
                            saved_kept = saved.get(kept_rel)
                            expected_saved = ("ok", saved_kept) if saved_kept else ("missing", "")
                            if kept_rel not in saved or exp_kept != expected_saved:
                                raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                        digest, original, kept = reader_images.turn_verified(
                            library, rel, rotation, turn_seen[cid][column], saved, current, cid,
                        )
                        turned_digests[rel] = digest
                        turned_digests[original] = kept
                        scanner_evidence.record_crop(library, row, side)
                except (OSError, scanner_evidence.CaptureError) as error:
                    raise IdentifyError(f"An image of {cid} could not be turned ({error})") from error
                if row.get(reader_images.MEDIA):
                    reader_images.bind(library, row)
                # As with device and manual turns, distinguish these verified
                # replacements from edits made outside the catalogue.
                row["image_revision"] = uuid.uuid4().hex
                # The old prediction referred to different image bytes. Remeasure with
                # the same feed-edge check and linked scans as a manual rotation.
                grader.clear_grade_from_row(row)
                if is_cut_off(row) or any(row.get(key) for key in app_cards.MEASURE_COLUMNS):
                    to_measure.add(cid)
        if last:
            for row in current:
                if row["card_id"] not in immutable:
                    row[ALERT_COLUMN] = alert(row)
        working = [row.copy() if row["card_id"] in immutable else row for row in current]
        detached = duplicates.mark_same_codes(working) - immutable
        to_measure.update(app_cards.reconcile_measurement_groups(library, before, current, detached))
        # A new identity can detach a scan or change which peer measurements
        # are used. Include both groupings, even when a peer was not a read target.
        measured = identity_review.measured_targets(current, to_measure, shared_before)
        updates = set(turns) | set(applied) | to_measure
        by_id_cur = {row["card_id"]: row for row in current}
        scopes = set(updates)
        for cid in updates:
            if cur_row := by_id_cur.get(cid):
                scopes.update(identity_review.reader_scope(current, cur_row))
        affected = duplicates.linked_owners(before, scopes)
        affected.update(duplicates.linked_owners(current, scopes | measured))
        peers = [row for row in current if row["card_id"] in affected and row["card_id"] not in expected_media]
        archives += tuple(r.copy() for r in peers if r["card_id"] not in linked_versions
                          and app_cards.intact_sources(library, r))
        peer_photos = activity.image_versions(library, peers)
        if any(peer_photos.get(cid) != digest for cid, digest in linked_versions.items()):
            raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
        reader_images.verify_files(library, linked_files)
        extra_peer_ids = {r["card_id"] for r in peers} - set(linked_versions)
        peer_files = linked_files | reader_images.snapshot_files(library, current, extra_peer_ids)
        if to_measure:
            keep = {old["card_id"] for old, new in zip(before, current, strict=True)
                    if old["card_id"] in to_measure and old["card_id"] not in turns and duplicates.original(old)
                    and measurement_review.independent_review(library, old, new)}
            app_cards.remeasure_groups(library, current, to_measure, turned_groups=approvals,
                                       preserve=keep, prior=before, altered=turns)

        def filled(row: dict) -> dict:
            return {column: value for column, value in row.items() if value}
        changed_ids = {row["card_id"] for row, old in zip(current, before, strict=True) if filled(row) != filled(old)}
        if turns or changed_ids:
            added = [*IDENTITY_COLUMNS, ALERT_COLUMN, duplicates.SAME_AS_COLUMN, duplicates.DUPLICATE_COLUMN]
            if turns:
                added.append("image_revision")
            if to_measure:
                added.extend(app_cards.MEASURE_COLUMNS)
            columns = columns + [column for column in added if column not in columns]
            touched = changed_ids | set(turns) | set(applied)
            by_id = {row["card_id"]: row for row in current}
            touched_scopes = set(touched)
            for cid in touched:
                if cur_row := by_id.get(cid):
                    touched_scopes.update(identity_review.reader_scope(current, cur_row))
            guarded = duplicates.linked_owners(before, touched_scopes)
            guarded.update(duplicates.linked_owners(current, touched_scopes | measured))
            base_guard = identity_review.commit_guard(
                library, current, guarded, edited=saved, files=peer_files, intact=archives,
            )

            def verify_commit() -> None:
                if catalogue.mirror_revision(catalogue_path) != mirror:
                    raise catalogue.CatalogueChanged(
                        f"{CATALOGUE_FILE} was changed by another program in the meantime. "
                        "This change was not saved: try again"
                    )
                if base_guard is not None:
                    base_guard()
                if activity.image_versions(library, peers) != peer_photos:
                    raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                linked_groups = duplicates.copy_groups(current)
                linked_touched = guarded & set(linked_groups)
                if linked_touched and identity_review.broken_reader_groups(library, current, linked_touched):
                    raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                reader_images.verify_files(library, {rel: ("file", digest) for rel, digest in turned_digests.items()})
                if expected_originals:
                    reader_images.verify_files(library, expected_originals)
                for cid, expected_by_path in expected_media.items():
                    row = by_id[cid]
                    if not identify_media.sources_intact(library, row):
                        raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                    if duplicates.pending(row):
                        if not identity_review._pending_target_valid(row, current):
                            raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                        if target_id := (row.get("rescan_target") or "").strip():
                            identity_review.check_reader_positions(library, current, row)
                            if issue := identity_review.reader_group_issue(library, current, row):
                                raise ApiError(issue, HTTPStatus.CONFLICT)
                            if identity_review.broken_reader_groups(library, current, {target_id}):
                                raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)
                    for rel, (exp_state, exp_digest) in expected_by_path.items():
                        if rel in turned_digests:
                            continue
                        state, digest = identify_media.file_state(library, rel)
                        if state == "invalid":
                            raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
                        if (state, digest) != (exp_state, exp_digest):
                            raise ApiError(reader_images._CHANGED, HTTPStatus.CONFLICT)

                # A peer's original can be restored during recognition or even
                # during publication. Recompute the load using the full index.
                if identify_media.disputed_pages(library, current) - immutable:
                    raise catalogue.CatalogueChanged("Scan pairing changed during identification. Review both sides.")

            def finalize(db) -> None:
                measurement_review.update_requests(library, db, before, current)
                if turns:
                    db.execute("DELETE FROM image_recovery")

            catalogue.commit_review(library, finalize, (columns, current), before_commit=verify_commit)
        return current

    if workers is None:
        workers = DEFAULT_WORKERS * max(1, len(_servers(url)))
    read: set[str] = set()
    unread: list[str] = []
    pending: dict[str, tuple[dict | None, dict, identify_media.Observed | None]] = {}
    in_a_row = 0
    # set to end the run early: the cards that are being read are finished, the others are passed over
    ending = threading.Event()
    # what went wrong with a card other than a server that did not answer: it ends the run, once what
    # the other cards gave has been saved
    failure: Exception | None = None

    def read_card_of(
        row: dict, guess: tuple[int, int] | None
    ) -> tuple[object, dict, str, identify_media.Observed | None] | None:
        if ending.is_set():
            return None
        if not identify_media.sources_intact(library, row):
            return None, {}, restore, None
        observed = identify_media.observe_card(library, row)
        if observed is None:
            return _SKIPPED_MEDIA, {}, "", None
        decoded = identify_media.Decoded()
        try:
            result, to_turn, problem = _identify_row(
                row, library, url, model, back_rotation, turn_images,
                likely=guess, verified=verified, found=ways, decoded=decoded,
            )
        except identify_media.UnsafeMedia:
            return _SKIPPED_MEDIA, {}, "", None
        if decoded.digests:
            observed = observed.with_seen(decoded.before_seq, decoded.digests, decoded.after_seq)
        return result, to_turn, problem, observed

    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    aborted = False
    try:
        for rows_of_step in (first, later):
            if ending.is_set():
                break
            cards = {pool.submit(read_card_of, row, likely(row) if rows_of_step is later else None): row
                     for row in rows_of_step}
            for card in as_completed(cards):
                try:
                    outcome = card.result()
                except Exception as error:   # noqa: BLE001 - whatever it is, the cards that were read are kept
                    failure = failure or error
                    ending.set()
                    continue
                if outcome is None:
                    continue
                result, to_turn, problem, observed = outcome
                if result is _SKIPPED_MEDIA:
                    if not announced_shared:
                        say(activity.SHARED_SCAN)
                        announced_shared = True
                    progress(len(read) + len(unread), len(todo))
                    continue
                card_id = cards[card]["card_id"]
                if result is not None and keeps(cards[card], result):
                    # (A card of which nothing was read counts as one that could not be read)
                    anything = any(result.get(field) for field in CODE_FIELDS)
                    result, to_turn, problem = {} if anything else None, {}, result["identify_note"]
                if result is None:
                    unread.append(problem)
                    if problem == restore:
                        changed_media.add(card_id)
                    else:
                        in_a_row += 1
                else:
                    read.add(card_id)
                    in_a_row = 0
                if result is not None or to_turn:
                    pending[card_id] = (result, to_turn, observed)
                progress(len(read) + len(unread), len(todo))
                if len(pending) >= SAVE_EVERY:
                    batch_pending, pending = pending, {}
                    save(batch_pending)
                    say(f"{len(read)} of {len(todo)} cards read")
                if in_a_row >= MAX_UNREAD_IN_A_ROW or stop():
                    ending.set()
    except BaseException:
        aborted = True
        raise
    finally:
        ending.set()
        pool.shutdown(wait=True)
        if not aborted:
            current = save(pending, last=True)
    if failure is not None:
        raise failure

    alerts = [row for row in current if row.get(ALERT_COLUMN) and (batch is None or row["batch"] == batch)]
    if unread:
        problem = f"{len(unread)} card(s) could not be read: {unread[-1]}"
        if not read and len(changed_media) == len(unread):
            raise IdentifyError(problem)
        if in_a_row >= MAX_UNREAD_IN_A_ROW or not read:
            raise IdentifyError(
                f"{problem}. " + (f"{len(read)} card(s) were read before that and are saved. " if read else "")
                + "Start the model server, or point --url at it, and run Identify again: it goes on where it stopped.")
        say(f"{problem}. They are left for the next run.")
    return [row for row in current if row["card_id"] in read], alerts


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

    from card_grading.app_settings import ApiError

    try:
        rows, alerts = identify_library(args.library, args.url, args.model, args.batch, args.redo, args.workers,
                                        args.back_rotation, not args.keep_images,
                                        say=lambda line: print(line, flush=True))
    except (IdentifyError, OSError, ApiError) as error:
        raise SystemExit(str(error)) from error

    if not rows:
        print("No cards left to identify (use --redo to identify cards again)")
    else:
        to_review = [row for row in rows if not row["card_code"]]
        print(f"{len(rows) - len(to_review)} of {len(rows)} card(s) identified, "
              f"for example {next((row['card_code'] for row in rows if row['card_code']), 'none')}")
        if to_review:
            print(f"{len(to_review)} need a look in the catalogue, "
                  f"for example {to_review[0]['card_id']}: {to_review[0]['identify_note']}")

    new = {row["card_id"] for row in rows}
    for row in alerts:
        print(f"ALERT{'' if row['card_id'] in new else ' (seen before)'}: {row['card_id']}  "
              f"{row['card_code'] or row['player']}  -  {row[ALERT_COLUMN]}")
    print(f"{len(alerts)} card(s) on the watchlist ({args.library / WATCHLIST_FILE})")


if __name__ == "__main__":
    main()
