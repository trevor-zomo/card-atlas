"""Read a specific selection of saved, unassigned pairs on this Mac, using only the local set lists."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import uuid
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path

import cv2
from PIL import Image

from card_grading import (
    activity,
    capture,
    capture_quality,
    checklist_search,
    copy_positions,
    dashboard,
    duplicates,
    evidence_checks,
    identify,
    identify_media,
    identity_drafts,
    identity_review,
    match_evidence,
    pricedb,
    prices,
    protection,
    reader_images,
    reader_pair,
    reader_pipe,
    scans,
    sets,
    strict_jpeg,
)
from card_grading.app_settings import READER_URL, STEP_READ, ApiError, Job, _safe_card_id, read_catalogue

_LIMIT = 500
_UNAVAILABLE = "The Mac reader is unavailable. Use the checklist or read the scans on an Apple device."
_CHANGED = "The library or set lists changed. Refresh Identification and check the remaining cards."


def _paths(library: Path, row: dict) -> tuple[Path, Path] | None:
    """Only the two saved working files, without redirects or links to the same file."""
    root = library.resolve()
    pair = (root / (row.get("front_file") or ""), root / (row.get("back_file") or ""))
    try:
        if (all(p.is_relative_to(root / "images") and p.resolve() == p and p.is_file()
                and 0 < p.stat().st_size <= reader_pipe.MAX_IMAGE for p in pair)
                and not pair[0].samefile(pair[1])):
            return pair
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _eligible(library: Path, item: dict, row: dict, *, rescan: bool = False) -> bool:
    return bool(item["status"] == "waiting" and item["can_read"] and not item["check_pair"] and not item["read"]
                and (rescan or duplicates.original(row)) and not row.get("card_code") and not protection.held(row)
                and not row.get("read_by") and row.get("price_product") != prices.BY_HAND
                and _paths(library, row))


def annotate(app, queue: dict, rows: list[dict], settings: dict) -> None:
    """Reuse the version in Identification, which includes both image digests and the last draft."""
    queue["local_reader"] = True
    queue["external_reader"] = bool((settings.get(READER_URL) or "").strip())
    by_id = {r["card_id"]: r for r in rows}
    waiting = {i["card_id"] for i in queue["items"] if _eligible(app.library, i, by_id[i["card_id"]])}
    if waiting:
        waiting.difference_update(evidence_checks.holds(app.library, rows, only=waiting))
        waiting.difference_update(identity_review.broken_reader_groups(app.library, rows, waiting))
        waiting.difference_update(
            [cid for cid in waiting if identity_review.reader_group_issue(app.library, rows, by_id[cid])]
        )
    for item in queue["items"]:
        item["can_read_local"] = item["card_id"] in waiting


def _rescan_versions(library, rows, ids: set[str]) -> dict[str, str]:
    """Bind a one-card read to both saved positions. Never use the target as a reading hint."""
    from card_grading.app_cards import intact_sources

    if not ids:
        return {}
    by_id = {r["card_id"]: r for r in rows}
    if len(by_id) != len(rows):
        return {}
    saved = identity_drafts.records(library, ids=list(ids))
    pairs = {}
    for cid in ids:
        row = by_id.get(cid)
        if (not row or row.get("second_look") != duplicates.SECOND_LOOK_WAITING
                or row.get("duplicate") or row.get("read_warning") or row.get("same_as")
                or not (target := by_id.get(row.get("rescan_target")))
                or not identity_review.current_reader_target(row, target) or not target.get("card_code")
                or identity_drafts.current(library, row, saved)
                or not _eligible(library, identity_review._item(library, row, {}), row, rescan=True)):
            continue
        if any(protection.held(r) or capture_quality.pair_flagged(r) or match_evidence.pair_hold(r)
               or not _paths(library, r) or not intact_sources(library, r) for r in (row, target)):
            continue
        pairs[cid] = target["card_id"]
    if not pairs:
        return {}
    involved = set(pairs) | set(pairs.values())
    blocked = (set(evidence_checks.holds(library, rows, only=involved)) | activity.shared_images(library, rows)
               | identify_media.disputed_pages(library, rows)
               | identity_review.broken_reader_groups(library, rows, involved, allow_repeat=set(pairs)))
    offered = {}
    for cid, other in pairs.items():
        if {cid, other} & blocked or identity_review.reader_group_issue(library, rows, by_id[cid]):
            continue
        try:
            copy_positions.require(library, rows, {cid, other}, proposed=[(cid, other)])
        except ApiError:
            continue
        # Both clients require four hashes, with the two edit versions in slots 0 and 2.
        # Bind the linked passes and retained originals into the comparison signature.
        peers = _peer_versions(rows, by_id[cid])
        files = reader_images.snapshot_files(library, rows, {cid, *peers})
        evidence = json.dumps((identity_drafts.signature(library, by_id[cid]), peers, files), sort_keys=True)
        offered[cid] = ".".join((activity.version(by_id[cid]), hashlib.sha256(evidence.encode()).hexdigest(),
                                 activity.version(by_id[other]), identity_drafts.signature(library, by_id[other])))
    return offered


def offer_rescans(library, rows: list[dict], rescans: list[dict]) -> None:
    """Pending comparisons stay out of bulk Identification, even when a directed read is available."""
    items = {i["card_id"]: i for i in rescans if i["kind"] == "match" and i.get("target_id")}
    for cid, version in _rescan_versions(library, rows, set(items)).items():
        items[cid]["local_read_version"] = version


def _targets(body: dict) -> tuple[str, dict[str, str]]:
    items, batch = body.get("targets"), body.get("batch")
    if (body.keys() != {"batch", "targets"} or not isinstance(batch, str) or not isinstance(items, list)
            or not 1 <= len(items) <= _LIMIT):
        raise ApiError(f"Choose up to {_LIMIT} unread cards from Identification.")
    selected = {}
    for item in items:
        if (not isinstance(item, dict) or item.keys() != {"card_id", "version"}
                or not isinstance(item["card_id"], str) or _safe_card_id(item["card_id"]) != item["card_id"]
                or item["card_id"] in selected or not isinstance(item["version"], str) or not item["version"]):
            raise ApiError("Choose each unread card once, with its current version.")
        selected[item["card_id"]] = item["version"]
    return batch, selected


def _check_library(app, key: str, guide: str | None = None) -> None:
    if not key or key != dashboard.source(app.library)["key"]:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)
    if guide is not None and app.guide_at_hand()[1] != guide:
        raise ApiError(_CHANGED, HTTPStatus.CONFLICT)


def _current(app, batch: str, selected: dict[str, str], *, rescan: bool = False,
             rows: list[dict] | None = None) -> dict[str, dict]:
    """Require an unchanged selection at submission and recheck each pair around the slow Vision call."""
    if rows is None:
        _, rows = read_catalogue(app.library)
    if rescan:
        if (len(selected) != 1 or _rescan_versions(app.library, rows, set(selected)) != selected
                or any(r["card_id"] in selected and r.get("batch") != batch for r in rows)):
            raise ApiError("This comparison changed. Check both saved positions in Matches.", HTTPStatus.CONFLICT)
        return {r["card_id"]: r for r in rows if r["card_id"] in selected}
    known = identity_drafts.records(app.library, ids=list(selected))
    current = {}
    for row in rows:
        cid = row["card_id"]
        if cid not in selected or (batch and row.get("batch") != batch):
            continue
        record = identity_drafts.current(app.library, row, known)
        item = identity_review._item(app.library, row, record, rows=rows)
        expected = identity_review.item_version(app.library, rows, row, record, exact=True)
        if cid in current or expected != selected[cid] or not _eligible(app.library, item, row):
            raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)
        current[cid] = row
    if (selected.keys() != current.keys() or evidence_checks.holds(app.library, rows, only=set(selected))
            or identity_review.broken_reader_groups(app.library, rows, set(selected))
            or any(identity_review.reader_group_issue(app.library, rows, row) for row in current.values())):
        raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)
    return current


def _files(library: Path, row: dict) -> tuple[bytes, bytes]:
    paths = _paths(library, row)
    if not paths:
        raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)

    def read(path):
        with path.open("rb") as stream:
            data = stream.read(reader_pipe.MAX_IMAGE + 1)
        if not data or len(data) > reader_pipe.MAX_IMAGE:
            raise ApiError("Check the size of the saved images.")
        return data

    return read(paths[0]), read(paths[1])


def _reader_face(library: Path, row: dict, side: str, working: bytes) -> bytes:
    """Avoid a second JPEG generation during local recognition of an unchanged named crop.

    The original must produce the exact working file with the normal encoder and no geometric
    operation. The saved working pair remains authoritative for every edit and measurement.
    """
    if (row.get("capture_source") != "scanner" or row.get("scan_pairing") != "named"
            or row.get("folder_originals") != "yes"
            or protection.held(row) or row.get("image_revision")
            or not (row.get(side + "_original") or "").endswith(".jpg")):
        return working
    path = capture.photo_source(library, row, side)
    if not path or not path.is_file() or not 0 < path.stat().st_size <= reader_pipe.MAX_IMAGE:
        return working
    with path.open("rb") as stream:
        data = stream.read(reader_pipe.MAX_IMAGE + 1)
    if (len(data) > reader_pipe.MAX_IMAGE or hashlib.sha256(data).hexdigest() != row.get(side + "_input_sha256")
            or hashlib.sha256(working).hexdigest() != row.get(side + "_crop_sha256")):
        raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)
    if data == working or not data.endswith(b"\xff\xd9") or data.count(b"\xff\xd9") != 1:
        return working
    # Never substitute camera exposures, other metadata, transformed pixels, or full scanner frames.
    with Image.open(io.BytesIO(data)) as source:
        if (source.format != "JPEG" or source.mode != "RGB" or source.info.get("progressive")
                or source.width * source.height > 5_000_000 or not scans.feed_edge(source)):
            return working
        dpi = scans.stated_dpi(source)
        if (dpi not in (300, 600) or dpi != scans.valid_dpi(row.get("dpi"))
                or not capture._is_one_card(*source.size, dpi)):
            return working
        jfif = struct.pack(">5sBBBHHBB", b"JFIF\0", 1, 1, 1, int(dpi), int(dpi), 0, 0)
        if source.applist != [("APP0", jfif), ("COM", source.info["comment"])]:
            return working
        try:
            strict_jpeg.verify(data, source.size, required=True)
        except (RuntimeError, OSError):
            return working
        encoded = io.BytesIO()
        source.save(encoded, format="JPEG", quality=95, dpi=(dpi, dpi), comment=source.info["comment"])
        return data if encoded.getvalue() == working else working


def _repeated(front: bytes, back: bytes, *, saved: bool = False) -> bool:
    """The Mac helper receives JPEG only. In-place review can include legacy single-frame PNGs."""
    with Image.open(io.BytesIO(front)) as a, Image.open(io.BytesIO(back)) as b:
        identical = front == back
        previews = []
        for image in (a, b):
            png = saved and image.format == "PNG" and image.n_frames == 1
            if (image.format != "JPEG" and not png) or image.width * image.height > 32_000_000:
                raise ApiError("Check both saved images." if saved else "Check the two saved JPEGs.")
            image.load()
            # Retain the detector's exact thumbnail and release full pixels before the next decode.
            if not identical:
                previews.append(Image.fromarray(reader_pair._grey(image)))
            image.close()
        return identical or reader_pair.repeated_face(*previews)


def _wrong_sport(reading: dict) -> bool:
    """A clear position can contradict a checklist. Never infer a product from a position."""
    # As with sets.product_warning, unqualified checklist brands denote baseball.
    brand = (reading.get("brand") or "").lower().replace("-", " ").split()
    if not brand or brand[-1] == "sports" or {"soccer", "multi", "multisport", "multisports"}.intersection(brand):
        return False
    sport = brand[-1] if brand[-1] in pricedb.SPORTS else "baseball"
    position = " ".join((reading.get("player_position") or "").split()).title()
    if position in {"Point Guard", "Shooting Guard", "Small Forward", "Power Forward"}:
        return sport != "basketball"
    if position in {"Goaltender", "Goalie", "Defenseman", "Defenceman", "Left Wing", "Right Wing"}:
        return sport != "hockey"
    if position in (identify.OTHER_POSITIONS | {"Kicker", "Offensive Tackle"}) - {"Center"}:
        return sport != "football"
    return sport != "baseball" and position in set(identify.POSITIONS.values()) - {"Coach", "Manager"}


def _supported(reading: dict, checklist, *, editions: tuple[str, ...] = ()) -> bool:
    """Require two independent name readings, a printed number and a single matching product."""
    proof = reading["evidence"]
    name = identify._words(reading["player"])
    key = pricedb.card_key(reading)
    if (not proof["sure"] or proof["twin"] != bool(editions) or proof["warning"] or reading["identify_note"]
            or not all(key) or not name or identify._words(proof["front"]) != name
            or identify._words(proof["back"]) != name or _wrong_sport(reading)
            or not proof["number"] or pricedb.card_key(reading | {"card_number": proof["number"]}) != key
            or match_evidence.device_conflict(reading, proof) or sets.product_warning(reading, checklist)):
        return False
    entry = checklist.cards.get(key)
    if not entry or identify._words(entry["player"]) != name:
        return False
    # Only the other verified physical size is excluded from the rival check.
    # Another year or publisher can disprove uniqueness even without a checklist.
    products = {key, *(pricedb.card_key(reading | {"brand": brand}) for brand in editions)}
    extras = checklist.price_only_products(None, key[2]) if isinstance(checklist, pricedb.SqliteChecklist) else ()
    for other in (*checklist.numbered.get(key[2], ()), *extras):
        if pricedb.card_key(other) not in products and any(
                identify._words(alias) == name for alias in other["player"].split(sets.NAMES_SEPARATOR)):
            return False
    return True


def _other_year(reading: dict, guide: checklist_search.Index) -> bool:
    """A one-digit mistake may still match the exact name and product in a different year."""
    year, maker, number, name = checklist_search.checklist_key(reading)
    if not (number.isascii() and number.isdigit() and len(number) <= 3):
        return False
    for other, product, rival, _ in guide.by_name.get(name, ()):
        if (maker == product and year != other and rival.isascii() and rival.isdigit()
                and len(rival) == len(number) and sum(a != b for a, b in zip(number, rival, strict=True)) == 1):
            return True
    return False


def _peer_versions(rows: list[dict], row: dict) -> dict[str, str]:
    """An identification may change the link to a pass that the reader never sees."""
    cid = row["card_id"]
    scope = {cid}
    if duplicates.pending(row):
        scope.add(row["rescan_target"])
    peers = duplicates.linked_owners(rows, scope) - {cid}
    if not peers:
        return {}
    return {r["card_id"]: activity.version(r) for r in rows if r["card_id"] in peers}


def _store(app, key: str, cid: str, version: str, row: dict, decision: str, payload: dict,
           images: tuple[bytes, bytes], revision: str, guide: checklist_search.Index,
           verify_peers: Callable[[], None] | None, *,
           pre_kept: dict[str, tuple[str, str]] | None = None,
           pre_originals: dict[str, tuple[str, str]] | None = None) -> tuple[str, bool]:
    """Use the same locked activity and media transactions as a read from an Apple client."""
    stamp = activity.version(row)
    pending = duplicates.pending(row)
    if pending:
        from card_grading.app_cards import intact_sources

        _, participants = read_catalogue(app.library)
        target = next((r for r in participants if r["card_id"] == row.get("rescan_target")), None)
        expected = version.split(".")[2:]

    def check_source():
        _check_library(app, key, revision)
        if verify_peers is not None:
            verify_peers()
        if pending:
            if (not target or not _paths(app.library, target)
                    or [activity.version(target), identity_drafts.signature(app.library, target)] != expected
                    or not intact_sources(app.library, target)):
                raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)

    def observed_pair():
        return reader_images.ReadPair(app.library, row, images, check_source,
                                      kept=pre_kept, originals=pre_originals)

    observed = observed_pair()
    if decision == "repeat":
        if pending:
            raise ApiError("The two images appear to repeat one face. Check both originals in Scan repair.")
        reading = {"read_by": "Image check", "identify_note": match_evidence.REPEATED_FACE,
                   "evidence": {"warning": match_evidence.REPEATED_FACE}}
        identity_review.decide(app, {"card_id": cid, "version": version, "action": "stage",
                                     "reading": reading, "suggestions": []}, observed=observed, repeated=True)
        return "review", False
    verified = payload.get("verified_number")
    payload = {k: v for k, v in payload.items() if k != "verified_number"}
    if (payload.keys() != {"reading", "front_rotation", "back_rotation", "suggestions"}
            or any(payload.get(s + "_rotation") not in (0, 90, 180, 270) for s in ("front", "back"))):
        raise ApiError(reader_pipe.BAD_REPLY)
    reading = identity_review._device_pair(payload | {"review_only": True})
    if reading["read_by"] != "Mac":
        raise ApiError(reader_pipe.BAD_REPLY)
    conflict = match_evidence.review_conflict(reading)
    warning = ""
    editions = ()
    proof = reading["evidence"]
    if (decision == "review" and not conflict and proof["twin"] and proof["sure"] and not proof["warning"]
            and proof["number"] == reading["card_number"] and proof["number"]
            and identify._words(proof["front"]) == identify._words(reading["player"])):
        size = match_evidence.scan_size(app.library, row)
        if pair := identity_review.mac_size_pair(app.library, reading, payload["suggestions"], size):
            # The device write rechecks the calibrated pair against the bound
            # files. All the usual name, number, sport and rival checks still run.
            editions = tuple(pair.values())
            reading = reading | {"brand": pair[size], "identify_note": ""}
            decision = "identify"
    if not conflict:
        if decision == "dispute":
            warning = match_evidence.PAIR_DISPUTED
        elif decision == "identify" and _wrong_sport(reading):
            warning = match_evidence.SPORT_CONFLICT
        elif decision == "identify" and verified is not None and verified != reading["evidence"]["number"]:
            warning = match_evidence.WRONG_NUMBER
        elif (decision == "identify" and not verified and reading["evidence"]["sure"]
              and not reading["evidence"]["warning"]
              and any(_other_year(reading | {"brand": brand}, guide) for brand in editions or (reading["brand"],))):
            warning = (prices.NOTE_PRODUCT + " Another year lists this player one digit away. "
                       "Check the printed number and year.")
    if warning:
        reading = reading | {"evidence": reading["evidence"] | {"warning": warning, "sure": False}}
    payload = payload | {"reading": reading}
    if conflict or (pending and match_evidence.local_pair_warning(reading)):
        # The device review route expects just the selected pair. _current has checked the
        # complete comparison version, and observed rechecks the exact images at commit.
        token = ({"device_review_version": identity_drafts.signature(app.library, row)}
                 if pending else {"version": version})
        app.device_read_card(cid, payload | {"review_only": True, "_version": stamp} | token,
                             library_key=key, observed=observed)
        return "review", False
    if decision == "identify" and _supported(reading, sets.load_checklist(app.library), editions=editions):
        from card_grading.app_cards import MEASURE_COLUMNS

        # Resolving the edition shouldn't re-encode measured JPEGs and
        # replace corner readings. OCR already used the upright images.
        preserve = editions and any(row.get(k) for k in MEASURE_COLUMNS)
        turns = {key: 0 if preserve else payload[key] for key in ("front_rotation", "back_rotation")}
        try:
            result = app.device_read_card(
                cid, reading | {"_version": stamp} | turns, library_key=key, observed=observed)
        except (prices.PriceError, pricedb.PriceDbError):
            if pending:
                raise ApiError("Local prices are unavailable. Check the guide before reading this rescan.") from None
            # Recheck the pre-rotation inputs after the media journal rolls back. Keep the text for review.
            observed = observed_pair()
            identity_review.decide(app, payload | {"card_id": cid, "version": version, "action": "stage"},
                                   observed=observed)
            return "pricing", False
        if result.get("card_code") and not result.get("identify_note"):
            return "identified", bool(result.get("price_ungraded") and not prices.unconfirmed_price(result))
        return "review", False
    if pending:
        # Pending scans cannot use Identification drafts. Leave an uncertain
        # suggestion out of both the catalogue and the list of copy matches.
        return "manual", False
    if decision == "identify" and not reading["evidence"]["warning"] and not reading["identify_note"]:
        reason = ("Check the printed name on the back before choosing the set."
                  if not reading["evidence"]["back"] else "Confirm the name, year, maker and printed number.")
        payload["reading"] = reading | {"evidence": reading["evidence"] |
                                        {"warning": prices.NOTE_PRODUCT + " " + reason, "sure": False}}
    identity_review.decide(app, payload | {"card_id": cid, "version": version, "action": "stage"},
                           observed=observed)
    return "review", False


def start(app, body: dict, key: str | None, *, rescan: bool = False) -> dict:
    executable = app.mac_reader
    if executable is None:
        raise ApiError(_UNAVAILABLE, HTTPStatus.SERVICE_UNAVAILABLE)
    batch, selected = _targets(body)
    total = len(selected)
    destination = "Matches" if rescan else "Identification"

    def work(job: Job) -> str:
        from card_grading.app_cards import media_guard_state

        job.at(STEP_READ, 0, total)
        job.card_ids = []
        counts = dict(identified=0, review=0, pricing=0, skipped=0, priced=0, manual=0)
        try:
            if job.stop.is_set():
                raise reader_pipe.Stopped
            guide, revision = app.guide()
            if job.stop.is_set():
                raise reader_pipe.Stopped
            index = checklist_search.index(guide)
            with reader_pipe.session(executable, job, guide) as reader:
                for position, (cid, version) in enumerate(selected.items(), 1):
                    if job.stop.is_set():
                        break
                    item = {cid: version}
                    _check_library(app, key, revision)
                    try:
                        with app.lock:
                            _, rows = read_catalogue(app.library)
                            row = _current(app, batch, item, rescan=rescan, rows=rows)[cid]
                            # Keep the card's own kept/archived originals and all comparison
                            # sources stable while the library lock is free, and again at commit.
                            peers = _peer_versions(rows, row)
                            if peers != submitted_peers[cid]:
                                raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)
                            files, intact = media_guard_state(app.library, rows, set(peers)) if peers else ({}, ())
                            images = _files(app.library, row)
                            pre_observed = reader_images.ReadPair(app.library, row, images, lambda: None)
                            reader_images.verify_files(app.library, submitted_files[cid])
                        repeat = _repeated(*images)
                        reading = images
                        if not repeat:
                            reading = (_reader_face(app.library, row, "front", images[0]),
                                       _reader_face(app.library, row, "back", images[1]))
                            if reading != images:
                                repeat = _repeated(*reading)
                    except (OSError, ApiError, Image.DecompressionBombError, cv2.error):
                        counts["skipped"] += 1
                        job.say(f"{cid} · Check both saved images and refresh the selection.")
                        job.at(STEP_READ, position, total)
                        continue
                    # The library lock is free throughout recognition. Never submit the same pair again on error.
                    decision, payload = ("repeat", {}) if repeat else reader.read(*reading)
                    if job.stop.is_set():
                        break
                    if payload is None:
                        counts["skipped"] += 1
                        job.say(f"{cid} · Could not read both images. Check this card in {destination}.")
                    else:
                        with app.lock:
                            _check_library(app, key, revision)
                            try:
                                _, rows = read_catalogue(app.library)
                                current = _current(app, batch, item, rescan=rescan, rows=rows)[cid]
                                if (activity.version(current) != activity.version(row)
                                        or _peer_versions(rows, current) != peers
                                        or _files(app.library, current) != images):
                                    raise ApiError(identity_review.CONFLICT, HTTPStatus.CONFLICT)
                                pre_observed.recheck()
                                # Recognition runs unlocked. Keep the old file receipts
                                # but check ownership against the current catalogue, including
                                # any new card that now shares a comparison image.
                                verify_peers = identity_review.commit_guard(
                                    app.library, rows, set(peers), review_pages=True, files=files, intact=intact)
                                if verify_peers is not None:
                                    verify_peers()
                                if job.stop.is_set():
                                    break
                                result, priced = _store(app, key, cid, version, current, decision, payload,
                                                        images, revision, index, verify_peers,
                                                        pre_kept=pre_observed.kept,
                                                        pre_originals=pre_observed.originals)
                                if result != "manual":
                                    job.card_ids.append(cid)
                                counts[result] += 1
                                counts["priced"] += int(priced)
                            except (ApiError, OSError, sets.SetError, pricedb.PriceDbError, prices.PriceError) as error:
                                counts["skipped"] += 1
                                job.say(f"{cid} · Check this card in {destination}. {error}")
                    job.at(STEP_READ, position, total)
        except (ApiError, reader_pipe.Stopped):
            if not job.stop.is_set():
                raise
        if job.stop.is_set():
            job.cancelled = True
        if counts["skipped"]:
            job.went_wrong(f"{counts['skipped']} skipped. Check the images or refresh {destination}.")
        if counts["pricing"]:
            job.went_wrong(f"{counts['pricing']} readings saved for review after a local pricing error.")
        prefix = f"Stopped after {job.done} of {total}. " if job.cancelled else ""
        if rescan:
            if counts["identified"]:
                return "Rescan identified. Compare both faces in Matches and confirm the physical copy."
            if counts["review"]:
                return "Check the rescan in Matches. The reading needs review and no copy was linked."
            return prefix + "No match saved. Check the rescan manually in Matches."
        return (f"{prefix}{counts['identified']} identified on this Mac, {counts['priced']} with raw prices. "
                f"{counts['review'] + counts['pricing']} saved for review. {counts['skipped']} skipped.")

    with app.lock:
        _check_library(app, key)
        app._require_idle_writer()
        _, rows = read_catalogue(app.library)
        submitted = _current(app, batch, selected, rescan=rescan, rows=rows)
        # Guide preparation and starting the Mac reader can take time. A file or
        # position changed during setup must not become the baseline for adoption.
        submitted_peers = {cid: _peer_versions(rows, row) for cid, row in submitted.items()}
        submitted_files = {
            cid: reader_images.snapshot_files(app.library, rows if peers else [submitted[cid]], {cid, *peers})
            for cid, peers in submitted_peers.items()
        }
        # Job numbers restart with the server. Keep this receipt outside the feeder ID alphabet.
        return app.start("Read on this Mac", work, writes_catalogue=False, kind="identities", stoppable=True,
                         request_id="mac:" + uuid.uuid4().hex)
