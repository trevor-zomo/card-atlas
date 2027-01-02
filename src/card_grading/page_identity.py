"""Exact scan reuse is a veto. An agreeing pair never establishes physical identity."""

from __future__ import annotations

import hashlib
import io
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import rgb, scanner_evidence
from card_grading.scanner_guard import CaptureError

SIDES = ("front", "back")


def raster(image: Image.Image) -> str:
    """Use all decoded RGB samples without depending on metadata or a quarter-turn."""
    data = rgb.pixels(image)
    # A sparse orientation key just orders candidates. Hash every pixel in a
    # winning orientation, including every tied candidate on uniform stock.
    choices = []
    for k in range(4):
        view = np.rot90(data, k)
        height, width, _ = view.shape
        sample = view[::max(1, height // 16), ::max(1, width // 16)]
        choices.append((view.shape, sample.tobytes()))
    first = min(choices)
    # OpenCV copies whole RGB triples into contiguous storage for SHA-256.
    # Keep the sparse selection, including its tie rule, byte-for-byte stable.
    turns = (None, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE)
    result = min(hashlib.sha256(cv2.rotate(data, turns[k]) if k else data).hexdigest()
                 for k, key in enumerate(choices) if key == first)
    return f"{first[0][0]}x{first[0][1]}:{result}"


@lru_cache(maxsize=16384)
def _pixels(path: Path, stamp: tuple) -> str:
    """Bind the decoded colour samples independent of file comments and quarter turns."""
    try:
        with Image.open(path) as image:
            if getattr(image, "n_frames", 1) != 1:
                return ""
            key = raster(image)
        if scanner_evidence.file_stamp(path) == stamp:
            return key
    except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
        pass
    return ""


def pixels(path: Path | None) -> str:
    if path and (stamp := scanner_evidence.file_stamp(path)):
        return _pixels(path, stamp)
    return ""


def _source_pixels(path: Path, digest: str, seen: dict[str, str]) -> str:
    """Share a successful decode only between independently verified files in this lookup."""
    stamp = scanner_evidence.file_stamp(path)
    if not stamp or not scanner_evidence.matches(path, digest):
        return ""
    key = seen.get(digest) or pixels(path)
    if not key or scanner_evidence.file_stamp(path) != stamp:
        return ""
    seen[digest] = key
    return key


def _ambiguous(pairs):
    partners = defaultdict(set)
    for a, b in pairs.values():
        if a and b:
            partners[a].add(b)
            partners[b].add(a)
    return {cid for cid, (a, b) in pairs.items()
            if a and b and (a == b or len(partners[a]) > 1 or len(partners[b]) > 1)}


def _recorded(row: dict, side: str) -> str:
    receipt = row.get(side + "_page_pixels")
    if isinstance(receipt, str):
        source, _, key = receipt.partition(":")
        if source == row.get(side + "_input_sha256") and re.fullmatch(r"[0-9]+x[0-9]+:[0-9a-f]{64}", key):
            return key
    return ""


def unarchived(rows: list[dict]) -> list[dict]:
    """Only older complete paper pairs without source paths or a recorded raster key."""
    from card_grading import capture, protection

    return [row for row in rows if row.get("load_id") and row.get("dpi")
            and not any(row.get(k) for k in ("scan_pairing", "source_digest", "capture_source", "folder_originals"))
            and all(row.get(s + "_file") and row.get(s + "_input_sha256") and not row.get(s + "_original")
                    and not row.get(s + "_page_pixels") for s in SIDES)
            and not protection.held(row) and not capture.pair_flagged(row)]


def before_metadata(source: bytes | Path) -> str:
    """Compare against a legacy *whole-file* receipt, never just the rendered card interior."""
    try:
        opened = source.open("rb") if isinstance(source, Path) else io.BytesIO(source)
        with opened as stream, Image.open(stream) as im:
            limit = stream.tell()
            if (im.format != "JPEG" or not 0 < limit <= 1 << 20 or len(im.applist) > 32
                    or sum(kind == "APP1" for kind, _ in im.applist) > 1 or im.getexif().get(274, 1) != 1):
                return ""
            if any(kind == "APP1" for kind, _ in im.applist) and not im.getexif():
                return ""
            from card_grading.app_settings import MAX_UPLOAD_BYTES
            if stream.seek(0, 2) > MAX_UPLOAD_BYTES:
                return ""
            # Only remove unique ancillary records already identified by Pillow.
            # Leave colour profiles, image data and all other segments unchanged.
            stream.seek(0)
            head = stream.read(limit)
            if len(head) != limit:
                return ""
            for kind, data in im.applist:
                if kind != "COM" and not (kind == "APP1" and data.startswith(b"Exif\0\0")):
                    continue
                marker = b"\xff\xfe" if kind == "COM" else b"\xff\xe1"
                record = marker + (len(data) + 2).to_bytes(2, "big") + data
                if head.count(record) != 1:
                    return ""
                head = head.replace(record, b"", 1)
            if len(head) < limit:
                digest = hashlib.sha256(head)
                while block := stream.read(1 << 20):
                    digest.update(block)
                return digest.hexdigest()
    except (OSError, RuntimeError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
        pass
    return ""


@lru_cache(maxsize=16384)
def _prior(path: Path, stamp: tuple) -> str:
    if not stamp:
        return ""
    key = before_metadata(path)
    return key if scanner_evidence.file_stamp(path) == stamp else ""


@lru_cache(maxsize=16384)
def _checked_source(library: Path, side: str, original: str, key: str, batch: str, digest: str,
                    stamp: tuple, receipt: tuple) -> Path:
    """Bind only a successful source lookup to its current file and manifest, never a hold."""
    from card_grading import capture

    row = {"load_id": key, "batch": batch, side + "_original": original, side + "_input_sha256": digest}
    path = capture.archived_source(library, row, side)
    if not path or not scanner_evidence.matches(path, digest):
        raise ValueError("Unverified original")
    return path


def _source(library: Path, row: dict, side: str) -> Path | None:
    """Only the verified, current source can describe this face. The opposite face may be a retake."""
    if not row.get(side + "_original"):
        return None
    try:
        from card_grading import capture

        original = row[side + "_original"]
        relative = Path(original)
        path = library / relative
        # Recovery packages depend on other evidence files. Resolve those afresh.
        # Always check the directory chain, even for an otherwise unchanged file.
        if (not row.get("recovery_position") and relative.suffix != ".evidence"
                and relative.is_relative_to(capture.ORIGINALS_DIR) and ".." not in relative.parts
                and path.resolve() == path):
            key = row.get("load_id") or ""
            manifest = path.parent / "manifest.json" if scanner_evidence.archived_page(relative, key) else None
            receipt = scanner_evidence.file_stamp(manifest) if manifest else ()
            stamp = scanner_evidence.file_stamp(path)
            if not stamp or (manifest and not receipt):
                return None
            source = _checked_source(library, side, original, key, row.get("batch") or "",
                                     row.get(side + "_input_sha256"), stamp, receipt)
            if (stamp == scanner_evidence.file_stamp(path)
                    and (not manifest or receipt == scanner_evidence.file_stamp(manifest))):
                return source
            return None
        path = capture.archived_source(library, row, side)
        if path and scanner_evidence.matches(path, row.get(side + "_input_sha256")):
            return path
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    return None


def _crop(root: Path, row: dict, side: str, source_sizes: set[str] | None = None) -> str:
    try:
        path = root / (row.get(side + "_file") or "")
        if not path.is_relative_to(root / "images") or path.resolve() != path:
            return ""
        receipt = row.get(side + "_crop_sha256")
        if receipt and not scanner_evidence.matches(path, receipt):
            return ""
        if source_sizes and receipt:
            # raster() orders the dimensions before hashing. A quarter turn
            # or a different EXIF orientation cannot change that ordered pair.
            with Image.open(path) as image:
                short, long = sorted(image.size)
                if image.format == "JPEG" and f"{short}x{long}" not in source_sizes:
                    return ""
        return pixels(path)
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError, SyntaxError, Image.DecompressionBombError):
        pass
    return ""


class _Index:
    """A source may have several wrappers. A working copy is a derivative, never an alternate original.

    In particular, two originals which produce identical crops need not be the same scan.
    Compare full samples with full samples, and detect submitting a working file as a new source.
    """

    def __init__(self, library: Path, rows: list[dict], decoded: dict[str, str] | None = None, *,
                 review_only: bool = False, journal=None):
        from card_grading.page_history import Earlier

        root = library.resolve()
        aliases = (decoded or {}).copy()
        self.crops = {}
        self.verified = set()
        self.archived_pairs = set()
        older = unarchived(rows)
        seen = {}
        for row in rows:
            cid = row["card_id"]
            intact = 0
            for side in SIDES:
                digest = row.get(side + "_input_sha256")
                if not digest or not row.get(side + "_file"):
                    continue
                path = _source(library, row, side)
                key = _source_pixels(path, digest, seen) if path else _recorded(row, side)
                if key:
                    if path:
                        intact += 1
                    self.verified.add(cid)
                    aliases.setdefault(digest, key)
                    if older and path and (old := _prior(path, scanner_evidence.file_stamp(path))):
                        aliases.setdefault(old, key)
            if intact == len(SIDES):
                self.archived_pairs.add(cid)
        self.aliases = aliases
        self.sources = {r["card_id"]: self.resolve(tuple(r.get(s + "_input_sha256") or "" for s in SIDES))
                        for r in rows}
        for row in older:
            if any(row[s + "_input_sha256"] in aliases for s in SIDES):
                self.verified.add(row["card_id"])

        # With every original verified and every crop bound, review compares
        # crops only against these sources. Imports, repairs and older editable
        # faces also need other comparisons, so retain their full crop keys.
        sizes = None
        if (review_only and len(self.archived_pairs) == len(rows)
                and all(row.get(side + "_crop_sha256") for row in rows for side in SIDES)):
            sizes = {key.partition(":")[0] for pair in self.sources.values() for key in pair}
        for row in rows:
            cid = row["card_id"]
            if cid in self.verified:
                self.crops[cid] = tuple(_crop(root, row, side, sizes) for side in SIDES)
        self.earlier = Earlier(library, rows, self, journal=journal)

    def resolve(self, pair):
        return tuple(self.aliases.get(key) or key for key in pair)

    def derivatives(self, owners) -> set[str]:
        """Never assign a rendered image the evidentiary role of another scan."""
        return {crop for cid in owners if cid in self.crops
                for key, crop in zip(self.sources[cid], self.crops[cid], strict=True)
                if crop and key and crop != key}


_HEX64 = re.compile(r"[0-9a-f]{64}")


def protected_pair_key(row: dict, *, transferred=False,
                       marked: set[str] | frozenset[str] | None = None) -> str:
    """Bind both confirmed inputs, or the two left after the last marked input moved away."""
    if marked is not None:
        status = row.get("protection") or ""
        if not status:
            return ""
        keys = []
        for side in SIDES:
            key = row.get(side + "_input_sha256") or ""
            if row.get(side + "_file") and not key:
                return ""
            if key and not _HEX64.fullmatch(key):
                return ""
            keys.append(key)
        if not any(keys):
            return ""
        ordered = sorted(marked)
        if any(not _HEX64.fullmatch(digest) for digest in ordered):
            return ""
        payload = f"scoped:{status}:{','.join(sorted(keys))}:{'|'.join(ordered)}"
        return hashlib.sha256(payload.encode()).hexdigest()
    keys = [row.get(side + "_input_sha256") or "" for side in SIDES]
    if any(not _HEX64.fullmatch(key) for key in keys):
        return ""
    prefix = b"transferred:" if transferred else b""
    return hashlib.sha256(prefix + "".join(sorted(keys)).encode()).hexdigest()


def _retired_inputs(row: dict) -> set[str] | None:
    from card_grading import page_history

    text = row.get(page_history.COLUMN) or ""
    if not text:
        return set()
    try:
        return {face.raw for face in page_history.decode(text) if face.retired}
    except page_history.CaptureError:
        return None


def protected_inputs(row: dict) -> set[str] | None:
    """Which sources can carry a hold to another scan? None means no safe restriction."""
    from card_grading import protection

    if not protection.held(row):
        return set()
    marked = row.get("protected_input_sha256") or ""
    pair = row.get("protected_pair_sha256") or ""
    if not isinstance(marked, str) or not isinstance(pair, str):
        return None
    if pair and _HEX64.fullmatch(pair):
        # Scoped binding covers multi-digest sets (including retired sources),
        # single-sided transfers, and scoped manual holds from exchanges.
        if marked:
            parts = marked.split("|")
            valid = bool(parts[0]) and parts == sorted(set(parts)) and all(_HEX64.fullmatch(d) for d in parts)
            digests = set(parts) if valid else None
        else:
            digests = set()
        if digests is not None and pair == protected_pair_key(row, marked=digests):
            current = {d for side in SIDES if (d := row.get(side + "_input_sha256") or "") and _HEX64.fullmatch(d)}
            retired = _retired_inputs(row)
            if retired is not None and digests <= (current | retired):
                return digests
            return None
    if row["protection"] == protection.MANUAL:
        return None
    if pair and not marked:
        if pair == protected_pair_key(row):
            return {row[side + "_input_sha256"] for side in SIDES}
        if pair == protected_pair_key(row, transferred=True):
            return set()
    if marked and not pair and _HEX64.fullmatch(marked):
        if any(row.get(side + "_input_sha256") == marked for side in SIDES):
            return {marked}
        retired = _retired_inputs(row)
        if retired is not None and marked in retired:
            return {marked}
    return None


def protected_copies(library: Path, rows: list[dict], *, include_repeats=False,
                     index: _Index | None = None, prefer: set[str] | None = None) -> dict[str, dict[str, str]]:
    """Map reused input digests to their owners. Compare exact files or full rasters, never similar artwork."""
    from card_grading import protection

    index = index or _Index(library, rows)
    owners: dict[str, list[str]] = {}
    root = library.resolve()
    # A JPEG rotation changes the decoded working image. Earlier crops
    # follow the exact input even if a repair moved it to a different row.
    # Never transfer a hold via the other face or a former partner.
    crops_by_input = defaultdict(dict)
    for history in index.earlier.owners.values():
        for face in history:
            if face.crop:
                crops_by_input[face.raw][face.crop] = None

    def working(row: dict, i: int, sizes: set[str] | None = None) -> str:
        cid = row["card_id"]
        if cid not in index.sources or not row.get(SIDES[i] + "_input_sha256"):
            return ""
        # The shared review index can skip crops that cannot match any
        # original. A legacy import may only have a working image. An
        # exact pixel match can still exclude it from measurement.
        return index.crops.get(cid, ("", ""))[i] or _crop(root, row, SIDES[i], sizes)

    def record_owner(key: str, owner: str) -> None:
        if not key:
            return
        bucket = owners.setdefault(key, [])
        if owner not in bucket:
            bucket.append(owner)

    all_rows = (*rows, *index.earlier.deleted.values())
    tiers = ([row for row in all_rows if protection.held(row) and row["protection"] != protection.REUSED],)
    if include_repeats:
        tiers = (*tiers, [row for row in all_rows if row.get("protection") == protection.REUSED])
    for tier in tiers:
        for row in tier:
            cid = row["card_id"]
            raw = [row.get(side + "_input_sha256") for side in SIDES]
            scoped = protected_inputs(row)
            for i in (0, 1):
                if scoped is not None and raw[i] not in scoped:
                    continue
                for key in (index.sources.get(cid, ("", ""))[i], working(row, i), *crops_by_input.get(raw[i], ())):
                    record_owner(key, cid)
            for face in index.earlier.owners.get(cid, ()):
                # An exchanged image that returned to its own row is only
                # pairing history here. A retired retake still belongs here.
                if (not face.retired and face.raw not in raw) or (scoped is not None and face.raw not in scoped):
                    continue
                # A retake can retire the last rotation of a protected page.
                # Earlier crops still belong to that exact input, even after
                # an exchange moved the input to a different card.
                for key in (face.source, face.crop, face.raw, index.aliases.get(face.raw),
                            *crops_by_input.get(face.raw, ())):
                    record_owner(key, cid)
    copies = {}
    if not owners:
        return copies
    owner_sizes = {key.partition(":")[0] for key in owners if ":" in key}
    for row in rows:
        cid = row["card_id"]
        if not protection.held(row) or row["protection"] == protection.REUSED:
            for i, side in enumerate(SIDES):
                digest = row.get(side + "_input_sha256")
                if not digest:
                    continue
                key = index.sources[cid][i]
                crop = working(row, i, owner_sizes) if owner_sizes else ""
                candidates = [owner for candidate in (key, crop, *crops_by_input.get(digest, ()))
                              for owner in owners.get(candidate, ())]
                if not candidates:
                    continue
                owner = next((o for o in candidates if o != cid and o in prefer), None) if prefer else None
                if owner is None:
                    owner = next((o for o in candidates if o != cid), None)
                if owner is not None:
                    copies.setdefault(cid, {})[digest] = owner
    return copies


def conflicts(library: Path, pairs: list[tuple[str, str]], rows: list[dict], decoded: dict[str, str]) -> set[int]:
    """Compare partners in one identity space. A new wrapper cannot add or remove a partner."""
    if not pairs:
        return set()
    index = _Index(library, rows, decoded)
    proposed = {i: index.resolve(pair) for i, pair in enumerate(pairs)}
    copied = index.derivatives(index.sources)
    return (proposed.keys() & _ambiguous(index.sources | proposed)) | {
        i for i, pair in proposed.items() if index.earlier.disputes(pair) or any(key in copied for key in pair)
    }


def incoming(library: Path, loaded: list, rows: list[dict]) -> set[int]:
    """Use the same evidence at operator review and final publication."""
    pairs, decoded = [], {}
    older = unarchived(rows)
    pages = []
    for sides in loaded:
        pairs.append(tuple(p.input_sha256 if p else "" for p in sides))
        pages.extend(p for p in sides if p and p.path and p.source)

    def identify(page):
        key = pixels(page.source)
        if not scanner_evidence.matches(page.source, page.input_sha256):
            raise CaptureError("The staged original changed. Keep all source files and try again.")
        old = _prior(page.source, scanner_evidence.file_stamp(page.source)) if key and older else ""
        return key, old

    # Allow the same pixel budget as two working faces per task for an uncropped page.
    parallel = len(pages) >= 8 and rgb.fits_batch((p.source for p in pages), 2 * rgb.MAX_PARALLEL_PIXELS)
    results = scanner_evidence._map_files(identify, pages, workers=4 if parallel else 1)
    for page, (key, old) in zip(pages, results, strict=True):
        if key:
            decoded[page.input_sha256] = key
            if old:
                decoded[old] = key
    return conflicts(library, pairs, rows, decoded)


def conflicting_repair(library: Path, rows: list[dict], selected: list[dict], sources: dict,
                       side: str, replacement: bytes | None) -> bool:
    """Check a proposed exchange. None preflights a new, independent photo before upload."""
    decoded = {}
    # A genuinely new photo has no current or historical partner. Use a
    # distinct key so checks on the retained face see a complete pair.
    key = object() if replacement is None else ""
    if replacement:
        with Image.open(io.BytesIO(replacement)) as image:
            key = raster(image)
        decoded[hashlib.sha256(replacement).hexdigest()] = key
        if old := before_metadata(replacement):
            decoded[old] = key
    index = _Index(library, rows, decoded)
    moved = SIDES.index(side)
    proposed = index.sources.copy()
    for row in selected:
        cid = row["card_id"]
        donor = sources[cid]
        pair = list(index.sources[cid])
        pair[moved] = index.sources[donor["card_id"]][moved] if donor else key
        proposed[cid] = tuple(pair)
    if (_ambiguous(proposed).intersection(sources)
            or any(index.earlier.disputes(proposed[cid]) for cid in sources)):
        return True
    # Swapping two genuine sides is valid. Replacing either one with a working copy is not.
    copies = index.derivatives(index.sources)
    return any(page in copies for cid in sources for page in proposed[cid])


def review(library: Path, rows: list[dict], *, journal=None) -> tuple[set[str], dict[str, str]]:
    """Build one snapshot for both reviews. No verdict or membership survives this call."""
    from card_grading import protection

    if not rows:
        return set(), {}
    index = _Index(library, rows, review_only=True, journal=journal)
    return disputed(library, rows, index=index), protection.shared(library, rows, index=index)


def disputed(library: Path, rows: list[dict], *, index: _Index | None = None) -> set[str]:
    """Recheck accepted pairs without discrediting a previous intact acquisition on a rejected import."""
    from card_grading import capture

    accepted = {r["card_id"]: r for r in rows if not capture.pair_flagged(r)}
    if not accepted:
        return set()
    index = index or _Index(library, rows)
    sources = {cid: index.sources[cid] for cid in index.verified & accepted.keys() if all(index.sources[cid])}
    held = _ambiguous(sources)
    held.update(index.earlier.invalid & accepted.keys())
    # A record ID or a crop alone cannot prove that a surviving earlier
    # acquisition is intact. Both archived page receipts must still resolve.
    for cid in accepted:
        earlier = cid if cid in index.archived_pairs else None
        if index.earlier.disputes(index.sources[cid], existing=earlier):
            held.add(cid)
    editable = {cid for cid in sources if not all(accepted[cid].get(s + "_crop_sha256") for s in SIDES)}
    # A changed unsealed face must not discredit its intact donor.
    copies = index.derivatives((index.verified & accepted.keys()) - editable)
    held.update(cid for cid, pair in sources.items() if any(key in copies for key in pair))
    if not editable:
        return held

    # An old working face has no independent crop receipt. Compare it to
    # both representations of other pages, but hold only unsealed owners.
    partners = defaultdict(list)
    legacy = []
    # A rejected pair cannot supply a competing partner. Its retained files
    # can still reveal a later substitution on a face with no crop receipt.
    rejected = {row["card_id"] for row in rows if capture.reused_source(row)
                or capture.REUSED_PAGE in (row.get("note") or "")}
    for cid in index.verified - rejected:
        source = index.sources[cid]
        crop = index.crops[cid]
        faces = [frozenset((source[i], crop[i])) - {""} for i in (0, 1)]
        for i in (0, 1):
            for key in faces[i]:
                partners[key].append((cid, source[i], faces[1 - i]))
            if cid in editable and crop[i] and not accepted[cid].get(SIDES[i] + "_crop_sha256"):
                legacy.append((cid, source[i], crop[i], faces[1 - i]))
    for cid, original, key, opposite in legacy:
        if key in opposite or any(other != cid and other_page != original and opposite.isdisjoint(peer)
                                  for other, other_page, peer in partners[key]):
            held.add(cid)
    return held
