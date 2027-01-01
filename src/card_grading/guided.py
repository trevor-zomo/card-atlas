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
    activity,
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
from card_grading.app_cards import card_view, finest_scans, intact_measure_media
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


_INTERNAL_REQUEST_FIELDS = ("stamp", "code", "revision", "image", "requested", "binding", "group", "signature",
                            "_restrictions")
_RESULT_STATES = ("pending", "saved", "protected", "undone", "dismissed", "superseded")


def _exact_group(rows: list[dict], original: dict, expected_ids) -> list[dict] | None:
    """Require exact eligible measurement-group membership in the expected order."""
    cid = original.get("card_id") or ""
    if (not cid or not isinstance(expected_ids, list) or not expected_ids
            or not all(isinstance(member_id, str) and member_id for member_id in expected_ids)
            or len(set(expected_ids)) != len(expected_ids) or cid not in expected_ids):
        return None
    current_group = measurement_review._groups(rows).get(cid)
    if not current_group:
        return None
    by_id = {scan["card_id"]: scan for scan in current_group}
    if len(by_id) != len(expected_ids) or set(by_id) != set(expected_ids):
        return None
    return [by_id[member_id] for member_id in expected_ids]


def _request_snapshot_matches(library: Path, rows: list[dict], original: dict, request: dict, *,
                              before: dict[str, dict] | None = None, check_signature: bool = True,
                              cached: bool = False) -> bool:
    if any(k in request and request[k] != (original.get(column) or "")
           for k, column in (("revision", "measurement_revision"), ("image", "image_revision"))):
        return False
    if "binding" in request and request["binding"] != measurement_review.row_binding(original):
        return False
    if "signature" in request and "group" not in request:
        return False
    if "group" in request:
        scans = _exact_group(rows, original, request["group"])
        if scans is None or measurement_review.restrictions(scans) != request.get("_restrictions", {}):
            return False
        if check_signature and "signature" in request:
            signed_scans = scans
            if before is not None:
                if not all(scan["card_id"] in before and isinstance(before[scan["card_id"]], dict)
                           for scan in scans):
                    return False
                signed_scans = [
                    scan | (measurement_review._OPTIONAL_DEFAULTS | before[scan["card_id"]])
                    for scan in scans
                ]
            if measurement_review._scan_signature(library, signed_scans, cached=cached) != request["signature"]:
                return False
    return True


def _request_matches(library: Path, rows: list[dict], original: dict, request: dict, *,
                     settings: dict | None = None, check_signature: bool = True,
                     cached: bool = False) -> bool:
    if not _request_snapshot_matches(library, rows, original, request,
                                     check_signature=check_signature, cached=cached):
        return False
    items = _requests(library, rows, [original], settings or load_settings(library))
    return bool(items
                and request.get("requested", items[0]["requested"]) == items[0]["requested"]
                and set(request["locations"]) == set(items[0]["locations"]))


def _check_change_snapshot(library: Path, change: dict, group: list[dict], *,
                           undo_first: str = "", cached: bool = False) -> bool:
    before = change.get("before")
    signature = change.get("signature")
    if (not group or not isinstance(before, dict) or not before
            or not all(isinstance(v, dict) for v in before.values())
            or not isinstance(signature, str) or not signature):
        return False
    expected = {cid: measurement_review._OPTIONAL_DEFAULTS | values for cid, values in before.items()}
    current = {r["card_id"]: measurement_review._snapshot(r) for r in group}
    if current != expected:
        # Only earlier versions stamped a first undo on otherwise empty
        # rows. Match one complete version of the group and the exact run.
        if not undo_first or current != measurement_review._legacy_first_undo(expected, undo_first):
            return False
    return (measurement_review.restrictions(group) == change.get("_restrictions", {})
            and measurement_review._signature(library, group, cached=cached) == signature)


def _start(app, rows: list[dict], ids: list[str]) -> dict:
    if (not isinstance(ids, list) or not ids or not all(isinstance(cid, str) for cid in ids)
            or len(set(ids)) != len(ids)):
        raise ApiError("Select one or more different cards from the pull list.")
    cards = {r["card_id"]: r for r in rows if duplicates.original(r)}
    selected = [cards[cid] for cid in ids if cid in cards]
    groups = measurement_review._groups(rows)
    if evidence_checks.holds(app.library, rows, set(ids)) or any(
        not intact_measure_media(app.library, scan)
        for cid in ids for scan in groups.get(cid, ())
    ):
        raise ApiError("Check the scans and their original files before preparing another pass.", HTTPStatus.CONFLICT)
    items = _requests(app.library, rows, selected, app.settings())
    if len(items) != len(ids):
        raise ApiError("The pull list changed. Refresh and select the cards again.", HTTPStatus.CONFLICT)
    by_id = {item["card_id"]: item for item in items}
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
                         "_restrictions": measurement_review.restrictions(group),
                         "group": [s["card_id"] for s in group],
                         "signature": measurement_review._scan_signature(app.library, group, cached=False)})
    return {"requests": requests, "outcomes": [], "retries": 0, "step": uuid.uuid4().hex}


