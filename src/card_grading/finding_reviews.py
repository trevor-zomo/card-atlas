"""Reversible collector decisions for a specific scan. Never change research labels or grades."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from http import HTTPStatus
from pathlib import Path

from card_grading.app_settings import ApiError, _safe_card_id

DECISIONS = ("confirmed", "clear", "print", "scan", "wear", "scratch", "crease")


def _path(library: Path, card_id: str, side: str, digest: str) -> Path:
    if side not in ("front", "back") or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ApiError("Invalid scan reference")
    folder = library.resolve() / "finding-reviews"
    path = folder / f"{_safe_card_id(card_id)}-{side}-{digest}.json"
    if folder.is_symlink() or path.is_symlink():
        raise ApiError("Review files cannot be links")
    return path


def load(library: Path, card_id: str, side: str, digest: str) -> dict:
    path = _path(library, card_id, side, digest)
    if not path.exists():
        return {"revision": "", "decisions": {}}
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise ApiError("Could not read the saved findings", HTTPStatus.CONFLICT) from error
    if (not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("revision"), str)
            or (data.get("card_id"), data.get("side"), data.get("image_sha256")) != (card_id, side, digest)
            or not isinstance(data.get("decisions"), dict)
            or any(not re.fullmatch("[0-9a-f]{24}", key) or value not in DECISIONS
                   for key, value in data["decisions"].items())):
        raise ApiError("The saved findings do not match this scan", HTTPStatus.CONFLICT)
    return {"revision": data["revision"], "decisions": data["decisions"]}


def _display(report: dict, record: dict) -> dict:
    """Return decisions keyed by the finding IDs presented in this view."""
    sites = {item["site_id"]: item["id"] for item in report["findings"] if "site_id" in item}
    if not sites:
        return record
    return record | {"decisions": {sites[k]: v for k, v in record["decisions"].items() if k in sites}}


def present(report: dict, record: dict, context: str) -> dict:
    """Bind each selection to the exact comparison without losing saved image annotations."""
    findings = []
    for item in report["findings"]:
        site = item["id"]
        selection = hashlib.sha256(f"{context}:{report['side']}:{site}".encode()).hexdigest()[:24]
        findings.append(item | {"id": selection, "site_id": site})
    view = report | {"findings": findings}
    return view | _display(view, record)


def validate(body: dict) -> None:
    if (body.keys() != {"side", "image_sha256", "revision", "finding_id", "decision"}
            or not all(isinstance(v, str) for v in body.values())
            or body["side"] not in ("front", "back")
            or not re.fullmatch("[0-9a-f]{64}", body["image_sha256"])
            or not re.fullmatch("[0-9a-f]{24}", body["finding_id"])
            or body["decision"] not in ("", *DECISIONS)):
        raise ApiError("Choose a finding on this scan and a valid review decision")


def save(library: Path, card_id: str, digest: str, report: dict, body: dict, *, before_save=None) -> dict:
    """Caller holds the catalogue lock and has re-read the image digest after inspection."""
    side = body["side"]
    if body["image_sha256"] != digest or report["image_sha256"] != digest or report["side"] != side:
        raise ApiError("The scan changed. Reload the findings before reviewing.", HTTPStatus.CONFLICT)
    key, decision = body["finding_id"], body["decision"]
    item = next((entry for entry in report["findings"] if entry["id"] == key), None)
    if item is None:
        raise ApiError("This finding is no longer on the scan. Reload the findings.", HTTPStatus.CONFLICT)
    key = item.get("site_id", key)
    previous = load(library, card_id, side, digest)
    decisions = previous["decisions"]
    if decision == decisions.get(key, ""):
        return _display(report, previous)  # idempotent after a dropped response
    if body["revision"] != previous["revision"]:
        raise ApiError("Another review was saved. Reload the findings to see it.", HTTPStatus.CONFLICT)
    if decision:
        decisions[key] = decision
    else:
        decisions.pop(key, None)
    review = {"revision": uuid.uuid4().hex, "decisions": decisions}
    record = dict(review, schema=1, card_id=card_id, side=side, image_sha256=digest)
    path = _path(library, card_id, side, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.parent / (review["revision"] + ".tmp")
    try:
        pending.write_text(json.dumps(record, allow_nan=False))
        if before_save is not None:
            before_save()
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return _display(report, review)
