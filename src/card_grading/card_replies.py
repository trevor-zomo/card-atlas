"""Keep what the FF-680W answered during one private pass, apart from its images."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from pathlib import Path

FILE = "replies.jsonl"
ROOM = 16 * 1024 + 3  # The driver's buffer and its note about a reply that did not fit.
KEEP = 1000  # Replies kept at each end of an unusually long log.


class Replies:
    """Reply headers and active settings, word for word and in order.

    The driver never logs pixels or the reply with the serial number. A driver
    from before this log has nothing to hand over, and the pass runs as usual.
    """

    def __init__(self, lib):
        self.started = time.monotonic()
        self.entries: list[dict] = []
        self._take = getattr(lib, "sane_epsonds_card_replies_v1", None)
        if self._take is not None:
            self._take.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._take.restype = ctypes.c_int
            self._records()  # Not from an earlier pass of this process.

    def _records(self) -> list[tuple[bytes, bytes]]:
        if self._take is None:
            return []
        room = ctypes.create_string_buffer(ROOM)
        size = self._take(room, ROOM)
        left = room.raw[:max(0, size)]
        records = []
        while left:
            end = 3 + int.from_bytes(left[1:3], "big")
            records.append((left[:1], left[3:end]))
            left = left[end:]
        return records

    def collect(self, problem: str = "") -> None:
        """Add the replies behind the last driver call, and its result if it did not succeed."""
        ms = round(1000 * (time.monotonic() - self.started), 1)
        new = []
        for kind, data in self._records():
            if kind == b"D" and new:
                new[-1]["data"] = data.decode("latin-1")
            elif kind == b"H":
                new.append({"ms": ms, "header": data.rstrip(b"\0").decode("latin-1")})
            else:
                new.append({"ms": ms, "missing": "A reply did not fit"})
        if problem:
            if not new:
                new.append({"ms": ms})
            new[-1]["result"] = problem
        for entry in new:
            last = self.entries[-1] if self.entries else {}
            # The host asks again until the next image is ready.
            if (entry.keys() == {"ms", "header"} and entry["header"] == last.get("header")
                    and entry["header"][4:12] == "x0000000" and not last.keys() & {"data", "result"}):
                last.update(repeats=last.get("repeats", 0) + 1, last_ms=ms)
            else:
                self.entries.append(entry)
        if len(self.entries) > 3 * KEEP:
            # The settings are at the start and a failure is at the end.
            cut = slice(KEEP, len(self.entries) - KEEP)
            dropped = sum(e.get("omitted", 1) for e in self.entries[cut])
            self.entries[cut] = [{"omitted": dropped}]

    def keep(self, folder: Path, failure: BaseException | None = None) -> None:
        """One reply per line, then the scan's own error. Call only when the scanner is free again.

        A log that cannot be written is reported but never hides that error.
        """
        if not self.entries:
            return
        lines = self.entries + ([{"error": str(failure)}] if failure else [])
        try:
            with (folder / FILE).open("x") as stream:
                stream.writelines(json.dumps(line) + "\n" for line in lines)
        except OSError as error:
            print(f"Could not save the scanner's answers. {error}", file=sys.stderr)
