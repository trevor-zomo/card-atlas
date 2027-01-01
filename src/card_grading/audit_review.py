"""Check old automatic Mac identities against a local guide, without feeding a card.

Use a closed, backed-up CardAtlas collection. This command never opens a device,
starts a service, changes an identification, or imports an edited spreadsheet.
By default it only reports observations. A separate option places proven disputes
in the existing review queue as one reversible catalogue decision.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from card_grading import (
    activity,
    backup_publication,
    capture,
    catalogue,
    duplicates,
    match_evidence,
    offline,
    page_history,
    page_identity,
    pricedb,
    prices,
    reader_audit,
    reader_images,
    reader_pipe,
)
from card_grading.app_settings import ApiError, Job, _safe_card_id

CHANGED = "The catalogue, set lists, reader or pictures changed. Start a new check."
UNREADY = "Open and reconcile this collection in CardAtlas before checking earlier Mac readings."


@contextmanager
def _database(library: Path, name: str):
    path = library / name
    if not path.is_file() or path.is_symlink() or backup_publication.pending(library):
        raise ApiError(UNREADY)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db


def _guide(library: Path) -> bytes:
    """Export one committed guide. Run schema setup and export only on a disposable snapshot."""
    with tempfile.TemporaryDirectory(prefix="cardatlas-lists-") as folder:
        local = Path(folder)
        with _database(library, pricedb.DB_FILE) as db:
            db.row_factory = sqlite3.Row
            if not pricedb._get_meta(db, "revision"):
                raise ApiError(UNREADY)
            for kind, name in (("guide", pricedb.GUIDE_FILE), ("checklist", pricedb.CHECKLIST_FILE)):
                if ((catalogue.csv_mirror() and (library / name).is_symlink())
                        or pricedb.needs_import(db, library, kind)):
                    raise ApiError(UNREADY)
            with closing(sqlite3.connect(local / pricedb.DB_FILE)) as frozen:
                db.backup(frozen)
        guide = offline.guide_export(local, sync=False)
    if not guide.get("sets"):
        raise ApiError("Load the local sports-card set lists before checking earlier Mac readings.")
    return json.dumps(guide, separators=(",", ":")).encode()


@dataclass
class _Snapshot:
    revision: str
    mirror: str
    columns: list[str]
    rows: list[dict]
    reserved: set[str]
    journal: tuple


def _conflicts(library: Path, rows: list[dict], journal: tuple) -> set[str]:
    """A reused page can have a new filename or a different JPEG wrapper."""
    disputed, protected = page_identity.review(library, rows, journal=journal)
    return activity.shared_images(library, rows) | disputed | set(protected)


def _snapshot(library: Path) -> _Snapshot:
    """Read the saved rows and ownership decisions without migrating a database or allocating specimen IDs."""
    path = library / catalogue.CATALOGUE_FILE
    with _database(library, catalogue.CATALOGUE_DB_FILE) as db:
        meta = catalogue._get_meta(db)
        mirror = catalogue.mirror_revision(path)
        pending_edit = catalogue.csv_mirror() and (
            path.is_symlink() or mirror != catalogue._seen_sha256(meta)
            or not catalogue._db_matches_csv(meta, catalogue._csv_signature(path)))
        if (not meta.get("revision") or pending_edit
                or db.execute("SELECT 1 FROM import_publications UNION ALL SELECT 1 FROM image_recovery").fetchone()):
            raise ApiError(UNREADY)
        columns, rows = catalogue._read_db_rows(db, meta)
        journal = page_history.snapshot(library, db=db)
        drafts = {cid for cid, in db.execute("SELECT card_id FROM identity_reviews")}
        sent = set(db.execute("""SELECT c.card_id,c.scanned_at FROM capture_identities c
                                 JOIN grading_submissions s ON c.specimen_id=s.specimen_id
                                 WHERE s.voided_at IS NULL"""))
    if len({r.get("card_id") for r in rows}) != len(rows) or any(not r.get("card_id") for r in rows):
        raise ApiError(UNREADY)
    # Inspect all owners before selecting a batch. A shared image could be the
    # reason two readings disagree, even if only one owner is being checked.
    reserved = drafts | capture.saved_targets(library, rows) | _conflicts(library, rows, journal)
    for row in rows:
        if (row["card_id"], row.get("scanned_at") or "") in sent:
            reserved.add(row["card_id"])
        if row.get("duplicate") == duplicates.RESCAN:
            reserved.update((row["card_id"], row.get("same_as") or ""))
    return _Snapshot(meta["revision"], mirror, columns, rows, reserved, journal)


def _eligible(library: Path, row: dict, reserved: set[str]) -> bool:
    # Drafts are already reserved. Check the saved pair itself, without
    # starting the interactive review's checklist import on a closed library.
    return (row["card_id"] not in reserved and reader_audit.eligible(row) and not row.get("read_warning")
            and reader_images.managed_pair(row) and reader_images.current(library, row)
            and not reader_images.previous_pair_issue(library, row)
            and match_evidence.scan_size(library, row) != "conflict")


def _flag(row: dict, finding: reader_audit.Finding) -> dict:
    warning = reader_audit.warning(finding)
    if not warning or warning not in match_evidence.PAIR_WARNINGS:
        raise ApiError(CHANGED)
    saved = row | {"read_warning": warning}
    if any(row.get(k) for k in (*prices.PRICE_FIELDS, "price_dearest")):
        saved["price_binding"] = "review"
    if match_evidence.pair_hold(saved) != warning:
        raise ApiError(CHANGED)
    return saved


def run(library: Path, helper: Path, *, batch="", card_ids=(), flag_disputes=False) -> dict:
    """Inspect one selection. No automatic acceptance, pricing, linking, rotation or remeasurement."""
    root = library.resolve(strict=True)
    if not helper.is_absolute() or helper.resolve(strict=True).is_relative_to(root):
        raise ApiError("Select the installed local Mac reader outside the collection.")
    if ((batch and card_ids) or not isinstance(card_ids, (tuple, list)) or not isinstance(batch, str)
            or type(flag_disputes) is not bool):
        raise ApiError("Choose a batch or individual card IDs.")
    ids = {_safe_card_id(cid) for cid in card_ids}
    if len(ids) != len(card_ids):
        raise ApiError("Choose each card only once.")
    initial = _snapshot(root)
    selection = [r for r in initial.rows if (not ids or r["card_id"] in ids) and (not batch or r.get("batch") == batch)]
    if not selection or (ids and len(ids) != len(selection)):
        raise ApiError("That selection is missing from this collection.")
    signature = offline.signature(root)
    guide = _guide(root)
    if offline.signature(root) != signature:
        raise ApiError(CHANGED)
    job = Job("Check earlier Mac readings", flag_disputes)
    results, observed = [], {}
    event = ""
    with reader_audit.session(helper, guide, job) as audit:
        for row in selection:
            cid = row["card_id"]
            if not _eligible(root, row, initial.reserved):
                results.append(dict(card_id=cid, status="excluded", reason="not_eligible", flagged=False))
                continue
            finding = audit.review(root, row)
            if not finding or finding.card_id != cid or (not finding.binding and finding.status != "unresolved"):
                raise ApiError(CHANGED)
            observed[cid] = finding
            results.append(dict(card_id=cid, status=finding.status, reason=finding.reason, flagged=False))

        disputed = {cid for cid, finding in observed.items() if finding.status == "disputed"}
        with capture.catalogue_lock(root):
            current = _snapshot(root)
            if current != initial:
                raise ApiError(CHANGED)
            rows = {row["card_id"]: row for row in current.rows}

            def check(ids, journal):
                # Another file can become an alias without changing the chosen
                # row's bytes, its reader binding or the catalogue revision.
                if set(ids) & _conflicts(root, current.rows, journal):
                    raise ApiError(CHANGED)
                for cid in ids:
                    if observed[cid].binding and not audit.current(root, rows[cid], observed[cid]):
                        raise ApiError(CHANGED)
                if (offline.signature(root) != signature
                        or catalogue.mirror_revision(root / catalogue.CATALOGUE_FILE) != current.mirror):
                    raise ApiError(CHANGED)

            check(observed, current.journal)
            if flag_disputes and disputed:
                def check_record(db, _event_id):
                    if catalogue._get_meta(db).get("revision") != current.revision:
                        raise ApiError(CHANGED)

                def before_commit():
                    # A retired file can reappear without editing any catalogue
                    # row. Resolve history again while the flag is reversible.
                    with _database(root, catalogue.CATALOGUE_DB_FILE) as db:
                        check(disputed, page_history.snapshot(root, db=db))

                updates = [_flag(row, observed[cid]) if cid in disputed else row for cid, row in rows.items()]
                event = activity.commit(root, "Flagged conflicting Mac readings", (current.columns, updates),
                                        subjects=sorted(disputed), after_record=check_record,
                                        before_commit=before_commit)
                for item in results:
                    item["flagged"] = item["card_id"] in disputed

    return dict(results=results, activity_id=event, counts=dict(Counter(r["status"] for r in results)),
                policy=reader_audit.POLICY)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--library", required=True, type=Path, help="Existing, backed-up CardAtlas collection")
    parser.add_argument("--mac-reader", required=True, type=Path, help="Absolute path to the trusted CardAtlasReader")
    choose = parser.add_mutually_exclusive_group()
    choose.add_argument("--batch", help="Exact batch name")
    choose.add_argument("--card-id", action="append", default=[], help="One exact ID, repeat for additional cards")
    parser.add_argument("--flag-disputes", action="store_true",
                        help="Send conflicting pairs to review as one undoable change. Otherwise only print results.")
    args = parser.parse_args(argv)
    if args.batch is not None and not args.batch.strip():
        parser.error("Enter the exact name of one batch.")
    try:
        result = run(args.library, args.mac_reader, batch=args.batch or "", card_ids=args.card_id,
                     flag_disputes=args.flag_disputes)
    except (OSError, ApiError, ValueError, sqlite3.Error, pricedb.PriceDbError, reader_pipe.Stopped) as exc:
        parser.error(str(exc) or "The local check stopped.")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
