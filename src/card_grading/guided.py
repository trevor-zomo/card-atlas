"""A shared, resumable walk through a fixed list of physical cards.

The session stores a snapshot of each request and a one-use capture token. Its current
state comes from the actual scans and measurement history, so restarting or switching
clients during a scan or a comparison never consumes the next card.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    capture,
    catalogue,
    cleanup,
    confidence,
    duplicates,
    evidence_checks,
    measurement_review,
    protection,
    rescan_center,
    scan_backing,
    specimens,
)
from card_grading.app_cards import card_view, finest_scans
from card_grading.app_settings import SCAN_LANE, ApiError, load_settings, read_catalogue


def _load(library: Path) -> dict | None:
    rows = catalogue.review_data(library, "SELECT record FROM rescan_session")
    return json.loads(rows[0][0]) if rows else None


def _store(db, session: dict | None) -> None:
    if session is None:
        db.execute("DELETE FROM rescan_session")
    else:
        db.execute("INSERT OR REPLACE INTO rescan_session VALUES (1, ?)", (json.dumps(session),))


def _requests(library: Path, rows: list[dict], selected: list[dict], settings: dict) -> list[dict]:
    finest = finest_scans(rows)
    views = [card_view(row, settings, finest=finest) for row in selected]
    specimens.enrich(library, rows, views, settings)
    items = rescan_center.center(selected, views, measurement_review.queue_records(library), catalogue_rows=rows,
                                 library=library)
    return [item for item in items if item["kind"] == "capture"]


_INTERNAL_REQUEST_FIELDS = ("stamp", "code", "revision", "image", "requested", "binding", "group", "signature")


def _request_matches(library: Path, rows: list[dict], original: dict, request: dict, *,
                     settings: dict | None = None, check_signature: bool = True) -> bool:
    if any(k in request and request[k] != (original.get(column) or "")
           for k, column in (("revision", "measurement_revision"), ("image", "image_revision"))):
        return False
    if "binding" in request and request["binding"] != measurement_review.row_binding(original):
        return False
    if "group" in request:
        expected_ids = request["group"]
        if not isinstance(expected_ids, list) or not expected_ids:
            return False
        current_group = measurement_review._groups(rows).get(original["card_id"], [original])
        scans = measurement_review._resolve_group_scans(library, original, expected_ids, current_group)
        if scans is None:
            return False
        if check_signature and "signature" in request:
            if measurement_review._scan_signature(library, scans, cached=True) != request["signature"]:
                return False
    items = _requests(library, rows, [original], settings or load_settings(library))
    return bool(items
                and request.get("requested", items[0]["requested"]) == items[0]["requested"]
                and set(request["locations"]) == set(items[0]["locations"]))


def _start(app, rows: list[dict], ids: list[str]) -> dict:
    if (not isinstance(ids, list) or not ids or not all(isinstance(cid, str) for cid in ids)
            or len(set(ids)) != len(ids)):
        raise ApiError("Select one or more different cards from the pull list.")
    cards = {r["card_id"]: r for r in rows if duplicates.original(r)}
    selected = [cards[cid] for cid in ids if cid in cards]
    if evidence_checks.holds(app.library, rows, set(ids)):
        raise ApiError("Check the scans and their original files before preparing another pass.", HTTPStatus.CONFLICT)
    items = _requests(app.library, rows, selected, app.settings())
    if len(items) != len(ids):
        raise ApiError("The pull list changed. Refresh and select the cards again.", HTTPStatus.CONFLICT)
    by_id = {item["card_id"]: item for item in items}
    groups = measurement_review._groups(rows)
    requests = []
    for row in selected:
        cid = row["card_id"]
        item = by_id[cid]
        group = groups.get(cid, [row])
        requests.append({"card_id": cid, "stamp": row.get("scanned_at") or "",
                         "code": row.get("card_code") or "", "old": measurement_review._limit(row),
                         "old_front": row.get("corners_seen") or "", "old_back": row.get("back_corners_seen") or "",
                         "reason": item["reason"], "locations": item["locations"], "requested": item["requested"],
                         "revision": row.get("measurement_revision") or "", "image": row.get("image_revision") or "",
                         "binding": measurement_review.row_binding(row),
                         "group": [s["card_id"] for s in group],
                         "signature": measurement_review._scan_signature(app.library, group, cached=False)})
    return {"requests": requests, "outcomes": [], "retries": 0, "step": uuid.uuid4().hex}


def _current(library, rows, session) -> dict:
    request = session["requests"][len(session["outcomes"])]
    cid = request["card_id"]
    current = {k: v for k, v in request.items() if k not in _INTERNAL_REQUEST_FIELDS}
    original = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
    if (not original or (original.get("scanned_at") or "") != request["stamp"]
            or (request["code"] and request["code"] != original.get("card_code"))):
        return current | {"phase": "changed", "message": "The original changed. Set it aside and check the card."}
    if evidence_checks.problem(library, rows, cid):
        return current | {"phase": "changed", "message": "Check the existing scans and original files first."}
    captures = [r for r in rows if r.get("rescan_step") == session["step"]]
    if protection.held(original) or any(protection.held(r) for r in captures):
        return current | {"phase": "changed", "message": "A protected image cannot confirm paper edges. "
                          "Keep the card out of the feeder. Check it in Photos or Import."}
    if cid in specimens.sent_in(library, rows):
        return current | {"phase": "changed", "message": "This card was submitted for grading. Skip this step."}
    changed_request = current | {"phase": "changed", "message": "This request changed or was resolved. "
                                 "Skip it and check the current pull list before handling the card."}
    if not captures:
        if cid in capture.saved_targets(library, rows):
            return current | {"phase": "changed", "message": "A capture is waiting. Check Matches and saved scans "
                              "before handling this card again."}
        settings = load_settings(library)
        if not _request_matches(library, rows, original, request, settings=settings, check_signature=True):
            return changed_request
        reason = specimens.handling_holds(library, rows, settings=settings, selected={cid}).get(cid)
        keep = bool(reason)
        message = ("Keep this card out of the feeder. Use Photos or Import to check both faces." if keep
                   else "Check both saved originals first. Use Photos or Import for valuable, damaged or protected "
                        "cards or unknown stock. Each pass needs fresh confirmation.")
        return current | {"phase": "ready", "message": f"{reason} {message}" if reason else message,
                          "feeder_allowed": not keep}
    paired = [r for r in captures if r.get("duplicate") == duplicates.RESCAN and r.get("same_as") == cid]
    pending = [r for r in captures if duplicates.pending(r)]
    if len(paired) > 1 or (len(paired) + len(pending) > 1):
        return current | {"phase": "multiple", "message": "Several cards arrived. Check each one in Matches."}
    base_rows = [r for r in rows if r not in captures]
    if pending:
        if not _request_matches(library, base_rows, original, request, check_signature=True):
            return changed_request
        scan = pending[0]
        if not scan.get("card_code"):
            return current | {"phase": "identify", "scan_id": scan["card_id"],
                              "message": scan.get("identify_note") or "Identify the new scan before comparing it."}
        return current | {"phase": "compare", "scan_id": scan["card_id"],
                          "message": scan.get("rescan_reason") or "Check both sides before combining scans."}
    if not paired or not paired[0].get("rescan_run"):
        return current | {"phase": "separate", "message": "No link to this copy. Check the images or set it aside."}
    scan = paired[0]
    unavailable = current | {"phase": "changed", "message": "This comparison is unavailable or changed. "
                             "Skip this step and check the saved images in Measurement history."}
    try:
        run = measurement_review._load(library, scan["rescan_run"])
        change = next((c for c in run["changes"] if c["card_id"] == cid), None)
        if not change or scan["card_id"] not in change["before"]:
            return unavailable
        group = measurement_review._groups(rows).get(cid, [])
        if change["state"] in ("pending", "saved") and (issue := confidence.location_issue(change["after"])):
            return unavailable | {"message": issue.advice}
        if change["state"] == "saved":
            measurement_review._check(library, change, group, run["id"])
        if (change["state"] == "pending"
                and {r["card_id"]: measurement_review._snapshot(r) for r in group} != change["before"]):
            return unavailable
    except (ApiError, KeyError, TypeError, ValueError):
        return unavailable
    state = change["state"]
    if state == "pending" and not _request_matches(library, base_rows, original, request, check_signature=False):
        return changed_request
    if state == "protected" and (
            any(k in request and request[k] != (original.get(column) or "")
                for k, column in (("revision", "measurement_revision"), ("image", "image_revision")))
            or ("binding" in request and request["binding"] != measurement_review.row_binding(original))):
        return changed_request
    pre_original = (original | change["before"][cid]) if state == "saved" else original
    if state == "saved":
        if (any(k in request and request[k] != (pre_original.get(column) or "")
                for k, column in (("revision", "measurement_revision"), ("image", "image_revision")))
                or ("binding" in request and request["binding"] != measurement_review.row_binding(pre_original))):
            return unavailable
    has_active = bool(change.get("_retired_request")) if state == "saved" else None
    required = measurement_review.guided_required(
        library, base_rows, pre_original, scan, current["locations"], has_active_request=has_active)
    missing = measurement_review.guided_missing(change["after"], required)
    coverage = {}
    if sites := change["after"].get(scan_backing.COLUMN):
        names = set(sites.split("|"))
        if sites == "none" or names <= scan_backing.SITES:
            review = set((change["after"].get(scan_backing.EXTRA) or "").split("|"))
            coverage = {"backed": len(names & scan_backing.SITES),
                        "jpeg_review": sorted((review & scan_backing.SITES) - names)}
    hold = (measurement_review.backing_issue(change["before"][cid], change["after"])
            if state in ("saved", "pending") else "")
    ok = state in ("saved", "pending") and not missing and not hold
    message = hold or change["reason"]
    if ok:
        message = "The requested areas are visible. " + (message or "Check the combined result.")
    elif state in ("undone", "dismissed", "superseded"):
        message = "The earlier proposal is no longer active. Check History before another scan."
    return current | {"phase": "result", "scan_id": scan["card_id"], "run_id": run["id"], "state": state,
                      "ok": ok, "message": message, "missing": missing or change["locations"], **coverage,
                      **{k: change[k] for k in ("old", "new", "old_front", "old_back", "front", "back", "level")}}


def _view(library: Path, rows: list[dict], session: dict) -> dict:
    counts = Counter(item["action"] for item in session["outcomes"])
    result = {"total": len(session["requests"]), "done": len(session["outcomes"]), "retries": session["retries"],
              "accepted": counts["accept"], "skipped": counts["skip"], "aside": counts["aside"],
              "step": session["step"], "outcomes": session["outcomes"]}
    if session["step"]:
        result["current"] = _current(library, rows, session)
    result["version"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def view(library: Path, rows: list[dict]) -> dict | None:
    session = _load(library)
    return _view(library, rows, session) if session else None


def capture_options(library: Path, rows: list[dict], cid: str, step: str) -> dict:
    session = view(library, rows)
    current = (session or {}).get("current", {})
    if (current.get("card_id") != cid or current.get("phase") != "ready" or session["step"] != step):
        # Offline clients retry 409 when another job has the scanner. A spent step
        # cannot become current again and must keep the photos for manual review.
        raise ApiError("This session moved on. Reopen it to check the current copy.", HTTPStatus.PRECONDITION_FAILED)
    return {"rescan_step": step, "rescan_sites": "|".join(current["locations"])}


def update(app, options: dict) -> dict:
    """Check the exact displayed step before advancing. Save the decision and progress together."""
    action = options.get("action")
    with app.lock:
        app._require_idle_writer()
        if app.running(SCAN_LANE):
            raise ApiError("Wait for the current capture to finish.", HTTPStatus.CONFLICT)
        _, rows = read_catalogue(app.library)
        session = _load(app.library)
        pulled = None
        if action == "start":
            if session and session["step"]:
                raise ApiError("A session is already in progress. Resume it first.", HTTPStatus.CONFLICT)
            if "cleanup_version" in options:
                cleanup.require_rescan(app, rows, options["cleanup_version"], options.get("card_ids"))
            session = _start(app, rows, options.get("card_ids"))
        else:
            shown = _view(app.library, rows, session) if session else None
            if not shown or shown["version"] != options.get("version"):
                raise ApiError("The session changed. Refresh to see the current card.", HTTPStatus.CONFLICT)
            current = shown.get("current")
            if not current:
                if action != "close":
                    raise ApiError("The session is finished.")
                catalogue.commit_review(app.library, lambda db: _store(db, None))
                return {"session": None}
            if action == "end":
                session["step"] = ""
            else:
                if action == "retry":
                    if current["phase"] in ("ready", "changed"):
                        raise ApiError("Open the current card before scanning.")
                    if current["phase"] in ("compare", "identify", "multiple"):
                        raise ApiError("Review or keep the waiting scans separate before another pass.",
                                       HTTPStatus.CONFLICT)
                    session["retries"] += 1
                    if current.get("state") == "protected" and current.get("run_id"):
                        request = session["requests"][len(session["outcomes"])]
                        record = measurement_review.queue_records(app.library).get(current["card_id"], {})
                        if (not request.get("requested") and record.get("hold_run") == current["run_id"]
                                and set(record.get("locations", [])) == set(request["locations"])):
                            request["requested"] = True
                elif action in ("skip", "aside", "accept"):
                    if action == "accept" and not current.get("ok"):
                        raise ApiError("Compare the scans and resolve the missing evidence before accepting.",
                                       HTTPStatus.CONFLICT)
                    session["outcomes"].append({"action": action, **{
                        key: current[key] for key in ("card_id", "scan_id", "old", "new") if key in current}})
                else:
                    raise ApiError("Choose accept, retry, skip, set aside or end.")
                finished = len(session["outcomes"]) == len(session["requests"])
                session["step"] = "" if finished else uuid.uuid4().hex
                if action in ("accept", "retry") and current.get("state") == "pending":
                    measurement_review.decide(app, {"run_id": current["run_id"], "card_ids": [current["card_id"]],
                                                    "action": "apply" if action == "accept" else "dismiss"},
                                              on_commit=lambda db: _store(db, session))
                    return {"session": _view(app.library, rows, session)}
                if action == "aside" and current["phase"] != "changed":
                    original = next(r for r in rows if r["card_id"] == current["card_id"])
                    pulled = (original["card_id"], rescan_center.pull_record(app.library, original, True))

        def save(db):
            _store(db, session)
            if pulled:
                measurement_review.save_record(db, *pulled)

        catalogue.commit_review(app.library, save)
        return {"session": _view(app.library, rows, session)}
