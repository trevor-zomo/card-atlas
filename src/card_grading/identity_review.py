"""Review unassigned cards against the local checklist without changing saved identities."""

from __future__ import annotations

import hashlib
import json
import stat
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple

from card_grading import (
    activity,
    capture,
    capture_quality,
    catalogue,
    checklist_search,
    dashboard,
    duplicates,
    grader,
    identify,
    identify_media,
    identity_drafts,
    match_evidence,
    page_history,
    page_identity,
    pricedb,
    prices,
    protection,
    reader_images,
    rescan_center,
    scanner_evidence,
    sets,
)
from card_grading.app_cards import (
    CODE_FIELDS,
    _library_file,
    clean_field,
    intact_measure_media,
    intact_sources,
    measure_centering,
    measurement_groups,
    reconcile_measurement_groups,
    remeasure_groups,
    same_card,
)
from card_grading.app_settings import (
    MAX_FIELD_LENGTH,
    READER_MODEL,
    READER_URL,
    STEP_READ,
    ApiError,
    Job,
    _safe_card_id,
    read_catalogue,
)
from card_grading.checklist_search import checklist_key, name_key
from card_grading.duplicates import linked_owners

CONFLICT = "This card changed. Refresh and check both sides before confirming."
# The format-1 Mac reader has no physical scale. Recognize only its specific
# size caveat, including on previously staged readings that lack a confidence flag.
MAC_SIZE_NOTE = "Read on Mac: The same card in two sizes: a photo does not show which one this is."
PAGE_DISPUTE = ("An original image may belong to more than one pair. "
                "Compare both faces and restore the correct originals before identifying this card.")
SIZE_WARNING = match_evidence.SIZE_WARNING
READ_FIELDS = (*CODE_FIELDS, "team", "player_position", "identify_note", "read_front", "read_back", "read_number",
               "read_warning", "read_listed")


def measured_targets(rows: list[dict], changed: set[str], shared_before: set[str]) -> set[str]:
    """Return cards whose measurements ``remeasure_groups`` actually refreshed."""
    if not changed:
        return set()
    groups = same_card(rows)
    affected = changed | {scan["card_id"] for cid in changed for scan in groups.get(cid, ())}
    measured_groups = measurement_groups(rows)
    measured = set()
    for row in rows:
        cid = row["card_id"]
        if (cid not in affected or cid in shared_before or not row.get("front_file")
                or protection.held(row) or capture.pair_flagged(row) or match_evidence.pair_hold(row)):
            continue
        measured.add(cid)
        for peer in measured_groups.get(cid, ()):
            if peer["card_id"] not in shared_before and not match_evidence.pair_hold(peer):
                measured.add(peer["card_id"])
    return measured


def comparison_version(library: Path, rows: list[dict], cid: str, *, records: dict | None = None) -> str:
    """Bind a decision to both faces and the confirmed or suspended passes of this copy."""
    owners = linked_owners(rows, {cid})
    versions = []
    for row in rows:
        if row["card_id"] in owners:
            draft = (records or {}).get(row["card_id"], {}).get("revision", "")
            versions.append((activity.version(row), identity_drafts.signature(library, row), draft))
    return hashlib.sha256(json.dumps(sorted(versions)).encode()).hexdigest()


def reader_scope(rows: list[dict], row: dict) -> set[str]:
    """Return ``row`` and, for a pending directed rescan, its existing comparison target."""
    scope = {row["card_id"]}
    if duplicates.pending(row) and (target := (row.get("rescan_target") or "").strip()):
        if any(other["card_id"] == target for other in rows):
            scope.add(target)
    return scope


def current_reader_target(row: dict, target: dict | None) -> bool:
    """Only the original selected at capture can support a directed reading."""
    return bool(target and target["card_id"] == row.get("rescan_target") and duplicates.original(target)
                and not protection.held(target) and not capture.pair_flagged(target)
                and not match_evidence.pair_hold(target)
                and row.get("rescan_stamp") and row["rescan_stamp"] == target.get("scanned_at")
                and (not row.get("rescan_code") or row["rescan_code"] == target.get("card_code")))


def _pending_target_valid(row: dict, rows: list[dict]) -> bool:
    """Verify a directed pending rescan still points to its original target."""
    target_id = row.get("rescan_target") or ""
    if not target_id:
        return not (row.get("rescan_stamp") or row.get("rescan_code"))
    target = next((other for other in rows if other["card_id"] == target_id), None)
    return bool(target_id.strip()) and current_reader_target(row, target)


def _reader_proposed_links(rows: list[dict], row: dict) -> tuple[tuple[str, str], ...]:
    """Return the proposed link for a pending directed rescan whose target exists in ``rows``."""
    if duplicates.pending(row) and (target := (row.get("rescan_target") or "").strip()):
        if target != row["card_id"] and any(other["card_id"] == target for other in rows):
            return ((row["card_id"], target),)
    return ()


def check_reader_positions(library: Path, rows: list[dict], row: dict) -> None:
    """Reject existing feeder-position conflicts and proposed same-load directed rescans."""
    from card_grading import copy_positions

    scope = reader_scope(rows, row)
    proposed = _reader_proposed_links(rows, row)
    if proposed:
        copy_positions.require(library, rows, scope, proposed=proposed)
    else:
        copy_positions.check_change(library, rows, scope)


def _peer_pair_conflict(library: Path, row: dict, *, records: dict | None = None) -> bool:
    """True when a linked peer or comparison target carries an unresolved pair dispute."""
    if capture.pair_flagged(row) or match_evidence.pair_hold(row) or needs_pair_check(library, row, records=records):
        return True
    record = identity_drafts.current(library, row, identity_drafts.records(library) if records is None else records)
    return bool(_pair_problem(_reading(row, record)))


def reader_group_issue(library: Path, rows: list[dict], row: dict, *, records: dict | None = None) -> str:
    """Block identity and reader actions when a linked peer or directed target is conflicted or protected."""
    cid = row["card_id"]
    scope = reader_scope(rows, row)
    owners = linked_owners(rows, scope)
    target_id = (row.get("rescan_target") or "").strip() if duplicates.pending(row) else ""
    peers = [other for other in rows if other["card_id"] in owners and other["card_id"] != cid]
    if not peers:
        return ""
    if records is None:
        records = identity_drafts.records(library, ids=[other["card_id"] for other in peers])
    for other in peers:
        if _peer_pair_conflict(library, other, records=records):
            return "Check the linked scan pair in Identify cards before saving this reading."
        if target_id and other["card_id"] == target_id and protection.check_image(library, rows, other):
            return "The selected original has protected images. Review both scans in Matches before reading."
    return ""


def _kept_originals_valid(library: Path, row: dict) -> bool:
    """Any implicit kept pre-turn original under originals/ must be a regular file or absent."""
    root = library.resolve()
    for side in ("front", "back"):
        if kept := identify_media.kept_original_rel(row.get(side + "_file") or ""):
            state, _ = reader_images.file_state(root, kept)
            if not reader_images.usable_kept_original(root, kept, state):
                return False
    return True


def _row_reader_broken(library: Path, row: dict, *, allow_repeat: bool = False,
                       allow_imageless: bool = False) -> bool:
    """True when ``row`` cannot supply intact, decodable working images for a reader baseline."""
    if not _kept_originals_valid(library, row):
        return True
    if not intact_measure_media(library, row):
        return True
    if reader_images.managed_pair(row):
        issue = reader_images.working_pair_issue(library, row)
        if allow_repeat and issue == match_evidence.REPEATED_FACE:
            return False
        return bool(issue)
    if not intact_sources(library, row):
        return True
    front, back = row.get("front_file") or "", row.get("back_file") or ""
    if not front:
        return not (allow_imageless and not back)
    # Older and front-only records may legitimately have no back.
    # A regular file alone does not establish that any pixels survived.
    return any(not page_identity.pixels(_library_file(library, path))
               for path in (front, back) if path)


