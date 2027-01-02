"""Guards for standalone broken faces, pending rescan targets, and managed-pair kept originals."""

from __future__ import annotations

import io
import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    dashboard,
    duplicates,
    grader,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    reader_images,
    scanner_evidence,
    sets,
)
from test_clipped_centering import _plain_passes
from test_independent_decisions import row as make_ind_row
from test_partial_reader_pair import _back, encoded, partial
from test_protection_activity_restore import _open_app
from test_set_page_review import _by_id

CARD = dict(year="1989", brand="TOPPS", card_number="1", player="PLAYER A")
CARD_CODE = identify.card_code("1989", "TOPPS", "1", "PLAYER A")
PROOF_MATCH = dict(front="PLAYER A", back="PLAYER A", number="1", warning="", sure=True, twin=False)
PROOF_CONFLICT = dict(front="PLAYER A", back="WRONG PLAYER", number="1", warning="", sure=False, twin=False)
DISPUTE_READING = dict(
    year="",
    brand="",
    card_number="1",
    player="",
    team="",
    player_position="",
    read_by="Mac",
    identify_note=match_evidence.DIFFERENT_NAMES,
    evidence=dict(
        front="PLAYER A",
        back="PLAYER B",
        number="1",
        warning=match_evidence.DIFFERENT_NAMES,
        sure=False,
        twin=False,
    ),
)


@pytest.fixture(autouse=True)
def _stub_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner, hardware, network, reader, or grader call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner", "scan_into_library"):
        if hasattr(capture, name):
            monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _snapshot(lib: Path):
    return (
        app.read_catalogue(lib),
        catalogue._mirror_hash(lib / "cards.csv"),
        identity_drafts.records(lib),
        activity.history(lib),
    )


def _init_library(lib: Path) -> None:
    lib.mkdir(parents=True, exist_ok=True)
    app.save_settings(lib, {"auto": False, "notify": False})
    sets.add_set(lib, "1989", "TOPPS", ["PLAYER A #1|2.00|80.00|200.00", "PLAYER B #2|3.00|90.00|220.00"], "test")


def _make_archived_card(lib: Path, card_id: str = "Box1-0001", *, front_only: bool = False,
                        load_id: str = "a" * 32) -> dict:
    _init_library(lib)
    row = _plain_passes(lib, clipped=False)[0]
    f_src = lib / row["front_file"]
    b_src = lib / row["back_file"]

    spool = lib / "failed_scans" / f"Box1-20261228-120000-00{card_id[-4:]}"
    spool.mkdir(parents=True, exist_ok=True)
    (lib / ".scan_requests/loads").mkdir(parents=True, exist_ok=True)
    meta = scanner_evidence.start_acquisition(
        lib,
        spool,
        dict(batch="Box1", spool=spool.name, load_id=load_id, dpi=600, single_sided=front_only, turned_sides=["front"]),
    )
    p1 = spool / "page_0001.tif"
    Image.new("RGB", (47, 59), (11, 22, 33)).save(p1, format="TIFF", dpi=(600, 600))
    pages = [p1]
    if not front_only:
        p2 = spool / "page_0002.tif"
        Image.new("RGB", (47, 59), (44, 55, 66)).save(p2, format="TIFF", dpi=(600, 600))
        pages.append(p2)
    scanner_evidence.record_transfer(lib, spool, meta, pages)
    archived = scanner_evidence.archive(spool, lib, {})
    load_dir = archived.pages[0].parent
    manifest_sha = scanner_evidence.digest(load_dir / "manifest.json")
    source_digest = archived.record["source_digest"]
    f_sha = archived.record["files"]["page_0001.tif"]
    front_orig = archived.pages[0].relative_to(lib).as_posix()
    if front_only:
        b_src.unlink(missing_ok=True)
        b_sha, back_orig = "", ""
    else:
        b_sha = archived.record["files"]["page_0002.tif"]
        back_orig = archived.pages[1].relative_to(lib).as_posix()

    row.update(
        card_id=card_id,
        batch="Box1",
        position="1",
        scanned_at="2026-12-28T12:00:00",
        status="ok",
        year="",
        brand="",
        card_number="",
        player="",
        card_code="",
        read_by="",
        dpi="600",
        capture_source="scanner",
        load_id=load_id,
        source_digest=source_digest,
        manifest_sha256=manifest_sha,
        front_original=front_orig,
        back_original=back_orig,
        front_input_sha256=f_sha,
        back_input_sha256=b_sha,
        front_crop_sha256=scanner_evidence.digest(f_src),
        back_crop_sha256="" if front_only else scanner_evidence.digest(b_src),
    )
    if front_only:
        row["back_file"] = ""
    assert app_cards.intact_sources(lib, row)
    return row


