"""Hold a Mac read to its two original inputs until the library commit finishes."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path

from card_grading import activity, capture, scanner_evidence
from card_grading.app_settings import ApiError

_CHANGED = "The saved pair changed during reading. Check both images in Identification."
MEDIA = "read_media_sha256"
REVIEW = "The images for this reading changed. Restore the original pair or correct the card in Scan repair."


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
        if not scanner_evidence.matches(path, self.expected[name]):
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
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