def broken_reader_groups(library: Path, rows: list[dict], selected: set[str], *,
                         allow_repeat: set[str] | None = None,
                         allow_imageless: set[str] | None = None) -> set[str]:
    """A missing or unreadable pass at the start of a read cannot become its accepted baseline.

    Check every selected card and every existing member of its physical-copy
    group. A pending directed rescan passes its comparison target in ``selected``.
    Printing matches and unrelated copies do not participate.
    """
    if not selected:
        return set()
    groups = duplicates.copy_groups(rows)
    broken: set[str] = set()
    for row in rows:
        cid = row["card_id"]
        if cid in broken:
            continue
        group = groups.get(cid)
        if group:
            if group.isdisjoint(selected):
                continue
            if _row_reader_broken(library, row):
                broken.update(group)
        elif cid in selected:
            # Standalone cards may still enter a pair-hold/repeat path on themselves
            # when explicitly permitted, while corrupt, empty, or unintact faces block.
            if _row_reader_broken(
                library, row,
                allow_repeat=allow_repeat is None or cid in allow_repeat,
                allow_imageless=bool(allow_imageless and cid in allow_imageless),
            ):
                broken.add(cid)
    return broken


def require_reader_pages(library: Path, rows: list[dict], subjects: set[str]) -> None:
    """Distinct working files can still carry the same page with conflicting partners."""
    if subjects & identify_media.disputed_pages(library, rows):
        raise ApiError(PAGE_DISPUTE, HTTPStatus.CONFLICT)


def commit_guard(library: Path, rows: list[dict], subjects: set[str], *,
                 observed: reader_images.ReadPair | None = None, edited=None,
                 reviewed: tuple[tuple[dict, str], ...] = (),
                 files: dict[str, tuple[str, str]] | None = None,
                 intact: tuple[dict, ...] = (),
                 review_pages: bool = False, distinct: set[str] | None = None, extra=None):
    """Recheck shared ownership, edited media, byte snapshots, and observed pair evidence right before SQLite commit."""
    guarded = set(subjects)
    # A split can change ownership without publishing any measurement. The
    # healthy members of the former group must still have separate files.
    unshared = guarded | (distinct or set())
    paths = tuple(edited) if edited else ()
    expected_files = dict(files) if files else None
    intact_rows = tuple(intact)
    if (not unshared and not paths and observed is None and not reviewed
            and not expected_files and not intact_rows and extra is None):
        return None

    def verify() -> None:
        if unshared:
            activity.require_unshared(library, rows, unshared)
        if guarded and review_pages:
            require_reader_pages(library, rows, guarded)
        if paths:
            activity.require_editable(library, paths, rows, subjects=guarded or None)
        if observed is not None:
            observed.recheck()
        # A working face can be replaced in place without acquiring a second
        # owner. Use the pre-edit fields, since confirming changes the identity.
        for row, expected in reviewed:
            if identity_drafts.signature(library, row) != expected:
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        if expected_files:
            reader_images.verify_files(library, expected_files)
        for row in intact_rows:
            if not intact_sources(library, row):
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        if extra is not None:
            extra()

    return verify


def _eligible(library, row: dict, *, checklist=None) -> bool:
    return duplicates.original(row) and (
        not row.get("card_code") or capture_quality.pair_flagged(row)
        or bool(match_evidence.pair_hold(row)) or bool(_saved_conflict(library, row))
        or bool(row.get("inherited_set") and sets.product_warning(row, checklist or sets.load_checklist(library))))


def _saved_conflict(library, row: dict) -> str:
    """A code or a second reading cannot silently clear a dispute on the recorded faces."""
    if row.get("read_by") != identify.BY_HAND and row.get("card_code"):
        return _pair_problem(row) or reader_images.previous_pair_issue(library, row)
    return ""


def _pair_problem(reading: dict, size: str = "") -> str:
    """A conflict needs an explicit check even if a checklist entry fits one of the scans."""
    if size == "conflict" or reading.get("read_warning") == SIZE_WARNING:
        return SIZE_WARNING
    if capture_quality.pair_flagged(reading):
        return capture_quality.PAIR
    return match_evidence.pair_hold(reading)


def _warning(reading: dict) -> str:
    return _pair_problem(reading) or reading.get("read_warning") or reading.get("identify_note") or ""


def _reading(row: dict, record: dict) -> dict:
    # Staging a new text suggestion cannot silently dismiss an earlier pairing warning.
    return (record.get("reading") or row) | {"capture_checks": row.get("capture_checks") or "",
                                             "note": row.get("note") or ""}


def needs_pair_check(library, row: dict, *, records=None) -> bool:
    """Check before the first field edit, while staged evidence still matches the original row."""
    if _saved_conflict(library, row):
        return True
    if not _eligible(library, row) and not (row.get("duplicate") == duplicates.RESCAN and not row.get("card_code")):
        return False
    record = identity_drafts.current(library, row, identity_drafts.records(library) if records is None else records)
    return bool(_pair_problem(_reading(row, record), match_evidence.scan_size(library, row)))


def retain_pair_check(library, row: dict) -> None:
    """Turning or swapping the same two images expires a draft without resolving a disputed pair."""
    if capture_quality.pair_flagged(row) or not needs_pair_check(library, row):
        return
    checks = json.loads(row.get("capture_checks") or "[]")
    row["capture_checks"] = json.dumps([*checks, {"code": "pair", "side": ""}])
    prices.forget_prices(row)


def _effective_later(record: dict, linked_key: str = "") -> bool:
    return bool(record.get("later")) and (record.get("linked_shared") or "") == linked_key


def _cached_file_state(root: Path, rel: str) -> tuple[str, str]:
    """Match ``reader_images.file_state`` using the stat-keyed digest cache for intact regular files."""
    if not rel:
        return "empty", ""
    raw = Path(rel)
    if raw.is_absolute() or not raw.parts or ".." in raw.parts:
        return reader_images.file_state(root, rel)
    path = root / raw
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing", ""
    except OSError:
        return reader_images.file_state(root, rel)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return reader_images.file_state(root, rel)
    try:
        if path.resolve() != path:
            return reader_images.file_state(root, rel)
    except (OSError, RuntimeError, ValueError):
        return reader_images.file_state(root, rel)
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    digest = scanner_evidence._digest_at(path, stamp)
    return ("file", digest) if digest else reader_images.file_state(root, rel)


def _media_states(library: Path, rows: list[dict], card_ids: set[str], *,
                  exact: bool = False) -> dict[str, tuple[str, str]]:
    if exact:
        return reader_images.snapshot_files(library, rows, card_ids)
    root = library.resolve()
    states: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row.get("card_id") not in card_ids:
            continue
        for rel in reader_images._row_media_paths(row):
            if rel not in states:
                states[rel] = _cached_file_state(root, rel)
    return states


def item_version(library: Path, rows: list[dict] | None, row: dict, record: dict, *,
                 signature: str | None = None, exact: bool = False) -> str:
    """Bind an identity queue item to its working pair, linked passes, and kept/archived originals."""
    sig = identity_drafts.signature(library, row) if signature is None else signature
    base = identity_drafts.version_for(sig, record)
    if rows is None:
        return base
    cid = row["card_id"]
    peer_ids = linked_owners(rows, {cid}) - {cid}
    peers = {r["card_id"]: activity.version(r) for r in rows if r["card_id"] in peer_ids}
    files = _media_states(library, rows if peers else [row], {cid, *peers}, exact=exact)
    working = {row.get(side + "_file") or "" for side in ("front", "back") if row.get(side + "_file")}
    if not peers and all(state == "missing" for rel, (state, _) in files.items() if rel not in working):
        return base
    context = hashlib.sha256(json.dumps((peers, files), sort_keys=True).encode()).hexdigest()
    return f"{base}.{context}"


def _item(library, row: dict, record: dict, size: str | None = None, *, linked_key: str = "",
          rows: list[dict] | None = None) -> dict:
    reading = _reading(row, record)
    # Staged readings already carry the size check. A collector can also search
    # and confirm a card manually before a reader has ever seen it.
    if size is None and not record.get("reading"):
        size = match_evidence.scan_size(library, row)
    status = "waiting"
    if _effective_later(record, linked_key):
        status = "later"
    elif (record.get("reading") or row.get("identify_note") or row.get("read_by") == identify.BY_HAND
          or match_evidence.pair_hold(row)):
        status = "suggested" if record.get("suggestions") and not _warning(reading) else "review"
    check = _saved_conflict(library, row)
    if check and status == "waiting":
        status = "review"
    return {"card_id": row["card_id"], "status": status, "version": item_version(library, rows, row, record),
            "check_pair": bool(check or _pair_problem(reading, size or "")),
            "read": bool(record.get("reading")), "can_read": row.get("read_by") != identify.BY_HAND}


def _page_hold_key(library: Path, disputed: set[str]) -> str:
    """A page restored or exchanged elsewhere must reopen a deferred dispute."""
    from card_grading import evidence_checks

    media = evidence_checks.media_revision(library, catalogue.revision(library))
    return "pages:" + hashlib.sha256(json.dumps([media, sorted(disputed)]).encode()).hexdigest()