def _stage_body(lib: Path, row: dict) -> dict:
    body = dict(
        review_only=True,
        _version=activity.version(row),
        reading=DISPUTE_READING,
        front_rotation=0,
        back_rotation=0,
        suggestions=[],
    )
    if duplicates.pending(row):
        body["device_review_version"] = identity_drafts.signature(lib, row)
    else:
        body["version"] = identity_drafts.version(lib, row, {})
    return body


def _mutate_file(lib: Path, rel: str, mode: str) -> None:
    path = lib / rel
    if mode == "corrupt":
        path.write_bytes(b"corrupt-kept-original")
    elif mode == "delete":
        path.unlink()
    elif mode == "symlink_same_bytes":
        copy = lib / "outside_copy.jpg"
        copy.write_bytes(path.read_bytes())
        path.unlink()
        os.symlink(os.path.relpath(copy, path.parent), path)
    elif mode == "inplace_utime":
        st0 = path.stat()
        raw = path.read_bytes()
        mutated = raw[:-2] + bytes([raw[-2] ^ 0xFF, raw[-1]])
        with path.open("r+b") as fh:
            fh.write(mutated)
        os.utime(path, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    else:
        raise AssertionError(mode)


# ---- Finding 4a: Pending rescan target ownership and broken target / peer checks


@pytest.mark.parametrize("route", ["device_read", "device_read_conflict", "stage_review_only"])
@pytest.mark.parametrize("issue", [
    "target_corrupt_front",
    "target_empty_back",
    "target_missing_archive",
    "target_repeated_face",
    "target_broken_peer",
    "target_suspended_broken_peer",
    "target_shared",
    "target_peer_shared",
])
def test_pending_rescan_blocks_broken_or_shared_target_and_target_peers(tmp_path, route, issue):
    lib = tmp_path / f"{route}_{issue}"
    _init_library(lib)
    if issue == "target_missing_archive":
        target = _make_archived_card(lib, "Box1-0001")
        target.update(CARD, card_code=CARD_CODE, read_by="hand")
        (lib / "originals/loads" / ("a" * 32) / "manifest.json").unlink()
    else:
        target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
        target.update(CARD, card_code=CARD_CODE)

    rows = [target]
    if issue == "target_corrupt_front":
        (lib / target["front_file"]).write_bytes(b"corrupt")
    elif issue == "target_empty_back":
        (lib / target["back_file"]).write_bytes(b"")
    elif issue == "target_repeated_face":
        face = _back(3)
        (lib / target["front_file"]).write_bytes(encoded(partial(face, True)))
        (lib / target["back_file"]).write_bytes(encoded(face))
    elif issue in ("target_broken_peer", "target_suspended_broken_peer", "target_peer_shared"):
        peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="hand")
        if issue == "target_suspended_broken_peer":
            peer.update(
                year="", brand="", card_number="", player="", card_code="",
                second_look=duplicates.SECOND_LOOK_REVIEW,
                rescan_target="Box1-0001",
                rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]),
            )
            (lib / peer["front_file"]).write_bytes(b"corrupt")
        else:
            peer.update(CARD, card_code=CARD_CODE, same_as="Box1-0001", duplicate=duplicates.RESCAN)
            if issue == "target_broken_peer":
                (lib / peer["back_file"]).write_bytes(b"corrupt")
        rows.append(peer)
        if issue == "target_peer_shared":
            bystander = make_ind_row(lib, "Box1-0004", shade=25, read_by="")
            bystander["back_file"] = "./" + peer["front_file"]
            rows.append(bystander)
    elif issue == "target_shared":
        bystander = make_ind_row(lib, "Box1-0004", shade=25, read_by="")
        bystander["back_file"] = "./" + target["front_file"]
        rows.append(bystander)

    pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_stamp=target["scanned_at"],
    )
    rows.append(pend)
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        with pytest.raises(app.ApiError) as caught:
            if route == "device_read":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            elif route == "device_read_conflict":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_CONFLICT))
            else:
                api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
        assert caught.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("route", ["device_read", "stage_review_only"])