def _current(library, rows, session, *, cached: bool = False) -> dict:
    request = session["requests"][len(session["outcomes"])]
    cid = request["card_id"]
    current = {k: v for k, v in request.items() if k not in _INTERNAL_REQUEST_FIELDS}
    original = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
    if (not original or (original.get("scanned_at") or "") != request["stamp"]
            or (request["code"] and request["code"] != original.get("card_code"))):
        return current | {"phase": "changed", "message": "The original changed. Set it aside and check the card."}
    original_group = measurement_review._groups(rows).get(cid, [original])
    if evidence_checks.problem(library, rows, cid) or any(
        not intact_measure_media(library, scan) for scan in original_group
    ):
        return current | {"phase": "changed", "message": "Check the existing scans and original files first."}
    captures = [r for r in rows if r.get("rescan_step") == session["step"]]
    if protection.held(original) or any(protection.held(r) for r in captures):
        return current | {"phase": "changed", "message": "A protected image cannot confirm paper edges. "
                          "Keep the card out of the feeder. Check it in Photos or Import."}
    if cid in specimens.sent_in(library, rows):
        return current | {"phase": "changed", "message": "This card was submitted for grading. Skip this step."}
    changed_request = current | {"phase": "changed", "message": "This request changed or was resolved. "
                                 "Skip it and check the current pull list before handling the card."}
    waiting_capture = current | {"phase": "changed", "message": "A capture is waiting. Check Matches and saved scans "
                                 "before handling this card again."}
    if not captures:
        if cid in capture.saved_targets(library, rows):
            return waiting_capture
        settings = load_settings(library)
        if not _request_matches(library, rows, original, request, settings=settings,
                                check_signature=True, cached=cached):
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
        step_captures = {id(r) for r in paired} | {id(r) for r in pending}
        base_rows = [r for r in rows if id(r) not in step_captures]
        if not _request_snapshot_matches(library, base_rows, original, request, check_signature=True, cached=cached):
            return changed_request
        return current | {"phase": "multiple", "message": "Several cards arrived. Check each one in Matches."}
    if pending:
        scan = pending[0]
        if ((scan.get("rescan_target") and scan["rescan_target"] != cid)
                or (scan.get("rescan_stamp") and scan["rescan_stamp"] != (original.get("scanned_at") or ""))):
            return changed_request
        base_rows = [r for r in rows if r is not scan]
        if not _request_matches(library, base_rows, original, request, check_signature=True, cached=cached):
            return changed_request
        if not scan.get("card_code"):
            return current | {"phase": "identify", "scan_id": scan["card_id"],
                              "message": scan.get("identify_note") or "Identify the new scan before comparing it."}
        return current | {"phase": "compare", "scan_id": scan["card_id"],
                          "message": scan.get("rescan_reason") or "Check both sides before combining scans."}
    if not paired:
        if cid in capture.saved_targets(library, rows):
            return waiting_capture
        if not _request_matches(library, rows, original, request, check_signature=True, cached=cached):
            return changed_request
        return current | {"phase": "separate", "message": "No link to this copy. Check the images or set it aside."}
    scan = paired[0]
    unavailable = current | {"phase": "changed", "message": "This comparison is unavailable or changed. "
                             "Skip this step and check the saved images in Measurement history."}
    if not scan.get("rescan_run"):
        return unavailable
    base_rows = [r for r in rows if r is not scan]
    try:
        run = measurement_review._load(library, scan["rescan_run"])
        change = next((c for c in run["changes"] if isinstance(c, dict) and c.get("card_id") == cid), None)
        if not change:
            return unavailable
        before = change.get("before")
        after = change.get("after")
        state = change.get("state")
        if (state not in _RESULT_STATES or not isinstance(before, dict) or not isinstance(after, dict)
                or cid not in before or scan["card_id"] not in before
                or not all(isinstance(v, dict) for v in before.values())):
            return unavailable
        group = measurement_review._groups(rows).get(cid, [])
        if not group or group[0]["card_id"] != cid or scan["card_id"] not in {r["card_id"] for r in group}:
            return unavailable
        if state in ("pending", "saved") and (issue := confidence.location_issue(after)):
            return unavailable | {"message": issue.advice}
        records = measurement_review.queue_records(library)
        pre_original = original
        if state == "pending":
            measurement_review._check(library, change, group, records=records, listing=cached)
            if measurement_review._cut_preview_outdated(library, change, group):
                # None of the requested areas can be cleared by an obsolete
                # or altered proposal. Don't expose its grades or site claims.
                return unavailable | {"message": measurement_review.REMEASURE_CUT,
                                      "ok": False, "missing": current["locations"]}
            if not _request_matches(library, base_rows, original, request, check_signature=True, cached=cached):
                return changed_request
        elif state == "saved":
            measurement_review._check(library, change, group, run["id"], records=records, listing=cached)
            if measurement_review._cut_preview_outdated(library, change, group):
                return unavailable | {"message": measurement_review.REMEASURE_CUT}
            pre_original = original | (measurement_review._OPTIONAL_DEFAULTS | before[cid])
            if not _request_snapshot_matches(library, base_rows, pre_original, request,
                                             before=before, check_signature=True, cached=cached):
                return unavailable
        elif state == "protected":
            if not _check_change_snapshot(library, change, group, cached=cached):
                return unavailable
            if measurement_review._cut_preview_outdated(library, change, group):
                return unavailable | {"message": measurement_review.REMEASURE_CUT}
            record = records.get(cid, {})
            current_hold = measurement_review._hold_id(
                group[0], records, library=library, group=group, cached=cached,
            )
            if ((record.get("hold_run") and record["hold_run"] != run["id"])
                    or not measurement_review.active(group[0], record, library=library, group=group, cached=cached)):
                return unavailable
            if (current_hold and current_hold != run["id"]
                    and not (current_hold == "legacy" and not record.get("hold_run"))):
                return unavailable
            if not _request_snapshot_matches(library, base_rows, original, request,
                                             check_signature=True, cached=cached):
                return changed_request
        else:
            first = state == "undone" and not change.get("_restored_request")
            if not _check_change_snapshot(library, change, group,
                                          undo_first=run["id"] if first else "", cached=cached):
                return unavailable
            current_hold = measurement_review._hold_id(
                group[0], records, library=library, group=group, cached=cached,
            )
            if current_hold != change.get("hold_run", ""):
                return unavailable
            if measurement_review._cut_preview_outdated(library, change, group):
                return unavailable | {"message": measurement_review.REMEASURE_CUT}
            if not _request_snapshot_matches(library, base_rows, original, request,
                                             check_signature=True, cached=cached):
                return changed_request
        has_active = bool(change.get("_retired_request")) if state == "saved" else None
        required = measurement_review.guided_required(
            library, base_rows, pre_original, scan, current["locations"],
            records=records, cached=cached, has_active_request=has_active)
        missing = (required if measurement_review._protected_hold(change)
                   else measurement_review.guided_missing(after, required))
        coverage = {}
        if sites := after.get(scan_backing.COLUMN):
            names = set(sites.split("|"))
            if sites == "none" or names <= scan_backing.SITES:
                review = set((after.get(scan_backing.EXTRA) or "").split("|"))
                coverage = {"backed": len(names & scan_backing.SITES),
                            "jpeg_review": sorted((review & scan_backing.SITES) - names)}
        hold = (measurement_review.backing_issue(measurement_review._OPTIONAL_DEFAULTS | before[cid], after)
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
    except (ApiError, KeyError, TypeError, ValueError):
        return unavailable


def _view(library: Path, rows: list[dict], session: dict, *, cached: bool = False) -> dict:
    counts = Counter(item["action"] for item in session["outcomes"])
    result = {"total": len(session["requests"]), "done": len(session["outcomes"]), "retries": session["retries"],
              "accepted": counts["accept"], "skipped": counts["skip"], "aside": counts["aside"],
              "step": session["step"], "outcomes": session["outcomes"]}
    if session["step"]:
        result["current"] = _current(library, rows, session, cached=cached)
    result["version"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def view(library: Path, rows: list[dict]) -> dict | None:
    session = _load(library)
    return _view(library, rows, session, cached=False) if session else None


def capture_options(library: Path, rows: list[dict], cid: str, step: str) -> dict:
    session = _load(library)
    shown = _view(library, rows, session, cached=False) if session else None
    current = (shown or {}).get("current", {})
    if not step or current.get("card_id") != cid or current.get("phase") != "ready" or shown["step"] != step:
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
            shown = _view(app.library, rows, session, cached=False) if session else None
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
                    if current.get("state") == "saved":
                        raise ApiError("Undo or review the saved measurement in History before another pass.",
                                       HTTPStatus.CONFLICT)
                    session["retries"] += 1
                    request = session["requests"][len(session["outcomes"])]
                    if current["phase"] == "result":
                        group = measurement_review._groups(rows).get(current["card_id"])
                        if group:
                            request["group"] = [s["card_id"] for s in group]
                            request["_restrictions"] = measurement_review.restrictions(group)
                            request["signature"] = measurement_review._scan_signature(app.library, group, cached=False)
                    if current.get("state") == "protected" and current.get("run_id"):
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
                    _, rows = read_catalogue(app.library)
                    return {"session": _view(app.library, rows, session)}
                if action == "aside" and current["phase"] != "changed":
                    original = next(r for r in rows if r["card_id"] == current["card_id"])
                    pulled = (original["card_id"], rescan_center.pull_record(app.library, original, True))

        def save(db):
            _store(db, session)
            if pulled:
                measurement_review.save_record(db, *pulled)

        if pulled:
            # Setting a copy aside changes its physical pull record. Use the
            # same undo order as Pull in the rescan list, atomically with progress.
            activity.commit(app.library, "Pulled card", subjects=[pulled[0]], review=save)
        else:
            catalogue.commit_review(app.library, save)
        return {"session": _view(app.library, rows, session)}