class ReviewNotice(NamedTuple):
    """A shared-file or original-page warning, bound to all its contributing evidence."""

    key: str
    warning: str
    direct: bool
    page_dispute: bool
    faces: str
    links: tuple[dict, ...]

    def detail(self) -> dict:
        fields = {"shared_image": True}
        if self.faces:
            fields["shared_faces"] = self.faces
        if self.page_dispute:
            fields["page_dispute"] = True
        return fields

    def hold(self, item: dict, record: dict) -> None:
        later = not self.direct and _effective_later(record, self.key)
        item.update(self.detail(), status="later" if later else "review", check_pair=True,
                    pair_hint=self.warning, can_read=False)


def _later_key(library: Path, rows: list[dict], cid: str) -> str:
    notice = review_notices(library, rows).get(cid)
    return notice.key if notice else ""


def _catalogue_for_links(library: Path, rows: list[dict], shared: set[str]) -> list[dict]:
    """Use the full library when a caller passes a single-card slice alongside library-wide shared IDs."""
    if not shared:
        return rows
    row_ids = {cid for row in rows if (cid := (row.get("card_id") or "").strip())}
    if shared <= row_ids:
        return rows
    try:
        _, full = read_catalogue(library)
    except (ApiError, OSError):
        return rows
    if full and row_ids <= {cid for row in full if (cid := (row.get("card_id") or "").strip())}:
        return full
    return rows


def _linked_shared_detail(rows: list[dict], cid: str, conflicts: list[set[tuple[str, str, str]]],
                          direct_shared: set[str], groups: dict[str, set[str]]) -> dict:
    """Describe a shared-file hold caused by a confirmed rescan or suspended owner transfer."""
    group = groups.get(cid)
    if not group:
        return {}
    peers = sorted((group - {cid}) & direct_shared)
    if not peers:
        return {}
    by_id = {r["card_id"]: r for r in rows}
    links, rescan_ids, suspended_ids = [], [], []
    for peer_id in peers:
        peer = by_id.get(peer_id, {})
        if peer.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN:
            links.append({"card_id": peer_id, "kind": "rescan", "action": "separate_copy"})
            rescan_ids.append(peer_id)
        else:
            links.append({"card_id": peer_id, "kind": "suspended", "action": "resolve_match"})
            suspended_ids.append(peer_id)
    peer_set = set(peers)
    affected = [conflict for conflict in conflicts if any(owner in peer_set for owner, _, _ in conflict)]
    owners = set().union(*affected) if affected else set()
    labels = sorted({(owner, side) for owner, side, _ in owners},
                    key=lambda p: (p[0] not in peer_set, p[0], p[1] != "front"))
    faces = [f"{owner} {side}" for owner, side in labels[:6]]
    if len(labels) > len(faces):
        faces.append(f"{len(labels) - len(faces)} more")
    listed = ", ".join(peers[:3]) + (f" and {len(peers) - 3} more" if len(peers) > 3 else "")
    verb = "shares" if len(peers) == 1 else "share"
    if rescan_ids and not suspended_ids:
        noun = "Linked rescan" if len(peers) == 1 else "Linked rescans"
        route = "Restore separate images or correct a mistaken link before confirming or reading."
    elif suspended_ids and not rescan_ids:
        noun = "Suspended rescan" if len(peers) == 1 else "Suspended rescans"
        route = "Resolve the match in Rescan Center or restore separate images before confirming or reading."
    else:
        noun = "Linked scans"
        route = ("Check the rescan link or resolve the match in Rescan Center, "
                 "or restore separate images before confirming or reading.")
    result = {
        "shared_image": True,
        "warning": f"{noun} {listed} {verb} a file. {route}",
        "shared_links": links,
    }
    if faces:
        result["shared_faces"] = " · ".join(faces)
    return result


def review_notices(library: Path, rows: list[dict], *,
                   direct: dict[str, activity.SharedIssue] | None = None,
                   disputed: set[str] | None = None) -> dict[str, ReviewNotice]:
    """Use the full copy graph for display and deferrals. Editing still checks actual file owners."""
    direct = activity.shared_issues(library, rows) if direct is None else direct
    if disputed is None:
        disputed = identify_media.disputed_pages(library, rows)
    if not direct and not disputed:
        return {}
    page_key = _page_hold_key(library, disputed) if disputed else ""
    groups = duplicates.copy_groups(rows) if direct else {}
    affected = linked_owners(rows, set(direct)) | disputed
    conflicts = None
    notices = {}
    for cid in affected:
        issue = direct.get(cid)
        peers = sorted((groups.get(cid, set()) - {cid}) & direct.keys())
        info = {}
        keys = [issue.key] if issue else []
        if peers:
            peer_keys = [(other, direct[other].key) for other in peers]
            keys.append(hashlib.sha256(json.dumps(peer_keys).encode()).hexdigest())
            if not issue:
                if conflicts is None:
                    conflicts = activity.image_conflicts(library, rows)
                info = _linked_shared_detail(rows, cid, conflicts, set(direct), groups)
        if cid in disputed:
            keys.append(page_key)
        key = keys[0] if len(keys) == 1 else hashlib.sha256(json.dumps(keys).encode()).hexdigest()
        warning = PAGE_DISPUTE if cid in disputed and not issue else info.get("warning", activity.SHARED_SCAN)
        notices[cid] = ReviewNotice(key, warning, bool(issue), cid in disputed,
                                    issue.faces if issue else info.get("shared_faces", ""),
                                    tuple(info.get("shared_links", ())))
    return notices


def queue(library, rows: list[dict], views: list[dict], *, guide=None, shared: set[str] | None = None,
          catalogue_rows: list[dict] | None = None, notices: dict[str, ReviewNotice] | None = None) -> dict:
    saved = identity_drafts.records(library)
    items, confirmed = [], 0
    checklist = None
    graph = (catalogue_rows if catalogue_rows is not None
             else _catalogue_for_links(library, rows, shared or set()))
    # Version each item against its connected component. Rebuilding the entire
    # ownership graph per card made a queue of independent cards quadratic.
    components = duplicates.copy_groups(graph)
    peers: dict[str, list[dict]] = {}
    for member in graph:
        cid = member["card_id"]
        if cid in components:
            # copy_groups shares one set across each connected component.
            anchor = next(iter(components[cid]))
            peers[cid] = peers.setdefault(anchor, [])
            peers[cid].append(member)
    for row, view in zip(rows, views, strict=True):
        # A later checklist can reveal a rival series even after a successful price lookup.
        if checklist is None and row.get("inherited_set") and row.get("card_code"):
            checklist = sets.load_checklist(library)
        if not _eligible(library, row, checklist=checklist):
            rec = saved.get(row["card_id"], {})
            if rec.get("confirmed") and rec["confirmed"] == row.get("card_code") and (
                    rec.get("stamp") == row.get("scanned_at") and duplicates.original(row)):
                confirmed += 1
            continue
        cid = row["card_id"]
        record = identity_drafts.current(library, row, saved)
        item = _item(library, row, record, rows=peers.get(cid, [row]))
        if notices is None:
            notices = review_notices(library, graph)
        if cid in notices:
            notices[cid].hold(item, record)
        else:
            if item["status"] == "suggested":
                if checklist is None:
                    checklist = sets.load_checklist(library)
                if sets.product_warning(row | _reading(row, record), checklist):
                    item["status"] = "review"
            if guide and item["check_pair"]:
                if clue := checklist_conflict(guide, _reading(row, record)):
                    item["pair_hint"] = clue
            if issue := reader_images.previous_pair_issue(library, row):
                item["pair_hint"] = issue
                view["identify_note"] = issue
        items.append(item)
        if record or item["check_pair"]:
            view.update(unread=False, needs_look=True)
    return {"confirmed": confirmed, "items": items}


def _find(app, rows: list[dict], cid: str, *, version: str | None = None,
          strict_version: bool = False) -> tuple[dict, dict, str]:
    row = next((r for r in rows if r["card_id"] == cid and _eligible(app.library, r)), None)
    if not row:
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    record = identity_drafts.records(app.library).get(cid, {})
    signature = identity_drafts.signature(app.library, row)
    if record.get("signature") != signature:
        record = {}
    if version is not None:
        expected = item_version(app.library, rows, row, record, signature=signature, exact=True)
        if version != expected:
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    return row, record, signature


