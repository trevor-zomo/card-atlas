"""Keep recognition, confirmation and turns tied to every contributing face and pre-turn original."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from card_grading import (
    acquisition_positions,
    activity,
    app,
    capture,
    catalogue,
    dashboard,
    duplicates,
    grader,
    identify,
    identity_drafts,
    identity_review,
    local_reader,
    match_evidence,
    prices,
    reader_images,
    reader_pipe,
    rescan_center,
)
from test_device_reader_guards import (
    CARD,
    CARD_CODE,
    DISPUTE_READING,
    PROOF_CONFLICT,
    PROOF_MATCH,
    _init_library,
    _make_archived_card,
    _mutate_file,
    _snapshot,
    _stage_body,
)
from test_independent_decisions import row as make_ind_row
from test_partial_reader_pair import _back, encoded, partial
from test_protection_activity_restore import _open_app
from test_set_page_review import _by_id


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


def _kept_path(lib: Path, rel: str) -> Path:
    return lib / "originals" / Path(rel).relative_to("images")


def _configure_sync_read_missing(api, monkeypatch, *, rotation=(0, 0), on_read=None):
    api.mac_reader_only = False
    api.reader_state = lambda refresh=False: {"reachable": True}
    api.await_guide = lambda: None
    api.start = lambda name, work, **kw: work(app.Job(name, False))

    def fake_read(row, library, *args, found=None, decoded=None, **kwargs):
        if decoded is not None:
            for col in ("front_file", "back_file"):
                if row.get(col):
                    decoded.digests[col] = hashlib.sha256((library / row[col]).read_bytes()).hexdigest()
        if on_read is not None:
            on_read(row, library)
        if found is not None:
            found[row["card_id"]] = rotation
        return (
            dict(
                CARD,
                card_code=CARD_CODE,
                read_by="reader",
                read_source="reader",
                read_front="PLAYER A",
                read_back="PLAYER A",
                read_number="1",
                identify_note="",
                read_warning="",
            ),
            {},
            "",
        )

    monkeypatch.setattr(identify, "_identify_row", fake_read)


def _run_local_reader(api, cid: str, *, rescan: bool, decision: str = "identify", rot: int = 0,
                      on_read=None, reading: dict | None = None, suggestions: list | None = None,
                      force_repeat: bool = False):
    api.mac_reader = api.library / "stub"
    api.mac_reader_only = True
    api.start = lambda name, work, **kw: work(app.Job(name, False))
    cur = app.read_catalogue(api.library)[1]
    if rescan:
        ver = local_reader._rescan_versions(api.library, cur, {cid})[cid]
    else:
        row = next(r for r in cur if r["card_id"] == cid)
        ver = identity_review._item(api.library, row, {}, rows=cur)["version"]
    payload_reading = reading or (
        CARD | dict(team="", player_position="", read_by="Mac", identify_note="", evidence=PROOF_MATCH)
    )
    payload_suggestions = [CARD] if suggestions is None else suggestions

    class StubSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, _front, _back):
            if on_read is not None:
                on_read()
            return (
                decision,
                dict(reading=payload_reading, front_rotation=rot, back_rotation=0, suggestions=payload_suggestions),
            )

    def _repeated_hook(front, back, *, saved=False):
        if not saved and on_read is not None:
            on_read()
        return True

    with patch.object(reader_pipe, "session", return_value=StubSession()):
        if force_repeat:
            with patch.object(local_reader, "_repeated", _repeated_hook):
                return local_reader.start(
                    api, dict(batch="Box1", targets=[dict(card_id=cid, version=ver)]),
                    dashboard.source(api.library)["key"], rescan=rescan,
                )
        return local_reader.start(
            api, dict(batch="Box1", targets=[dict(card_id=cid, version=ver)]),
            dashboard.source(api.library)["key"], rescan=rescan,
        )


# identity_review.decide & read_missing


@pytest.mark.parametrize("action", ["stage", "confirm"])
@pytest.mark.parametrize("case", [
    "corrupt_standalone",
    "empty_standalone",
    "broken_archive",
    "broken_peer",
    "suspended_broken_peer",
    "preexisting_symlink_kept",
    "preexisting_corrupt_kept",
    "preexisting_linked_kept",
])
def test_decide_blocks_corrupt_empty_archive_and_peer_images(tmp_path, action, case):
    lib = tmp_path / f"decide_{action}_{case}"
    _init_library(lib)
    if case == "broken_archive":
        row = _make_archived_card(lib, "Box1-0001")
        (lib / "originals/loads" / ("a" * 32) / "manifest.json").unlink()
        rows = [row]
    else:
        row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
        row.update(year="", brand="", card_number="", player="", card_code="")
        rows = [row]
        if case == "corrupt_standalone":
            (lib / row["front_file"]).write_bytes(b"corrupt")
        elif case == "empty_standalone":
            (lib / row["front_file"]).write_bytes(b"")
        elif case in ("preexisting_corrupt_kept", "preexisting_linked_kept"):
            capture.keep_original(lib, row["front_file"])
            kept = _kept_path(lib, row["front_file"])
            if case == "preexisting_corrupt_kept":
                kept.write_bytes(b"unreadable pre-turn image")
            else:
                os.link(kept, lib / "another-name.jpg")
        elif case == "preexisting_symlink_kept":
            capture.keep_original(lib, row["front_file"])
            _mutate_file(lib, str(Path("originals") / Path(row["front_file"]).relative_to("images")),
                         "symlink_same_bytes")
        elif case == "broken_peer":
            peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001",
                                duplicate=duplicates.RESCAN, read_by="")
            peer.update(year="", brand="", card_number="", player="", card_code="")
            (lib / peer["back_file"]).write_bytes(b"corrupt")
            rows.append(peer)
        else:
            peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
            peer.update(
                year="", brand="", card_number="", player="", card_code="",
                second_look=duplicates.SECOND_LOOK_REVIEW,
                rescan_target="Box1-0001",
                rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]),
            )
            (lib / peer["front_file"]).write_bytes(b"corrupt")
            rows.append(peer)

    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    with closing(_open_app(lib)) as api:
        det = identity_review.detail(api, "Box1-0001")
        req = dict(action=action, card_id="Box1-0001", version=det["version"])
        if action == "confirm":
            req["fields"] = CARD
        else:
            req.update(reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH), suggestions=[CARD])
        with pytest.raises(app.ApiError) as caught:
            identity_review.decide(api, req)
        assert caught.value.status == 409
    assert _snapshot(lib) == before

    # Deferral and resume stay usable so manual triage is never trapped.
    with closing(_open_app(lib)) as api:
        d1 = identity_review.detail(api, "Box1-0001")
        identity_review.decide(api, dict(action="later", card_id="Box1-0001", version=d1["version"]))
        d2 = identity_review.detail(api, "Box1-0001")
        assert d2["status"] == "later"
        identity_review.decide(api, dict(action="resume", card_id="Box1-0001", version=d2["version"]))
        assert identity_review.detail(api, "Box1-0001")["status"] != "later"


@pytest.mark.parametrize("mode", [
    "clean_managed",
    "front_only",
    "legacy_duplex",
    "imageless_manual",
    "unrelated_corrupt_copy",
    "manual_pair_repair",
])
def test_decide_clean_standalone_and_manual_repair_controls_succeed(tmp_path, mode):
    lib = tmp_path / f"decide_ctrl_{mode}"
    _init_library(lib)
    if mode == "imageless_manual":
        rows = [dict(card_id="Box1-0001", batch="Box1", status="ok", scanned_at="2026-12-28T12:00:00")]
    else:
        row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
        row.update(year="", brand="", card_number="", player="", card_code="")
        rows = [row]
        if mode == "front_only":
            row["back_file"] = ""
        elif mode == "legacy_duplex":
            (lib / "old").mkdir()
            for side in ("front", "back"):
                (lib / row[side + "_file"]).rename(lib / "old" / f"{side}.jpg")
                row[side + "_file"] = f"old/{side}.jpg"
        elif mode == "unrelated_corrupt_copy":
            copy_row = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001",
                                    duplicate=duplicates.COPY, read_by="hand")
            copy_row.update(CARD, card_code=CARD_CODE)
            (lib / copy_row["front_file"]).write_bytes(b"corrupt")
            rows.append(copy_row)
    app.write_catalogue(lib, [], rows)

    with closing(_open_app(lib)) as api:
        det = identity_review.detail(api, "Box1-0001")
        proof = PROOF_CONFLICT if mode == "manual_pair_repair" else PROOF_MATCH
        res_stage = identity_review.decide(api, dict(
            action="stage", card_id="Box1-0001", version=det["version"],
            reading=CARD | dict(read_by="Mac", identify_note="", evidence=proof),
            suggestions=[CARD],
        ))
        assert res_stage["activity_id"]
        det2 = identity_review.detail(api, "Box1-0001")
        confirm_req = dict(action="confirm", card_id="Box1-0001", version=det2["version"], fields=CARD)
        if mode == "manual_pair_repair":
            with pytest.raises(app.ApiError, match="physical card"):
                identity_review.decide(api, confirm_req)
            confirm_req["checked_pair"] = True
        res_confirm = identity_review.decide(api, confirm_req)
        assert res_confirm["confirmed"] is True and res_confirm["price"] == "2.00"
        assert _by_id(lib)["Box1-0001"]["card_code"] == CARD_CODE


def test_decide_standalone_repeated_face_allows_stage_but_blocks_confirm(tmp_path):
    lib = tmp_path / "decide_repeat"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    face = _back(3)
    (lib / row["front_file"]).write_bytes(encoded(partial(face, True)))
    (lib / row["back_file"]).write_bytes(encoded(face))
    app.write_catalogue(lib, [], [row])

    with closing(_open_app(lib)) as api:
        det = identity_review.detail(api, "Box1-0001")
        staged = identity_review.decide(api, dict(
            action="stage", card_id="Box1-0001", version=det["version"],
            reading=dict(read_by="Image check", identify_note=match_evidence.REPEATED_FACE,
                         evidence=dict(warning=match_evidence.REPEATED_FACE)),
            suggestions=[],
        ), repeated=True)
        assert staged["activity_id"]
        det2 = identity_review.detail(api, "Box1-0001")
        with pytest.raises(app.ApiError) as caught:
            identity_review.decide(api, dict(
                action="confirm", card_id="Box1-0001", version=det2["version"], fields=CARD, checked_pair=True,
            ))
        assert caught.value.status == 409
        assert not _by_id(lib)["Box1-0001"].get("card_code")


@pytest.mark.parametrize("action", ["stage", "confirm"])
@pytest.mark.parametrize("tamper", ["manifest", "peer_kept"])
def test_decide_late_commit_archive_or_peer_kept_tamper_rolls_back(tmp_path, monkeypatch, action, tamper):
    lib = tmp_path / f"decide_late_{action}_{tamper}"
    _init_library(lib)
    if tamper == "manifest":
        row = _make_archived_card(lib, "Box1-0001")
        rows = [row]
        manifest = lib / "originals/loads" / ("a" * 32) / "manifest.json"
        peer_kept = None
    else:
        row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
        row.update(year="", brand="", card_number="", player="", card_code="")
        peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
        peer.update(
            year="", brand="", card_number="", player="", card_code="",
            second_look=duplicates.SECOND_LOOK_REVIEW,
            rescan_target="Box1-0001",
            rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]),
        )
        capture.keep_original(lib, peer["front_file"])
        peer_kept = str(Path("originals") / Path(peer["front_file"]).relative_to("images"))
        manifest = None
        rows = [row, peer]

    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)
    orig_ev = activity._event
    fired = []

    def inject(*args, **kwargs):
        res = orig_ev(*args, **kwargs)
        if not fired:
            fired.append(True)
            if tamper == "manifest":
                manifest.unlink()
            else:
                _mutate_file(lib, peer_kept, "inplace_utime")
        return res

    monkeypatch.setattr(activity, "_event", inject)
    with closing(_open_app(lib)) as api:
        det = identity_review.detail(api, "Box1-0001")
        req = dict(action=action, card_id="Box1-0001", version=det["version"])
        if action == "confirm":
            req["fields"] = CARD
        else:
            req.update(reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH), suggestions=[CARD])
        with pytest.raises(app.ApiError) as caught:
            identity_review.decide(api, req)
        assert fired == [True] and caught.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("case", [
    "pending_corrupt_target",
    "pending_broken_target_peer",
    "pending_suspended_target_peer",
    "pending_target_broken_archive",
    "pending_target_position_conflict",
    "pending_missing_target",
    "pending_stale_target",
    "pending_review_missing_stamp",
    "pending_review_blank_target",
    "pending_recoded_target",
    "pending_demoted_target",
    "standalone_corrupt",
    "standalone_broken_archive",
    "standalone_broken_peer",
    "standalone_suspended_peer",
])
def test_read_missing_blocks_broken_target_peers_archive_and_standalone(tmp_path, monkeypatch, case):
    lib = tmp_path / f"rm_{case}"
    _init_library(lib)
    pos_map = None

    if case.startswith("pending_"):
        if case == "pending_target_broken_archive":
            target = _make_archived_card(lib, "Box1-0001")
            target.update(CARD, card_code=CARD_CODE, read_by="hand")
            (lib / "originals/loads" / ("a" * 32) / "manifest.json").unlink()
        else:
            target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
            target.update(CARD, card_code=CARD_CODE)
        pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
        pend.update(
            year="", brand="", card_number="", player="", card_code="",
            second_look=duplicates.SECOND_LOOK_WAITING,
            rescan_target="Box1-0001",
            rescan_code=CARD_CODE,
            rescan_stamp=target["scanned_at"],
        )
        rows = [pend] if case == "pending_missing_target" else [target, pend]
        if case == "pending_corrupt_target":
            (lib / target["front_file"]).write_bytes(b"corrupt")
        elif case == "pending_broken_target_peer":
            peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001",
                                duplicate=duplicates.RESCAN, read_by="hand")
            peer.update(CARD, card_code=CARD_CODE)
            (lib / peer["back_file"]).write_bytes(b"corrupt")
            rows.append(peer)
        elif case == "pending_suspended_target_peer":
            peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
            peer.update(
                year="", brand="", card_number="", player="", card_code="",
                second_look=duplicates.SECOND_LOOK_REVIEW,
                rescan_target="Box1-0001",
                rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]),
            )
            (lib / peer["front_file"]).write_bytes(b"corrupt")
            rows.append(peer)
        elif case == "pending_target_position_conflict":
            peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001",
                                duplicate=duplicates.RESCAN, read_by="hand")
            peer.update(CARD, card_code=CARD_CODE)
            rows.append(peer)
            pos_map = {
                "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
                "Box1-0002": acquisition_positions.Position(frozenset({"feed-1"}), 2),
                "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 1),
            }
        elif case == "pending_stale_target":
            pend["rescan_stamp"] = "2020-01-01"
        elif case == "pending_review_missing_stamp":
            pend.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_stamp="")
        elif case == "pending_review_blank_target":
            pend.update(second_look=duplicates.SECOND_LOOK_REVIEW, rescan_target=" ")
        elif case == "pending_recoded_target":
            pend["rescan_code"] = "1981-TOPPS-10-OTHER"
        elif case == "pending_demoted_target":
            target.update(duplicate=duplicates.RESCAN, same_as="Box1-0050")
        cid = "Box1-0003"
    else:
        if case == "standalone_broken_archive":
            row = _make_archived_card(lib, "Box1-0001")
            (lib / "originals/loads" / ("a" * 32) / "manifest.json").unlink()
            rows = [row]
        else:
            row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
            row.update(year="", brand="", card_number="", player="", card_code="")
            rows = [row]
            if case == "standalone_corrupt":
                (lib / row["front_file"]).write_bytes(b"corrupt")
            elif case == "standalone_broken_peer":
                peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001",
                                    duplicate=duplicates.RESCAN, read_by="")
                peer.update(year="", brand="", card_number="", player="", card_code="")
                (lib / peer["back_file"]).write_bytes(b"corrupt")
                rows.append(peer)
            else:
                peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
                peer.update(
                    year="", brand="", card_number="", player="", card_code="",
                    second_look=duplicates.SECOND_LOOK_REVIEW,
                    rescan_target="Box1-0001",
                    rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]),
                )
                (lib / peer["front_file"]).write_bytes(b"corrupt")
                rows.append(peer)
        cid = "Box1-0001"

    # Add a clean sibling card to verify batch read_missing skips broken cards without blocking clean ones.
    clean = make_ind_row(lib, "Box1-0009", shade=28, read_by="")
    clean.update(year="", brand="", card_number="", player="", card_code="")
    rows.append(clean)
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    def _resolve_positions(_lib, rs):
        return {r["card_id"]: pos_map.get(r["card_id"], acquisition_positions.Position()) for r in rs}

    with closing(_open_app(lib)) as api:
        api.mac_reader_only = False
        api.reader_state = lambda refresh=False: {"reachable": True}
        api.await_guide = lambda: None
        api.start = lambda name, work, **kw: work(app.Job(name, False))
        monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: pytest.fail("Reader must not run"))

        ctx = (patch.object(acquisition_positions, "resolve", side_effect=_resolve_positions)
               if pos_map is not None else patch.object(capture, "scanner_installed", return_value=False))
        with ctx:
            with pytest.raises(app.ApiError) as caught:
                identity_review.read_missing(api, {"card_id": cid})
            assert caught.value.status == 409
            assert _snapshot(lib) == before

            if not case.startswith("pending_"):
                seen = []
                _configure_sync_read_missing(api, monkeypatch, on_read=lambda r, _l: seen.append(r["card_id"]))
                identity_review.read_missing(api, {"batch": "Box1"})
                assert seen == ["Box1-0009"]
                assert "Box1-0009" in identity_drafts.records(lib)
                assert cid not in identity_drafts.records(lib)


@pytest.mark.parametrize("mode", [
    "mid_read_target_corrupt",
    "late_commit_target_archive",
    "late_commit_unturned_back_kept",
    "pre_media_plant_front_kept",
    "clean_rot90",
])
def test_read_missing_pending_mid_read_late_commit_and_clean_controls(tmp_path, monkeypatch, mode):
    lib = tmp_path / f"rm_pend_{mode}"
    _init_library(lib)
    if mode == "late_commit_target_archive":
        target = _make_archived_card(lib, "Box1-0001")
        target.update(CARD, card_code=CARD_CODE, read_by="hand")
        manifest = lib / "originals/loads" / ("a" * 32) / "manifest.json"
    else:
        target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
        target.update(CARD, card_code=CARD_CODE)
        manifest = None
    pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_code=CARD_CODE,
        rescan_stamp=target["scanned_at"],
    )
    if mode == "late_commit_unturned_back_kept":
        capture.keep_original(lib, pend["back_file"])
    app.write_catalogue(lib, [], [target, pend])
    before = _snapshot(lib)
    front_before = (lib / pend["front_file"]).read_bytes()
    joined = []
    monkeypatch.setattr(rescan_center, "join", lambda *a, **kw: joined.append(kw.get("only")) or [])

    with closing(_open_app(lib)) as api:
        def on_read(_row, _lib):
            if mode == "mid_read_target_corrupt":
                (lib / target["front_file"]).write_bytes(b"corrupt-mid-read")

        _configure_sync_read_missing(api, monkeypatch, rotation=(90, 0), on_read=on_read)

        if mode == "mid_read_target_corrupt":
            msg = identity_review.read_missing(api, {"card_id": "Box1-0003"})
            assert "changed" in msg and not joined
            assert _snapshot(lib) == before
            assert (lib / pend["front_file"]).read_bytes() == front_before
            return

        if mode == "clean_rot90":
            msg = identity_review.read_missing(api, {"card_id": "Box1-0003"})
            assert "Check the scan in Matches." in msg and joined == ["Box1-0003"]
            assert _by_id(lib)["Box1-0003"]["card_code"] == CARD_CODE
            assert _by_id(lib)["Box1-0003"]["price_ungraded"] == "2.00"
            assert (lib / pend["front_file"]).read_bytes() != front_before
            assert _kept_path(lib, pend["front_file"]).read_bytes() == front_before
            return

        fired = []
        if mode == "pre_media_plant_front_kept":
            orig_media = activity.media

            def plant_before_media(*args, **kwargs):
                if not fired:
                    fired.append(True)
                    kf = _kept_path(lib, pend["front_file"])
                    kf.parent.mkdir(parents=True, exist_ok=True)
                    kf.write_bytes(b"rogue-pre-media")
                return orig_media(*args, **kwargs)

            monkeypatch.setattr(activity, "media", plant_before_media)
        else:
            orig_mark = catalogue._mark_changed

            def inject_at_commit(conn):
                orig_mark(conn)
                if not fired:
                    fired.append(True)
                    if mode == "late_commit_target_archive":
                        manifest.unlink()
                    else:
                        _kept_path(lib, pend["back_file"]).write_bytes(b"corrupt-back-kept-late")

            monkeypatch.setattr(catalogue, "_mark_changed", inject_at_commit)

        with pytest.raises(app.ApiError) as caught:
            identity_review.read_missing(api, {"card_id": "Box1-0003"})
        assert fired == [True] and caught.value.status == 409 and not joined

    assert _snapshot(lib) == before
    assert (lib / pend["front_file"]).read_bytes() == front_before
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


# stage_device_pair(review_only=True)


@pytest.mark.parametrize("kind", ["pending_target_conflict", "non_pending_conflict", "late_position_conflict", "clean"])
def test_stage_device_pair_enforces_copy_positions(tmp_path, monkeypatch, kind):
    lib = tmp_path / f"stage_pos_{kind}"
    _init_library(lib)
    c1 = make_ind_row(lib, "Box1-0001", shade=10, read_by="" if kind == "non_pending_conflict" else "hand")
    if kind != "non_pending_conflict":
        c1.update(CARD, card_code=CARD_CODE)
    else:
        c1.update(year="", brand="", card_number="", player="", card_code="")
    c2 = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand")
    c2.update(CARD, card_code=CARD_CODE)
    pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_code=CARD_CODE,
        rescan_stamp=c1["scanned_at"],
    )
    rows = [c1, c2] if kind == "non_pending_conflict" else [c1, c2, pend]
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    state = {"conflict": kind in ("pending_target_conflict", "non_pending_conflict")}

    def resolve_pos(_lib, rs):
        if state["conflict"]:
            mapping = {
                "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
                "Box1-0002": acquisition_positions.Position(frozenset({"feed-1"}), 2),
                "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 1),
            }
        else:
            mapping = {
                "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
                "Box1-0002": acquisition_positions.Position(frozenset({"feed-2"}), 1),
                "Box1-0003": acquisition_positions.Position(frozenset({"feed-3"}), 1),
            }
        return {r["card_id"]: mapping.get(r["card_id"], acquisition_positions.Position()) for r in rs}

    monkeypatch.setattr(acquisition_positions, "resolve", resolve_pos)
    target_row = c1 if kind == "non_pending_conflict" else pend
    fired = []
    if kind == "late_position_conflict":
        orig_ev = activity._event

        def flip_conflict(*args, **kwargs):
            res = orig_ev(*args, **kwargs)
            if not fired:
                fired.append(True)
                state["conflict"] = True
            return res

        monkeypatch.setattr(activity, "_event", flip_conflict)

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        body = _stage_body(lib, target_row)
        if kind == "clean":
            res = api.device_read_card(target_row["card_id"], body, library_key=lk)
            assert res["review_only"] is True and res["activity_id"]
            assert _by_id(lib)["Box1-0003"]["second_look"] == duplicates.SECOND_LOOK_REVIEW
        else:
            with pytest.raises(app.ApiError) as caught:
                api.device_read_card(target_row["card_id"], body, library_key=lk)
            assert caught.value.status == 409
            if kind == "late_position_conflict":
                assert fired == [True]
            assert _snapshot(lib) == before


@pytest.mark.parametrize("mode", [
    "missing",
    "stale",
    "empty_stamp",
    "orphan_stamp",
    "blank_target",
    "recoded",
    "linked_demoted",
    "pending_demoted",
    "undirected_clean",
    "directed_clean",
])
def test_stage_device_pair_enforces_current_reader_target(tmp_path, mode):
    lib = tmp_path / f"stage_target_{mode}"
    _init_library(lib)
    target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    target.update(CARD, card_code=CARD_CODE)
    pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="" if mode == "undirected_clean" else "Box1-0001",
        rescan_code="" if mode == "undirected_clean" else CARD_CODE,
        rescan_stamp="" if mode in ("undirected_clean", "empty_stamp") else target["scanned_at"],
    )
    if mode in {"orphan_stamp", "blank_target"}:
        pend.update(rescan_target="" if mode == "orphan_stamp" else " ")
    if mode == "missing":
        rows = [pend]
    else:
        if mode == "stale":
            pend["rescan_stamp"] = "2020-01-01"
        elif mode == "recoded":
            pend["rescan_code"] = "1981-TOPPS-10-OTHER"
        elif mode == "linked_demoted":
            target.update(duplicate=duplicates.RESCAN, same_as="Box1-0050")
        elif mode == "pending_demoted":
            target.update(second_look=duplicates.SECOND_LOOK_WAITING)
        rows = [target, pend]
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        body = _stage_body(lib, pend)
        if mode.endswith("_clean"):
            res = api.device_read_card("Box1-0003", body, library_key=lk)
            assert res["review_only"] is True and res["activity_id"]
            assert _by_id(lib)["Box1-0003"]["second_look"] == duplicates.SECOND_LOOK_REVIEW
        else:
            with pytest.raises(app.ApiError) as caught:
                api.device_read_card("Box1-0003", body, library_key=lk)
            assert caught.value.status == 409
            assert _snapshot(lib) == before


# local_reader kept pre-turn original custody


@pytest.mark.parametrize("rescan", [False, True])
@pytest.mark.parametrize("mode", [
    "corrupt_existing_rot0",
    "corrupt_existing_rot90",
    "delete_existing_rot0",
    "delete_existing_rot90",
    "inplace_utime_existing_rot0",
    "symlink_same_bytes_rot0",
    "plant_rogue_when_missing_rot0",
    "plant_rogue_when_missing_rot90",
    "unrotated_back_kept_corrupt_rot90",
    "dispute_corrupt_kept",
])
def test_local_reader_blocks_mid_read_kept_original_mutations(tmp_path, rescan, mode):
    lib = tmp_path / f"lr_mid_r{int(rescan)}_{mode}"
    _init_library(lib)
    if rescan:
        target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
        target.update(CARD, card_code=CARD_CODE)
        pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
        pend.update(
            year="", brand="", card_number="", player="", card_code="",
            second_look=duplicates.SECOND_LOOK_WAITING,
            rescan_target="Box1-0001",
            rescan_code=CARD_CODE,
            rescan_stamp=target["scanned_at"],
        )
        rows, cid = [target, pend], "Box1-0003"
    else:
        owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
        owner.update(year="", brand="", card_number="", player="", card_code="")
        rows, cid = [owner], "Box1-0001"

    cur_row = next(r for r in rows if r["card_id"] == cid)
    kept_front = _kept_path(lib, cur_row["front_file"])
    kept_back = _kept_path(lib, cur_row["back_file"])
    kept_front_rel = str(Path("originals") / Path(cur_row["front_file"]).relative_to("images"))
    if mode == "unrotated_back_kept_corrupt_rot90":
        capture.keep_original(lib, cur_row["front_file"])
        capture.keep_original(lib, cur_row["back_file"])
    elif "when_missing" not in mode:
        capture.keep_original(lib, cur_row["front_file"])

    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)
    orig_front_bytes = (lib / cur_row["front_file"]).read_bytes()

    def mutate_during_read():
        if mode in ("corrupt_existing_rot0", "corrupt_existing_rot90", "dispute_corrupt_kept"):
            kept_front.write_bytes(b"corrupt-cid-kept")
        elif mode in ("delete_existing_rot0", "delete_existing_rot90"):
            kept_front.unlink()
        elif mode == "inplace_utime_existing_rot0":
            _mutate_file(lib, kept_front_rel, "inplace_utime")
        elif mode == "symlink_same_bytes_rot0":
            _mutate_file(lib, kept_front_rel, "symlink_same_bytes")
        elif mode in ("plant_rogue_when_missing_rot0", "plant_rogue_when_missing_rot90"):
            kept_front.parent.mkdir(parents=True, exist_ok=True)
            kept_front.write_bytes(b"rogue-preturn-bytes")
        elif mode == "unrotated_back_kept_corrupt_rot90":
            kept_back.write_bytes(b"corrupt-back-kept")

    rot = 90 if "rot90" in mode else 0
    decision = "dispute" if mode == "dispute_corrupt_kept" else "identify"
    reading = DISPUTE_READING if decision == "dispute" else None

    with closing(_open_app(lib)) as api:
        _run_local_reader(api, cid, rescan=rescan, decision=decision, rot=rot,
                          on_read=mutate_during_read, reading=reading)

    assert _snapshot(lib) == before
    assert (lib / cur_row["front_file"]).read_bytes() == orig_front_bytes
    saved = _by_id(lib)[cid]
    assert not saved.get("card_code") and not saved.get(reader_images.MEDIA)
    assert not identity_drafts.records(lib)


@pytest.mark.parametrize("path_mode", [
    "review_stage_mid_read",
    "repeat_stage_mid_read",
    "late_commit_rot90_front_kept",
    "late_commit_rot90_back_kept",
    "late_commit_plant_missing_rot0",
    "price_fallback_clean_rollback",
    "price_fallback_post_rollback_tamper",
])
def test_local_reader_guards_stage_repeat_price_fallback_and_late_commit_kept(tmp_path, monkeypatch, path_mode):
    lib = tmp_path / f"lr_paths_{path_mode}"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    kept_front = _kept_path(lib, owner["front_file"])
    kept_back = _kept_path(lib, owner["back_file"])
    if path_mode != "late_commit_plant_missing_rot0":
        capture.keep_original(lib, owner["front_file"])
    if path_mode == "late_commit_rot90_back_kept":
        capture.keep_original(lib, owner["back_file"])
    kept_front_before = kept_front.read_bytes() if kept_front.exists() else None
    app.write_catalogue(lib, [], [owner])
    before = _snapshot(lib)
    front_before = (lib / owner["front_file"]).read_bytes()

    with closing(_open_app(lib)) as api:
        if path_mode == "review_stage_mid_read":
            unsure = CARD | dict(
                team="", player_position="", read_by="Mac", identify_note="",
                evidence=PROOF_MATCH | dict(sure=False),
            )
            _run_local_reader(api, "Box1-0001", rescan=False, decision="review", reading=unsure,
                              on_read=lambda: kept_front.write_bytes(b"corrupt-review-kept"))
        elif path_mode == "repeat_stage_mid_read":
            _run_local_reader(api, "Box1-0001", rescan=False, force_repeat=True,
                              on_read=lambda: kept_front.write_bytes(b"corrupt-repeat-kept"))
        elif path_mode == "price_fallback_clean_rollback":
            def fail_price_and_tamper(*args, **kwargs):
                kept_front.write_bytes(b"corrupt-during-price-error")
                raise prices.PriceError("temporary price failure")

            monkeypatch.setattr(prices, "price_row", fail_price_and_tamper)
            _run_local_reader(api, "Box1-0001", rescan=False, decision="identify", rot=90)
            # activity.media rolled back both working front and kept_front on PriceError;
            # verify the fallback stage still observed clean pre-read state and staged a review draft.
            assert (lib / owner["front_file"]).read_bytes() == front_before
            assert kept_front.read_bytes() == kept_front_before
            assert "Box1-0001" in identity_drafts.records(lib)
            assert not _by_id(lib)["Box1-0001"].get("card_code")
            return
        elif path_mode == "price_fallback_post_rollback_tamper":
            orig_ev = activity._event
            fired = []

            def fail_price(*args, **kwargs):
                raise prices.PriceError("temporary price failure")

            def tamper_fallback_commit(*args, **kwargs):
                res = orig_ev(*args, **kwargs)
                if not fired:
                    fired.append(True)
                    kept_front.write_bytes(b"corrupt-fallback-commit")
                return res

            monkeypatch.setattr(prices, "price_row", fail_price)
            monkeypatch.setattr(activity, "_event", tamper_fallback_commit)
            _run_local_reader(api, "Box1-0001", rescan=False, decision="identify", rot=90)
            assert fired == [True]
        else:
            orig_ev = activity._event
            fired = []

            def late_tamper(*args, **kwargs):
                res = orig_ev(*args, **kwargs)
                if not fired:
                    fired.append(True)
                    if path_mode == "late_commit_rot90_front_kept":
                        kept_front.write_bytes(b"corrupt-late-front")
                    elif path_mode == "late_commit_rot90_back_kept":
                        kept_back.write_bytes(b"corrupt-late-back")
                    else:
                        kept_front.parent.mkdir(parents=True, exist_ok=True)
                        kept_front.write_bytes(b"planted-late-rot0")
                return res

            monkeypatch.setattr(activity, "_event", late_tamper)
            rot = 90 if "rot90" in path_mode else 0
            _run_local_reader(api, "Box1-0001", rescan=False, decision="identify", rot=rot)
            assert fired == [True]

    assert _snapshot(lib) == before
    assert (lib / owner["front_file"]).read_bytes() == front_before
    if path_mode == "late_commit_rot90_front_kept":
        assert kept_front.read_bytes() == kept_front_before
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("mode", [
    "first_turn_rot90",
    "second_turn_preserves_kept",
    "unrelated_card_kept_changes",
    "preexisting_symlink_blocked",
])
def test_local_reader_clean_kept_controls_and_preexisting_symlink(tmp_path, mode):
    lib = tmp_path / f"lr_ctrl_{mode}"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    other = make_ind_row(lib, "Box1-0002", shade=18, read_by="hand")
    other.update(CARD, card_code=CARD_CODE)
    kept_front = _kept_path(lib, owner["front_file"])
    kept_other = _kept_path(lib, other["front_file"])
    kept_before = None

    if mode == "second_turn_preserves_kept":
        capture.keep_original(lib, owner["front_file"])
        Image.new("RGB", (200, 280), (140, 80, 30)).save(kept_front, format="JPEG", quality=95)
        kept_before = kept_front.read_bytes()
    elif mode == "unrelated_card_kept_changes":
        capture.keep_original(lib, other["front_file"])
    elif mode == "preexisting_symlink_blocked":
        capture.keep_original(lib, owner["front_file"])
        _mutate_file(lib, str(Path("originals") / Path(owner["front_file"]).relative_to("images")),
                     "symlink_same_bytes")

    app.write_catalogue(lib, [], [owner, other])
    front_before = (lib / owner["front_file"]).read_bytes()
    before = _snapshot(lib)

    with closing(_open_app(lib)) as api:
        if mode == "preexisting_symlink_blocked":
            with pytest.raises(app.ApiError) as caught:
                _run_local_reader(api, "Box1-0001", rescan=False, decision="identify", rot=0)
            assert caught.value.status == 409
            assert _snapshot(lib) == before
            return

        def touch_other():
            if mode == "unrelated_card_kept_changes":
                kept_other.write_bytes(b"unrelated-card-original-changed")

        rot = 90 if mode in ("first_turn_rot90", "second_turn_preserves_kept") else 0
        _run_local_reader(api, "Box1-0001", rescan=False, decision="identify", rot=rot, on_read=touch_other)

    with closing(_open_app(lib)) as api:
        saved = _by_id(lib)["Box1-0001"]
        assert saved["card_code"] == CARD_CODE and saved["price_ungraded"] == "2.00"
        assert saved[reader_images.MEDIA] and reader_images.current(lib, saved)
        if rot:
            assert (lib / owner["front_file"]).read_bytes() != front_before
            assert kept_front.read_bytes() == (front_before if mode == "first_turn_rot90" else kept_before)


# identify_library kept pre-turn original custody & concurrent turns


def _stub_identify_row(monkeypatch, *, rot_front: int = 0, rot_back: int = 0, on_read=None):
    def fake_id(record, library, *args, decoded=None, **kwargs):
        if decoded is not None:
            decoded.before_seq = identify_media_seq(library)
            for col in ("front_file", "back_file"):
                if record.get(col):
                    decoded.digests[col] = hashlib.sha256((library / record[col]).read_bytes()).hexdigest()
            decoded.after_seq = identify_media_seq(library)
        if on_read is not None:
            on_read(record, library)
        ways = {}
        if rot_front and decoded is not None and "front_file" in decoded.digests:
            ways["front_file"] = (rot_front, decoded.digests["front_file"])
        if rot_back and decoded is not None and "back_file" in decoded.digests:
            ways["back_file"] = (rot_back, decoded.digests["back_file"])
        return (
            dict(
                CARD,
                card_code=CARD_CODE,
                read_by="test",
                read_source="reader",
                read_front="PLAYER A",
                read_back="PLAYER A",
                read_number="1",
                identify_note="",
                read_warning="",
            ),
            ways,
            "",
        )

    monkeypatch.setattr(identify, "_identify_row", fake_id)


def identify_media_seq(lib: Path) -> int:
    from card_grading import identify_media

    return identify_media.activity_seq(lib)


@pytest.mark.parametrize("mode", [
    "mid_read_corrupt_existing_rot0",
    "mid_read_corrupt_existing_rot90",
    "mid_read_delete_existing_rot0",
    "mid_read_plant_rogue_rot90",
    "mid_read_unrotated_back_kept_rot90",
    "mid_read_symlink_kept_rot0",
    "mid_read_external_hardlink_kept_rot0",
    "preexisting_symlink_kept",
    "pre_media_plant_front_kept_rot90",
    "late_commit_unturned_back_kept_rot90",
    "late_commit_kept_corrupt_rot0",
    "late_commit_plant_missing_rot0",
])
def test_identify_library_blocks_kept_original_mutations_mid_read_and_late_commit(tmp_path, monkeypatch, mode):
    lib = tmp_path / f"idlib_{mode}"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    kf = _kept_path(lib, row["front_file"])
    kb = _kept_path(lib, row["back_file"])
    kf_rel = str(Path("originals") / Path(row["front_file"]).relative_to("images"))

    if mode in ("mid_read_plant_rogue_rot90", "pre_media_plant_front_kept_rot90", "late_commit_plant_missing_rot0"):
        pass
    elif mode == "preexisting_symlink_kept":
        capture.keep_original(lib, row["front_file"])
        _mutate_file(lib, kf_rel, "symlink_same_bytes")
    else:
        capture.keep_original(lib, row["front_file"])
        capture.keep_original(lib, row["back_file"])

    app.write_catalogue(lib, [], [row])
    before = _snapshot(lib)
    front_before = (lib / row["front_file"]).read_bytes()
    outside = tmp_path / f"outside_{mode}.jpg"
    rot_front = 90 if "rot90" in mode else 0

    def on_read(_rec, _lib):
        if mode in ("mid_read_corrupt_existing_rot0", "mid_read_corrupt_existing_rot90"):
            kf.write_bytes(b"corrupt-mid-read")
        elif mode == "mid_read_delete_existing_rot0":
            kf.unlink()
        elif mode == "mid_read_plant_rogue_rot90":
            kf.parent.mkdir(parents=True, exist_ok=True)
            kf.write_bytes(b"rogue-mid-read")
        elif mode == "mid_read_unrotated_back_kept_rot90":
            kb.write_bytes(b"corrupt-back-mid-read")
        elif mode == "mid_read_symlink_kept_rot0":
            _mutate_file(lib, kf_rel, "symlink_same_bytes")
        elif mode == "mid_read_external_hardlink_kept_rot0":
            os.link(kf, outside)

    _stub_identify_row(monkeypatch, rot_front=rot_front, on_read=on_read)

    if mode.startswith("mid_read_") or mode == "preexisting_symlink_kept":
        read_rows, _ = identify.identify_library(lib, redo=True, workers=1, turn_images=True)
        assert read_rows == []
        assert _snapshot(lib) == before
        assert (lib / row["front_file"]).read_bytes() == front_before
        return

    fired = []
    if mode == "pre_media_plant_front_kept_rot90":
        orig_media = activity.media

        def plant(*args, **kwargs):
            if not fired:
                fired.append(True)
                kf.parent.mkdir(parents=True, exist_ok=True)
                kf.write_bytes(b"rogue-pre-media")
            return orig_media(*args, **kwargs)

        monkeypatch.setattr(activity, "media", plant)
    else:
        orig_commit = catalogue.commit_review

        def hook_commit(library, *args, before_commit=None, **kwargs):
            def wrapped():
                if not fired:
                    fired.append(True)
                    if mode == "late_commit_unturned_back_kept_rot90":
                        kb.write_bytes(b"corrupt-back-late")
                    elif mode == "late_commit_kept_corrupt_rot0":
                        kf.write_bytes(b"corrupt-front-late")
                    else:
                        kf.parent.mkdir(parents=True, exist_ok=True)
                        kf.write_bytes(b"planted-late")
                if before_commit is not None:
                    before_commit()

            return orig_commit(library, *args, before_commit=wrapped, **kwargs)

        monkeypatch.setattr(catalogue, "commit_review", hook_commit)

    with pytest.raises(app.ApiError) as caught:
        identify.identify_library(lib, redo=True, workers=1, turn_images=True)
    assert fired == [True] and caught.value.status == 409
    assert _snapshot(lib) == before
    assert (lib / row["front_file"]).read_bytes() == front_before
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("mode", [
    "clean_first_turn_save",
    "clean_second_turn_preserves_kept",
    "unrelated_card_kept_changes",
    "concurrent_owner_first_turn_preserved",
    "concurrent_owner_second_turn_preserved",
    "concurrent_owner_undo_turn_preserved",
    "concurrent_owner_turn_then_delete_kept_blocked",
    "concurrent_owner_turn_while_back_kept_corrupt_blocked",
])
def test_identify_library_preserves_legitimate_turns_and_blocks_mixed_tamper(tmp_path, monkeypatch, mode):
    lib = tmp_path / f"idlib_turns_{mode}"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(year="", brand="", card_number="", player="", card_code="")
    other = make_ind_row(lib, "Box1-0002", shade=18, read_by="hand")
    other.update(CARD, card_code=CARD_CODE)
    kf = _kept_path(lib, row["front_file"])
    kb = _kept_path(lib, row["back_file"])
    ko = _kept_path(lib, other["front_file"])
    kept_before = None

    if mode in ("clean_second_turn_preserves_kept", "concurrent_owner_second_turn_preserved"):
        capture.keep_original(lib, row["front_file"])
        Image.new("RGB", (200, 280), (140, 80, 30)).save(kf, format="JPEG", quality=95)
        kept_before = kf.read_bytes()
    elif mode == "unrelated_card_kept_changes":
        capture.keep_original(lib, other["front_file"])
    elif mode == "concurrent_owner_turn_while_back_kept_corrupt_blocked":
        capture.keep_original(lib, row["back_file"])

    app.write_catalogue(lib, [], [row, other])
    front_before = (lib / row["front_file"]).read_bytes()
    back_before = (lib / row["back_file"]).read_bytes()

    with closing(_open_app(lib)) as api:
        prior = None
        if mode == "concurrent_owner_undo_turn_preserved":
            prior = api.rotate_card("Box1-0001", "front", 180)
            assert kf.read_bytes() == front_before

        acted = []

        def on_read(rec, _lib):
            if rec["card_id"] != "Box1-0001" or acted:
                return
            acted.append(True)
            if mode == "unrelated_card_kept_changes":
                ko.write_bytes(b"unrelated-other-card-kept")
            elif mode in (
                "concurrent_owner_first_turn_preserved",
                "concurrent_owner_second_turn_preserved",
                "concurrent_owner_turn_then_delete_kept_blocked",
                "concurrent_owner_turn_while_back_kept_corrupt_blocked",
            ):
                api.rotate_card("Box1-0001", "front", 180)
                if mode == "concurrent_owner_turn_then_delete_kept_blocked":
                    kf.unlink()
                elif mode == "concurrent_owner_turn_while_back_kept_corrupt_blocked":
                    kb.write_bytes(b"corrupt-other-side-kept")
            elif mode == "concurrent_owner_undo_turn_preserved":
                activity.undo(api, {"id": prior["activity_id"]})

        rot_front = 180 if mode in ("clean_first_turn_save", "clean_second_turn_preserves_kept") else 0
        rot_back = 90 if mode == "concurrent_owner_first_turn_preserved" else 0
        _stub_identify_row(monkeypatch, rot_front=rot_front, rot_back=rot_back, on_read=on_read)

        read_rows, _ = identify.identify_library(lib, redo=False, workers=1, turn_images=True)

    assert acted == [True]
    after = _by_id(lib)["Box1-0001"]
    if mode.endswith("_blocked"):
        assert read_rows == []
        assert not after.get("card_code")
        return

    assert [r["card_id"] for r in read_rows] == ["Box1-0001"]
    assert after["card_code"] == CARD_CODE
    if mode == "clean_first_turn_save":
        assert (lib / row["front_file"]).read_bytes() != front_before
        assert kf.read_bytes() == front_before
    elif mode in ("clean_second_turn_preserves_kept", "concurrent_owner_second_turn_preserved"):
        assert kf.read_bytes() == kept_before
    elif mode == "concurrent_owner_first_turn_preserved":
        assert kf.read_bytes() == front_before
        assert (lib / row["back_file"]).read_bytes() != back_before
        assert kb.read_bytes() == back_before
    elif mode == "concurrent_owner_undo_turn_preserved":
        assert not kf.exists()
        assert (lib / row["front_file"]).read_bytes() == front_before

@pytest.mark.parametrize("damage", ["corrupt", "empty", "linked"])
def test_reader_inputs_reject_an_unusable_pre_turn_copy(tmp_path, damage):
    from card_grading import identify_media

    _init_library(tmp_path)
    row = make_ind_row(tmp_path, "Box1-0001", shade=12, read_by="")
    images = [(tmp_path / row[side + "_file"]).read_bytes() for side in ("front", "back")]
    capture.keep_original(tmp_path, row["front_file"])
    kept = _kept_path(tmp_path, row["front_file"])
    assert identify_media.observe_card(tmp_path, row) is not None
    reader_images.ReadPair(tmp_path, row, tuple(images), lambda: None)
    if damage == "linked":
        os.link(kept, tmp_path / "second-name.jpg")
    else:
        kept.write_bytes(b"damaged" if damage == "corrupt" else b"")
    before = kept.read_bytes()
    with pytest.raises(app.ApiError) as error:
        reader_images.ReadPair(tmp_path, row, tuple(images), lambda: None)
    assert error.value.status == 409 and identify_media.observe_card(tmp_path, row) is None
    assert kept.read_bytes() == before
