"""Evidence captured while an asynchronous card reading is in flight."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from card_grading import duplicates, identity_drafts


class UnsafeMedia(Exception):
    """A card image path is outside the library, a symlink, or hardlinked to another file."""


_SOURCE_BINDING_FIELDS = (
    "card_id", "scanned_at", "load_id", "front_file", "back_file",
    "front_original", "back_original", "front_input_sha256", "back_input_sha256",
    "source_digest", "manifest_sha256", "capture_source", "sides", "protection",
    "dpi", "card_size",
)


@dataclass
class Decoded:
    """Receipts for the actual bytes opened, even when no rotation was requested."""

    before_seq: int = 0
    after_seq: int = 0
    digests: dict[str, str] = field(default_factory=dict)

    def matches(self, row: dict, expected: dict[str, tuple[str, str]]) -> bool:
        return all(expected.get(row[col]) == ("file", sha) for col, sha in self.digests.items())


def kept_original_rel(relative: str) -> str:
    """Return the implicit pre-turn original path ``originals/<subpath>`` for a face under ``images/``."""
    if not relative:
        return ""
    name = Path(relative)
    if (not name.is_absolute() and ".." not in name.parts
            and name.parts and name.parts[0].casefold() == "images"):
        from card_grading import capture

        return str(Path(capture.ORIGINALS_DIR, *name.parts[1:]))
    return ""


@dataclass(frozen=True)
class Observed:
    """Immutable snapshot of a card's source bindings and on-disk image digests when reading started."""

    before_seq: int
    after_seq: int
    sources: tuple[str, ...]
    files: tuple[tuple[str, str, str], ...]
    kept: tuple[tuple[str, str, str], ...] = ()
    originals: tuple[tuple[str, str, str], ...] = ()
    decoded_files: tuple[tuple[str, str], ...] = ()

    def with_seen(self, before_seq: int, seen: dict[str, str], after_seq: int) -> Observed:
        start_seq = self.before_seq if not before_seq else min(self.before_seq, before_seq)
        end_seq = max(self.after_seq, after_seq)
        return Observed(
            start_seq, end_seq, self.sources, self.files, self.kept, self.originals,
            tuple(sorted(seen.items())),
        )


def _source_binding(row: dict) -> tuple[str, ...]:
    return tuple(str(row.get(field) or "") for field in _SOURCE_BINDING_FIELDS)


def activity_seq(library: Path) -> int:
    from card_grading import catalogue

    found = catalogue.review_data(library, "SELECT COALESCE(MAX(seq), 0) FROM activity")
    return int(found[0][0]) if found else 0


def resolve_library_path(library: Path, relative: str) -> tuple[Path, Path] | None:
    """Return ``(resolved_root, target_path)`` if ``relative`` stays inside ``library`` without symlinks."""
    try:
        root = library.resolve()
        name = Path(os.path.normpath(relative))
        if not name.parts or ".." in name.parts:
            return None
        if name.is_absolute():
            if name.is_relative_to(root):
                path = name
            elif name.is_relative_to(library):
                path = root / name.relative_to(library)
            else:
                return None
        else:
            path = root / name
        if not path.is_relative_to(root):
            return None
        return root, path
    except (OSError, RuntimeError, ValueError):
        return None