def checklist_conflict(guide, reading: dict) -> str:
    """Prioritize exact, distinct entries in one set. Never infer a swap from this hint."""
    front, back = (name_key(reading.get("read_" + face) or "") for face in ("front", "back"))
    number = (reading.get("read_number") or "").strip().lstrip("#").lower()
    year, maker, _ = prices._key(reading)
    if not all((front, back, number, year, maker)) or front == back:
        return ""
    try:
        index = checklist_search.index(guide()[0])
    except (ApiError, OSError):
        return ""  # Comparing the scans still works when set lists are unavailable.
    match = index.get((year, maker, number, back))
    if not match:
        return ""
    alternatives = {key[2] for key in index.by_name.get(front, ()) if key[:2] == (year, maker)}
    if len(alternatives) != 1 or number in alternatives or "" in alternatives:
        return ""
    return (f"{year} {identify._title(match['brand'])} checklist · Front name matches "
            f"#{next(iter(alternatives)).upper()}. Back name and number match #{number.upper()}.")


def mac_size_pair(library: Path, reading: dict, suggestions: list[dict], size: str) -> dict[str, str]:
    """Verify the two leading suggestions against both local checklist entries."""
    if not size or reading.get("identify_note") != MAC_SIZE_NOTE or len(suggestions) < 2:
        return {}
    checklist = sets.load_checklist(library)
    editions = match_evidence.size_listings(reading, checklist)
    if not editions.get(size) or not all(editions.values()):
        return {}
    expected = {checklist_key(reading | {"brand": brand}) for brand in editions.values()}
    if (len(expected) != 2 or checklist_key(reading) not in expected
            or {checklist_key(s) for s in suggestions[:2]} != expected):
        return {}
    for year, maker, number, player in expected:
        entry = checklist.cards.get((year, maker, number))
        if not entry or name_key(entry["player"]) != player:
            return {}
    return editions


def _reader_suggestions(app, reading: dict, size: str) -> list[dict]:
    """A connected reader supplies text, not a ranked list. Require an exact local match."""
    if _warning(reading) or not reading.get("read_front") or not reading.get("read_number"):
        return []
    year, brand, number, name = checklist_key(reading)
    guide = checklist_search.index(app.guide()[0])
    base = brand.removesuffix(sets.MINI_SET)
    mini = (year, base + sets.MINI_SET, number, name)
    if brand.endswith(sets.MINI_SET) and size != "mini":
        return []
    if (twins := match_evidence.size_listings(reading, sets.load_checklist(app.library))) and not twins.get(size):
        return []
    if mini in guide and not size:
        # A photograph cannot distinguish the standard set from its Mini edition.
        return []
    match = guide.get(mini if size == "mini" else (year, base, number, name))
    return [{field: match[field] for field in CODE_FIELDS}] if match else []


def cleanup_clue(app, rows: list[dict], row: dict, records: dict, *, shared: set[str] | None = None) -> dict | None:
    """Preview the same first option as Identify, only with a unique printed clue in the box's set.

    A misread statistic or team can trigger a pair check. Give the collector a number to look for,
    without favoring one side of a real conflict or preselecting anything for confirmation.
    """
    shared_in = activity.shared_images(app.library, rows) if shared is None else set(shared)
    graph_rows = _catalogue_for_links(app.library, rows, shared_in)
    if (row["card_id"] in linked_owners(graph_rows, shared_in)
            or row["card_id"] in identify_media.disputed_pages(app.library, graph_rows)):
        return None
    draft = identity_drafts.current(app.library, row, records)
    if not draft.get("reading") or capture_quality.pair_flagged(row):
        return None
    reading = _reading(row, draft)
    hint = match_evidence.box_hint(rows, row)
    if (not hint or reading.get("read_warning") == SIZE_WARNING
            or (reading.get("read_warning") or "").startswith(prices.NOTE_PRODUCT)):
        return None
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict" or checklist_conflict(app.guide_at_hand, reading):
        return None
    try:
        index = checklist_search.index(app.guide_at_hand()[0])
        checklist = sets.load_checklist(app.library)
        if sets.product_warning(row | reading, checklist):
            return None
    except (ApiError, OSError, sets.SetError):
        return None
    options = checklist_search.candidates(index, row, draft, hint, size, "")
    if not options:
        return None
    best = options[0]
    key = checklist_key(best)
    year, maker, number, _ = key
    if key[:2] != prices._key(hint)[:2] or not number:
        return None
    if maker.endswith(sets.MINI_SET) != (size == "mini"):
        return None
    if (twins := match_evidence.size_listings(best, checklist)) and not twins.get(size):
        return None
    if not size and (year, maker + sets.MINI_SET, number, key[3]) in index:
        return None
    printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
    names = [name_key(reading.get("read_" + face) or "") for face in ("front", "back")]
    # A team or rookie title can occur several times. A printed number can narrow
    # those choices, but must never override a name that points to a different card.
    faces = [{k for k in index.by_name.get(name, ()) if k[:2] == key[:2]} for name in names]
    if printed:
        if printed != number or any(face and key not in face for face in faces):
            return None
        matches = {k for k in index.by_number.get(printed, ()) if k[:2] == key[:2]}
    else:
        matches = set.union(*faces)
    if matches != {key}:
        return None
    return {field: best[field] for field in CODE_FIELDS}


def detail(app, card_id: str, query: str = "") -> dict:
    cid = _safe_card_id(card_id)
    _, rows = read_catalogue(app.library)
    row, record, _ = _find(app, rows, cid)
    return describe(app, rows, row, record, query)


def describe(app, rows, row, record, query: str = "", *, shared: set[str] | None = None) -> dict:
    """Rank one reading using the caller's snapshot of the whole library."""
    cid = row["card_id"]
    reading = _reading(row, record)
    shared_in = activity.shared_images(app.library, rows) if shared is None else set(shared)
    graph_rows = _catalogue_for_links(app.library, rows, shared_in)
    notice = review_notices(app.library, graph_rows).get(cid)
    is_shared = notice is not None
    disputed = bool(notice and notice.page_dispute)
    hint, size = match_evidence.box_hint(rows, row), match_evidence.scan_size(app.library, row)
    options = ([] if disputed or (is_shared and not query) else checklist_search.candidates(
        checklist_search.index(app.guide()[0]), row, record, hint, size, query.strip()[:120]))
    warning = (notice.warning if notice else
               reader_images.previous_pair_issue(app.library, row)
               or checklist_conflict(app.guide, reading) or _warning(reading))
    if not warning and (record.get("reading") or row.get("inherited_set")):
        warning = sets.product_warning(row | reading, sets.load_checklist(app.library))
    if not is_shared and size == "conflict":
        warning = SIZE_WARNING
    if not warning and not options and not query:
        warning = "No checklist match yet. Search by player or #number, or enter the identity."
    fields = {k: reading.get(k) or row.get(k) or "" for k in CODE_FIELDS}
    item = _item(app.library, row, record, size, linked_key=notice.key if notice else "", rows=graph_rows)
    # Earlier Mac drafts stay in review. Prefill the measured edition when
    # the original images still agree, without rewriting the saved evidence.
    if (warning == MAC_SIZE_NOTE and record.get("source") == "Apple Vision"
            and not item["check_pair"] and size in ("standard", "mini")):
        stock = "Mini" if size == "mini" else "standard"
        if (reading.get("read_number") and reading["read_number"] == reading.get("card_number")
                and name_key(reading.get("read_front") or "") == name_key(fields["player"])
                and (editions := mac_size_pair(app.library, reading, record.get("suggestions", []), size))):
            fields["brand"] = editions[size]
            warning = f"Both scans match {stock} stock. Check the printed name and number before confirming."
        else:
            warning = f"Both scans indicate {stock} stock. Check the name and number against both set lists."
    if notice:
        notice.hold(item, record)
        if notice.links:
            item["shared_links"] = list(notice.links)
    if warning.startswith(prices.NOTE_PRODUCT) and item["status"] == "suggested":
        item["status"] = "review"
    quick = None
    if options and not query and not warning and item["status"] == "suggested" and not item["check_pair"]:
        # Only expose a one-tap confirmation when the leading choice also fits unique
        # printed evidence. Keep the normal editor available for all other readings.
        matches = _reader_suggestions(app, reading, size)
        if matches and checklist_key(matches[0]) == checklist_key(options[0]):
            _, _, number, player = checklist_key(matches[0])
            printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
            if printed == number and player and name_key(reading.get("read_front") or "") == player:
                quick = matches[0]
    # The format-1 checklist can display a comparative quote for a shared number.
    # Preview the exact hand-confirmed choice for both search and Quick Review.
    if options:
        try:
            with pricedb.SqliteGuide(app.library) as guide:
                for option in options:
                    projected = option | {"read_by": identify.BY_HAND, "miscut": row.get("miscut"),
                                          "card_code": identify.card_code(*(option[k] for k in CODE_FIELDS))}
                    option["ungraded"] = (row.get("price_ungraded") or "" if row.get("price_product") == prices.BY_HAND
                                          else prices.guide_prices(projected, guide)["price_ungraded"])
        except pricedb.PriceDbError:
            for option in options:
                option["ungraded"] = ""
    clue = None
    if (not query and not is_shared and not disputed and not warning.startswith(prices.NOTE_PRODUCT)
            and (item["check_pair"] or item["status"] == "review")):
        clue = cleanup_clue(app, rows, row, {cid: record}, shared=shared_in)
    return item | {"quick": quick, "clue": clue,
        "fields": fields, "candidates": options, "box_hint": hint or None, "size": size,
        "warning": warning or "", "source": record.get("source", ""), "facts": match_evidence.facts(reading),
        "front_rotation": record.get("front_rotation", 0), "back_rotation": record.get("back_rotation", 0)}