def test_pending_rescan_clean_target_with_unrelated_broken_copy_succeeds(tmp_path, route):
    lib = tmp_path / f"clean_{route}"
    _init_library(lib)
    target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    target.update(CARD, card_code=CARD_CODE)
    healthy_peer = make_ind_row(lib, "Box1-0002", shade=14, same_as="Box1-0001", duplicate=duplicates.RESCAN,
                                read_by="hand")
    healthy_peer.update(CARD, card_code=CARD_CODE)
    unrelated_copy = make_ind_row(lib, "Box1-0004", shade=18, same_as="Box1-0001", duplicate=duplicates.COPY,
                                  read_by="hand")
    unrelated_copy.update(CARD, card_code=CARD_CODE)
    (lib / unrelated_copy["front_file"]).write_bytes(b"corrupt")
    pend = make_ind_row(lib, "Box1-0003", shade=22, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_stamp=target["scanned_at"],
    )
    app.write_catalogue(lib, [], [target, healthy_peer, unrelated_copy, pend])

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if route == "device_read":
            api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            assert _by_id(lib)["Box1-0003"]["card_code"] == CARD_CODE
        else:
            res = api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
            assert res["review_only"] is True and res["activity_id"]


@pytest.mark.parametrize("route", ["device_read", "device_read_rot90", "device_read_conflict", "stage_review_only"])
@pytest.mark.parametrize("tamper_kind", ["target_bytes", "target_peer_kept", "target_hardlink"])
def test_pending_rescan_rolls_back_on_late_target_or_peer_change(tmp_path, monkeypatch, route, tamper_kind):
    lib = tmp_path / f"late_{route}_{tamper_kind}"
    _init_library(lib)
    target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    target.update(CARD, card_code=CARD_CODE)
    peer = make_ind_row(lib, "Box1-0002", shade=14, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand")
    peer.update(CARD, card_code=CARD_CODE)
    capture.keep_original(lib, peer["front_file"])
    peer_kept = str(Path("originals") / Path(peer["front_file"]).relative_to("images"))
    bystander = make_ind_row(lib, "Box1-0004", shade=18, read_by="")
    pend = make_ind_row(lib, "Box1-0003", shade=22, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_stamp=target["scanned_at"],
    )
    app.write_catalogue(lib, [], [target, peer, bystander, pend])
    before = _snapshot(lib)
    pend_front_before = (lib / pend["front_file"]).read_bytes()
    orig_ev = activity._event
    fired = []

    def tamper(*args, **kwargs):
        res = orig_ev(*args, **kwargs)
        if not fired:
            fired.append(True)
            if tamper_kind == "target_bytes":
                _mutate_file(lib, target["front_file"], "inplace_utime")
            elif tamper_kind == "target_peer_kept":
                _mutate_file(lib, peer_kept, "corrupt")
            else:
                dst = lib / bystander["back_file"]
                dst.unlink()
                os.link(lib / target["front_file"], dst)
        return res

    monkeypatch.setattr(activity, "_event", tamper)
    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        with pytest.raises(app.ApiError) as caught:
            if route == "device_read":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            elif route == "device_read_rot90":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            elif route == "device_read_conflict":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_CONFLICT))
            else:
                api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
        assert fired == [True] and caught.value.status == 409

    assert _snapshot(lib) == before
    assert (lib / pend["front_file"]).read_bytes() == pend_front_before
    assert not (lib / "originals" / Path(pend["front_file"]).relative_to("images")).exists()
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


# ---- Finding 4b: Standalone corrupt/empty faces & clean positive controls