def read_regular_bytes(library: Path, relative: str) -> tuple[str, bytes]:
    """Read an existing, unlinked regular file inside ``library`` without any stat cache.

    Returns ``("ok", bytes)``, ``("missing", b"")``, or ``("invalid", b"")`` for symlinks,
    external paths, non-regular files, or hardlinked files (``st_nlink > 1``).
    """
    resolved = resolve_library_path(library, relative)
    if resolved is None:
        return "invalid", b""
    root, path = resolved
    try:
        info = path.lstat()
    except FileNotFoundError:
        try:
            parent = path.parent
            if parent.resolve() != parent or not parent.is_relative_to(root):
                return "invalid", b""
        except (OSError, RuntimeError, ValueError):
            return "invalid", b""
        return "missing", b""
    except (OSError, ValueError):
        return "invalid", b""
    try:
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or info.st_nlink > 1 or path.resolve() != path):
            return "invalid", b""
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino) or before.st_nlink > 1:
                return "invalid", b""
            data = stream.read()
            after = os.fstat(stream.fileno())
            if after.st_nlink > 1 or (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
                return "invalid", b""
        return "ok", data
    except (OSError, RuntimeError, ValueError):
        return "invalid", b""


def file_state(library: Path, relative: str) -> tuple[str, str]:
    state, data = read_regular_bytes(library, relative)
    if state == "ok":
        return "ok", hashlib.sha256(data).hexdigest()
    return state, ""


def sources_intact(library: Path, row: dict) -> bool:
    """Verify source provenance plus uncached working-crop SHA-256 digests."""
    from card_grading import app_cards

    if not app_cards.intact_sources(library, row) or not app_cards.intact_measure_media(library, row):
        return False
    for side in ("front", "back"):
        crop_sha = row.get(f"{side}_crop_sha256")
        rel = row.get(f"{side}_file")
        if crop_sha and rel and file_state(library, rel) != ("ok", crop_sha):
            return False
    return True


def observe_card(library: Path, row: dict) -> Observed | None:
    """Snapshot a card's source bindings, working faces, and kept/local originals before reading."""
    from card_grading import reader_images

    before_seq = activity_seq(library)
    root = library.resolve()
    files: list[tuple[str, str, str]] = []
    kept: list[tuple[str, str, str]] = []
    originals: list[tuple[str, str, str]] = []
    seen_paths: set[str] = set()
    for side in ("front", "back"):
        col = f"{side}_file"
        rel = row.get(col) or ""
        if rel:
            state, digest = file_state(library, rel)
            if state == "invalid":
                return None
            files.append((col, state, digest))
            seen_paths.add(rel)
            if kept_rel := kept_original_rel(rel):
                kstate, kdigest = file_state(library, kept_rel)
                if not reader_images.usable_kept_original(root, kept_rel, "file" if kstate == "ok" else kstate):
                    return None
                kept.append((col, kstate, kdigest))
                seen_paths.add(kept_rel)
        if orig := (row.get(f"{side}_original") or ""):
            if orig not in seen_paths and resolve_library_path(library, orig) is not None:
                ostate, odigest = reader_images.file_state(root, orig)
                if ostate not in ("file", "missing"):
                    return None
                originals.append((orig, ostate, odigest))
                seen_paths.add(orig)
    after_seq = activity_seq(library)
    return Observed(before_seq, after_seq, _source_binding(row), tuple(files), tuple(kept), tuple(originals))


def _side_turn_transitions(library: Path, row: dict, side: str, before_seq: int,
                           kept_rel: str = "") -> list[tuple[int, tuple[str, str], tuple[str, str]] | None]:
    """Return ordered allowed turn transitions for ``(working_rel, kept_rel)`` after ``before_seq``."""
    from card_grading import catalogue

    cid = row.get("card_id") or ""
    path = row.get(f"{side}_file") or ""
    if not cid or not path:
        return []
    events = catalogue.review_data(
        library,
        "SELECT a.seq, a.kind, a.title, a.payload FROM activity a "
        "JOIN activity_cards c ON c.seq = a.seq "
        "WHERE c.card_id = ? AND a.seq > ? ORDER BY a.seq ASC",
        (cid, before_seq),
    )
    if not events:
        return []
    allowed_titles = {f"Rotated {side}", "Read card on device"}
    transitions: list[tuple[int, tuple[str, str], tuple[str, str]] | None] = []
    for seq, kind, title, raw in events:
        try:
            event = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return [None]
        if not isinstance(event, dict):
            return [None]
        if kind == "undo":
            reverses = event.get("reverses")
            if not isinstance(reverses, str) or not reverses:
                return [None]
            prior = catalogue.review_data(
                library, "SELECT kind, title, payload FROM activity WHERE id = ?", (reverses,))
            if not prior:
                return [None]
            rev_kind, rev_title, rev_raw = prior[0]
            try:
                rev = json.loads(rev_raw)
                images = rev.get("images") or {}
                originals = rev.get("originals") or {}
            except (AttributeError, ValueError, TypeError, RecursionError):
                return [None]
            if not isinstance(images, dict) or not isinstance(originals, dict):
                return [None]
            eff_kind, eff_title, reverse = rev_kind, rev_title, True
        else:
            images = event.get("images")
            originals = event.get("originals")
            if not isinstance(images, dict) or not isinstance(originals, dict):
                continue
            eff_kind, eff_title, reverse = kind, title, False
        old_w, new_w = originals.get(path), images.get(path)
        old_k = originals.get(kept_rel) if kept_rel else ""
        new_k = images.get(kept_rel) if kept_rel else ""
        working_changed = old_w != new_w
        kept_changed = bool(kept_rel) and old_k != new_k
        if not working_changed and not kept_changed:
            continue
        if (eff_kind != "edit" or eff_title not in allowed_titles
                or not isinstance(old_w, str) or not old_w
                or not isinstance(new_w, str) or not new_w):
            transitions.append(None)
            continue
        if kept_rel:
            if (kept_rel not in originals or kept_rel not in images
                    or not isinstance(old_k, str) or not isinstance(new_k, str)):
                transitions.append(None)
                continue
            # A legitimate turn either records the first correct save of the pre-turn
            # working bytes ("" -> old_w) or preserves an existing kept original unchanged.
            valid_kept = (old_k == "" and new_k == old_w) or (bool(old_k) and new_k == old_k)
            if not valid_kept:
                transitions.append(None)
                continue
        src = (new_w, new_k) if reverse else (old_w, old_k)
        dst = (old_w, old_k) if reverse else (new_w, new_k)
        transitions.append((seq, src, dst))
    return transitions


def _verifiably_turned_pair(library: Path, row: dict, side: str,
                            before_w: str, before_k: str, after_w: str, after_k: str,
                            before_seq: int, after_seq: int, *, decoded_sha: str,
                            kept_rel: str = "") -> bool:
    """Whether ``(before_w, before_k)`` became ``(after_w, after_k)`` solely via recorded CardAtlas turns."""
    transitions = _side_turn_transitions(library, row, side, before_seq, kept_rel=kept_rel)
    if not transitions:
        return before_w == decoded_sha == after_w and before_k == after_k

    def follows(start: int, initial: tuple[str, str]) -> bool:
        state = initial
        saw_decoded = state[0] == decoded_sha
        for item in transitions[start:]:
            if item is None:
                return False
            seq, src, dst = item
            if src != state:
                return False
            state = dst
            if seq <= after_seq and state[0] == decoded_sha:
                saw_decoded = True
        return saw_decoded and state == (after_w, after_k)

    if follows(0, (before_w, before_k)):
        return True
    for index, item in enumerate(transitions):
        if item is not None and item[0] <= after_seq and item[2] == (before_w, before_k):
            if follows(index + 1, (before_w, before_k)):
                return True
    return False


def check_observed(library: Path, row: dict, observed: Observed | None) -> tuple[bool, dict[str, tuple[str, str]]]:
    """Verify that ``row``, its working images, and its kept/local originals still match what was observed."""
    if observed is None or _source_binding(row) != observed.sources:
        return False, {}
    kept_by_col = {col: (state, digest) for col, state, digest in observed.kept}
    decoded_by_col = dict(observed.decoded_files)
    expected: dict[str, tuple[str, str]] = {}
    for col, seen_state, seen_digest in observed.files:
        rel = row.get(col) or ""
        side = col.removesuffix("_file")
        kept_rel = kept_original_rel(rel)
        state, digest = file_state(library, rel)
        seen_kstate = seen_kdigest = kstate = kdigest = ""
        if kept_rel:
            if col not in kept_by_col:
                return False, {}
            seen_kstate, seen_kdigest = kept_by_col[col]
            kstate, kdigest = file_state(library, kept_rel)
            if kstate == "invalid":
                return False, {}
        if seen_state == "missing":
            if state != "missing" or col in decoded_by_col:
                return False, {}
            expected[rel] = ("missing", "")
            if kept_rel:
                if (kstate, kdigest) != (seen_kstate, seen_kdigest):
                    return False, {}
                expected[kept_rel] = (kstate, kdigest)
            continue
        if state != "ok":
            return False, {}
        crop_sha = row.get(f"{side}_crop_sha256")
        if crop_sha and digest != crop_sha:
            return False, {}
        decoded_sha = decoded_by_col.get(col, seen_digest)
        before_k = seen_kdigest if kept_rel and seen_kstate == "ok" else ""
        after_k = kdigest if kept_rel and kstate == "ok" else ""
        if not _verifiably_turned_pair(
            library, row, side, seen_digest, before_k, digest, after_k,
            observed.before_seq, observed.after_seq, decoded_sha=decoded_sha, kept_rel=kept_rel,
        ):
            return False, {}
        expected[rel] = ("ok", digest)
        if kept_rel:
            expected[kept_rel] = (kstate, kdigest)
    if observed.originals:
        from card_grading import reader_images

        root = library.resolve()
        for orig_rel, seen_ostate, seen_odigest in observed.originals:
            if reader_images.file_state(root, orig_rel) != (seen_ostate, seen_odigest):
                return False, {}
    return True, expected


def repeated_image(row: dict) -> bool:
    """True when one row reuses the same image path, original path, or media digest on both sides."""
    from card_grading import confidence

    if confidence.repeated_image(row):
        return True
    front, back = (row.get(side + "_original") or "" for side in ("front", "back"))
    if not front or not back:
        return False
    return (unicodedata.normalize("NFD", os.path.normpath(front)).casefold()
            == unicodedata.normalize("NFD", os.path.normpath(back)).casefold())


def _same_card_original_aliases(root: Path, rows: list[dict]) -> set[str]:
    """Catch a single row whose front_original and back_original resolve to the same file."""
    from card_grading import activity

    identities: dict[Path, tuple] = {}
    held: set[str] = set()
    for row in rows:
        front, back = row.get("front_original") or "", row.get("back_original") or ""
        if not front or not back:
            continue
        keys = []
        for raw in (front, back):
            names = activity._names(root, "", raw)
            if not names:
                break
            name = names[0][0]
            if name not in identities:
                identities[name] = activity._file_identity(root, name)
            keys.append(identities[name])
        if len(keys) == 2 and keys[0] == keys[1]:
            held.add(row["card_id"])
    return held


def _disputed_pages(root: Path, probed: list[dict], counts: Counter[str]) -> set[str]:
    """Archived page disputes (including re-wrapped originals and page history) and reused recovery crops."""
    from card_grading import evidence_checks, page_identity

    if not probed:
        return set()
    aliases: dict[str, str] = {}
    if any(count > 1 for count in counts.values()):
        seen: set[str] = set()
        unique_rows: list[dict] = []
        for index, row in enumerate(probed):
            cid = row["card_id"]
            if cid in seen:
                synth = f"\0dup/{index}"
                aliases[synth] = cid
                unique_rows.append(row | {"card_id": synth})
            else:
                seen.add(cid)
                unique_rows.append(row)
    else:
        unique_rows = probed
    disputed, _ = page_identity.review(root, unique_rows)
    reused = {cid for cid, _ in evidence_checks.reused_photos(root, unique_rows)}
    if not aliases:
        return disputed | reused
    return {aliases.get(cid, cid) for cid in disputed | reused}


def repeated_pages(library: Path, rows: list[dict]) -> set[str]:
    """A shared original can invalidate two otherwise distinct crops of an identified card."""
    disputed = {row["card_id"] for row in rows if repeated_image(row)}
    disputed.update(_same_card_original_aliases(library.resolve(), rows))
    return disputed


def disputed_pages(library: Path, rows: list[dict]) -> set[str]:
    """Use the full catalogue, even when only one batch is being read or corrected."""
    root = library.resolve()
    counts = Counter(row["card_id"] for row in rows)
    disputed = repeated_pages(root, rows)
    disputed.update(_disputed_pages(root, rows, counts))
    return duplicates.linked_owners(rows, disputed)


def holds(library: Path, rows: list[dict]) -> tuple[set[str], set[str]]:
    """Return shared owners and all holds, including disputed pages, drafts and linked peers."""
    from card_grading import activity, copy_positions, identity_review
    from card_grading.app_settings import ApiError

    direct_shared = activity.shared_images(library, rows)
    shared_peers = duplicates.linked_owners(rows, direct_shared)
    counts = Counter((row.get("card_id") or "").strip() for row in rows)
    dup_ids = duplicates.linked_owners(rows, {cid for cid, count in counts.items() if cid and count > 1})
    draft_held = duplicates.linked_owners(rows, identity_drafts.held_ids(library, rows))
    groups = duplicates.copy_groups(rows)
    position_held: set[str] = set()
    broken_linked: set[str] = set()
    pair_linked: set[str] = set()
    if groups:
        position_held = duplicates.linked_owners(rows, set(copy_positions.Positions(library, rows).blocked))
        broken_linked = identity_review.broken_reader_groups(library, rows, set(groups))
        group_rows = [row for row in rows if row["card_id"] in groups]
        saved_drafts = identity_drafts.records(library, ids=[row["card_id"] for row in group_rows])
        pair_linked = duplicates.linked_owners(
            rows,
            {row["card_id"] for row in group_rows
             if identity_review._peer_pair_conflict(library, row, records=saved_drafts)},
        )
    held = (shared_peers | dup_ids | draft_held | position_held | broken_linked | pair_linked
            | disputed_pages(library, rows))
    # Pending directed rescans depend on an unchanged, unconflicted, loose target from a compatible load.
    for row in rows:
        cid = row["card_id"]
        target_id = (row.get("rescan_target") or "").strip()
        if cid in held or not duplicates.pending(row) or not (
                target_id or row.get("rescan_stamp") or row.get("rescan_code")):
            continue
        scope = identity_review.reader_scope(rows, row)
        owners = duplicates.linked_owners(rows, scope)
        if (owners & held or not identity_review._pending_target_valid(row, rows)
                or identity_review.reader_group_issue(library, rows, row)
                or (target_id and bool(identity_review.broken_reader_groups(library, rows, {target_id})))):
            held.add(cid)
            continue
        try:
            identity_review.check_reader_positions(library, rows, row)
        except ApiError:
            held.add(cid)
    return shared_peers, held
