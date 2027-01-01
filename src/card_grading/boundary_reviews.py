"""Human reference marks in original image coordinates, separate from the catalogue and grades."""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import uuid
from http import HTTPStatus
from pathlib import Path

from card_grading.app_settings import ApiError, _safe_card_id

CORNERS = ("tl", "tr", "bl", "br")


def _labels(data: dict, width: int, height: int) -> dict:
    """Omitted means unreviewed. Null explicitly means there is no visible tip to locate."""
    if not isinstance(data, dict) or data.keys() - set(CORNERS):
        raise ApiError("Choose only the four named corners")
    labels = {}
    for name, xy in data.items():
        if xy is None:
            labels[name] = None
            continue
        if (not isinstance(xy, list) or len(xy) != 2
                or not all(type(n) in (int, float) and 0 <= n <= max(width, height) for n in xy)):
            raise ApiError("Each visible corner needs two finite image coordinates")
        x, y = (round(n, 2) for n in xy)
        if not (0 <= (width - x if name[1] == "r" else x) < width / 2
                and 0 <= (height - y if name[0] == "b" else y) < height / 2):
            raise ApiError(f"Place the {name.upper()} mark inside its own corner of the scan")
        labels[name] = [x, y]
    return labels


def _path(library: Path, card_id: str, side: str, digest: str) -> Path:
    folder = library.resolve() / "boundary-reviews"
    if side not in ("front", "back") or len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest):
        raise ApiError("Invalid scan reference")
    path = folder / f"{_safe_card_id(card_id)}-{side}-{digest}.json"
    if folder.is_symlink() or path.is_symlink():
        raise ApiError("Review files cannot be links")
    return path


def load(library: Path, card_id: str, side: str, digest: str, size: tuple[int, int]) -> dict | None:
    path = _path(library, card_id, side, digest)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise ApiError("The saved review could not be read", HTTPStatus.CONFLICT) from exc
    if (not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("revision"), str)
            or "labels" not in data):
        raise ApiError("The saved review has an invalid format", HTTPStatus.CONFLICT)
    if tuple(data.get(k) for k in ("card_id", "side", "image_sha256", "width", "height")) != (
            card_id, side, digest, *size):
        raise ApiError("This review does not match the scan", HTTPStatus.CONFLICT)
    data["labels"] = _labels(data["labels"], *size)
    return data


def save(library: Path, card_id: str, side: str, source: bytes, size: tuple[int, int], body: dict, *,
         before_save=None) -> dict:
    """Caller holds the same library lock used for rotations, swaps and catalogue edits."""
    if set(body) != {"side", "image_sha256", "revision", "labels"}:
        raise ApiError("Expected the scan, revision and reviewed corners")
    digest = hashlib.sha256(source).hexdigest()
    if digest != body["image_sha256"]:
        raise ApiError("The scan changed. Reopen the workbench before marking it.", HTTPStatus.CONFLICT)
    old = load(library, card_id, side, digest, size)
    if body["revision"] != (old["revision"] if old else None):
        raise ApiError("Another review was saved. Reopen the workbench to see it.", HTTPStatus.CONFLICT)
    result = {"schema": 1, "card_id": card_id, "side": side, "image_sha256": digest,
              "width": size[0], "height": size[1], "labels": _labels(body["labels"], *size),
              "revision": uuid.uuid4().hex, "saved_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    path = _path(library, card_id, side, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix("." + result["revision"] + ".tmp")
    try:
        pending.write_text(json.dumps(result, indent=2, allow_nan=False))
        if before_save is not None:
            before_save()
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return result


def compare(review: dict, inspection: dict) -> dict:
    """Only score explicitly reviewed corners. Distances are in native pixels."""
    errors = {}
    missed, extra = [], []
    for code, label in review["labels"].items():
        found = inspection["corners"][code]["point"]
        if label is None and found is not None:
            extra.append(code)
        elif label is not None and found is None:
            missed.append(code)
        elif label is not None:
            errors[code] = round(math.dist(label, found), 2)
    return {"missed": missed, "unexpected": extra, "distance_px": errors}
