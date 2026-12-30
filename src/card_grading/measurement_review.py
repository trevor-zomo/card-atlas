"""Reversible measurement changes, grouped by physical card and bound to the exact scans."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import uuid
from collections import Counter
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    activity,
    capture,
    catalogue,
    condition,
    confidence,
    duplicates,
    evidence_checks,
    grader,
    prices,
    protection,
    scan_backing,
    scanner_evidence,
    specimens,
)
from card_grading.app_cards import (
    MEASURE_COLUMNS,
    cards_of,
    finest_scans,
    intact_sources,
    is_stale,
    measure_centering,
    measurement_groups,
)
from card_grading.app_settings import STEP_MEASURE, ApiError, Job, read_catalogue

REVISION = "measurement_revision"
FIELDS = (*MEASURE_COLUMNS, REVISION)
ACTIONS = {"apply": ("pending", "saved"), "undo": ("saved", "undone"), "dismiss": ("pending", "dismissed")}
STATES = ("pending", "protected", "saved", "undone", "dismissed")
REMEASURE_CUT = ("The linked preview cannot verify the printed border on a clipped pass. "
                 "Measure again using the saved scans before applying this change.")
SITE = re.compile(r"((?:front|back) (?:top|bottom|left|right)(?:-left|-right)? (?:corner|border)) ")
SCOPES = {"stale": "Older measurements", "waiting": "Waiting cards", "all": "All cards", "card": "One card"}


def _snapshot(row: dict) -> dict:
    return {k: row.get(k) or "" for k in FIELDS}


def _signature(library: Path, scans: list[dict], *, cached: bool = False) -> str:
    """Ignore prices, triage and personal grades. A different scan, even at the same path, invalidates review."""
    digest = hashlib.sha256()
    for row in scans:
        info = [row.get(k) or "" for k in ("card_id", "scanned_at", "front_file", "back_file", "dpi", "card_code")]
        if capture.keeps_uploads(row) or any(row.get(k) for k in ("source_digest", "front_backing", "back_backing")):
            info.extend(row.get(k) or "" for k in ("source_digest", "front_original", "back_original",
                                                    "front_backing", "back_backing", "manifest_sha256",
                                                    "front_crop_sha256", "back_crop_sha256"))
            info.append(intact_sources(library, row))
        if row.get("feed_cut_before_edit"):
            info.extend(("feed_cut_before_edit", row["feed_cut_before_edit"]))
        digest.update(json.dumps([*info, capture.is_cut_off(row)]).encode())
        for key in ("front_file", "back_file"):
            try:
                path = (library / (row.get(key) or "")).resolve()
                if path.is_relative_to(library.resolve()) and path.is_file():
                    # Reuse stamped evidence when listing past decisions. Verify fresh bytes before any write.
                    stamp = scanner_evidence.file_stamp(path) if cached else ()
                    if stamp and (value := scanner_evidence._digest_at(path, stamp)):
                        digest.update(bytes.fromhex(value))
                    else:
                        digest.update(hashlib.sha256(path.read_bytes()).digest())
                    continue
            except OSError:
                pass
            digest.update(b"missing")
    return digest.hexdigest()


def _groups(rows: list[dict]) -> dict[str, list[dict]]:
    together = measurement_groups(rows)
    return {r["card_id"]: [r, *(s for s in together.get(r["card_id"], []) if s is not r)] for r in rows
            if r.get("duplicate") != duplicates.RESCAN and not protection.held(r) and not capture.pair_flagged(r)}


def initial_sources(library: Path, rows: list[dict], ids: set[str]) -> dict[str, tuple]:
    """Bind background work to the same scan group and measurement revision it started with."""
    return {cid: (_signature(library, scans), [_snapshot(r) for r in scans])
            for cid, scans in _groups(rows).items() if cid in ids}


def _limit(row: dict) -> int | None:
    value = row.get("scan_grade") or ""
    return prices.scan_grade(row) or (int(value) if str(value) in {str(n) for n in range(1, 11)} else None)


def _limit_sites(row: dict) -> list[str]:
    """Preserve both the first finding and the most worn corner, even if another defect leads."""
    sites = []
    for i, note in enumerate((row.get("condition_note") or "").split("; ")):
        match = SITE.match(note)
        if match and (i == 0 or (row.get("corner_wear") and f"worn back {row['corner_wear']} mm" in note)):
            sites.append(match[1])
    return sites


def supported_sites(row: dict) -> set[str]:
    """A visible tip on a full scanner frame still needs its own backing evidence."""
    seen = set((row.get("measured_sites") or "").split("|"))
    if row.get(scan_backing.COLUMN):
        covered = set(row[scan_backing.COLUMN].split("|")) & scan_backing.SITES
        seen -= {site + " corner" for site in scan_backing.SITES - covered}
    return seen


def missing_sites(row: dict) -> list[str]:
    """Only name a specific corner when its absence was actually measured."""
    if not row.get("measured_sites"):
        return []
    seen = supported_sites(row)
    return [f"{side} {site} corner" for side in ("front", "back") for site in condition.CORNERS
            if f"{side} {site} corner" not in seen and (side == "front" or row.get("back_corners_seen"))]


def guided_missing(row: dict, requested: list[str]) -> list[str]:
    """Guided acceptance needs the requested areas and, on scanner frames, all eight backed tips."""
    seen = supported_sites(row)
    required = list(requested)
    if row.get(scan_backing.COLUMN):
        required.extend(f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS)
    return list(dict.fromkeys(site for site in required if site and site not in seen))


def backing_issue(before: dict, after: dict) -> str:
    """A held partial inspection can add detail or lower a limit, but cannot raise one."""
    sites = after.get(scan_backing.COLUMN)
    disputed = after.get(scan_backing.EXTRA) or after.get(scan_backing.CONFLICT)
    if not (sites or disputed or before.get(scan_backing.COLUMN)) or not (old := _limit(before)):
        return ""
    if not sites or sites in (*scan_backing.HOLDS, "unverified"):
        return "Scanner evidence is missing or disputed. Check the original scans and measure again."
    if (_limit(after) or 0) > old and (disputed or guided_missing(after, [])):
        return "There is too little verified backing to raise this limit. Measure the saved scans again."
    return ""


def _protect(old: dict, new: dict, review: dict) -> tuple[str, list[str]]:
    before, after = _limit(old), _limit(new)
    coverage = set((new.get("measured_sites") or "").split("|"))
    lost = [site for site in _limit_sites(old) if site not in coverage]
    if new.get(scan_backing.COLUMN) == "scale":
        return scan_backing.SCALE_ADVICE, lost
    if new.get(scan_backing.COLUMN) == "print":
        return scan_backing.PRINT_ADVICE, lost
    if new.get(scan_backing.COLUMN) == "alignment":
        return scan_backing.ALIGNMENT_ADVICE, lost
    if not new.get("corners_seen"):
        return "The saved images could not be measured. Check the files or capture both faces again.", lost
    if before and (advice := scan_backing.review_advice(new)):
        return advice, lost
    if before and not after:
        return "The new scan cannot support a limit. The earlier measurement is preserved.", lost
    if before and lost:
        return "The earlier finding at the " + " and ".join(lost) + " is no longer measurable.", lost
    if issue := confidence.location_issue(new):
        return issue.advice, lost
    if before and any((confidence._count(old.get(k)) or 0) > (confidence._count(new.get(k)) or 0)
                      for k in ("corners_seen", "back_corners_seen")):
        return "Fewer corners are visible than before. Keep the earlier measurement.", lost
    # A brand-new card still gets its initial inspection, including an honest 'unrated' result.
    if (before or is_stale(old) or old.get("corners_seen")) and review["action"] == "rescan":
        return review["advice"], lost
    if before and after > before and review["level"] in ("low", "unrated"):
        return "There is too little evidence to raise this limit.", lost
    return backing_issue(old, new), []


def _change(library: Path, scans: list[dict], dpi: float, guided: dict | None = None, *,
            reconfirm: bool = False) -> dict | None:
    row = scans[0]
    signature = _signature(library, scans)
    copies = [s.copy() for s in scans]
    measure_centering(library, [copies[0]], copies)
    new = copies[0]
    after = {k: new.get(k) or "" for k in MEASURE_COLUMNS}
    # New location metadata alone does not require a decision on a previously measured card.
    # A previously protected recheck needs an explicit confirmation, even if the original readings return.
    if not guided and not reconfirm and all(
            all((s.get(k) or "") == v for k, v in after.items() if k != "measured_sites") for s in scans):
        return None
    # A personal grade or model estimate does not strengthen or weaken physical evidence.
    has_photo = any(scan.get("capture_source") == "photo" for scan in scans)
    previous = confidence.review(row | {"ai_grade": ""}, dpi, {}, has_photo=has_photo)
    linked_issue = next((issue for peer in scans[1:] if (issue := confidence.linked_capture_issue(peer))), None)
    review = confidence.review(new | {"ai_grade": ""}, dpi, {}, has_photo=has_photo, linked_issue=linked_issue)
    blocked, lost = _protect(row, new, review)
    sites = lost or missing_sites(new)
    if guided:
        missing = guided_missing(after, (guided.get("rescan_sites") or "").split("|"))
        if missing:
            sites = missing
            blocked = ("Check the extra rows of the original Epson JPEG before handling this card again. "
                       "The requested corners still lack verified backing." if after.get(scan_backing.EXTRA)
                       else "The new scan still misses a requested area or its backing. Keep the saved assessment.")
        elif not all((library / (guided.get(f) or "")).is_file() for f in ("front_file", "back_file")):
            blocked = "The new scan needs both sides. Keep the saved assessment."
        elif not _limit(new):
            blocked = blocked or "There is still too little evidence for a scan limit."
    return {"card_id": row["card_id"], "batch": row.get("batch") or "", "player": row.get("player") or "",
            "old": _limit(row), "new": _limit(new),
            "reason": blocked or (linked_issue.advice if linked_issue else review["limiter"]),
            "previous_reason": previous["limiter"], "previous_level": previous["level"],
            "old_front": row.get("corners_seen") or "", "old_back": row.get("back_corners_seen") or "",
            "front": new.get("corners_seen") or "", "back": new.get("back_corners_seen") or "",
            "level": review["level"], "locations": sites, "state": "protected" if blocked else "pending",
            "before": {s["card_id"]: _snapshot(s) for s in scans}, "after": after, "signature": signature}


def _new_run(label: str, total: int, changes: list[dict]) -> dict:
    return {"id": uuid.uuid4().hex, "label": label, "total": total, "unchanged": total - len(changes),
            "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "changes": changes}


def _summary(run: dict) -> dict:
    counts = Counter(c["state"] for c in run["changes"])
    return {k: v for k, v in run.items() if k != "changes"} | {state: counts[state] for state in STATES}


def _store(run: dict, db) -> None:
    db.execute("INSERT INTO measurement_runs VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
               "SET summary=excluded.summary, changes=excluded.changes",
               (run["id"], json.dumps(_summary(run)), json.dumps(run["changes"])))


def _load(library: Path, run_id: str) -> dict:
    rows = catalogue.review_data(library, "SELECT summary, changes FROM measurement_runs WHERE id=?", (run_id,))
    if not rows:
        raise ApiError("No such measurement review.", HTTPStatus.NOT_FOUND)
    summary, changes = rows[0]
    return json.loads(summary) | {"changes": json.loads(changes)}


def _cut_preview_outdated(library: Path, change: dict, group: list[dict]) -> bool:
    """Both halves of an old pending review may predate cut-aware centering."""
    if len(group) < 2 or not any(capture.intake_cut(row) for row in group):
        return False
    # The old proposal must supply its own receipts. Never borrow an omitted
    # column from a later measurement that is already in the catalogue.
    proposed = dict.fromkeys(MEASURE_COLUMNS, "") | change["after"]
    return not evidence_checks.joint_measurement(library, [row | proposed for row in group])


def history(library: Path, run_id: str = "") -> dict:
    if not run_id:
        rows = catalogue.review_data(library, "SELECT summary FROM measurement_runs ORDER BY rowid DESC")
        return {"runs": [json.loads(row[0]) for row in rows]}
    run = _load(library, run_id)
    groups = None
    for change in run["changes"]:
        if change["state"] != "pending" or len(change.get("before") or {}) < 2:
            continue
        if groups is None:
            groups = _groups(read_catalogue(library)[1])
        if _cut_preview_outdated(library, change, groups.get(change["card_id"], [])):
            # Only project the hold. The archived proposal stays intact and
            # dismissible, and a new measurement can be taken from the files.
            change.update(remeasure=True, new=None, reason=REMEASURE_CUT, level="unrated", front="", back="")
    return _summary(run) | {"changes": [{k: v for k, v in c.items() if k not in ("signature", "before", "after")}
                                        for c in run["changes"]]}


def active(row: dict, record: dict) -> bool:
    """Old requests follow only their original card, and disappear after better measurements."""
    return bool(not protection.held(row) and record.get("reason") and record.get("stamp") == row.get("scanned_at") and
                record.get("revision", "") == (row.get("measurement_revision") or ""))


def grading_hold(row: dict, record: dict) -> bool:
    """Only a protected recheck against this measurement revision pauses a projection."""
    return active(row, record) and bool(record.get("grading_hold") or (
        not record.get("manual") and record.get("limit") and record.get("priority") == 0))


def _hold_id(row: dict, records: dict) -> str:
    record = records.get(row["card_id"], {})
    if not grading_hold(row, record):
        return ""
    return record.get("hold_run") or "legacy"


def queue_records(library: Path) -> dict[str, dict]:
    return {cid: json.loads(data) for cid, data in catalogue.review_data(library, "SELECT card_id, record "
                                                                                "FROM rescan_queue")}


def requests(library: Path, rows: list[dict]) -> dict[str, dict]:
    """The records that ask for a card to be scanned: not of one at PSA, or back in a holder that no scanner takes."""
    sent = set(specimens.sent_in(library, rows)) | capture.saved_targets(library, rows)
    return {cid: record for cid, record in queue_records(library).items() if cid not in sent}


def save_record(db, cid: str, record: dict) -> None:
    db.execute("INSERT OR REPLACE INTO rescan_queue VALUES (?, ?)", (cid, json.dumps(record)))


def _record_protected(db, run: dict, groups: dict) -> None:
    for c in run["changes"]:
        if c["state"] != "protected":
            continue
        cid = c["card_id"]
        row = groups[cid][0]
        existing = db.execute("SELECT record FROM rescan_queue WHERE card_id=?", (cid,)).fetchone()
        record = json.loads(existing[0]) if existing else {}
        if record.get("stamp") != row.get("scanned_at"):
            record = {"stamp": row.get("scanned_at")}
        record["grading_hold"] = bool(c["old"])
        record["hold_run"] = run["id"]
        if record.get("manual") and active(row, record):
            save_record(db, cid, record)
            continue
        record.pop("manual", None)
        record.update(reason=c["reason"], locations=c["locations"], priority=0 if c["old"] and not c["new"] else 2,
                      limit=c["old"], revision=row.get(REVISION) or "")
        save_record(db, cid, record)


def _check(library: Path, change: dict, group: list[dict], undo_id: str = "", *, records=None, listing=False) -> None:
    expected = change["before"]
    if undo_id:
        expected = dict.fromkeys(expected, change["after"] | {REVISION: undo_id})
    # Reviews saved before per-corner backing was recorded have these
    # columns implicitly empty. A new nonempty observation still invalidates them.
    defaults = dict.fromkeys((scan_backing.COLUMN, scan_backing.EXTRA, scan_backing.CONFLICT,
                              scan_backing.ASSESSMENT, *scan_backing.OPTIONAL_READINGS), "")
    expected = {cid: defaults | values for cid, values in expected.items()}
    # A later protected attempt can leave every saved measurement unchanged.
    # Neither an old preview nor undo can clear that newer warning.
    if group:
        current = _hold_id(group[0], queue_records(library) if records is None else records)
        if current != ("" if undo_id else change.get("hold_run", "")):
            raise ApiError("A newer measurement check changed this review. Preview it again.", HTTPStatus.CONFLICT)
    if ({r["card_id"]: _snapshot(r) for r in group} != expected
            or _signature(library, group, cached=listing) != change["signature"]):
        raise ApiError(f"{change['card_id']} changed since this review. No changes applied. Preview it again.",
                       HTTPStatus.CONFLICT)


def _mark_first_undo(row: dict, run_id: str) -> None:
    """Undoing a first measurement prevents automatic remeasurement on the next idle tick."""
    if not any(row.get(k) for k in MEASURE_COLUMNS):
        row[REVISION] = "undone-" + run_id


def _assign(change: dict, group: list[dict], run_id: str, undo: bool = False) -> None:
    for row in group:
        grader.bind_legacy_estimate(row)
        if undo:
            row.update(change["before"][row["card_id"]])
            _mark_first_undo(row, run_id)
        else:
            row.update(change["after"], measurement_revision=run_id)
    change["state"] = "undone" if undo else "saved"


def decide(app, options: dict, *, on_commit=None) -> dict:
    """All selected changes succeed together. The client cannot supply grades, findings or undo values."""
    action, ids = options.get("action"), options.get("card_ids")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ApiError("Choose apply, dismiss or undo.")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        raise ApiError("Choose at least one card to review.")
    with app.lock:
        app._require_idle_writer()
        run = _load(app.library, str(options.get("run_id") or ""))
        src, dst = ACTIONS[action]
        wanted = set(ids)
        chosen = [c for c in run["changes"] if c["card_id"] in wanted and c["state"] == src]
        if len(chosen) != len(ids):
            raise ApiError("The selection changed or includes a protected measurement. Refresh the review.",
                           HTTPStatus.CONFLICT)
        update = None
        if action == "dismiss":
            for c in chosen:
                c["state"] = dst
        else:
            columns, rows = read_catalogue(app.library)
            if action == "undo":
                from card_grading import copy_positions
                copy_positions.require(app.library, rows, wanted)
            if action == "apply" and evidence_checks.holds(app.library, rows, wanted):
                raise ApiError("The evidence changed since this review. Check both sides and the original files.",
                               HTTPStatus.CONFLICT)
            groups = _groups(rows)
            records = queue_records(app.library)
            for c in chosen:
                group = groups.get(c["card_id"], [])
                _check(app.library, c, group, run["id"] if action == "undo" else "", records=records)
                # Pending proposals can predate the checks used by a new preview.
                if action == "apply":
                    if issue := confidence.location_issue(c["after"]):
                        raise ApiError(issue.advice, HTTPStatus.CONFLICT)
                    # The linked scan retains its original request after the guided session ends.
                    for scan in group:
                        if scan.get("rescan_run") == run["id"] and guided_missing(
                                c["after"], (scan.get("rescan_sites") or "").split("|")):
                            raise ApiError("A requested area or its backing is still missing.", HTTPStatus.CONFLICT)
                    if reason := backing_issue(group[0], c["after"]):
                        raise ApiError(reason, HTTPStatus.CONFLICT)
                    if _cut_preview_outdated(app.library, c, group):
                        raise ApiError(REMEASURE_CUT, HTTPStatus.CONFLICT)
                _assign(c, group, run["id"], action == "undo")
            update = columns, rows
        def persist(db):
            _store(run, db)
            if on_commit:
                on_commit(db)

        title = {"apply": "Applied measurements", "undo": "Undid measurements",
                 "dismiss": "Dismissed measurements"}[action]
        activity.commit(app.library, title, update, review=persist, kind="measure", run_id=run["id"], subjects=ids)
        return _summary(run)


def measure(app, rows: list[dict], wanted: set[str], label: str, job: Job | None = None, *,
            preview: bool = True, linked: tuple[list[str], list[dict]] | None = None) -> tuple[int, dict]:
    """Measure copies only. Re-read the live rows under lock so edits made during a long job survive.

    Legacy callers can populate a new scan. Replacing an existing limit needs an explicit decision.
    A physical rescan link is committed with its review, never halfway through a join.
    """
    held = evidence_checks.holds(app.library, rows, wanted)
    if linked and held:
        raise ApiError("Check the original files and paired faces before linking these scans.", HTTPStatus.CONFLICT)
    groups = [g for g in _groups(rows).values() if any(s["card_id"] in wanted for s in g)
              and held.get(g[0]["card_id"]) not in ("pair", "protected", scan_backing.POSITIONS)]
    dpi = finest_scans(rows)
    changes, centred = [], 0
    records = queue_records(app.library)
    guided = {s["same_as"]: s for s in rows if linked and s["card_id"] in wanted and s.get("rescan_step")}
    if job:
        job.at(STEP_MEASURE, 0, len(groups))
    for i, group in enumerate(groups, 1):
        if job and job.stop.is_set():
            return 0, {}
        cid = group[0]["card_id"]
        change = _change(app.library, group, dpi[cid], guided.get(cid),
                         reconfirm=grading_hold(group[0], records.get(cid, {})))
        outcome = (change["after"] if change else group[0]).get(scan_backing.COLUMN)
        if linked and outcome == "print":
            raise ApiError(scan_backing.PRINT_ADVICE, HTTPStatus.CONFLICT)
        if linked and outcome == "alignment" and any(r.get("source_digest") for r in group):
            raise ApiError(scan_backing.ALIGNMENT_ADVICE, HTTPStatus.CONFLICT)
        if change:
            change["hold_run"] = _hold_id(group[0], records)
            changes.append(change)
        centred += bool((change["after"] if change else group[0]).get("centering_worst"))
        if job:
            job.at(STEP_MEASURE, i, len(groups))
    if set(guided) - {change["card_id"] for change in changes}:
        raise ApiError("Both faces of this copy must be available for a guided comparison. "
                       "Check the images and keep protected cards out of the feeder.", HTTPStatus.CONFLICT)
    run = _new_run(label, len(groups), changes)
    for scan in guided.values():
        scan["rescan_run"] = run["id"]
    with app.lock:
        if job and job.stop.is_set():
            return 0, {}
        columns, current = linked or read_catalogue(app.library)
        fresh = _groups(current)
        if evidence_checks.holds(app.library, current, wanted) != held:
            raise ApiError("The scan evidence changed while measuring. Check the saved scans.", HTTPStatus.CONFLICT)
        update = linked
        current_records = queue_records(app.library)
        for change in changes:
            group = fresh.get(change["card_id"], [])
            _check(app.library, change, group, records=current_records)
            if not preview and change["card_id"] not in guided and change["state"] == "pending" and (
                    change["old"] == change["new"] or not any(change["before"][change["card_id"]].values())
                    or (linked and change["old"] is None)):
                _assign(change, group, run["id"])
                update = columns, current

        def persist(db):
            _store(run, db)
            _record_protected(db, run, fresh)

        reply = _summary(run)
        if linked:
            originals = {r["same_as"] for r in current if r["card_id"] in wanted and r.get("same_as")}
            reply["activity_id"] = activity.commit(
                app.library, "Linked rescans", update, review=persist, subjects=wanted | originals,
                kind="link", focus=min(wanted), run_id=run["id"])
        elif update:
            activity.commit(app.library, "Measured scans", update, review=persist, kind="measure", run_id=run["id"])
        else:
            catalogue.commit_review(app.library, persist)
        if job:
            job.run_id = run["id"]
        return centred, reply


def _decision_data(raw, kind):
    # An unreadable decision cannot suppress a new suggestion or break the
    # collection view. Leave the original run intact for investigation.
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _kept_decisions(library: Path, wanted: set[str]):
    """Consult existing history without requiring a separate Activity record."""
    ids = []
    for run_id, data in catalogue.review_data(library, "SELECT id, summary FROM measurement_runs ORDER BY rowid DESC"):
        run = _decision_data(data, dict)
        if run_id and run.get("id") == run_id and (run.get("dismissed") or run.get("undone")):
            ids.append(run_id)
    # Read only runs with decisions, in small batches since a single run can cover the whole collection.
    for offset in range(0, len(ids), 16):
        batch = tuple(ids[offset:offset + 16])
        query = "SELECT id, changes FROM measurement_runs WHERE id IN (" + ",".join("?" for _ in batch) + ")"
        for run_id, data in catalogue.review_data(library, query, batch):
            for change in _decision_data(data, list):
                if (not isinstance(change, dict) or not isinstance(change.get("card_id"), str)
                        or change["card_id"] not in wanted or change.get("state") not in ("dismissed", "undone")
                        or not change.get("signature") or not isinstance(change.get("before"), dict)
                        or not change["before"] or not all(isinstance(v, dict) for v in change["before"].values())):
                    continue
                if change["state"] == "undone":
                    for before in change["before"].values():
                        _mark_first_undo(before, run_id)
                yield change


def review_ids(library: Path, rows: list[dict], records: dict, holds: dict, *,
               waiting: bool = False, batch: str = "") -> set[str]:
    """Collector-requested checks include older unbound readings. Never add them to the automatic queue."""
    wanted = set()
    for row in rows:
        cid = row["card_id"]
        if ((batch and row.get("batch") != batch) or not duplicates.original(row) or protection.held(row)
                or capture.pair_flagged(row) or holds.get(cid) in ("pair", "protected", scan_backing.POSITIONS)
                or active(row, records.get(cid, {}))):
            continue
        if (is_stale(row) or (waiting and not row.get("corners_seen"))
                or (holds.get(cid) in scan_backing.MEASUREMENT_RECHECKS and any(row.get(k) for k in MEASURE_COLUMNS))):
            wanted.add(cid)
    if not wanted:
        return wanted
    groups = None
    for change in _kept_decisions(library, wanted):
        if groups is None:
            groups = _groups(rows)
        cid = change["card_id"]
        try:
            _check(library, change, groups[cid], records=records, listing=True)
        except ApiError:
            continue  # The scans or readings changed since the decision.
        wanted.remove(cid)
        if not wanted:
            break
    return wanted


def preview(app, options: dict) -> dict:
    scope = options.get("scope")
    batch = str(options.get("batch") or "").strip()
    cid = str(options.get("card_id") or "")
    if not isinstance(scope, str) or scope not in SCOPES or (scope == "card" and not cid):
        raise ApiError("Choose older measurements, waiting cards, all cards or a single card.")
    label = SCOPES[scope] + (" · " + (cid or batch) if cid or batch else "")

    def work(job: Job) -> str:
        job.stoppable = True
        _, rows = read_catalogue(app.library)

        def eligible(row):
            if capture.pair_flagged(row):
                if scope == "card" and row["card_id"] == cid:
                    raise ApiError("Check both sides in Scan repair before measuring this card.")
                return False
            if protection.held(row):
                if scope == "card" and row["card_id"] == cid:
                    raise ApiError(protection.PAUSED)
                return False
            if scope == "card":
                return row["card_id"] == cid
            return duplicates.original(row)

        if scope in ("stale", "waiting"):
            holds = evidence_checks.holds(app.library, rows, grading=True)
            wanted = review_ids(app.library, rows, queue_records(app.library), holds,
                                waiting=scope == "waiting", batch=batch)
        else:
            wanted = {r["card_id"] for r in rows if (not batch or r["batch"] == batch) and eligible(r)}
        if scope == "card" and not wanted:
            raise ApiError("This card is no longer in the library.")
        _, result = measure(app, rows, wanted, label, job)
        job.at("")
        if not result:
            return "Preview cancelled. No measurements changed."
        return (f"Checked {cards_of(result['total'])}. {result['pending']} to review, "
                f"{result['protected']} protected, {result['unchanged']} unchanged.")

    return app.start("Preview measurements", work, writes_catalogue=False, kind="preview")