def _record(app, row: dict, reading: dict, source: str, suggestions: list | None, rotations: tuple = (0, 0), *,
            previous: dict | None = None) -> dict:
    fields = {k: " ".join(str(reading.get(k) or "").split())[:200] for k in READ_FIELDS}
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict":
        fields["read_warning"] = SIZE_WARNING
    elif source == "Apple Vision" and reading.get("evidence"):
        proof = reading["evidence"]
        cleaned = {key: fields["read_" + key] for key in ("front", "back", "number", "warning")}
        conflict = match_evidence.device_conflict(row | fields, proof | cleaned, fields["identify_note"])
        if conflict:
            fields["read_warning"] = conflict
    elif reading.get("read_source") == "reader":
        fields |= sets.full_name_on_back(row | fields | {"read_source": "reader"}, sets.load_checklist(app.library))
        if conflict := match_evidence.face_conflict(row | fields | {"read_source": "reader"}):
            fields["read_warning"] = conflict
    original = _reading(row, previous or {})
    if prior := _pair_problem(original):
        # A new dispute or a known gap can change the repair plan. Keep
        # those observations together. A matching suggestion alone cannot
        # replace the last independent evidence of a conflicting pair.
        conflict = _pair_problem(fields)
        new_pair = conflict and fields["read_front"] and (fields["read_back"] or fields["read_number"])
        missing = (capture.MISSING_PAGE in (row.get("note") or "") and fields["read_front"]
                   and not (fields["read_back"] or fields["read_number"]))
        fields["read_warning"] = conflict or prior
        if not new_pair and not missing and match_evidence.pair_hold(original):
            for key in ("read_front", "read_back", "read_number", "read_listed"):
                fields[key] = original.get(key) or ""
    if not _pair_problem(fields):
        checklist = sets.load_checklist(app.library)
        if warning := sets.product_warning(row | fields, checklist):
            fields["read_warning"] = warning
        elif identify.paired_name(fields) and (brand := sets.sport_match(row | fields, checklist)):
            fields["brand"] = brand
    if suggestions is None:
        suggestions = _reader_suggestions(app, fields, size)
    return {"signature": identity_drafts.signature(app.library, row), "reading": fields, "source": source,
            "suggestions": suggestions, "front_rotation": rotations[0], "back_rotation": rotations[1]}


def _stage(app, options: dict, row: dict, previous: dict | None = None) -> dict:
    if row.get("read_by") == identify.BY_HAND:
        raise ApiError("Keep the hand-entered fields. Edit them directly to finish.", HTTPStatus.CONFLICT)
    reading = options.get("reading")
    suggestions = options.get("suggestions", [])
    if not isinstance(reading, dict) or not isinstance(suggestions, list) or len(suggestions) > 5:
        raise ApiError("Choose up to five checklist suggestions.")
    proof = reading.get("evidence") or {}
    if not isinstance(proof, dict):
        raise ApiError("Check the two face readings.")
    candidates = []
    for option in suggestions:
        if not isinstance(option, dict):
            raise ApiError("A checklist card was expected.")
        candidates.append({k: clean_field(k, option.get(k) or "") for k in CODE_FIELDS})
    angles = tuple(options.get(f"{s}_rotation", 0) for s in ("front", "back"))
    if any(n not in (0, 90, 180, 270) for n in angles):
        raise ApiError("Check the scan orientation.")
    observed = reading | {"read_front": proof.get("front"), "read_back": proof.get("back"),
                          "read_number": proof.get("number"), "read_warning": proof.get("warning"), "read_listed": ""}
    return _record(app, row, observed, "Apple Vision", candidates, angles, previous=previous)


def _device_pair(options: dict) -> dict:
    """This explicit review operation has no identity, price, link or image-edit controls."""
    allowed = {"review_only", "_version", "version", "device_review_version", "reading", "suggestions",
               "front_rotation", "back_rotation"}
    if options.get("review_only") is not True or options.keys() - allowed:
        raise ApiError("Choose review only to check the two scans.")
    reading = options.get("reading")
    required = {*CODE_FIELDS, "identify_note", "read_by", "evidence"}
    if (not isinstance(reading, dict) or not required <= reading.keys()
            or reading.keys() - required - {"team", "player_position"}):
        raise ApiError("Include the reading and evidence from both scans.")
    proof = reading["evidence"]
    fields = {"front", "back", "number", "warning"}
    if (not isinstance(proof, dict) or proof.keys() != fields | {"sure", "twin"}
            or not all(isinstance(proof[k], bool) for k in ("sure", "twin"))
            or not all(isinstance(v, str) and len(v) <= MAX_FIELD_LENGTH for v in
                       [*(reading[k] for k in reading if k != "evidence"), *(proof[k] for k in fields)])):
        raise ApiError("Check the front and back readings.")
    by = reading["read_by"].strip()
    if not by or by.lower() == identify.BY_HAND:
        raise ApiError("Include the device that read the scans.")
    suggestions = options.get("suggestions", [])
    if (not isinstance(suggestions, list) or len(suggestions) > 5
            or any(not isinstance(item, dict) or item.keys() != set(CODE_FIELDS)
                   or not all(isinstance(v, str) and v.strip() for v in item.values()) for item in suggestions)):
        raise ApiError("Include up to five checklist cards.")
    if any(type(options.get(side + "_rotation", 0)) is not int for side in ("front", "back")):
        raise ApiError("Check the scan orientation.")

    def printed(data, keys):
        values = {k: identify._printed(data, k) for k in keys}
        return {k: "" if text.strip(".") == "?" else text for k, text in values.items()}

    # An OCR placeholder must neither create a mismatch nor become a printed fact.
    return reading | printed(reading, CODE_FIELDS) | {
        "evidence": proof | printed(proof, ("front", "back", "number"))}


def _retire_disputed_quote(row: dict, record: dict) -> bool:
    """Retire guide prices. Hide unattributed amounts until reconciled without erasing the saved values."""
    if row.get("price_product") == prices.BY_HAND or not prices.disputed_reading(record):
        return False
    if not row.get("price_product"):
        if not any(row.get(k) for k in (*prices.PRICE_FIELDS, "price_dearest")) or row.get("price_binding") == "review":
            return False
        row["price_binding"] = "review"
        return True
    prices.forget_prices(row)
    return True