@pytest.mark.parametrize("case", [
    "stage_empty",
    "stage_corrupt",
    "stage_legacy_corrupt",
    "front_only_corrupt",
    "front_only_empty",
    "legacy_corrupt_front",
    "legacy_corrupt_back",
    "managed_corrupt_front",
    "no_files",
])
def test_standalone_corrupt_or_empty_faces_blocked_without_peer(tmp_path, case):
    lib = tmp_path / case
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    if case.startswith("front_only_"):
        row["back_file"] = ""
        (lib / row["front_file"]).write_bytes(b"" if case.endswith("_empty") else b"corrupt")
    elif case.startswith(("legacy_", "stage_legacy_")):
        (lib / "old").mkdir()
        for s in ("front", "back"):
            (lib / row[s + "_file"]).rename(lib / "old" / f"{s}.jpg")
            row[s + "_file"] = f"old/{s}.jpg"
        side = "back_file" if case.endswith("_back") else "front_file"
        (lib / row[side]).write_bytes(b"corrupt")
    elif case == "no_files":
        row["front_file"] = ""
        row["back_file"] = ""
    else:
        (lib / row["front_file"]).write_bytes(b"" if case.endswith("_empty") else b"corrupt")

    app.write_catalogue(lib, [], [row])
    before = _snapshot(lib)
    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        with pytest.raises(app.ApiError) as caught:
            if case.startswith("stage_"):
                api.device_read_card("Box1-0001", _stage_body(lib, row), library_key=lk)
            else:
                req = CARD | dict(read_by="Mac")
                if case.startswith(("legacy_", "managed_")):
                    req["evidence"] = PROOF_MATCH
                api.device_read_card("Box1-0001", req)
        assert caught.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("mode", [
    "front_only_rot0",
    "front_only_rot90",
    "front_only_second_turn",
    "legacy_duplex",
    "stage_managed",
    "stage_legacy",
])
def test_clean_standalone_front_only_legacy_and_stage_controls_succeed(tmp_path, mode):
    lib = tmp_path / mode
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    kept_before = None
    if mode.startswith("front_only_"):
        row["back_file"] = ""
        if mode == "front_only_second_turn":
            capture.keep_original(lib, row["front_file"])
            kept_path = lib / "originals" / Path(row["front_file"]).relative_to("images")
            Image.new("RGB", (180, 280), (90, 40, 140)).save(kept_path, format="JPEG", quality=95)
            kept_before = kept_path.read_bytes()
    elif mode in ("legacy_duplex", "stage_legacy"):
        (lib / "old").mkdir()
        for s in ("front", "back"):
            (lib / row[s + "_file"]).rename(lib / "old" / f"{s}.jpg")
            row[s + "_file"] = f"old/{s}.jpg"
    app.write_catalogue(lib, [], [row])
    front_before = (lib / row["front_file"]).read_bytes()

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if mode.startswith("stage_"):
            res = api.device_read_card("Box1-0001", _stage_body(lib, row), library_key=lk)
            assert res["review_only"] is True and res["activity_id"]
        else:
            req = CARD | dict(read_by="Mac")
            if mode in ("front_only_rot90", "front_only_second_turn"):
                req["front_rotation"] = 90
            if mode == "legacy_duplex":
                req["evidence"] = PROOF_MATCH
            api.device_read_card("Box1-0001", req)
            saved = _by_id(lib)["Box1-0001"]
            assert saved["card_code"] == CARD_CODE and saved["price_ungraded"] == "2.00"
            if mode in ("front_only_rot90", "front_only_second_turn"):
                expected = io.BytesIO()
                capture.render_turn(io.BytesIO(front_before), expected, 90)
                assert (lib / row["front_file"]).read_bytes() == expected.getvalue() != front_before
                kept_path = lib / "originals" / Path(row["front_file"]).relative_to("images")
                assert kept_path.read_bytes() == (kept_before if kept_before is not None else front_before)


def test_standalone_repeated_face_preserves_device_read_pair_hold_draft(tmp_path):
    lib = tmp_path / "repeated_standalone"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    face = _back(3)
    (lib / row["front_file"]).write_bytes(encoded(partial(face, True)))
    (lib / row["back_file"]).write_bytes(encoded(face))
    app.write_catalogue(lib, [], [row])

    with closing(_open_app(lib)) as api:
        with pytest.raises(app.ApiError, match="same side") as caught:
            api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
        assert caught.value.status == 409
    assert not _by_id(lib)["Box1-0001"].get("card_code")
    draft = identity_drafts.records(lib)["Box1-0001"]
    assert draft["reading"]["read_warning"] == match_evidence.REPEATED_FACE


# ---- Finding 5: Managed-pair kept pre-turn originals across all commit paths & turns


