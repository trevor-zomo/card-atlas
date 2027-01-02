"""Per-library activity and recovery. The client only chooses a server-issued event id.

Hold the catalogue lock through a change. Save the field deltas, previous review decisions
and exact postconditions in the same transaction as the new rows. Photos are kept once by
content hash in cards.db, including in backups. A short-lived write-ahead record covers the
gap between changing the image files and committing SQLite.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import stat
import tempfile
import unicodedata
import uuid
from collections.abc import Callable
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple

from card_grading import (
    capture_quality,
    card_store,
    catalogue,
    grader,
    grading_plan,
    identify,
    identity_drafts,
    page_history,
    pricedb,
    prices,
)
from card_grading.app_settings import APP_COLUMNS, ApiError, read_catalogue

CONFLICT = "This card or its scans changed. Refresh Activity and undo the newer change first."
PAGE_SIZE = 25
SUMMARY = "a.seq, a.id, a.created, a.kind, a.title, a.card_id, a.player, a.quantity, a.run_id, a.undone_by"
REVIEWS = ("identity_reviews", "rescan_queue", "grading_checks")
INTERNAL = {page_history.COLUMN, "fingerprint", "measurement_revision", "measured_sites", "feed_edge_ceilings",
            "inherited_set", "rescan_step",
            "rescan_run", "rescan_sites", "rescan_stamp", "rescan_moved", "card_id", "image_revision", "capture_checks",
            "load_id", grader.AI_MEDIA, grader.AI_EVIDENCE, "measurement_media_sha256", "read_media_sha256"}
ORDER = ("player", "year", "brand", "card_number", "price_ungraded", "value", "own_grade", "scan_grade",
         "duplicate", "same_as", "triage", "note", "status", "identify_note", "price_note")
LABELS = {"brand": "Maker", "card_number": "Number", "price_ungraded": "Ungraded price", "value": "My value",
          "own_grade": "My grade", "same_as": "Linked card", "duplicate": "Copy decision", "read_by": "Read by",
          "identify_note": "Identification note", "kept_apart": "Set aside", "price_product": "Price source",
          "scan_grade": "Scan limit", "ai_grade": "AI estimate", "second_look": "Rescan review"}
for _grade in range(1, 11):
    LABELS["price_psa" + str(_grade)] = f"PSA {_grade} price"


def _sparse(row: dict) -> dict:
    # The catalogue adds empty columns to all rows on first use. That isn't an edit.
    return {k: str(v) for k, v in row.items() if k and v is not None and v != ""}


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def version(row: dict) -> str:
    return _hash(_sparse(row))


def check_version(row: dict, shown, card=None) -> None:
    """``card()`` gives the card as it stands, which goes with the refusal."""
    if shown is not None and shown != version(row):
        raise ApiError("This card changed on another device. Refresh before saving.", HTTPStatus.CONFLICT,
                       card and card())


def image_paths(rows: list[dict], sides=("front", "back")) -> set[str]:
    paths = set()
    for row in rows:
        for side in sides:
            rel = row.get(side + "_file")
            if rel:
                try:
                    original = Path("originals") / Path(rel).relative_to("images")
                except ValueError as error:
                    raise ApiError("Only images inside the library can be changed.") from error
                paths.update((rel, str(original)))
    return paths


SHARED_SCAN = "These scans share a file. Check both cards and restore separate images before editing."


@lru_cache(maxsize=32768)
def _names(library: Path, image: str, original: str):
    """Only cache path spellings. The file behind a name can change without a catalogue edit."""
    names = []
    # A legacy path may include a redundant subfolder or an atypical root.
    # Account for that reference without ever authorizing edits through it.
    for raw, role in ((image, "image"), (original, "original")):
        if raw:
            name = Path(os.path.normpath(raw))
            if name.is_absolute():
                # Only an absolute spelling of a local library path counts.
                # Never stat a path imported from another volume or computer.
                if not name.is_relative_to(library):
                    continue
                name = name.relative_to(library)
            # Older imports can also store the working JPEG in a named album.
            if name.parts and ".." not in name.parts:
                names.append((name, role, None))
                if role == "image" and name.parts[0].casefold() == "images":
                    # Only the implicit backup depends on which directory the spelling denotes.
                    names.append((Path("originals", *name.parts[1:]), "kept", name.parts[0]))
    return tuple(names)


def _images_alias(library: Path, folder: str) -> bool:
    """A legacy Images/ album can be distinct from the managed images/ directory."""
    try:
        return (library / folder).samefile(library / "images")
    except (OSError, ValueError):
        # Reserve the backup until we can establish that the folders are distinct.
        return True


def _file_identity(library: Path, name: Path):
    """Identify existing files by volume and inode. Reserve missing names too.

    A symlink may point at a working file whose own name gives no clue that
    another row depends on it. Its target matters for ownership only. _path
    still refuses to replace or restore a file through the link itself.
    """
    path = library / name
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            path = path.resolve()
            name = path.relative_to(library)
            info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_dev, info.st_ino
    except (OSError, RuntimeError, ValueError):
        pass
    return None, unicodedata.normalize("NFD", str(name)).casefold()


def _references(library: Path, rows: list[dict]):
    # Reuse only within one check. Look up each distinct spelling once,
    # including an absent pre-edit copy that could be created on the next edit.
    identities = {}
    image_folders = {"images": True}
    for row in rows:
        for side in ("front", "back"):
            image, original = row.get(side + "_file"), row.get(side + "_original")
            for name, role, folder in _names(library, image or "", original or ""):
                if folder is not None:
                    if folder not in image_folders:
                        image_folders[folder] = _images_alias(library, folder)
                    if not image_folders[folder]:
                        continue
                if name not in identities:
                    identities[name] = _file_identity(library, name)
                yield identities[name], (row["card_id"], side, role), name


def image_conflicts(library: Path, rows: list[dict]) -> list[set[tuple[str, str, str]]]:
    """A working image or its pre-edit copy cannot establish two independent faces."""
    seen, repeated = {}, {}
    for key, owner, _ in _references(library.resolve(), rows):
        first = seen.setdefault(key, owner)
        if first != owner:
            repeated.setdefault(key, {first}).add(owner)
    return [group for group in repeated.values() if any(role != "original" for _, _, role in group)]


class SharedIssue(NamedTuple):
    key: str
    faces: str

    def detail(self) -> dict:
        return {"shared_image": True, "shared_faces": self.faces}


def image_versions(library: Path, rows: list[dict]) -> dict[str, str]:
    """Bind both faces and retained files of just the participating cards."""
    root = library.resolve()
    sources = {r["card_id"]: [] for r in rows}
    for key, (cid, side, role), name in _references(root, rows):
        digest = identity_drafts.file_digest(root, name) if key[0] is not None else ""
        sources[cid].append((side, role, str(name), key, digest))
    return {cid: _hash(parts) for cid, parts in sources.items()}


def shared_issues(library: Path, rows: list[dict]) -> dict[str, SharedIssue]:
    """Bind Later to the exact files and owners, including peers outside a filtered selection."""
    issues: dict[str, list[str]] = {}
    affected = {}
    collisions = image_conflicts(library, rows)
    if not collisions:
        return {}
    disputed = {cid for group in collisions for cid, _, _ in group}
    owners = [r for r in rows if r["card_id"] in disputed]
    media = image_versions(library, owners)
    versions = {r["card_id"]: (r.get("scanned_at"), r.get("load_id"), r.get("image_revision"),
                               media[r["card_id"]]) for r in owners}
    for group in collisions:
        members = sorted({cid for cid, _, _ in group})
        issue = _hash([sorted(group), [versions[cid] for cid in members]])
        for cid in members:
            issues.setdefault(cid, []).append(issue)
            affected.setdefault(cid, []).append(group)
    return {cid: SharedIssue(_hash(sorted(keys)), shared_detail(affected[cid], cid)["shared_faces"])
            for cid, keys in issues.items()}


def shared_images(library: Path, rows: list[dict]) -> set[str]:
    return {cid for group in image_conflicts(library, rows) for cid, _, _ in group}


def shared_detail(conflicts, card_id: str, *, can_replace: Callable[[str], bool] | None = None) -> dict:
    """Describe the affected faces without exposing file paths or proposing an exchange."""
    affected = [group for group in conflicts if any(cid == card_id for cid, _, _ in group)]
    if not affected:
        return {}
    owners = set().union(*affected)
    # An implicit pre-edit copy can repeat the same two working names.
    labels = sorted({(cid, side) for cid, side, _ in owners},
                    key=lambda p: (p[0] != card_id, p[0], p[1] != "front"))
    faces = [f"{cid} {side}" for cid, side in labels[:6]]
    if len(labels) > len(faces):
        faces.append(f"{len(labels) - len(faces)} more")
    detail = {"shared_image": True, "shared_faces": " · ".join(faces)}
    # A new upload can sever a mistaken original reference. It cannot safely
    # overwrite a shared working face or the file reserved for its backup.
    if can_replace and len(affected) == 1:
        for side in ("front", "back"):
            ref = (card_id, side, "original")
            if ref not in owners:
                continue
            remaining = owners - {ref}
            own = {face for cid, face, _ in remaining if cid == card_id}
            if side in own or (own and len(remaining) > 1):
                continue
            if can_replace(side):
                detail["shared_retake"] = side
                break
    return detail


def require_unshared(library: Path, rows: list[dict], subjects: set[str]) -> None:
    """An operation on one face may still depend on both images and their originals."""
    if subjects & shared_images(library, rows):
        raise ApiError(SHARED_SCAN, HTTPStatus.CONFLICT)


def media_references(library: Path, paths, rows: list[dict]) -> dict[str, set[tuple[str, str, str]]]:
    """Find all surviving faces that depend on a particular file, independent of content hashes."""
    if not paths or not rows:
        return {}
    root = library.resolve()
    targets = {}
    for rel in paths:
        targets.setdefault(_file_identity(root, Path(rel)), []).append(rel)
    owners = {}
    for key, owner, _ in _references(root, rows):
        for rel in targets.get(key, ()):
            owners.setdefault(rel, set()).add(owner)
    return owners


def require_editable(library: Path, paths, rows: list[dict], *, subjects: set[str] | None = None) -> None:
    """Check the entire catalogue before opening a journal, even for a filtered operation."""
    if not paths:
        return
    for owners in media_references(library, paths, rows).values():
        if len(owners) > 1 or (subjects is not None and any(owner[0] not in subjects for owner in owners)):
            raise ApiError(SHARED_SCAN, HTTPStatus.CONFLICT)
    for rel in paths:
        path = _path(library, rel)
        if path.exists() and path.stat().st_nlink > 1:
            raise ApiError(SHARED_SCAN, HTTPStatus.CONFLICT)


def _path(library: Path, rel: str) -> Path:
    root = library.resolve()
    name = Path(rel)
    path = root / name
    problem = "This image is outside the library or cannot be safely replaced."
    if (not name.parts or name.parts[0] not in ("images", "originals") or ".." in name.parts
            or name.suffix.lower() not in (".jpg", ".jpeg", ".tif", ".tiff", ".png", ".webp", ".bmp")):
        raise ApiError(problem)
    try:
        if path.resolve() != path:
            raise ApiError(problem)
        # A new file or directory is fine. exists() also reports False for
        # ENOTDIR, which would let us open a recovery journal we cannot replay.
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(path.stat().st_mode):
                raise ApiError(problem)
    except (OSError, RuntimeError) as error:
        raise ApiError(problem) from error
    return path


def _images(library: Path, paths, db=None, *, readonly: list[str] | None = None) -> dict:
    result = {}
    for rel in paths:
        path = _path(library, rel)
        if not path.exists():
            result[rel] = ""
            continue
        with path.open("rb") as stream:
            # Different files can have identical bytes. Owner-write belongs
            # to the original's path, not the deduplicated activity image.
            if (readonly is not None and Path(rel).parts[0] == "originals"
                    and not os.fstat(stream.fileno()).st_mode & stat.S_IWUSR):
                readonly.append(rel)
            data = stream.read()
        key = hashlib.sha256(data).hexdigest()
        if db is not None:
            db.execute("INSERT OR IGNORE INTO activity_images VALUES (?, ?)", (key, data))
        result[rel] = key
    return result


def write_image(path: Path, data: bytes, *, readonly: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            if readonly:
                # Only remove permissions, and only on our unpublished copy.
                os.fchmod(stream.fileno(), os.fstat(stream.fileno()).st_mode & stat.S_IRUSR)
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _readonly_originals(paths, images: dict) -> set[str]:
    if (not isinstance(paths, list)
            or any(not isinstance(path, str) or Path(path).parts[:1] != ("originals",) or not images.get(path)
                   for path in paths)):
        raise ApiError("Check the saved original file record before recovery.", HTTPStatus.CONFLICT)
    return set(paths)


def _pending_readonly(raw: str | None, images: dict) -> set[str]:
    if raw is None:   # Legacy journal, or all originals were writable.
        return set()
    try:
        paths = json.loads(raw)
    except (ValueError, TypeError) as error:
        raise ApiError("Check the saved original file record before recovery.", HTTPStatus.CONFLICT) from error
    return _readonly_originals(paths, images)


def _restore(library: Path, images: dict, *, readonly: set[str] | None = None) -> None:
    for rel, digest in images.items():
        path = _path(library, rel)
        if not digest:
            path.unlink(missing_ok=True)
            continue
        saved = catalogue.review_data(library, "SELECT body FROM activity_images WHERE digest=?", (digest,))
        if not saved or hashlib.sha256(saved[0][0]).hexdigest() != digest:
            raise ApiError("The saved scan is missing or damaged. Restore the library backup.", HTTPStatus.CONFLICT)
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            if readonly and rel in readonly:
                write_image(path, saved[0][0], readonly=True)
            else:
                write_image(path, saved[0][0])
    for rel in images:   # what an interrupted swap had put aside: the next swap would take it for the other side
        path = _path(library, rel)
        path.with_name(path.name + ".swap").unlink(missing_ok=True)


def recover(library: Path) -> None:
    """Called under the library lock on startup and after an interrupted media change."""
    pending = catalogue.review_data(
        library, "SELECT files, (SELECT value FROM meta WHERE key='image_recovery_readonly') FROM image_recovery")
    if pending:
        images = json.loads(pending[0][0])
        readonly = _pending_readonly(pending[0][1], images)
        _restore(library, images, readonly=readonly)

        def done(db):
            db.execute("DELETE FROM image_recovery")
            # the copies were made for the change that did not happen, unless an earlier one is listed with them
            db.executemany("DELETE FROM activity_images WHERE digest=? AND NOT EXISTS "
                           "(SELECT 1 FROM activity WHERE instr(payload, digest))",
                           [(digest,) for digest in set(images.values())])

        catalogue.commit_review(library, done)


@contextlib.contextmanager
def media(library: Path, paths, *, keep=True, editing: list[dict] | None = None):
    """Save durable originals before touching either side. Clear recovery only at commit.

    Pass ``keep=False`` for a change that Activity does not list: nothing would ever ask for its photos again.
    """
    if not paths:
        yield {}
        return
    recover(library)
    if editing is not None:
        require_editable(library, paths, editing)
    saved, fresh = {}, set()

    def begin(db):
        known = {digest for (digest,) in db.execute("SELECT digest FROM activity_images")}
        readonly = []
        saved.update(_images(library, sorted(paths), db, readonly=readonly))
        fresh.update(set(saved.values()) - known)
        db.execute("INSERT INTO image_recovery VALUES (1, ?)", (json.dumps(saved),))
        if readonly:
            db.execute("INSERT INTO meta VALUES ('image_recovery_readonly', ?)", (json.dumps(readonly),))

    catalogue.commit_review(library, begin)
    try:
        yield saved
    finally:
        # Also handles an early return and a failed CSV export *after* a successful commit.
        recover(library)
        if not keep:
            catalogue.commit_review(library, lambda db: db.executemany(
                "DELETE FROM activity_images WHERE digest=?", [(digest,) for digest in fresh]))


def _metadata(db, ids) -> dict:
    records = {}
    for table in REVIEWS:
        for cid, raw in db.execute(f"SELECT card_id, record FROM {table}"):
            if cid in ids:
                records.setdefault(cid, {})[table] = raw
    return records


def _links(rows) -> dict:
    refs = {}
    for r in rows:
        for field in ("same_as", "rescan_target"):
            if r.get(field):
                refs.setdefault(r[field], []).append([field, r["card_id"]])
    return refs


def _guard(library, row, records, links, *, whole=False) -> str:
    """How a change leaves a card, but for the AI grade and the watchlist's mark: they come and go by themselves.

    ``whole`` counts them as well, as the entries of earlier versions did.
    """
    facts = {k: v for k, v in _sparse(row).items()
             if whole or k not in (*grader.AI_GRADE_COLUMNS, identify.ALERT_COLUMN)}
    return _hash([facts, identity_drafts.signature(library, row) if row else "", records, sorted(links)])


def _as_left(library, event, change, row, records, links) -> bool:
    """Is a card still as an entry left it?"""
    values = {key: new for key, (_, new) in change["values"].items()}
    if event["kind"] == "prices":   # it put nothing else on the card, and takes nothing else back
        return all((row.get(key) or "") == new for key, new in values.items())
    if any(values.get(key) and row.get(key) != values[key] for key in grader.AI_GRADE_COLUMNS):
        return False
    return any(change["expected"] == _guard(library, row, records, links, whole=whole) for whole in (False, True))


def _quote_version(row: dict) -> str:
    return _hash([row.get(k) or "" for k in (*identify.CODE_FIELDS, "card_code", *prices.PRICE_COLUMNS)])


def _before_refreshes(library, seq, rows: dict) -> dict:
    """Cards as they were before the price refreshes that came after an entry: nobody edited them."""
    rows = {cid: dict(row) for cid, row in rows.items()}
    for kind, raw in catalogue.review_data(library, "SELECT kind,payload FROM activity "
                                                   "WHERE kind IN ('prices','undo') AND undone_by='' "
                                                   "AND seq>? ORDER BY seq DESC", (seq,)):
        payload = json.loads(raw)
        if kind == "undo":
            # Reconstruct the earlier guard only for the exact price replacement recorded by Undo.
            for cid, check in payload.get("quote_checks", {}).items():
                if cid in rows and _quote_version(rows[cid]) == check["expected"]:
                    rows[cid].update({k: check["previous"][k] for k in prices.PRICE_COLUMNS})
            continue
        for cid, change in payload["cards"].items():
            for key, (old, new) in change["values"].items():
                if cid in rows and (rows[cid].get(key) or "") == new:
                    rows[cid][key] = old
    return rows


def _without(db, seq, cards: dict, ids: set, undo_id: str) -> None:
    """Take cards out of the price refreshes after an entry: their prices went with what was undone."""
    for later, first, raw in db.execute("SELECT seq, card_id, payload FROM activity WHERE kind='prices' "
                                        "AND undone_by='' AND seq>?", (seq,)).fetchall():
        payload = json.loads(raw)
        if not (gone := ids & payload["cards"].keys()):
            continue
        payload["cards"] = {cid: change for cid, change in payload["cards"].items() if cid not in gone}
        if first in gone and payload["cards"]:
            first = next(iter(payload["cards"]))
            db.execute("UPDATE activity SET card_id=?, player=? WHERE seq=?",
                       (first, cards.get(first, {}).get("player") or "", later))
        db.executemany("DELETE FROM activity_cards WHERE seq=? AND card_id=?", [(later, cid) for cid in gone])
        db.execute("UPDATE activity SET payload=?, quantity=?, undone_by=? WHERE seq=?",
                   (json.dumps(payload, separators=(",", ":")), len(payload["cards"]),
                    "" if payload["cards"] else undo_id, later))


def continues(event_id: str) -> Callable:
    """Goes with ``commit`` as ``after_record``, for work that is saved a part at a time: its parts are one entry.

    An edit that came between two parts keeps them apart, so that every entry stands where it happened.
    """
    def join(db, new_id):
        parts = db.execute("SELECT seq, payload FROM activity WHERE id IN (?, ?) ORDER BY seq",
                           (event_id, new_id)).fetchall()
        if len(parts) < 2 or parts[1][0] != parts[0][0] + 1:
            return
        (before, earlier), (seq, latest) = ((number, json.loads(raw)) for number, raw in parts)
        if earlier["cards"].keys() & latest["cards"].keys():
            return
        latest["cards"] = earlier["cards"] | latest["cards"]
        db.execute("UPDATE activity SET payload=?, quantity=? WHERE seq=?",
                   (json.dumps(latest, separators=(",", ":")), len(latest["cards"]), seq))
        db.execute("UPDATE activity_cards SET seq=? WHERE seq=?", (seq, before))
        db.execute("DELETE FROM activity WHERE seq=?", (before,))
    return join


def _event(db, event_id, kind, title, ids, first, player, payload, run_id=""):
    created = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    cursor = db.execute("INSERT INTO activity (id,created,kind,title,card_id,player,quantity,run_id,payload) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (event_id, created, kind, title, first, player, len(ids),
                                                       run_id, json.dumps(payload, separators=(",", ":"))))
    db.executemany("INSERT INTO activity_cards VALUES (?,?)", [(cursor.lastrowid, cid) for cid in ids])


def added(library: Path, rows: list[dict]) -> None:
    """A receipt for a load. Removing a particular capture is always a separate, recoverable edit."""
    if not rows:
        return
    catalogue.commit_review(library, lambda db: record_added(db, rows))


def record_added(db, rows: list[dict]) -> None:
    """Store a single load receipt in the transaction which publishes its cards."""
    ids = [r["card_id"] for r in rows]
    first = rows[0]
    _event(db, uuid.uuid4().hex, "add", f"Added to {first.get('batch') or 'library'}", ids, ids[0],
           first.get("player") or "", {"ids": ids, "batch": first.get("batch") or "",
                                       "scanned_at": first.get("scanned_at") or "",
                                       "load_id": first.get("load_id") or ""})


def notice(library: Path, title: str, ids: list[str]) -> None:
    """Something that happened to the library by itself. There is nothing to undo."""
    catalogue.commit_review(library, lambda db: _event(db, uuid.uuid4().hex, "notice", title, sorted(set(ids)), "",
                                                       "", {}))


def grading_event(db, row, title, values):
    """A historical fact can be voided through the grading ledger, never by replaying old card fields."""
    cid = row["card_id"]
    _event(db, uuid.uuid4().hex, "grading", title, [cid], cid, row.get("player") or "",
           {"cards": {cid: {"values": {k: ["", v] for k, v in values.items()}}}})


def commit(library: Path, title: str, update=None, *, review=None, subjects=(), kind="edit", focus="",
           images=None, run_id="", after_record=None, store=None, before_commit=None, retained_pairs=()) -> str:
    """Record only actual changes, including secondary copy links and derived prices.

    The review callback runs while the old catalogue is still visible in the same transaction.
    An optional final check runs after the rows are written, with rollback still possible.
    Metadata-only decisions do not rewrite the CSV. A measurement run keeps its existing undo UI.
    ``store`` takes the place of ``catalogue.commit_review`` for a change that is already in ``cards.csv``.
    """
    event_id = uuid.uuid4().hex
    result = ""
    if update is not None:
        columns, rows = update
        update = (list(dict.fromkeys([*columns, *APP_COLUMNS])), rows)

    def save(db):
        nonlocal result
        snapshot = card_store.Snapshot.read(db)
        old = snapshot.cards
        new = {r["card_id"]: r for r in rows} if update is not None else old
        ids = set(subjects)
        deltas = {}
        if update is not None:
            if store is not None and (len(new) != len(rows) or any(not cid or not cid.strip() for cid in new)):
                raise catalogue.CatalogueChanged("Check cards.csv for missing or repeated card IDs. "
                                                 "The saved catalogue is unchanged.")
            for cid in old.keys() | new.keys():
                if old.get(cid) == new.get(cid):
                    continue
                a, b = _sparse(old.get(cid, {})), _sparse(new.get(cid, {}))
                if a != b:
                    deltas[cid] = {k: [a.get(k, ""), b.get(k, "")] for k in sorted(a.keys() | b.keys())
                                   if a.get(k) != b.get(k)}
                    ids.add(cid)
            if store is not None:
                # An external cards.csv save reaches this point before replacing the old catalogue.
                from card_grading import copy_positions

                copy_positions.check_spreadsheet(library, old, new, deltas)
        from card_grading import measurement_review

        requests = measurement_review.edited_requests(library, db, old, new, deltas)
        ids.update(requests)
        before = _metadata(db, ids)
        for cid, record in requests.items():
            if record is None:
                measurement_review.clear_requests(db, [cid])
            else:
                measurement_review.save_record(db, cid, record)
        if review:
            review(db)
        after = _metadata(db, ids) if review or requests else before
        photos = _images(library, images) if images else {}
        readonly = []
        if images:
            if modes := db.execute("SELECT value FROM meta WHERE key='image_recovery_readonly'").fetchone():
                readonly = sorted(_pending_readonly(modes[0], images))
            db.execute("DELETE FROM image_recovery")
        if not deltas and before == after and (images or {}) == photos and not run_id:
            return snapshot
        links = _links(new.values())
        cards = {}
        indices = {cid: i for i, cid in enumerate(old)} if old.keys() - new.keys() else {}
        order = list(old) if indices else []
        for cid in sorted(ids):
            item = {"values": deltas.get(cid, {}),
                    "expected": _guard(library, new.get(cid, {}), after.get(cid, {}), links.get(cid, []))}
            if before.get(cid) != after.get(cid):
                item["review"] = before.get(cid, {})
                item["new_review"] = after.get(cid, {})
            if cid not in new and cid in old:
                # Undo should reconnect the actual scan, even if its old slot has since been reused.
                scan = db.execute("SELECT scan_id FROM card_scans WHERE card_id=? AND card_seq IS NOT NULL",
                                  (cid,)).fetchone()
                if scan:
                    item["scan_id"] = scan[0]
                item["index"] = i = indices[cid]
                item["previous"] = order[i - 1] if i else ""
                item["next"] = order[i + 1] if i + 1 < len(order) else ""
            cards[cid] = item
        first = focus if focus in ids else next(iter(cards), "")
        player = (new.get(first) or {}).get("player") or (old.get(first) or {}).get("player") or ""
        payload = {"cards": cards, "originals": images or {}, "images": photos}
        if readonly:
            payload["readonly_originals"] = readonly
        if retained_pairs:
            payload["retained_pairs"] = retained_pairs
        _event(db, event_id, kind, title, cards, first, player, payload, run_id)
        result = event_id
        if after_record:
            after_record(db, event_id)
        return snapshot

    writer = store or catalogue.commit_review
    if before_commit is None:
        writer(library, save, update)
    else:
        writer(library, save, update, before_commit=before_commit)
    return result


def _summary(row) -> dict:
    seq, key, created, kind, title, cid, player, count, run, undone, newer = row
    reason = ("Restored" if kind == "delete" else "Undone") if undone else (
        "View the cards" if kind == "add" else "Reversed" if kind == "undo" else
        "Measurement history" if kind == "measure" else "Grading record" if kind == "grading" else
        "Separate feeder positions" if kind == "positions" else
        "Old file kept" if kind == "notice" else
        "Newer changes" if newer else "")
    return dict(seq=seq, id=key, created=created, kind=kind, title=title, card_id=cid, player=player, count=count,
                run_id=run, can_undo=not reason, status=reason)


# An older action can become available again once the intervening edits have been undone.
# Looking the prices up again is no edit: it only stands in the way of undoing an earlier look-up.
_NEWER = """EXISTS (SELECT 1 FROM activity_cards AS c
             JOIN activity_cards later ON later.card_id=c.card_id AND later.seq>c.seq
             JOIN activity AS b ON b.seq=later.seq
             WHERE c.seq=a.seq AND b.undone_by='' AND b.kind NOT IN ('undo','add','measure','grading')
                   AND (b.kind<>'prices' OR a.kind='prices'))"""


def history(library: Path, *, before="", card_id="", deleted=False, limit=PAGE_SIZE) -> dict:
    args, where = [], []
    if before:
        if not str(before).isdigit() or len(str(before)) > 18:
            raise ApiError("Choose a valid activity page.")
        args.append(int(before))
        where.append("a.seq < ?")
    if card_id:
        args.append(card_id)
        where.append("a.seq IN (SELECT seq FROM activity_cards WHERE card_id=?)")
    if deleted:
        where.append("a.kind='delete' AND a.undone_by=''")
    clause = " WHERE " + " AND ".join(where) if where else ""
    rows = catalogue.review_data(library, f"SELECT {SUMMARY},{_NEWER} FROM activity a{clause} "
                                  "ORDER BY a.seq DESC LIMIT ?", (*args, limit + 1))
    return {"items": [_summary(row) for row in rows[:limit]], "more": len(rows) > limit}


def recent(library: Path) -> dict:
    totals = catalogue.review_data(library, "SELECT COALESCE(MAX(seq),0), COALESCE(SUM(CASE WHEN kind='add' "
                                   "THEN quantity ELSE 0 END),0), COUNT(CASE WHEN kind!='add' THEN 1 END) "
                                   "FROM activity")
    cursor, added, edits = totals[0] if totals else (0, 0, 0)
    return {"cursor": cursor, "added": added, "edits": edits, "items": history(library, limit=3)["items"]}


def _load(library: Path, event_id: str) -> tuple[dict, dict]:
    if not isinstance(event_id, str):
        raise ApiError("Select a change from Activity.")
    rows = catalogue.review_data(library, f"SELECT {SUMMARY},{_NEWER},a.payload FROM activity a WHERE a.id=?",
                                 (event_id,))
    if not rows:
        raise ApiError("This change is no longer in this library.", HTTPStatus.NOT_FOUND)
    return _summary(rows[0][:-1]), json.loads(rows[0][-1])


def _review_labels(record: dict) -> dict:
    labels = {}
    if raw := record.get("identity_reviews"):
        draft = json.loads(raw)
        labels["review"] = ("Confirmed" if draft.get("confirmed") else "Later" if draft.get("later")
                            else "Suggested" if draft.get("suggestions") else "Check details")
        reading = draft.get("reading") or {}
        for face in ("front", "back"):
            if name := reading.get("read_" + face):
                labels[face + "_reading"] = name
    if "grading_checks" in record:
        inspection = grading_plan.inspection_record(record["grading_checks"])
        if inspection is None:
            labels["inspection"] = "Unreadable in-hand inspection"
        else:
            labels["inspection"] = ", ".join(k + (" checked" if v == "ok" else " flagged")
                                             for k, v in inspection["checks"].items())
            labels["inspection_note"] = inspection["note"]
    if raw := record.get("rescan_queue"):
        request = json.loads(raw)
        labels["location"] = ("Pulled" if request.get("pulled") else
                              "Returned" if request.get("returned_for") else "In storage")
        if request.get("personal"):
            labels["pull_list"] = "Added"
        labels["rescan_reason"] = request.get("reason") or ""
    return labels


def _differences(cid, item, payload):
    values = dict(item["values"])
    if "capture_checks" in values:
        def reminders(raw):
            return ", ".join((i["side"].capitalize() + " · " if i["side"] else "") + i["title"]
                             for i in capture_quality.recorded({"capture_checks": raw}))
        before, after = map(reminders, values["capture_checks"])
        if before != after:
            values["scan_reminders"] = [before, after]
    if "review" in item:
        a, b = _review_labels(item["review"]), _review_labels(item["new_review"])
        values.update({k: [a.get(k, ""), b.get(k, "")] for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)})
    if "index" not in item:
        for path, digest in payload.get("images", {}).items():
            if (path.startswith("images/") and payload["originals"][path] != digest
                    and Path(path).stem.startswith(cid + "_")):
                side = Path(path).stem[len(cid) + 1:]
                values[side + "_scan"] = ["Previous image" if payload["originals"][path] else "", "New image"]
    return [{"field": k, "label": LABELS.get(k, k.replace("_", " ").capitalize()),
             "before": values[k][0], "after": values[k][1]}
            for k in sorted(values, key=lambda k: ORDER.index(k) if k in ORDER else len(ORDER)) if k not in INTERNAL]


def detail(library: Path, event_id: str) -> dict:
    entry, payload = _load(library, event_id)
    if "reverses" in payload:
        _, payload = _load(library, payload["reverses"])
    cards = [{"card_id": cid, "changes": _differences(cid, item, payload)}
             for cid, item in payload.get("cards", {}).items()]
    if entry["kind"] == "undo":
        for card in cards:
            for change in card["changes"]:
                change["before"], change["after"] = change["after"], change["before"]
    if entry["kind"] == "add":
        cards = [{"card_id": cid, "changes": []} for cid in payload["ids"]]
    return entry | {"cards": cards}


def _restore_review(db, cid, records):
    for table in REVIEWS:
        if table in records:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?,?)", (cid, records[table]))
        else:
            db.execute(f"DELETE FROM {table} WHERE card_id=?", (cid,))


_MEDIA_FIELDS = (
    "front_file", "back_file", "front_original", "back_original",
    "front_input_sha256", "back_input_sha256", "front_crop_sha256", "back_crop_sha256",
    "front_page_pixels", "back_page_pixels",
)


def _check_protection(library: Path, before_rows: dict[str, dict], rows: list[dict],
                      cards: dict, changing: set[str], *, restored: bool = False) -> None:
    """Refuse an undo that would unprotect a known protected image or reintroduce plastic-derived grades."""
    from card_grading import app_cards, page_identity, protection

    post_by_id = {r["card_id"]: r for r in rows}
    finding_fields = (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS)
    grade_fields = (*finding_fields, "measurement_revision")

    check_copy_targets, check_owner_triggers = set(), set()
    check_grade_targets, check_link_targets = set(), set()
    for cid in cards:
        post = post_by_id.get(cid)
        if post is None:
            continue
        pre = before_rows.get(cid, {})

        def changed(fields, pre=pre, post=post):
            return not pre or any((pre.get(k) or "") != (post.get(k) or "") for k in fields)

        files = {r.get(k) for r in (pre, post) for k in ("front_file", "back_file")}
        media = changed(_MEDIA_FIELDS) or not files.isdisjoint(changing)
        link = changed(("duplicate", "same_as"))
        label = changed(("protection", "protected_input_sha256", "protected_pair_sha256"))
        grades = any(post.get(k) for k in finding_fields) and changed(grade_fields)
        if link:
            check_link_targets.add(cid)
        if protection.held(post):
            if (label or media or grades) and any(post.get(k) for k in finding_fields):
                raise ApiError(
                    f"{cid} is marked protected. Keep measurements and AI grades cleared "
                    "instead of undoing this change.",
                    HTTPStatus.CONFLICT,
                )
            if label or media:
                check_owner_triggers.add(cid)
        else:
            if label or media or link or grades:
                check_copy_targets.add(cid)
            if grades or media:
                check_grade_targets.add(cid)

    if not (check_copy_targets or check_owner_triggers or check_grade_targets or check_link_targets):
        return

    has_primary = any(protection.held(r) and r["protection"] != protection.REUSED for r in rows)
    if not has_primary:
        deleted = page_history.deleted_owners(library)
        has_primary = any(protection.held(r) and r["protection"] != protection.REUSED for r in deleted.values())

    post_copies: dict[str, dict[str, str]] = {}
    if has_primary and rows:
        post_copies = page_identity.protected_copies(
            library, rows, prefer=check_owner_triggers or None,
        )

    for cid in sorted(check_copy_targets):
        matches = post_copies.get(cid)
        if not matches:
            continue
        owner = next(iter(matches.values()))
        verb = "restoring" if restored and cid not in before_rows else "undoing this change on"
        raise ApiError(
            f"Check the protected image on {owner} before {verb} {cid}.",
            HTTPStatus.CONFLICT,
        )

    if check_owner_triggers and post_copies:
        for cid in sorted(post_copies):
            row = post_by_id.get(cid)
            if row is None or protection.held(row):
                continue
            owners = set(post_copies[cid].values()) & check_owner_triggers
            if owners:
                owner = min(owners)
                raise ApiError(
                    f"{cid} is currently marked loose for the same image as {owner}. "
                    f"Undo the newer change on {cid} or mark {owner} protected directly instead.",
                    HTTPStatus.CONFLICT,
                )

    groups = app_cards.same_card(rows)
    all_protected = {r["card_id"] for r in rows if protection.held(r)} | set(post_copies)

    # A new exclusion or changed link can invalidate any dependent peer.
    # Restored grades alone can only add a dependency to the restored row.
    peers = check_grade_targets | {
        r["card_id"] for cid in check_owner_triggers | check_link_targets for r in groups.get(cid, ())
    }
    blocked = {r["card_id"] for cid in peers for r in groups.get(cid, ())} & all_protected
    derived = protection.derived_peers(library, rows, blocked, groups=groups) & peers
    if derived:
        peer = min(derived)
        source = min(r["card_id"] for r in groups[peer] if r["card_id"] in blocked)
        raise ApiError(
            f"{peer} has measurements or an AI grade derived from protected scan {source}. "
            f"Clear or re-measure {peer} before undoing this change.",
            HTTPStatus.CONFLICT,
        )
    for cid in sorted(check_grade_targets):
        if protection.missing_contributor(library, post_by_id[cid], groups.get(cid, [])):
            raise ApiError(
                f"{cid} was measured with scans that are no longer linked or have changed. "
                "Check the contributing scans before restoring this result.",
                HTTPStatus.CONFLICT,
            )


def undo(app, options: dict) -> dict:
    """Restore the whole decision or refuse. Never accept replacement values from a client."""
    with app.lock:
        app._require_idle_writer()
        library = app.library
        columns, rows = read_catalogue(library)
        event, saved = _load(library, options.get("id"))
        if not event["can_undo"]:
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        cards = saved["cards"]
        current, links = {r["card_id"]: r for r in rows}, _links(rows)
        files = _images(library, saved["images"])
        # Incremental backups can retain an exact original from before deletion.
        if any(digest != saved["images"][rel] and
               (event["kind"] != "delete" or digest != saved["originals"][rel]) for rel, digest in files.items()):
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        changing = {rel for rel, digest in files.items() if digest != saved["originals"][rel]}
        require_editable(library, changing, rows, subjects=set(cards))
        checks = {}
        catalogue.commit_review(library, lambda db: checks.update(_metadata(db, cards)))
        earlier = _before_refreshes(library, event["seq"], {cid: current[cid] for cid in cards if cid in current})
        for cid, change in cards.items():
            if (("index" in change) == (cid in current)
                    or not _as_left(library, event, change, earlier.get(cid, {}), checks.get(cid, {}),
                                    links.get(cid, []))):
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        # Re-insert adjacent deletions in original scan order, independent of selection and card ID order.
        order = list(current)
        before_rows = {cid: dict(current[cid]) for cid in cards if cid in current}
        undo_record = {"reverses": event["id"]}
        # Reversing a repair can retire its replacement. Remember it before
        # restoring files. Do not retire a face transferred between two rows.
        returning = {pair[0] for item in cards.values() for field, pair in item["values"].items()
                     if field in ("front_input_sha256", "back_input_sha256")}
        for cid, change in sorted(cards.items(), key=lambda item: item[1].get("index", -1)):
            row = current.get(cid, {})
            if row and change["values"].get("card_id", ["shown before"])[0] == "":
                rows.remove(row)   # the change had brought the card (a line that was added to cards.csv)
                order.remove(cid)
                continue
            if row and change["values"].keys() & {*identify.CODE_FIELDS, *prices.PRICE_COLUMNS}:
                # what was looked up since are the prices of what is undone
                row.update({key: earlier[cid].get(key) or "" for key in prices.PRICE_COLUMNS})
            if {row.get("front_file"), row.get("back_file")} & saved["originals"].keys():
                retired = [side for side in ("front", "back") if (key := side + "_input_sha256") in change["values"]
                           and row.get(key) and row[key] not in returning]
                previous = dict(row)
                page_history.remember(library, previous, retiring=retired)
                if previous.get(page_history.COLUMN):
                    undo_record.setdefault("retired_pages", {})[cid] = [
                        row.get("load_id") or "", row.get("scanned_at") or "", previous[page_history.COLUMN]]
                grader.clear_grade_from_row(row)   # what the AI gave since is of the scans that go
            elif row and not row.get("protection") and change["values"].get("protection", ("", ""))[0]:
                # An AI estimate produced while a card was temporarily unmarked cannot survive returning to protected.
                grader.clear_grade_from_row(row)
            row.update({key: values[0] for key, values in change["values"].items()})
            if "index" in change:
                index = (order.index(change["next"]) if change["next"] in order else
                         order.index(change["previous"]) + 1 if change["previous"] in order else change["index"])
                rows.insert(index, row)
                order.insert(index, cid)
        undo_id = uuid.uuid4().hex
        restored = event["kind"] == "delete"

        def save(db):
            from card_grading import measurement_review

            if not saved["images"] and any({"card_code", "brand"} & c["values"].keys() for c in cards.values()):
                measurement_review.carry_undos(library, db, current | earlier, current, cards)
            if event["kind"] == "link":
                # Old measurement proposals cannot be applied after the physical link is gone.
                run = measurement_review._load(library, event["run_id"])
                for item in run["changes"]:
                    item["state"] = "undone" if item["state"] in ("saved", "undone") else "dismissed"
                measurement_review._store(run, db)
            for cid, change in cards.items():
                if "review" in change:
                    _restore_review(db, cid, change["review"])
            db.execute("UPDATE activity SET undone_by=? WHERE id=?", (undo_id, event["id"]))
            _without(db, event["seq"], current, {cid for cid, change in cards.items() if change["values"].keys()
                                                 & {*identify.CODE_FIELDS, *prices.PRICE_COLUMNS}}, undo_id)
            if saved["images"]:
                db.execute("DELETE FROM image_recovery")
            count = sum("index" in change for change in cards.values())
            title = f"Restored {count} cards" if count > 1 else "Restored card"
            _event(db, undo_id, "undo", title if restored else "Undid · " + event["title"],
                   cards, event["card_id"], event["player"], undo_record)
            if count:
                snapshot = card_store.Snapshot.read(db)
                snapshot.restored = {
                    cid: (item["scan_id"], {key: values[0] for key, values in item["values"].items()})
                    for cid, item in cards.items() if "index" in item and "scan_id" in item
                }
                return snapshot

        with media(library, saved["images"]):
            readonly = _readonly_originals(saved.get("readonly_originals", []), saved["originals"])
            _restore(library, saved["originals"], readonly=readonly)
            # Undo can restore a previous link, or bring back a removed member.
            # Its earlier decision is no substitute for the original feeder record.
            from card_grading import copy_positions
            restored_links = {cid for cid, change in cards.items()
                              if "index" in change or change["values"].keys() & {"same_as", "duplicate"}}
            copy_positions.require(library, rows, restored_links)
            _check_protection(library, before_rows, rows, cards, changing, restored=restored)
            # An undo restores catalogue values, but leaves later imports in the guide.
            # Recheck after restoring the actual pictures for decisions that depend on size.
            terms = {*identify.CODE_FIELDS, "read_by", *prices.PRICE_COLUMNS}
            changed = {cid for cid, item in cards.items() if "index" in item or item["values"].keys() & terms}
            quotes = {row["card_id"]: row for row in rows if row["card_id"] in changed}
            replacements = {}
            issues = prices.price_issues(library, list(quotes.values()), replacements=replacements, catalogue_rows=rows)
            for cid, warning in issues.items():
                if warning == prices.CHECK_QUOTE:
                    raise ApiError("Check the local price guide before undoing this decision.", HTTPStatus.CONFLICT)
                if warning == prices.STALE_QUOTE:
                    row = quotes[cid]
                    previous = {k: row.get(k) or "" for k in prices.PRICE_COLUMNS}
                    prices.forget_prices(row)
                    row.update(replacements.get(cid, {"price_binding": "review", "price_note": warning}))
                    check = {"previous": previous, "expected": _quote_version(row)}
                    undo_record.setdefault("quote_checks", {})[cid] = check
                elif warning.startswith(prices.NOTE_PRODUCT):
                    pricedb._withhold_product(quotes[cid], warning)
                else:
                    quotes[cid].update(price_binding="review", price_note=warning)
            update = (columns, rows) if any(c["values"] for c in cards.values()) else None
            catalogue.commit_review(library, save, update)
        if saved["images"]:
            with app._thumbnails_lock:
                app._thumbnails.clear()
        return {"id": undo_id, "card_id": event["card_id"], "restored": restored}
