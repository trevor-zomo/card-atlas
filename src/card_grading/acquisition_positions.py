"""Historical feeder positions for the physical-copy veto. Never grant pairing or grading credit here."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from card_grading import card_driver, scan_backing
from card_grading import scanner_evidence as evidence
from card_grading.scanner_guard import CaptureError

_KEY = re.compile("[0-9a-f]{32}")
_INVALID = (CaptureError, OSError, RuntimeError, ValueError, KeyError, TypeError,
            IndexError, AttributeError, OverflowError)


@dataclass(frozen=True)
class Position:
    """An empty, certain position is neutral. Withhold a join on *any* uncertain member."""

    feed_ids: frozenset[str] = frozenset()
    ordinal: int = 0
    uncertain: bool = False
    requested: int = field(default=0, compare=False)  # Reconciled stack size for display only.


_UNKNOWN = Position(uncertain=True)


def _require(condition) -> None:
    if not condition:
        raise ValueError("Inconsistent acquisition position")


def _publications(library, selected):
    """Read original add order alongside the permanent recovery roster, even in a closed backup."""
    from card_grading import recovery_reservations

    orders = {}

    def check(db, tables, known):
        orders.clear()
        if "activity" not in tables:
            return
        ids = tuple(selected)
        events = defaultdict(set)
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            sql = ("SELECT c.seq,c.card_id FROM activity_cards c JOIN activity a ON c.seq=a.seq "
                   f"WHERE a.kind='add' AND c.card_id IN ({marks})")
            for seq, cid in db.execute(sql, chunk):
                events[seq].add(cid)
        for seq, wanted in events.items():
            count, text = db.execute("SELECT quantity,payload FROM activity WHERE seq=?", (seq,)).fetchone()
            event = json.loads(text)
            members = event["ids"]
            _require(isinstance(members, list) and len(members) == count == len(set(members))
                     and set(members).intersection(selected) == wanted)
            for i, cid in enumerate(members, 1):
                if cid in wanted:
                    stamp = event.get("scanned_at") or ""
                    entry = (event.get("load_id") or "", i, count)
                    history = orders.setdefault(cid, {})
                    history[stamp] = entry if stamp not in history else None

    records = recovery_reservations.records(library, _check=check)
    return orders, records


def _readback(root, manifest, jpgs):
    """Match a private duplex readback to the ordered transfer, including legacy transfer checksums."""
    files, tifs, dpi = manifest["files"], manifest["pages"], manifest["dpi"]

    def get(name):
        return evidence.read_object(root / name) if name in files else {}

    driver, request, report = get("sane.json"), get("request.json"), get("report.json")
    count = len(tifs)
    settings = manifest["settings"]
    pilot = driver.get("pilot_cards")
    _require(driver.get("backend") == "epsonds-card-v1" and len(jpgs) == count and not count % 2
             and not settings.get("single_sided") and type(dpi) is int and dpi > 0
             and isinstance(driver["pages"], list) and len(driver["pages"]) == count
             and all(isinstance(p, dict) for p in driver["pages"])
             and evidence.same_settings(report.get("driver", driver), driver)
             and all(evidence.same_settings(request[k], report[k]) for k in request.keys() & report.keys()))
    for source in (settings, request, report):
        _require(evidence.same_settings(source.get("dpi", dpi), dpi)
                 and evidence.same_settings(source.get("card_count", count // 2), count // 2)
                 and evidence.same_settings(source.get("pilot_cards", pilot), pilot))
    if pilot is not None:
        _require(type(pilot) is int and pilot in card_driver.PILOT_COUNTS and count == 2 * pilot
                 and driver.get("img_reader") == "v2")
        if "flipped" in request:
            turned = ["back"] if request["flipped"] else ["front"]
            _require(type(request["flipped"]) is bool and settings.get("turned_sides", turned) == turned)
        if evidence.ACQUISITION in files:
            _require(evidence.same_settings(request, evidence.pilot_request(settings)))
    _require(evidence._private_readback(driver, request, report, dpi, count, pilot=bool(pilot)))
    transfer = get("transfer.json").get("files")
    if "transfer.json" in files:
        _require(isinstance(transfer, dict) and set(transfer) == set(tifs + jpgs)
                 and all(entry["sha256"] == files[name] for name, entry in transfer.items()))
    elif not all({"sha256", "tiff_sha256"} <= p.keys() for p in driver["pages"]):
        # Old calibration sessions bind the ordered driver and every original in the published
        # archive, before per-page JPEG/TIFF checksums were added to the driver record.
        from card_grading import calibration

        _require(not pilot and calibration.ID.fullmatch(request["session"]) and calibration.ID.fullmatch(request["id"])
                 and report["driver"] == driver
                 and calibration._receipts(report, request["session"], request["id"]) == driver["pages"])
    for i, (page, tif, jpg) in enumerate(zip(driver["pages"], tifs, jpgs, strict=True), 1):
        side = "front" if i % 2 else "back"
        _require(evidence.same_settings(page.get("page", i), i)
                 and page.get("side", side) == side
                 and type(page.get("bytes")) is int and page["bytes"] == (root / jpg).stat().st_size
                 and page.get("sha256", files[jpg]) == files[jpg]
                 and page.get("tiff_sha256", files[tif]) == files[tif]
                 and (not pilot or {"page", "side", "sha256", "tiff_sha256"} <= page.keys()))
    # A re-keyed or older transfer can retain this readback but lack the private acquisition marker.
    return "device:" + evidence._settings_digest({"driver": driver, "pages": [files[n] for n in tifs + jpgs]})


def _archive(library, key):
    root = library / evidence.ARCHIVES / key
    _require(root.resolve() == root)
    path = root / "manifest.json"
    before = evidence.file_stamp(path)
    manifest = evidence.read_object(path)
    files, settings = manifest["files"], manifest["settings"]
    tifs, jpgs = evidence._pages(root)
    receipts = evidence._receipts(root)
    _require(type(manifest["version"]) is int and manifest["version"] == 1
             and manifest["load_id"] == key and manifest["pages"] == tifs
             and isinstance(files, dict) and set(files) == set(tifs + jpgs + receipts)
             and isinstance(settings, dict) and settings.get("turned_sides", []) in ([], ["front"], ["back"])
             and all(type(settings.get(k, False)) is bool for k in ("protected", "photo", "single_sided"))
             and type(manifest["cards"]) is int
             and manifest["cards"] == (len(tifs) if settings.get("single_sided") else (len(tifs) + 1) // 2))
    source = hashlib.sha256("".join(files[n] for n in tifs).encode()).hexdigest()
    _require(source == manifest["source_digest"])
    stamps = {root / name: evidence.file_stamp(root / name) for name in files}
    _require(all(evidence.matches(root / name, value) for name, value in files.items()))

    ids = set()
    intent = evidence.intent_path(library, key)
    if evidence.ACQUISITION in files:
        evidence._verify_acquisition(library, root, manifest)
        marker = evidence.read_object(root / evidence.ACQUISITION)
        if not settings.get("load_id"):
            _require(key == source[:32] and not intent.exists() and not intent.is_symlink()
                     and set(settings) <= {*evidence.CAPTURE_FIELDS, "protected", "photo"}
                     and all(evidence.same_settings(settings.get(k), marker.get(k)) for k in evidence.CAPTURE_FIELDS))
        else:
            _require(settings["load_id"] == key)
        _require(evidence.same_settings(manifest["dpi"], marker["dpi"]))
        if evidence.SPOOL_ORIGIN in files:
            _require(_KEY.fullmatch(evidence.read_object(root / evidence.SPOOL_ORIGIN)["token"]))
        ids.add("acquisition:" + marker["load_id"])
    elif intent.exists() or intent.is_symlink():
        # Pre-portable confirmed loads have a separate, library-local copy of the old scan settings.
        from card_grading import capture

        _require(evidence.SPOOL_ORIGIN not in files and {"dpi", "single_sided", "turned_sides"} <= settings.keys()
                 and evidence.same_settings(evidence.read_object(intent), capture._legacy_scan_settings(settings))
                 and evidence.same_settings(manifest["dpi"], settings["dpi"]))
        ids.add("acquisition:" + key)
    else:
        _require(key == source[:32] and set(settings) <= {*evidence.CAPTURE_FIELDS, "protected", "photo"}
                 and evidence.SPOOL_ORIGIN not in files)
    if "sane.json" in files or "pilot_cards" in settings or "request.json" in files:
        ids.add(_readback(root, manifest, jpgs))
    elif not ids and receipts:
        # A checksum-only transfer can mix digital images from several passes.
        expected = {"files": {name: {"sha256": files[name]} for name in tifs + jpgs}}
        _require(receipts == ["transfer.json"] and evidence.read_object(root / "transfer.json") == expected)
    _require(not ids or settings.get("single_sided") or not len(tifs) % 2)
    digest = evidence.digest(path)
    _require(before and before == evidence.file_stamp(path) and root.resolve() == root
             and all(stamp and evidence.file_stamp(file) == stamp for file, stamp in stamps.items()))
    return frozenset(ids), manifest, digest


def _original(row, manifest):
    """Only an intact original slot can replace an absent historical add event."""
    pages, files = manifest["pages"], manifest["files"]
    width = 1 if manifest["settings"].get("single_sided") else 2
    numbers = []
    for side in ("front", "back"):
        original = Path(row.get(side + "_original") or "")
        if original == Path():
            continue
        _require(evidence.archived_page(original, manifest["load_id"])
                 and files[original.name] == row[side + "_input_sha256"])
        number = int(evidence.PAGE.fullmatch(original.name)[1])
        _require(pages[number - 1] == original.name)
        numbers.append(number)
    ordinal = (min(numbers) - 1) // width + 1
    start = width * (ordinal - 1) + 1
    _require(sorted(numbers) == list(range(start, min(start + width, len(pages) + 1))))
    return ordinal


def _position(row, order, ids, manifest, digest):
    _require(row.get("manifest_sha256") == digest and row.get("source_digest") == manifest["source_digest"]
             and not row.get("recovery_position") and not row.get("folder_originals"))
    if not ids:
        _require(not any(scan_backing.read(row, side).get("paired") for side in ("front", "back")))
        return Position()
    _require(isinstance(row.get("scanned_at"), str) and row["scanned_at"])
    if order:
        key, ordinal, count = order
        _require(key == manifest["load_id"] and count == manifest["cards"])
        if row.get("prior_pages"):
            from card_grading import page_history

            raw = {face.raw for face in page_history.decode(row["prior_pages"])}
            width = 1 if manifest["settings"].get("single_sided") else 2
            originals = manifest["pages"][(ordinal - 1) * width:ordinal * width]
            _require(all(manifest["files"][name] in raw for name in originals))
        elif row.get("capture_source") != "photo":
            _require(ordinal == _original(row, manifest))
    else:
        ordinal = _original(row, manifest)
    return Position(ids, ordinal)


def claims_position(row):
    """A feeder claim still needs protection when the underlying files cannot be read."""
    return (row.get("source_digest") or row.get("manifest_sha256") or row.get("recovery_position")
            or any(re.match(r"originals/(loads|recoveries)/[^/]+/", row.get(side + "_original") or "")
                   or scan_backing.read(row, side).get("paired") for side in ("front", "back")))


def recovery_positions(library: Path | None, rows: list[dict]) -> dict[str, Position]:
    """Only a verified recovery can turn a partial publication into stack directions."""
    from card_grading import recovery_archive, recovery_reservations

    # A stale CSV export may omit the marker on some or all recovered cards.
    # The original load and the roster survive later moves and photo retakes.
    known = {}
    if library is not None and any(r.get("load_id") or r.get("source_digest") for r in rows):
        try:
            known = recovery_reservations.records(library)
        except _INVALID:
            return {r["card_id"]: _UNKNOWN for r in rows if r.get("load_id") or claims_position(r)}
    published = {identity for item in known.values() for identity in item.published}
    prefix = recovery_archive.RECOVERIES.as_posix() + "/"
    recovered = [r for r in rows if r.get("recovery_position") or r.get("load_id") in known
                 or (r["card_id"], r.get("scanned_at")) in published
                 or any((r.get(s + "_original") or "").startswith(prefix) for s in ("front", "back"))]
    if not recovered or library is None:
        return {r["card_id"]: _UNKNOWN for r in recovered}
    return resolve(library, recovered)


def resolve(library: Path, rows: Iterable[dict]) -> dict[str, Position]:
    """Resolve any subset once per operation. Keep positions through box moves, retakes and rotations."""
    from card_grading import recovery_archive, recovery_reservations

    selected = list(rows)
    result = {row["card_id"]: _UNKNOWN for row in selected}
    if not result or len(result) != len(selected):
        return result
    try:
        library = library.resolve()
        orders, records = _publications(library, result)
    except _INVALID:
        return result
    groups = defaultdict(list)
    for row in selected:
        cid = row["card_id"]
        key = row.get("load_id") or ""
        try:
            identity = (cid, row.get("scanned_at") or "")
            order = orders[cid].get(identity[1]) if cid in orders else ()
            _require(order is not None and (not order or order[0] == key))
            if isinstance(key, str) and _KEY.fullmatch(key):
                groups[key].append((row, identity, order))
            elif not claims_position(row):
                result[cid] = Position()
        except _INVALID:
            continue

    for key, members in groups.items():
        try:
            item = records.get(key)
            recovery_reservations.check_outcome(library, key, item)
            archive = library / evidence.ARCHIVES / key
            if item:
                _require(not archive.exists() and not archive.is_symlink())
                recovery_reservations.historical(library, item)
                published = {identity: i for i, identity in enumerate(item.published, 1)}
                for row, identity, order in members:
                    i = published.get(identity)
                    if (i and str(row.get("recovery_position")) == str(i) and not row.get("folder_originals")
                            and row.get("source_digest") == item.revision and row.get("manifest_sha256") == item.digest
                            and (not order or order == (key, i, item.pairs))):
                        result[row["card_id"]] = Position(frozenset({"acquisition:" + key}), i,
                                                          requested=item.requested)
            elif archive.exists() or archive.is_symlink():
                evidence_set = _archive(library, key)
                for row, _, order in members:
                    try:
                        result[row["card_id"]] = _position(row, order, *evidence_set)
                    except _INVALID:
                        continue
            else:
                for path in (evidence.intent_path(library, key), library / recovery_archive.RECOVERIES / key):
                    _require(not path.exists() and not path.is_symlink())
                for row, _, _ in members:
                    if not claims_position(row):
                        result[row["card_id"]] = Position()
        except _INVALID:
            continue
    return result