@pytest.mark.parametrize("tamper_mode", [
    "corrupt",
    "delete",
    "symlink_same_bytes",
    "inplace_utime",
    "unexpected_create_back",
])
def test_managed_pair_pending_conflict_guards_kept_originals_at_commit(tmp_path, tamper_mode):
    lib = tmp_path / f"r5_pending_{tamper_mode}"
    row = _make_archived_card(lib, "Box1-0001")
    row.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="Box1-0099")
    capture.keep_original(lib, row["front_file"])
    kept_front = str(Path("originals") / Path(row["front_file"]).relative_to("images"))
    kept_back = lib / "originals" / Path(row["back_file"]).relative_to("images")
    app.write_catalogue(lib, [], [row])
    before = _snapshot(lib)
    orig_ev = activity._event
    fired = []

    def tamper(*args, **kwargs):
        res = orig_ev(*args, **kwargs)
        if not fired:
            fired.append(True)
            if tamper_mode == "unexpected_create_back":
                kept_back.parent.mkdir(parents=True, exist_ok=True)
                kept_back.write_bytes(b"unexpected-kept-back")
            else:
                _mutate_file(lib, kept_front, tamper_mode)
        return res

    with closing(_open_app(lib)) as api:
        with patch.object(activity, "_event", tamper):
            with pytest.raises(app.ApiError) as caught:
                api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_CONFLICT))
        assert fired == [True] and caught.value.status == 409
    assert _snapshot(lib) == before
    assert not _by_id(lib)["Box1-0001"].get("read_warning")


@pytest.mark.parametrize("path_kind", [
    "retire_unsupported_quote",
    "incomplete_no_turn",
    "incomplete_with_turn",
    "incomplete_with_turn_unrotated_back_kept",
    "second_turn_unrotated_back_kept",
])
def test_managed_pair_other_commit_paths_guard_kept_originals(tmp_path, monkeypatch, path_kind):
    lib = tmp_path / path_kind
    row = _make_archived_card(lib, "Box1-0001")
    if path_kind == "retire_unsupported_quote":
        row.update(CARD, card_code=CARD_CODE, read_by="Mac", read_source="device",
                   read_front="PLAYER A", read_back="PLAYER A", read_number="1",
                   price_product="price guide: PLAYER A #1", price_ungraded="2.00")
        sets.add_set(lib, "1989", "TOPPS CHROME", ["PLAYER A #1|15.00|40.00|80.00"], "rival")
    capture.keep_original(lib, row["front_file"])
    kept_front = str(Path("originals") / Path(row["front_file"]).relative_to("images"))
    if path_kind in ("second_turn_unrotated_back_kept", "incomplete_with_turn_unrotated_back_kept"):
        capture.keep_original(lib, row["back_file"])
        target_kept = str(Path("originals") / Path(row["back_file"]).relative_to("images"))
    else:
        target_kept = kept_front
    app.write_catalogue(lib, [], [row])
    before = _snapshot(lib)
    front_before = (lib / row["front_file"]).read_bytes()
    kept_front_before = (lib / kept_front).read_bytes()
    orig_ev = activity._event
    fired = []

    def tamper(*args, **kwargs):
        res = orig_ev(*args, **kwargs)
        if not fired:
            fired.append(True)
            _mutate_file(lib, target_kept, "corrupt")
        return res

    monkeypatch.setattr(activity, "_event", tamper)
    with closing(_open_app(lib)) as api:
        with pytest.raises(app.ApiError) as caught:
            if path_kind == "retire_unsupported_quote":
                api.device_read_card("Box1-0001", CARD | dict(
                    read_by="Mac", evidence=PROOF_MATCH | dict(number="", sure=False)))
            elif path_kind == "incomplete_no_turn":
                api.device_read_card("Box1-0001", dict(player="PLAYER A", read_by="iPhone"))
            elif path_kind in ("incomplete_with_turn", "incomplete_with_turn_unrotated_back_kept"):
                api.device_read_card("Box1-0001", dict(player="PLAYER A", read_by="iPhone", front_rotation=90))
            else:
                api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
        assert fired == [True] and caught.value.status == 409

    assert _snapshot(lib) == before
    assert (lib / row["front_file"]).read_bytes() == front_before
    if path_kind == "incomplete_with_turn":
        # activity.media restores both the rotated working face and its pre-existing kept original.
        assert (lib / kept_front).read_bytes() == kept_front_before
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("mode", ["pending_conflict", "first_turn", "second_turn", "incomplete_with_turn"])
def test_managed_pair_clean_kept_original_controls_and_turns_succeed(tmp_path, mode):
    lib = tmp_path / f"clean_{mode}"
    row = _make_archived_card(lib, "Box1-0001")
    if mode == "pending_conflict":
        row.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="Box1-0099")
    kept_path = lib / "originals" / Path(row["front_file"]).relative_to("images")
    kept_before = None
    if mode != "first_turn":
        capture.keep_original(lib, row["front_file"])
        if mode in ("second_turn", "incomplete_with_turn"):
            Image.new("RGB", (200, 280), (140, 80, 30)).save(kept_path, format="JPEG", quality=95)
        kept_before = kept_path.read_bytes()
    app.write_catalogue(lib, [], [row])
    front_before = (lib / row["front_file"]).read_bytes()

    with closing(_open_app(lib)) as api:
        if mode == "pending_conflict":
            res = api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_CONFLICT))
            assert res.get("activity_id") and _by_id(lib)["Box1-0001"]["read_warning"]
            assert kept_path.read_bytes() == kept_before
        elif mode == "incomplete_with_turn":
            api.device_read_card("Box1-0001", dict(player="PLAYER A", read_by="iPhone", front_rotation=90))
            assert _by_id(lib)["Box1-0001"]["player"] == "PLAYER A"
            assert (lib / row["front_file"]).read_bytes() != front_before
            assert kept_path.read_bytes() == kept_before
        else:
            api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            saved = _by_id(lib)["Box1-0001"]
            assert saved["card_code"] == CARD_CODE and saved["price_ungraded"] == "2.00"
            assert saved[reader_images.MEDIA] and reader_images.current(lib, saved)
            assert (lib / row["front_file"]).read_bytes() != front_before
            assert kept_path.read_bytes() == (front_before if mode == "first_turn" else kept_before)