def stage_device_pair(app, card_id: str, options: dict, library_key: str | None, *,
                      observed: reader_images.ReadPair | None = None) -> dict:
    """Stage a disputed pair with one undoable receipt, never using the ordinary adoption path."""
    cid = _safe_card_id(card_id)
    reading = _device_pair(options)
    with app.lock:
        app._require_idle_writer()
        if library_key != dashboard.source(app.library)["key"]:
            raise ApiError("Reconnect to the library before saving this review.", HTTPStatus.CONFLICT)
        columns, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid), None)
        if (not row or row.get("card_code") or row.get("read_by") == identify.BY_HAND
                or row.get("duplicate") == duplicates.RESCAN or capture.pair_flagged(row)
                or match_evidence.pair_hold(row)):
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        activity.check_version(row, options.get("_version") or "")
        pending = duplicates.pending(row)
        if pending and not _pending_target_valid(row, rows):
            raise ApiError("The selected original changed. Review both scans in Matches before reading.",
                           HTTPStatus.CONFLICT)
        scope = reader_scope(rows, row)
        check_reader_positions(app.library, rows, row)
        guarded = linked_owners(rows, scope)
        activity.require_unshared(app.library, rows, guarded)
        require_reader_pages(app.library, rows, guarded)
        if issue := reader_group_issue(app.library, rows, row):
            raise ApiError(issue, HTTPStatus.CONFLICT)
        if broken_reader_groups(app.library, rows, scope, allow_repeat={cid}):
            raise ApiError("Check the images and originals for every linked scan before review.",
                           HTTPStatus.CONFLICT)
        if observed is not None:
            observed.check()
        pre_files = reader_images.snapshot_files(app.library, rows, guarded)
        checked_sig = identity_drafts.signature(app.library, row)
        saved_draft = identity_drafts.records(app.library, ids=[cid]).get(cid)
        if saved_draft and saved_draft.get("signature") == checked_sig:
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        if pending:
            fresh = "version" not in options and options.get("device_review_version") == checked_sig
        else:
            expected_ver = item_version(app.library, rows, row, {}, signature=checked_sig, exact=True)
            fresh = "device_review_version" not in options and options.get("version") == expected_ver
        root = app.library.resolve()
        images = [root / (row.get(side + "_file") or "") for side in ("front", "back")]
        if (not fresh or not intact_sources(app.library, row)
                or not all(p.is_relative_to(root) and p.resolve() == p and p.is_file() for p in images)
                or images[0].samefile(images[1])):
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        reader_images.verify_files(app.library, pre_files)
        pre_row = row.copy()
        intact_rows = tuple(r.copy() for r in rows if r["card_id"] in guarded and intact_sources(app.library, r))
        # Only the local reader supplies an observed pair bound to exact image
        # bytes. A client that says "Mac" must still show independent evidence.
        local_dispute = pending and observed is not None and match_evidence.local_pair_warning(reading)
        if not local_dispute and not match_evidence.review_conflict(reading):
            raise ApiError("The reading does not show a scan pair disagreement.")
        record = _stage(app, options | {"reading": reading}, row)
        reader_images.verify_files(app.library, pre_files)
        if record["signature"] != checked_sig:
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        fields = record["reading"]
        conflict = _pair_problem(fields)
        if not conflict:
            raise ApiError("Check the reading from each side before saving.")
        update = None
        if pending:
            # Matches reads facts from the capture. Do not adopt even a complete proposed player or number.
            row.update({k: fields[k] for k in ("read_front", "read_back", "read_number", "read_listed")})
            row.update(read_by=reading["read_by"].strip(), read_source="device", read_warning=conflict,
                       identify_note=conflict, read_size="")
            duplicates.hold(row, conflict)
            prices.forget_prices(row)
            record["signature"] = identity_drafts.signature(app.library, row)
            reader_images.verify_files(app.library, pre_files)
            update = columns, rows
        elif _retire_disputed_quote(row, record):
            update = columns, rows
        def verify_stage() -> None:
            check_reader_positions(app.library, rows, pre_row)
            if pending and not _pending_target_valid(pre_row, rows):
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
            if issue := reader_group_issue(app.library, rows, pre_row):
                raise ApiError(issue, HTTPStatus.CONFLICT)

        change = activity.commit(app.library, "Check the scan pair", update, kind="identity", subjects=[cid],
                                 focus=cid, review=lambda db: identity_drafts.store(db, cid, record),
                                 before_commit=commit_guard(
                                     app.library, rows, guarded, review_pages=True, observed=observed,
                                     reviewed=((pre_row, checked_sig),),
                                     files=pre_files, intact=intact_rows,
                                     extra=verify_stage),
                                 after_record=observed.committed_images if observed else None)
        return {"card_id": cid, "review_only": True, "check_pair": True, "confirmed": False, "activity_id": change}


def hold_device_read(app, row: dict, reading: dict, rotations: dict, conflict: str = "", *, snapshot,
                     observed: reader_images.ReadPair | None = None) -> None:
    """Remember rejected evidence on an unassigned card without adopting fields or rotating images.

    Caller holds the writer lock and has already protected manual entries and active drafts.
    """
    if row.get("card_code") or not _eligible(app.library, row):
        return
    cid = row["card_id"]
    rows = snapshot[1]
    guarded = linked_owners(rows, {cid})
    pre_files = reader_images.snapshot_files(app.library, rows, guarded)
    pre_row = row.copy()
    checked_sig = identity_drafts.signature(app.library, pre_row)
    reader_images.verify_files(app.library, pre_files)
    intact_rows = tuple(r.copy() for r in rows if r["card_id"] in guarded and intact_sources(app.library, r))
    record = _stage(app, {"reading": reading, **{key + "_rotation": n for key, n in rotations.items()}}, row)
    reader_images.verify_files(app.library, pre_files)
    if record["signature"] != checked_sig:
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    if conflict:
        record["reading"]["read_warning"] = conflict
    pair = conflict or _pair_problem(_reading(row, record))
    if pair or record["reading"]["read_warning"].startswith(prices.NOTE_PRODUCT):
        title = "Check the scan pair" if pair else "Check the set"
        update = snapshot if _retire_disputed_quote(row, record) else None
        def verify_hold() -> None:
            check_reader_positions(app.library, rows, pre_row)
            if issue := reader_group_issue(app.library, rows, pre_row):
                raise ApiError(issue, HTTPStatus.CONFLICT)

        activity.commit(app.library, title, update, kind="identity", subjects=[cid], focus=cid,
                        review=lambda db: identity_drafts.store(db, cid, record),
                        before_commit=commit_guard(
                            app.library, rows, guarded, review_pages=True, observed=observed,
                            reviewed=((pre_row, checked_sig),),
                            files=pre_files, intact=intact_rows,
                            extra=verify_hold),
                        after_record=observed.committed_images if observed else None)


def apply_identity(app, row, record, fields, *, checked_pair=False):
    """Change a validated row in memory. The caller reconciles copy links and commits once."""
    size = match_evidence.scan_size(app.library, row)
    if issue := reader_images.working_pair_issue(app.library, row):
        raise ApiError(issue + " Correct the images in Scan repair before confirming.")
    if (_saved_conflict(app.library, row) or _pair_problem(_reading(row, record), size)) and checked_pair is not True:
        raise ApiError("Check that both scans belong to this physical card before confirming.")
    if not isinstance(fields, dict) or set(fields) != set(CODE_FIELDS):
        raise ApiError("Enter year, maker, number and player.")
    cleaned = {key: clean_field(key, fields[key]) for key in CODE_FIELDS}
    code = identify.card_code(*(cleaned[key] for key in CODE_FIELDS))
    if not code:
        raise ApiError("Enter year, maker, number and player.")
    keep_prices = row.get("price_product") == prices.BY_HAND and all(
        row.get(key) == value for key, value in cleaned.items())
    # A confirmed draft must retain its matching evidence for price refreshes.
    reading = record.get("reading") or {}
    if identify.paired_name(reading | cleaned):
        row.update({field: reading[field] for field in ("read_front", "read_back", "read_number")})
    row.update(cleaned, read_by=identify.BY_HAND, card_code=code, identify_note="", read_warning="")
    if row.get("inherited_set"):
        row["inherited_set"] = ""
    if capture.MISSING_PAGE in (row.get("note") or ""):
        row["note"] = "; ".join(part for part in row["note"].split("; ")
                                 if not part.startswith(capture.MISSING_PAGE))
    if row.get("capture_checks"):
        checks = [{"code": i["code"], "side": i["side"]} for i in capture_quality.recorded(row)
                  if i["code"] != "pair"]
        row["capture_checks"] = json.dumps(checks) if checks else ""
    if not keep_prices:
        prices.forget_prices(row)
        prices.price_row(row, app.library, checked_pair=checked_pair is True)
    row["alert"] = identify.alert_for(row, identify.load_watchlist(app.library))
    return {"confirmed": code, "stamp": row.get("scanned_at")}


def refresh_links(library, rows) -> set[str]:
    before = [r.copy() for r in rows]
    if detached := duplicates.mark_same_codes(rows):
        changed = reconcile_measurement_groups(library, before, rows, detached)
        if changed:
            remeasure_groups(library, rows, changed, prior=before)
        return changed
    return detached


