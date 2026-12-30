"""Hold a Mac read to its two original inputs until the library commit finishes."""

from __future__ import annotations

import hashlib
import io
import json
import stat
from collections.abc import Callable
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path

import cv2
from PIL import Image

from card_grading import activity, capture, scanner_evidence
from card_grading.app_settings import ApiError

_CHANGED = "The saved pair changed during reading. Check both images in Identification."
MEDIA = "read_media_sha256"
REVIEW = "The images for this reading changed. Restore the original pair or correct the card in Scan repair."


@lru_cache(maxsize=2048)
def _prior_pair(root: Path, files: tuple, stamps: tuple) -> str:
    """Keep a verdict, never decoded images. File stamps invalidate the cache after replacement."""
    from card_grading import local_reader, match_evidence

    row = {side + "_file": path for side, (path, _) in zip(("front", "back"), files, strict=True)}
    images = local_reader._files(root, row)
    if any(expected and hashlib.sha256(data).hexdigest() != expected
           for data, (_, expected) in zip(images, files, strict=True)):
        return REVIEW
    return match_evidence.REPEATED_FACE if local_reader._repeated(*images, saved=True) else ""


def managed_pair(row: dict) -> bool:
    """External clients return labels for working pictures stored under images/."""
    return all(isinstance(name, str) and name.startswith("images/")
               for name in (row.get("front_file"), row.get("back_file")))


def previous_pair_issue(library: Path, row: dict) -> str:
    """Older device reads can predate both the full-panel check and scanner receipts.

    Reconsider the actual pair, never other copies with the same printed identity.
    A negative test cannot identify a card or authorize a rescan link.
    """
    if row.get("read_source") != "device" or row.get("read_by") == "hand" or not row.get("card_code"):
        return ""
    return working_pair_issue(library, row)


def working_pair_issue(library: Path, row: dict) -> str:
    """A text confirmation cannot establish a second face when the pixels contradict it."""
    if not managed_pair(row):
        return ""
    from card_grading import app_cards

    try:
        root = library.resolve()
        files = tuple((row[side + "_file"], row.get(side + "_crop_sha256") or "") for side in ("front", "back"))
        if not app_cards.intact_sources(root, row):
            return REVIEW
        stamps = tuple(scanner_evidence.file_stamp(root / path) for path, _ in files)
        answer = _prior_pair(root, files, stamps)
        if stamps == tuple(scanner_evidence.file_stamp(root / path) for path, _ in files):
            return answer
    except (ApiError, Image.DecompressionBombError, KeyError, OSError, RuntimeError, TypeError, ValueError, cv2.error):
        pass
    return REVIEW


def device_pair(library: Path, row: dict) -> tuple[ReadPair, bool]:
    """Tie a returned reading to the current pair. This is not proof of what a remote reader saw."""
    from card_grading import local_reader

    try:
        images = local_reader._files(library, row)
        observed = ReadPair(library, row, images, lambda: None)
        repeated = local_reader._repeated(*images, saved=True)
        observed.check()
        return observed, repeated
    except (Image.DecompressionBombError, OSError, RuntimeError, TypeError, ValueError, cv2.error) as exc:
        raise ApiError(REVIEW, HTTPStatus.CONFLICT) from exc


def _media_key(library: Path, row: dict) -> str:
    """Identify the ordered working pair and any unturned copies kept by the image journal."""
    try:
        root = library.resolve()
        parts = [row["card_id"]]
        for side in ("front", "back"):
            relative = Path(row[side + "_file"])
            if not relative.is_relative_to("images") or ".." in relative.parts:
                return ""
            parts.extend((str(relative), row.get(side + "_original") or "", row.get(side + "_input_sha256") or ""))
            kept = Path(capture.ORIGINALS_DIR) / relative.relative_to("images")
            for name in (relative, kept):
                path = root / name
                if path.resolve() != path:
                    return ""
                stamp = scanner_evidence.file_stamp(path)
                if not stamp:
                    if name != kept or path.exists():
                        return ""
                    parts.append("")
                    continue
                digest = scanner_evidence._digest_at(path, stamp)
                if not digest or stamp != scanner_evidence.file_stamp(path):
                    return ""
                parts.append(digest)
        return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()
    except (KeyError, RuntimeError, TypeError, ValueError, OSError):
        return ""


def current(library: Path, row: dict) -> bool:
    return not row.get(MEDIA) or row[MEDIA] == _media_key(library, row)


def bind(library: Path, row: dict) -> None:
    """Call only on a witnessed read or an intentional turn of a verified pair."""
    if not (key := _media_key(library, row)):
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    row[MEDIA] = key


class ReadPair:
    """Use the observed bytes for rotation and verify both files inside the write transaction."""

    def __init__(self, library: Path, row: dict, images: tuple[bytes, bytes], checking: Callable[[], None]):
        self.root = library.resolve()
        self.check_source = checking
        self.scanned = row.copy()
        self.applied = None
        self.inputs = {row[f"{side}_file"]: data for side, data in zip(("front", "back"), images, strict=True)}
        self.expected = {name: hashlib.sha256(data).hexdigest() for name, data in self.inputs.items()}
        self.check()

    def check(self) -> None:
        for name, digest in self.expected.items():
            path = self.root / name
            if (not path.is_relative_to(self.root / ("images" if name in self.inputs else "originals"))
                    or path.resolve() != path or not scanner_evidence.matches(path, digest)):
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)

    def will_turn(self, saved: dict[str, str], rotations: dict, row: dict) -> None:
        """The image journal must own the expected version of each path we are going to change."""
        self.check()
        for side in rotations:
            name = row.get(side + "_file")
            if name not in self.inputs or saved.get(name) != self.expected[name]:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            original = str(Path("originals") / Path(name).relative_to("images"))
            if original not in saved:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            self.expected[original] = saved[original] or self.expected[name]

    def turn(self, name: str, degrees: int) -> None:
        """Never read an unrelated replacement as the input to a rotation."""
        source = io.BytesIO(self.inputs[name])
        target = io.BytesIO()
        capture.render_turn(source, target, degrees)
        data = target.getvalue()
        path = self.root / name
        try:
            info = path.lstat()
        except OSError as exc:
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT) from exc
        if (stat.S_ISLNK(info.st_mode) or path.resolve() != path
                or not scanner_evidence.matches(path, self.expected[name])):
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        if info.st_nlink > 1:
            raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
        activity.write_image(path, data)
        self.expected[name] = hashlib.sha256(data).hexdigest()

    def committed_images(self, _db, _event_id: str) -> None:
        """Raising here also rolls back labels, prices, activity and the media journal."""
        self.recheck()

    def record(self, row: dict) -> None:
        self.check()
        bind(self.root, row)
        self.applied = row.copy()

    def recheck(self) -> None:
        """Check again after SQLite prepares all rows, immediately before commit."""
        from card_grading.app_cards import intact_originals

        self.check()
        if not intact_originals(self.root, self.scanned) or (self.applied and not current(self.root, self.applied)):
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        self.check_source()
