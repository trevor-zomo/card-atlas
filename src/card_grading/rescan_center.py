"""Pair a new scan with one piece of cardboard. Keep uncertainty out of the measurements."""

from __future__ import annotations

from collections import Counter, defaultdict
from http import HTTPStatus
from pathlib import Path

from card_grading import catalogue, duplicates, measurement_review
from card_grading.app_cards import borders_apart, cards_of
from card_grading.app_settings import ApiError, Job, _safe_card_id, read_catalogue, write_catalogue


def prepare(library: Path, options: dict) -> dict | None:
    target = options.get("rescan_target")
    if not options.get("second_look"):
        if target:
            raise ApiError("A prepared card needs Second look enabled.")
        return None
    metadata = {"second_look": duplicates.SECOND_LOOK_WAITING}
    if not target:
        return metadata
    cid = _safe_card_id(target)
    _, rows = read_catalogue(library)
    row = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
    if not row or row["batch"].casefold() != str(options["batch"]).strip().casefold():
        raise ApiError("That original is no longer available in this box. Select the card again.",
                       HTTPStatus.PRECONDITION_FAILED)
    if (options.get("rescan_stamp") and options["rescan_stamp"] != row.get("scanned_at")
            or options.get("rescan_code") and options["rescan_code"] != row.get("card_code")):
        raise ApiError("The selected original changed. Check it before uploading again.",
                       HTTPStatus.PRECONDITION_FAILED)
    return metadata | {"rescan_target": cid, "rescan_stamp": row.get("scanned_at") or "",
                       "rescan_code": row.get("card_code") or ""}


def _originals(rows: list[dict]) -> dict[str, list[dict]]:
    by_code = defaultdict(list)
    for row in rows:
        if duplicates.original(row) and row.get("card_code"):
            by_code[row["card_code"]].append(row)
    return by_code


def _candidates(row: dict, originals: dict[str, list[dict]]) -> list[str]:
    result = []
    for candidate in originals.get(row.get("card_code"), []):
        if row.get("rescan_target"):
            if candidate["card_id"] != row["rescan_target"]:
                continue
            if row.get("rescan_stamp") and candidate.get("scanned_at") != row["rescan_stamp"]:
                continue
        result.append(candidate["card_id"])
    return result


def _link(row: dict, target: str) -> None:
    row.update(same_as=target, duplicate=duplicates.RESCAN, second_look="",
               rescan_reason="", rescan_target="", rescan_stamp="", rescan_code="")


def _commit_links(app, columns: list[str], rows: list[dict], ids: set[str]) -> dict:
    _, result = measurement_review.measure(app, rows, ids, "Combined scans", preview=False, linked=(columns, rows))
    return result


def join(app, job: Job) -> list[str]:
    """A unique verified copy can join automatically. Border and feeder matches are suggestions only."""
    with app.lock:
        columns, rows = read_catalogue(app.library)
        waiting = [r for r in rows if r.get("second_look") == duplicates.SECOND_LOOK_WAITING and r.get("card_code")]
        if not waiting:
            return []
        job.say(f"Checking {cards_of(len(waiting))} against their original scans ...")
        originals = _originals(rows)
        counts = Counter(r["card_code"] for r in waiting)
        guesses = duplicates.join_second_looks(waiting, rows, lambda r, other: borders_apart(app.library, r, other))
        joined = set()
        for row in waiting:
            cid = row["card_id"]
            candidates = _candidates(row, originals)
            code = row["card_code"]
            if not candidates:
                reason = ("The identity does not match the selected original. Check the set and card number."
                          if row.get("rescan_target") else "No original found. Check the identity or keep separately.")
            elif row.get("rescan_code") and code != row["rescan_code"]:
                reason = "The original was edited after this scan was prepared. Confirm the identity."
            elif len(originals[code]) > 1 or counts[code] > 1:
                reason = "Several copies could match. Compare both sides and confirm the physical copy."
            elif any(_uncertain(r) for r in (row, originals[code][0])):
                reason = "Check the scan and its identity before combining measurements."
            else:
                _link(row, candidates[0])
                joined.add(cid)
                continue
            if cid in guesses and not row.get("rescan_target"):
                row["rescan_suggestion"] = guesses[cid][0]
            duplicates.hold(row, reason)
        if joined:
            result = _commit_links(app, columns, rows, joined)
            job.run_id = result["id"]
        else:
            write_catalogue(app.library, columns, rows)
            result = {}
    messages = [f"{len(joined)} of {cards_of(len(waiting))} of the second look joined to their first scans "
                "and measured on both"]
    if len(joined) < len(waiting):
        messages.append(f"{cards_of(len(waiting) - len(joined))} to confirm in Rescan Center")
    if result.get("pending"):
        messages.append("Review the changed limits in Measurement history")
    return messages


