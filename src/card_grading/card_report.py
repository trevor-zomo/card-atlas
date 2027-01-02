"""What an FF-680W says about itself in a full check, apart from its serial number.

The codes and their meaning come from Epson's own source, ESCI2Defs.h in epsonscan2. A reading that
the scanner does not send, or sends damaged, is left out. It never becomes zero.
"""

from __future__ import annotations

import re

COUNTERS = {
    "DCNT": "Duplex scans", "SCNT": "One-sided scans", "DCRD": "Duplex card scans", "SCRD": "One-sided card scans",
    # DFUS counts the stops of the ultrasonic sensor. The calibration page sets the sensitivity of that one.
    "JAM ": "Paper jams", "DFUS": "Double feeds", "DFLN": "Double feeds by length",
    "DFSW": "Double feeds by software", "PPRT": "Protection stops", "CLN ": "Cleaning warnings",
    "RKIT": "Roller kit", "PURL": "Pickup roller", "RTRL": "Separation roller", "SPAD": "Separation pad",
}
LEVELS = {"OFF ": "Off", "LOW ": "Low", "MID ": "Medium", "NORM": "Normal", "HIGH": "High"}

# A binary curve or colour table may contain any byte, so its own length says where it ends.
_FIELD = re.compile(r"#(?:(?:GMT|CMX).{4}h([0-9A-Fa-f]{3})|([^#]{3})([^#]*))", re.S)
_ITEM = re.compile(r"(d(?:[0-9]{3}|-[0-9]{2})|i(?:[0-9]{7}|-[0-9]{6})|x[0-9A-Fa-f]{7})|h([0-9A-Fa-f]{3})|.{4}", re.S)


def _items(text: str) -> list[int | str]:
    """The numbers, counted strings and four-letter codes of one field, in order."""
    items, at = [], 0
    while token := _ITEM.match(text, at):
        at = token.end()
        if token[1]:
            items.append(int(token[1][1:], 16 if token[1].startswith("x") else 10))
        elif token[2]:
            size = int(token[2], 16)
            items.append(text[at:at + size].strip("\0 "))
            at += (size + 3) // 4 * 4
        else:
            items.append(token[0])
    return items


def _fields(reply: str) -> list[tuple[str, list[int | str]]]:
    fields, at = [], 0
    while field := _FIELD.search(reply, at):
        at = field.end() + int(field[1] or "0", 16)
        if field[2]:
            fields.append((field[2], _items(field[3])))
    return fields


def _value(fields: list, key: str, name: str = "") -> int | str | None:
    """The first item of a field, or the one behind a name, as in "#ADFJAM x0000003"."""
    for field, items in fields:
        if field == key and (not name or name in items[:-1]):
            return items[items.index(name) + 1 if name else 0] if items else None
    return None


def read(entries: list[dict], serial: str) -> dict:
    """The main facts in plain words, and every reply as the scanner sent it."""
    replies = {"normal": {}, "maintenance": {}}
    part = "normal"
    for entry in entries:
        header, data = entry.get("header", ""), entry.get("data", "")
        name = header[:4].strip()
        if name == "FIN":
            part = "maintenance"  # The check leaves the normal mode once, and then asks again.
        elif name and (data or header[5:12] == "0000000"):  # Announced data that never came is no answer.
            text = header[12:].partition("#---")[0] + data
            replies[part][name] = text.replace(serial, "*" * len(serial)) if serial else text
        elif "missing" in entry:
            replies["missing"] = entry["missing"]

    info, live = (_fields(replies["normal"].get(name, "")) for name in ("INFO", "STAT"))
    limits, values = (_fields(replies["maintenance"].get(name, "")) for name in ("INFO", "RESA"))

    def counted(fields: list) -> dict[str, int]:
        found = {name: _value(fields, "ADF", code) for code, name in COUNTERS.items()}
        return {name: number for name, number in found.items() if type(number) is int and number >= 0}

    glass, cleaning = None, ""
    if "STAT" in replies["normal"]:
        glass = {"DIRT": "Dirt reported", "INVD": "Not checked yet"}.get(
            _value(live, "GLS"), "Detection off" if _value(values, "GLS") == "OFF " else "No dirt reported")
        if _value(live, "GLS") == "DIRT":
            cleaning = "The scanner sees dirt on its glass. Clean it before the next pass."
        elif _value(live, "WRN", "ADF ") == "CLN ":
            cleaning = "The scanner is due for cleaning."
    return {"firmware": _value(info, "VER"), "glass": glass, "cleaning": cleaning,
            "paper_protection": LEVELS.get(_value(values, "ADF", "PRTF")),
            "counters": counted(values), "life_limits": counted(limits), "replies": replies}