def decide(app, options: dict, *, observed: reader_images.ReadPair | None = None, repeated=False) -> dict:
    action = options.get("action")
    cid = _safe_card_id(options.get("card_id"))
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        pre_owners = linked_owners(rows, {cid})
        guarded_ids = pre_owners if action in ("stage", "confirm") else {cid}
        pre_files = reader_images.snapshot_files(app.library, rows, guarded_ids)
        row, record, signature = _find(app, rows, cid, version=options.get("version") or "",
                                       strict_version=observed is not None)
        pre_row = row.copy()
        reviewed = ((pre_row, signature),)
        extra = None
        if action in ("stage", "confirm"):
            from card_grading import copy_positions

            guarded = pre_owners
            activity.require_unshared(app.library, rows, guarded)
            require_reader_pages(app.library, rows, guarded)
            copy_positions.check_change(app.library, rows, {cid})
            if issue := reader_group_issue(app.library, rows, row):
                raise ApiError(issue, HTTPStatus.CONFLICT)
            if observed is not None:
                observed.check()
            allow_repeat = {cid} if action == "stage" else set()
            allow_imageless = {cid} if observed is None and len(guarded) == 1 else set()
            if (broken_reader_groups(app.library, rows, {cid}, allow_repeat=allow_repeat,
                                     allow_imageless=allow_imageless)
                    or not intact_sources(app.library, row)):
                raise ApiError("Check the images and originals for every linked scan before saving.",
                               HTTPStatus.CONFLICT)
            reader_images.verify_files(app.library, pre_files)
            intact_rows = tuple(r.copy() for r in rows if r["card_id"] in guarded and intact_sources(app.library, r))

            def check_positions() -> None:
                copy_positions.check_change(app.library, rows, guarded)
                if issue := reader_group_issue(app.library, rows, pre_row):
                    raise ApiError(issue, HTTPStatus.CONFLICT)

            extra = check_positions
        elif action in ("later", "resume"):
            guarded = {cid}
            activity.require_unshared(app.library, rows, guarded)
            intact_rows = ()
        else:
            raise ApiError("Choose a suggestion, edit details or review later.")
        update = None
        if action == "stage":
            record = _stage(app, options, row, record)
            reader_images.verify_files(app.library, pre_files)
            if record["signature"] != signature:
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
            if repeated:
                record["source"] = "Image check"
            if _retire_disputed_quote(row, record):
                update = columns, rows
        elif action in ("later", "resume"):
            linked_key = _later_key(app.library, rows, cid)
            base = {k: v for k, v in record.items() if k != "linked_shared"}
            if action == "later":
                record = base | {"signature": signature, "later": True} | (
                    {"linked_shared": linked_key} if linked_key else {})
            else:
                record = base | {"signature": signature, "later": False}

            def verify_linked() -> None:
                if _later_key(app.library, rows, cid) != linked_key:
                    raise ApiError(CONFLICT, HTTPStatus.CONFLICT)

            extra = verify_linked
        elif action == "confirm":
            record = apply_identity(app, row, record, options.get("fields"), checked_pair=options.get("checked_pair"))
            shared_before = activity.shared_images(app.library, rows)
            detached = refresh_links(app.library, rows)
            measured = measured_targets(rows, detached, shared_before)
            extra_guarded = linked_owners(rows, {cid} | measured) - guarded
            if extra_guarded:
                pre_files.update(reader_images.snapshot_files(app.library, rows, extra_guarded))
                intact_rows += tuple(r.copy() for r in rows
                                     if r["card_id"] in extra_guarded and intact_sources(app.library, r))
                guarded |= extra_guarded
            update = columns, rows
        title = {"confirm": "Confirmed identity", "later": "Saved for later", "resume": "Resumed identification",
                 "stage": "Check repeated image" if repeated else "Read scans on device"}[action]
        change = activity.commit(app.library, title, update, kind="identity", subjects=[cid], focus=cid,
                                 review=lambda db: identity_drafts.store(db, cid, record),
                                 before_commit=commit_guard(
                                     app.library, rows, guarded, review_pages=action in ("stage", "confirm"),
                                     observed=observed, reviewed=reviewed, files=pre_files,
                                     intact=intact_rows, extra=extra),
                                 after_record=observed.committed_images if observed else None)
        return {"card_id": cid, "activity_id": change, "confirmed": action == "confirm",
                "price": row.get("price_ungraded") or "", "price_note": row.get("price_note") or ""}