def _uncertain(row: dict) -> bool:
    # Team and position are optional on leader cards. Neither contributes to the identity code.
    optional = {"", "no player position could be read", "no team could be read"}
    return (row.get("status") == "needs_review" or not row.get("front_file")
            or any(note not in optional for note in (row.get("identify_note") or "").split("; ")))


def resolve(app, options: dict) -> dict:
    cid, decision = _safe_card_id(options.get("card_id")), options.get("decision")
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid and duplicates.pending(r)), None)
        if row is None or (options.get("stamp") and row.get("scanned_at") != options["stamp"]):
            raise ApiError("This scan changed or was already reviewed. Refresh the list.", HTTPStatus.CONFLICT)
        if decision == "separate":
            row.update(second_look="", duplicate="", same_as="", rescan_target="", rescan_stamp="", rescan_code="",
                       rescan_reason="", rescan_suggestion="")
            duplicates.mark_same_codes(rows)
            if row.get("same_as"):
                row["duplicate"] = duplicates.COPY
            write_catalogue(app.library, columns, rows)
            return {"card_id": cid, "linked": False}
        if decision != "link":
            raise ApiError("Choose the same physical card or keep the scans separate.")
        target = _safe_card_id(options.get("target_id"))
        if target not in _candidates(row, _originals(rows)) or options.get("code") != row.get("card_code"):
            raise ApiError("The original and new scan must have the same verified identity.", HTTPStatus.CONFLICT)
        earlier = next(r for r in rows if r["card_id"] == target)
        if options.get("target_stamp") != earlier.get("scanned_at", ""):
            raise ApiError("The original changed. Compare the scans again.", HTTPStatus.CONFLICT)
        _link(row, target)
        row["rescan_suggestion"] = ""
        result = _commit_links(app, columns, rows, {cid})
        return {"card_id": target, "linked": True, "run_id": result["id"]}


def pull(app, options: dict) -> dict:
    cid, pulled = _safe_card_id(options.get("card_id")), options.get("pulled")
    if not isinstance(pulled, bool):
        raise ApiError("Choose pulled or still in the box.")
    with app.lock:
        _, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
        if not row or (options.get("stamp") and row.get("scanned_at") != options["stamp"]):
            raise ApiError("The card changed. Refresh the list.", HTTPStatus.CONFLICT)
        existing = measurement_review.queue_records(app.library).get(cid, {})
        if existing.get("stamp") != row.get("scanned_at"):
            existing = {"stamp": row.get("scanned_at")}
        existing.update(pulled=pulled, pulled_revision=row.get("measurement_revision") or "")
        catalogue.commit_review(app.library, lambda db: measurement_review.save_record(db, cid, existing))
    return {"card_id": cid, "pulled": pulled}


def center(rows: list[dict], views: list[dict], records: dict[str, dict]) -> list[dict]:
    originals = _originals(rows)
    copies = {r["card_id"]: (i, len(group)) for group in originals.values() for i, r in enumerate(group, 1)}
    items = []
    for row, view in zip(rows, views, strict=True):
        cid = row["card_id"]
        if cid in copies:
            view["copy_number"], view["copy_count"] = copies[cid]
        if row.get("duplicate") == duplicates.RESCAN:
            continue
        item = {"card_id": cid, "kind": "capture", "pulled": False, "locations": [], "target_id": "",
                "candidates": [], "requested": False}
        if duplicates.pending(row):
            candidates = _candidates(row, originals)
            target = row.get("rescan_target") or row.get("rescan_suggestion") or ""
            reason = row.get("rescan_reason") or "Confirm the original before combining scans."
            if not row.get("card_code"):
                reason = "Identify this new scan before linking it to an original."
            elif not candidates:
                reason = "No matching original. Check the set and number, or keep this scan separately."
            items.append(item | {"kind": "match", "priority": -1, "target_id": target,
                                 "reason": reason, "candidates": candidates})
            continue
        review = view["grade_review"]
        record = records.get(cid, {})
        if record.get("stamp") == row.get("scanned_at") and (
                record.get("pulled_revision", "") == (row.get("measurement_revision") or "")):
            item["pulled"] = bool(record.get("pulled"))
        if measurement_review.active(row, record):
            item.update(priority=record["priority"], reason=record["reason"], locations=record.get("locations", []),
                        requested=True)
            review.update(action="rescan", advice=record["reason"])
            view["review_summary"].update(recommendation="Rescan recommended", reason=record["reason"])
        elif review["action"] == "rescan" or (review["action"] == "optional" and view["closer_look"]):
            urgent = review["edge_status"] in ("sensitive", "incomplete") or not review["front_corners"]
            item.update(priority=2 if urgent else 3 if review["conflict"] or view["closer_look"] else 5,
                        reason=review["advice"], locations=measurement_review.missing_sites(row))
        else:
            continue
        items.append(item)
    return sorted(items, key=lambda item: item["priority"])
