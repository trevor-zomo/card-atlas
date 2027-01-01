"""Keep reader results bound to the original inputs through catalogue commit."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
from collections.abc import Callable
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path

import cv2
from PIL import Image

from card_grading import activity, capture, page_identity, scanner_evidence
from card_grading.app_settings import ApiError

_CHANGED = "The saved pair changed during reading. Check both images in Identification."
MEDIA = "read_media_sha256"
REVIEW = "The images for this reading changed. Restore the original pair or correct the card in Scan repair."


def file_state(root: Path, rel: str) -> tuple[str, str]:
    """Hash a regular library file directly without following symlinks or using stat caches."""
    if not rel:
        return "empty", ""
    try:
        raw = Path(rel)
        if raw.is_absolute():
            if not raw.is_relative_to(root):
                return "outside", ""
            raw = raw.relative_to(root)
        if not raw.parts or ".." in raw.parts:
            return "invalid", ""
        path = root / raw
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return "symlink", ""
        if path.resolve() != path:
            return "redirect", ""
        if not stat.S_ISREG(info.st_mode):
            return "other", ""
        if info.st_nlink > 1:
            return "shared", ""
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            finfo = os.fstat(stream.fileno())
            if (finfo.st_dev, finfo.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISREG(finfo.st_mode):
                return "changed", ""
            for chunk in iter(lambda: stream.read(1024 * 512), b""):
                digest.update(chunk)
            end = os.fstat(stream.fileno())
            if (end.st_nlink != 1 or end.st_ctime_ns != info.st_ctime_ns or end.st_size != info.st_size
                    or not os.path.samestat(end, path.lstat())):
                return "changed", ""
        return "file", digest.hexdigest()
    except FileNotFoundError:
        return "missing", ""
    except (OSError, RuntimeError, ValueError):
        return "error", ""


def usable_kept_original(root: Path, rel: str, state: str) -> bool:
    """A first turn may have no backup yet. A saved one must still decode as one image."""
    return state == "missing" or (state == "file" and bool(page_identity.pixels(root / rel)))


def _row_media_paths(row: dict) -> list[str]:
    """Every working face, explicit original, and implicit kept original referenced by ``row``."""
    paths: list[str] = []
    for side in ("front", "back"):
        if rel := (row.get(side + "_file") or ""):
            paths.append(rel)
            name = Path(rel)
            if (not name.is_absolute() and ".." not in name.parts
                    and name.parts and name.parts[0].casefold() == "images"):
                paths.append(str(Path(capture.ORIGINALS_DIR, *name.parts[1:])))
        if orig := (row.get(side + "_original") or ""):
            paths.append(orig)
    return paths


def snapshot_files(library: Path, rows: list[dict], card_ids: set[str]) -> dict[str, tuple[str, str]]:
    """Capture exact content state for every media file of ``card_ids``."""
    if not card_ids:
        return {}
    root = library.resolve()
    snapshot: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row.get("card_id") not in card_ids:
            continue
        for rel in _row_media_paths(row):
            if rel not in snapshot:
                snapshot[rel] = file_state(root, rel)
    return snapshot


def files_match(library: Path, expected: dict[str, tuple[str, str]]) -> bool:
    root = library.resolve()
    return all(file_state(root, rel) == state for rel, state in expected.items())


def verify_files(library: Path, expected: dict[str, tuple[str, str]]) -> None:
    if expected and not files_match(library, expected):
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)


def turn_verified(library: Path, rel: str, angle: int, expected_digest: str, saved: dict[str, str],
                   rows: list[dict], card_id: str) -> tuple[str, str, str]:
    """Rotate only the exact pre-analysis bytes, keeping the pre-turn original intact."""
    root = library.resolve()
    path = activity._path(library, rel)
    if not path.is_relative_to(root / "images"):
        raise ApiError("Only images inside the library can be changed.")
    kept_rel = str(Path(capture.ORIGINALS_DIR) / Path(rel).relative_to("images"))
    kept_path = activity._path(library, kept_rel)
    if saved.get(rel) != expected_digest or kept_rel not in saved:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    activity.require_editable(library, [rel, kept_rel], rows, subjects={card_id})
    try:
        info = path.lstat()
    except OSError as exc:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT) from exc
    if stat.S_ISLNK(info.st_mode) or path.resolve() != path or not stat.S_ISREG(info.st_mode):
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    if info.st_nlink > 1:
        raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
    with path.open("rb") as stream:
        finfo = os.fstat(stream.fileno())
        if (finfo.st_dev, finfo.st_ino) != (info.st_dev, info.st_ino):
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        raw = stream.read()
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    expected_kept = saved[kept_rel] or expected_digest
    if not saved[kept_rel]:
        if kept_path.exists() or kept_path.is_symlink():
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        activity.write_image(kept_path, raw)
    elif file_state(root, kept_rel) != ("file", expected_kept):
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    target = io.BytesIO()
    capture.render_turn(io.BytesIO(raw), target, -angle)
    turned = target.getvalue()
    try:
        after_info = path.lstat()
    except OSError as exc:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT) from exc
    if stat.S_ISREG(after_info.st_mode) and after_info.st_nlink > 1:
        raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
    if (stat.S_ISLNK(after_info.st_mode) or path.resolve() != path
            or not stat.S_ISREG(after_info.st_mode) or file_state(root, rel) != ("file", expected_digest)):
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    activity.write_image(path, turned)
    return hashlib.sha256(turned).hexdigest(), kept_rel, expected_kept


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

    def __init__(self, library: Path, row: dict, images: tuple[bytes, bytes], checking: Callable[[], None], *,
                 kept: dict[str, tuple[str, str]] | None = None,
                 originals: dict[str, tuple[str, str]] | None = None):
        self.root = library.resolve()
        self.check_source = checking
        self.scanned = row.copy()
        self.applied = None
        self.inputs = {row[f"{side}_file"]: data for side, data in zip(("front", "back"), images, strict=True)}
        self.expected = {name: hashlib.sha256(data).hexdigest() for name, data in self.inputs.items()}
        self.kept: dict[str, tuple[str, str]] = {}
        self.originals: dict[str, tuple[str, str]] = {}
        for name in self.inputs:
            rel = Path(name)
            if not rel.is_relative_to("images") or ".." in rel.parts:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            orig = str(Path(capture.ORIGINALS_DIR) / rel.relative_to("images"))
            state = kept[orig] if kept is not None and orig in kept else file_state(self.root, orig)
            if not usable_kept_original(self.root, orig, state[0]):
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            self.kept[orig] = state
        for side in ("front", "back"):
            if orig := (row.get(side + "_original") or ""):
                norm = str(Path(orig))
                if norm not in self.kept and norm not in self.expected:
                    self.originals[orig] = (
                        originals[orig] if originals is not None and orig in originals
                        else file_state(self.root, orig)
                    )
        self.check()

    def check(self) -> None:
        for name, digest in self.expected.items():
            path = self.root / name
            if not path.is_relative_to(self.root / "images") or path.resolve() != path:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            current = file_state(self.root, name)
            if current[0] == "shared":
                raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
            if current != ("file", digest):
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        for kept, state in self.kept.items():
            path = self.root / kept
            if not path.is_relative_to(self.root / capture.ORIGINALS_DIR) or file_state(self.root, kept) != state:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        for orig, state in self.originals.items():
            if file_state(self.root, orig) != state:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)

    def will_turn(self, saved: dict[str, str], rotations: dict, row: dict) -> None:
        """The image journal must own the expected version of each path we are going to change."""
        self.check()
        for side in rotations:
            name = row.get(side + "_file")
            if name not in self.inputs or saved.get(name) != self.expected[name]:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            original = str(Path(capture.ORIGINALS_DIR) / Path(name).relative_to("images"))
            if original not in saved:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            expected_before = ("file", saved[original]) if saved[original] else ("missing", "")
            if self.kept.get(original) != expected_before:
                raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
            self.kept[original] = ("file", saved[original] or self.expected[name])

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
        if stat.S_ISLNK(info.st_mode) or path.resolve() != path:
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        if info.st_nlink > 1:
            raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
        if file_state(self.root, name) != ("file", self.expected[name]):
            raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
        kept = str(Path(capture.ORIGINALS_DIR) / Path(name).relative_to("images"))
        if kept in self.kept and file_state(self.root, kept) != self.kept[kept]:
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