def read_missing(app, options: dict) -> dict:
    """Generate drafts only. Recheck each identity, both scans and the collector's latest decision at commit."""
    app.require_external_services()
    batch = str(options.get("batch") or "").strip()
    cid = _safe_card_id(options["card_id"]) if options.get("card_id") else ""
    if cid:
        with app.lock:
            _, current_rows = read_catalogue(app.library)
            selected = next((r for r in current_rows if r["card_id"] == cid), None)
            scope = reader_scope(current_rows, selected) if selected else {cid}
            owners = linked_owners(current_rows, scope)
            if owners & activity.shared_images(app.library, current_rows):
                raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
            require_reader_pages(app.library, current_rows, owners)
            if (selected and selected.get("read_by") != identify.BY_HAND and not selected.get("card_code")
                    and (_eligible(app.library, selected)
                         or (duplicates.pending(selected) and not match_evidence.pair_hold(selected)))):
                check_reader_positions(app.library, current_rows, selected)
                if duplicates.pending(selected) and not _pending_target_valid(selected, current_rows):
                    raise ApiError("The selected original changed. Review both scans in Matches before reading.",
                                   HTTPStatus.CONFLICT)
                if issue := reader_group_issue(app.library, current_rows, selected):
                    raise ApiError(issue, HTTPStatus.CONFLICT)
                if (broken_reader_groups(app.library, current_rows, scope, allow_repeat={cid})
                        or not intact_sources(app.library, selected)):
                    raise ApiError("Check the images and originals for every linked scan before reading.",
                                   HTTPStatus.CONFLICT)

    def _positions_ok(rows: list[dict], row: dict) -> bool:
        try:
            check_reader_positions(app.library, rows, row)
            return True
        except ApiError:
            return False

    def work(job: Job) -> str:
        with app.lock:
            _, rows = read_catalogue(app.library)
            saved = identity_drafts.records(app.library)
            todo = []
            shared = linked_owners(rows, activity.shared_images(app.library, rows))
            disputed = identify_media.disputed_pages(app.library, rows)
            if cid:
                selected = next((r for r in rows if r["card_id"] == cid), None)
                sel_owners = linked_owners(rows, reader_scope(rows, selected) if selected else {cid})
                if sel_owners & shared:
                    raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
                if sel_owners & disputed:
                    raise ApiError(PAGE_DISPUTE, HTTPStatus.CONFLICT)
            blocked = shared | disputed
            for row in rows:
                if (row["card_id"] in blocked or (cid and row["card_id"] != cid) or (batch and row["batch"] != batch)
                        or row.get("read_by") == identify.BY_HAND or row.get("card_code")):
                    continue
                if not _eligible(app.library, row) and not (
                        cid and duplicates.pending(row) and not match_evidence.pair_hold(row)):
                    continue
                key = row["card_id"]
                scope = reader_scope(rows, row)
                owners = linked_owners(rows, scope)
                if owners & blocked:
                    continue
                if duplicates.pending(row) and not _pending_target_valid(row, rows):
                    continue
                if (not _positions_ok(rows, row)
                        or reader_group_issue(app.library, rows, row, records=saved)
                        or broken_reader_groups(app.library, rows, scope, allow_repeat={key})
                        or not intact_sources(app.library, row)):
                    continue
                pre_files = reader_images.snapshot_files(app.library, rows, owners)
                sig = identity_drafts.signature(app.library, row)
                if not reader_images.files_match(app.library, pre_files):
                    continue
                record = saved.get(key)
                record = record if record and record.get("signature") == sig else {}
                if not cid and (record or row.get("identify_note")) and not record.get("needs_read"):
                    continue
                intact_ids = {r["card_id"] for r in rows if r["card_id"] in owners and intact_sources(app.library, r)}
                todo.append((row.copy(), identity_drafts.version_for(sig, record), sig, scope, owners, pre_files,
                             intact_ids))
        if not todo:
            return "No missing identities to read here."
        if not app.reader_state(refresh=True)["reachable"]:
            raise ApiError("The reader is offline. Search the checklist or read on a connected Apple device.")
        settings = app.settings()
        job.stoppable = True
        job.at(STEP_READ, 0, len(todo))
        kept = changed = 0
        for index, (row, version, pre_sig, pre_scope, pre_owners, pre_files, pre_intact_ids) in enumerate(todo):
            if job.stop.is_set():
                break
            key = row["card_id"]
            with app.lock:
                _, cur_rows = read_catalogue(app.library)
                cur = next((r for r in cur_rows if r["card_id"] == key), None)
                cur_records = identity_drafts.records(app.library, ids=[key])
                cur_draft = identity_drafts.current(app.library, cur, cur_records) if cur else {}
                cur_scope = reader_scope(cur_rows, cur) if cur else set()
                cur_owners = linked_owners(cur_rows, cur_scope) if cur else set()
                if (not cur or cur_scope != pre_scope or cur_owners != pre_owners
                        or bool(cur_owners & activity.shared_images(app.library, cur_rows))
                        or bool(cur_owners & identify_media.disputed_pages(app.library, cur_rows))
                        or (duplicates.pending(cur) and not _pending_target_valid(cur, cur_rows))
                        or not _positions_ok(cur_rows, cur)
                        or bool(reader_group_issue(app.library, cur_rows, cur))
                        or bool(broken_reader_groups(app.library, cur_rows, cur_scope, allow_repeat={key}))
                        or not reader_images.files_match(app.library, pre_files)
                        or identity_drafts.version(app.library, cur, cur_draft) != version
                        or cur.get("card_code") or cur.get("read_by") == identify.BY_HAND
                        or capture.pair_flagged(cur) != capture.pair_flagged(row)
                        or bool(match_evidence.pair_hold(cur)) != bool(match_evidence.pair_hold(row))
                        or any(r["card_id"] in pre_intact_ids and not intact_sources(app.library, r)
                               for r in cur_rows)):
                    changed += 1
                    job.at(STEP_READ, index + 1, len(todo))
                    continue
            found = {}
            decoded = identify_media.Decoded()
            try:
                reading, _, problem = identify._identify_row(
                    row | {"_review_only": True}, app.library, settings[READER_URL], settings[READER_MODEL],
                    None, False, found=found, decoded=decoded,
                )
            except identify_media.UnsafeMedia:
                changed += 1
                job.at(STEP_READ, index + 1, len(todo))
                continue
            if reading is None:
                job.went_wrong(problem or "The reader did not answer.")
                break
            app.await_guide()
            with app.lock:
                columns, latest = read_catalogue(app.library)
                now = next((r for r in latest if r["card_id"] == key), None)
                records = identity_drafts.records(app.library, ids=[key])
                current = identity_drafts.current(app.library, now, records) if now else {}
                now_scope = reader_scope(latest, now) if now else set()
                guarded = linked_owners(latest, now_scope) if now else set()
                if (not now or now_scope != pre_scope or guarded != pre_owners or not decoded.matches(row, pre_files)
                        or bool(guarded & activity.shared_images(app.library, latest))
                        or bool(guarded & identify_media.disputed_pages(app.library, latest))
                        or (duplicates.pending(now) and not _pending_target_valid(now, latest))
                        or not _positions_ok(latest, now)
                        or bool(reader_group_issue(app.library, latest, now))
                        or bool(broken_reader_groups(app.library, latest, now_scope, allow_repeat={key}))
                        or not reader_images.files_match(app.library, pre_files)
                        or identity_drafts.version(app.library, now, current) != version
                        or now.get("card_code") or now.get("read_by") == identify.BY_HAND
                        or capture.pair_flagged(now) != capture.pair_flagged(row)
                        or bool(match_evidence.pair_hold(now)) != bool(match_evidence.pair_hold(row))
                        or any(r["card_id"] in pre_intact_ids and not intact_sources(app.library, r)
                               for r in latest)):
                    changed += 1
                elif duplicates.pending(now):
                    # A targeted second scan has its own comparison screen and stays out of inventory.
                    # The feeder's opposite edge can leave the new capture upside down.
                    # Turn only this scan, after checking it has not changed since the read.
                    pre_now = now.copy()
                    expected_files = dict(pre_files)
                    intact_peers = tuple(r.copy() for r in latest if r["card_id"] in pre_intact_ids - {key})
                    angles = {side: angle for side, angle in zip(("front", "back"), found.get(key, (0, 0)), strict=True)
                              if angle and now.get(side + "_file")}
                    reading.update(sets.as_listed(now | reading, sets.load_checklist(app.library)))
                    if conflict := match_evidence.pair_hold(now | reading):
                        duplicates.hold(now, conflict)
                        prices.forget_prices(now)
                        angles = {}
                    with activity.media(app.library, activity.image_paths([now], angles),
                                        keep=False, editing=latest) as saved_media:
                        if angles:
                            page_history.remember(app.library, now)
                        for side, angle in angles.items():
                            if not scanner_evidence.intact_crop(app.library, now, side):
                                raise ApiError("Restore the saved scan before turning it.", HTTPStatus.CONFLICT)
                            rel = now[side + "_file"]
                            state = expected_files.get(rel)
                            if not state or state[0] != "file":
                                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
                            if kept_rel := identify_media.kept_original_rel(rel):
                                saved_kept = saved_media.get(kept_rel)
                                expected_saved = ("file", saved_kept) if saved_kept else ("missing", "")
                                if kept_rel not in saved_media or expected_files.get(kept_rel) != expected_saved:
                                    raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
                            turned_digest, kept_rel, kept_digest = reader_images.turn_verified(
                                app.library, rel, angle, state[1], saved_media, latest, key)
                            expected_files[rel] = ("file", turned_digest)
                            expected_files[kept_rel] = ("file", kept_digest)
                            scanner_evidence.record_crop(app.library, now, side)
                            if now.get(side + "_crop_sha256") and now[side + "_crop_sha256"] != turned_digest:
                                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
                        if angles:
                            if now.get(reader_images.MEDIA):
                                reader_images.bind(app.library, now)
                            grader.clear_grade_from_row(now)
                            measure_centering(app.library, [now], latest)
                        prices.forget_prices(now)
                        now.update(reading)
                        if now.get("card_code"):
                            prices.price_row(now, app.library)
                        intact_rows = ((now,) if key in pre_intact_ids else ()) + intact_peers
                        reviewed = () if angles else ((pre_now, pre_sig),)

                        def verify_pending(rows_now=latest, row_now=now) -> None:
                            check_reader_positions(app.library, rows_now, row_now)
                            if not _pending_target_valid(row_now, rows_now):
                                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
                            if issue := reader_group_issue(app.library, rows_now, row_now):
                                raise ApiError(issue, HTTPStatus.CONFLICT)

                        catalogue.commit_review(
                            app.library, lambda db: db.execute("DELETE FROM image_recovery"), (columns, latest),
                            before_commit=commit_guard(
                                app.library, latest, guarded, review_pages=True, edited=saved_media,
                                reviewed=reviewed, files=expected_files, intact=intact_rows,
                                extra=verify_pending))
                    if angles:
                        with app._thumbnails_lock:
                            app._thumbnails.clear()
                    rescan_center.join(app, job, only=key)
                    kept += 1
                else:
                    pre_now = now.copy()
                    intact_rows = tuple(r.copy() for r in latest if r["card_id"] in pre_intact_ids)
                    angles = tuple((-(angle or 0)) % 360 for angle in found.get(key, (0, 0)))
                    draft = _record(app, now, reading, "Card reader", None, angles, previous=current)
                    reader_images.verify_files(app.library, pre_files)
                    if draft["signature"] != pre_sig:
                        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
                    update = (columns, latest) if _retire_disputed_quote(now, draft) else None
                    def verify_draft(rows_now=latest, row_now=pre_now) -> None:
                        check_reader_positions(app.library, rows_now, row_now)
                        if issue := reader_group_issue(app.library, rows_now, row_now):
                            raise ApiError(issue, HTTPStatus.CONFLICT)

                    activity.commit(app.library, "Read scans", update, kind="identity", subjects=[key],
                                    review=lambda db, k=key, d=draft: identity_drafts.store(db, k, d),
                                    before_commit=commit_guard(
                                        app.library, latest, guarded, review_pages=True,
                                        reviewed=((pre_now, pre_sig),),
                                        files=pre_files, intact=intact_rows,
                                        extra=verify_draft))
                    kept += 1
            job.at(STEP_READ, index + 1, len(todo))
        prefix = "Stopped. " if job.stop.is_set() else ""
        if cid and duplicates.pending(todo[0][0]):
            return prefix + ("Check the scan in Matches." if kept else "The scan changed. Check Matches.")
        skipped = f" {changed} changed cards skipped." if changed else ""
        return prefix + f"{kept} suggestions saved for review." + skipped

    return app.start("Identify missing cards", work, writes_catalogue=False, kind="identities")
