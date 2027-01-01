"""One local Apple Vision process per requested job. No reader discovery or network fallback."""

from __future__ import annotations

import base64
import json
import os
import selectors
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

from card_grading.app_settings import ApiError, Job

MAX_IMAGE = 23 * 1024 * 1024  # Both base64 images plus framing must fit in a 64 MiB message.
MAX_REPLY = 64 * 1024
TIMEOUT = 100.0  # The first Vision invocation can be substantially slower than subsequent reads.
BAD_REPLY = "The Mac reader did not return a complete result for this pair. Check the remaining cards."


class Stopped(Exception):
    """Stop can arrive during guide setup, a pipe write, or a Vision request."""


def installed() -> Path:
    helper = Path(__file__).resolve().parents[2] / "apple" / ".build" / "release" / "CardAtlasReader"
    if sys.platform != "darwin" or not helper.is_file() or not os.access(helper, os.X_OK):
        raise ApiError("Build the CardAtlasReader release product on this Mac before enabling the Mac reader.")
    return helper


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated reply field")
    return result


class Reader:
    def __init__(self, process: subprocess.Popen, job: Job):
        self.job = job
        self.source = process.stdout.fileno()
        self.sink = process.stdin.fileno()
        for fd in (self.source, self.sink):
            os.set_blocking(fd, False)

    def _exchange(self, *blocks: bytes) -> dict:
        try:
            return self._message(*blocks)
        except OSError as error:
            if self.job.stop.is_set():
                raise Stopped from error
            raise ApiError("The Mac reader connection closed. Check the remaining cards.") from error

    def _message(self, *blocks: bytes) -> dict:
        deadline = time.monotonic() + TIMEOUT
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            def wait():
                while True:
                    if self.job.stop.is_set():
                        raise Stopped
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ApiError("The Mac reader timed out. Check the remaining cards before trying again.")
                    if selector.select(min(remaining, .2)):
                        return

            selector.register(self.sink, selectors.EVENT_WRITE)
            for block in (*blocks, b"\n"):
                pending = memoryview(block)
                while pending:
                    wait()
                    try:
                        n = os.write(self.sink, pending[:65536])
                    except BlockingIOError:
                        continue
                    if not n:
                        raise ApiError(BAD_REPLY)
                    pending = pending[n:]
            selector.unregister(self.sink)
            selector.register(self.source, selectors.EVENT_READ)
            while True:
                wait()
                try:
                    chunk = os.read(self.source, 8192)
                except BlockingIOError:
                    continue
                if not chunk or len(data) + len(chunk) > MAX_REPLY:
                    raise ApiError(BAD_REPLY)
                data.extend(chunk)
                if b"\n" in chunk:
                    break
        if not data.endswith(b"\n") or data.count(b"\n") != 1:
            raise ApiError(BAD_REPLY)
        try:
            reply = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        except (ValueError, RecursionError) as error:
            raise ApiError(BAD_REPLY) from error
        if not isinstance(reply, dict):
            raise ApiError(BAD_REPLY)
        return reply

    def load(self, guide: bytes):
        if len(guide) + 32 > 256 << 20 or b"\n" in guide:
            raise ApiError("The set lists could not be loaded by the Mac reader.")
        ready = self._exchange(b'{"version":1,"guide":', guide, b"}")
        if (ready.keys() != {"version", "ready"} or type(ready["version"]) is not int
                or ready["version"] != 1 or ready["ready"] is not True):
            raise ApiError("The Mac reader could not open the set lists. Check its build and the local guide.")

    def read(self, front: bytes, back: bytes) -> tuple[str, dict | None]:
        token = uuid.uuid4().hex
        if not all(0 < len(blob) <= MAX_IMAGE for blob in (front, back)):
            raise ApiError("One image is empty or too large for the Mac reader.")
        reply = self._exchange(b'{"id":"' + token.encode() + b'","front":"', base64.b64encode(front),
                               b'","back":"', base64.b64encode(back), b'"}')
        if reply.get("id") != token:
            raise ApiError(BAD_REPLY)
        decision = reply.get("decision")
        if decision in ("unreadable", "error") and reply.keys() == {"id", "decision"}:
            return decision, None
        checked = "verified_number" in reply
        number = reply.pop("verified_number", None)
        if (decision not in ("review", "identify", "dispute") or reply.keys() != {"id", "decision", "payload"}
                or not isinstance(reply["payload"], dict) or "verified_number" in reply["payload"]):
            raise ApiError(BAD_REPLY)
        if checked:
            reading = reply["payload"].get("reading")
            proof = reading.get("evidence") if isinstance(reading, dict) else None
            size_review = (decision == "review" and isinstance(proof, dict) and proof.get("twin") is True
                           and proof.get("sure") is True and proof.get("warning") == "")
            if ((decision != "identify" and not size_review) or not isinstance(number, str) or not number.isascii()
                    or not number.isdigit() or len(number) > 3):
                raise ApiError(BAD_REPLY)
            # This evidence belongs to the local process only. It never comes from a device payload.
            return decision, reply["payload"] | {"verified_number": number}
        return decision, reply["payload"]


@contextmanager
def session(executable: Path, job: Job, guide: bytes):
    if job.stop.is_set():
        raise Stopped
    try:
        process = subprocess.Popen([str(executable), "--stdio-v1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0)
    except OSError as error:
        raise ApiError("The Mac reader could not start. Check the local release build.") from error
    try:
        job.process = process
        try:
            reader = Reader(process, job)
        except OSError as error:
            raise ApiError("The Mac reader connection did not open.") from error
        reader.load(guide)
        yield reader
    finally:
        job.process = None
        for stream in (process.stdin, process.stdout):
            with suppress(OSError):
                stream.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