@pytest.mark.parametrize("pending_conflict", [False, True])
def test_read_pair_rejects_preexisting_symlink_kept_original(tmp_path, pending_conflict):
    lib = tmp_path / f"symlink_kept_{pending_conflict}"
    row = _make_archived_card(lib, "Box1-0001")
    if pending_conflict:
        row.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="Box1-0099")
    capture.keep_original(lib, row["front_file"])
    kept_rel = str(Path("originals") / Path(row["front_file"]).relative_to("images"))
    _mutate_file(lib, kept_rel, "symlink_same_bytes")
    app.write_catalogue(lib, [], [row])
    before = _snapshot(lib)

    with closing(_open_app(lib)) as api:
        with pytest.raises(app.ApiError) as caught:
            proof = PROOF_CONFLICT if pending_conflict else PROOF_MATCH
            api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=proof))
        assert caught.value.status == 409
    assert _snapshot(lib) == before


def test_reader_scope_and_broken_reader_groups_helpers(tmp_path):
    lib = tmp_path / "helpers"
    _init_library(lib)
    target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    target.update(CARD, card_code=CARD_CODE)
    pend = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_stamp=target["scanned_at"],
    )
    missing_target_pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    missing_target_pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-9999",
    )
    rows = [target, pend, missing_target_pend]

    assert identity_review.reader_scope(rows, target) == {"Box1-0001"}
    assert identity_review.reader_scope(rows, pend) == {"Box1-0002", "Box1-0001"}
    assert identity_review.reader_scope(rows, missing_target_pend) == {"Box1-0003"}
    assert not identity_review.broken_reader_groups(lib, rows, {"Box1-0002", "Box1-0001"}, allow_repeat={"Box1-0002"})

    (lib / target["front_file"]).write_bytes(b"corrupt")
    assert identity_review.broken_reader_groups(lib, rows, {"Box1-0002", "Box1-0001"}, allow_repeat={"Box1-0002"}) == {
        "Box1-0001"
    }
    # A standalone repeated face is permitted only for explicitly allowed subjects, never for a comparison target.
    face = _back(3)
    (lib / target["front_file"]).write_bytes(encoded(partial(face, True)))
    (lib / target["back_file"]).write_bytes(encoded(face))
    assert not identity_review.broken_reader_groups(lib, rows, {"Box1-0001"}, allow_repeat={"Box1-0001"})
    assert identity_review.broken_reader_groups(lib, rows, {"Box1-0002", "Box1-0001"}, allow_repeat={"Box1-0002"}) == {
        "Box1-0001"
    }
