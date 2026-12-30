"""Authority guards for legacy AI_MEDIA holds, peer/target conflicts, proposed positions, and linked peers."""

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
    app_cards,
    capture,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    identify,
    identity_drafts,
    identity_review,
    local_reader,
    prices,
    protection,
    reader_pipe,
    rescan_center,
    scan_backing,
)
from test_clipped_centering import _plain_passes
from test_device_reader_guards import (
    CARD,
    CARD_CODE,
    PROOF_CONFLICT,
    PROOF_MATCH,
    _init_library,
    _make_archived_card,
    _snapshot,
    _stage_body,
)
from test_independent_decisions import row as make_ind_row
from test_protection_activity_restore import _open_app
from test_set_page_review import _by_id

MEDIA = scan_backing.MEASURE_MEDIA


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


def _tweak_jpeg(path: Path) -> None:
    with Image.open(path) as im:
        im.load()
        comment, dpi = im.info.get("comment", b""), im.info.get("dpi", (600, 600))
        rgb = im.convert("RGB")
        cx, cy = rgb.width // 2, rgb.height // 2
        for dx in range(-4, 5):
            for dy in range(-4, 5):
                r, g, b = rgb.getpixel((cx + dx, cy + dy))
                rgb.putpixel((cx + dx, cy + dy), ((r + 17) % 256, (g + 23) % 256, (b + 31) % 256))
        rgb.save(path, format="JPEG", quality=95, dpi=dpi, comment=comment)


def _legacy_ai_media_row(lib: Path, cid: str = "Box1-0001", *, identified: bool = False,
                         tamper: bool = True) -> dict:
    row = _plain_passes(lib, clipped=False)[0]
    row.update(
        card_id=cid,
        batch="Box1",
        status="ok",
        read_by="hand" if identified else "",
        year=CARD["year"] if identified else "",
        brand=CARD["brand"] if identified else "",
        card_number=CARD["card_number"] if identified else "",
        player=CARD["player"] if identified else "",
        card_code=CARD_CODE if identified else "",
        price_product=prices.BY_HAND if identified else "",
        price_ungraded="2.00" if identified else "",
        price_psa8="80.00" if identified else "",
        own_grade="8",
    )
    app_cards.measure_centering(lib, [row], [row])
    row[MEDIA] = ""
    stamp = grader.pair_digest(lib, row)
    assert stamp
    row.update(
        ai_media_sha256=stamp,
        ai_grade="8",
        ai_expected="8.00",
        ai_model="prev",
        ai_probs=grader.format_probs({8: 1.0}),
    )
    row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    if tamper:
        _tweak_jpeg(lib / row["front_file"])
    return row


def _fake_identify_row(*, rot: int = 0, on_read=None):
    def _run(record, library, *a, found=None, decoded=None, **kw):
        if on_read is not None:
            on_read(record, library)
        for col in ("front_file", "back_file"):
            path = library / record[col]
            try:
                with Image.open(path) as im:
                    im.load()
            except Exception as exc:
                return None, {}, str(exc)
            if decoded is not None:
                decoded.digests[col] = hashlib.sha256(path.read_bytes()).hexdigest()
        if found is not None:
            found[record["card_id"]] = (rot, 0)
        turns = {"front_file": (rot, decoded.digests["front_file"])} if (rot and decoded is not None) else {}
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
            turns,
            "",
        )

    return _run


def _local_reader_session(*, rot: int = 0):
    class _Sess:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, _front, _back):
            return (
                "identify",
                dict(
                    reading=CARD | dict(
                        team="",
                        player_position="",
                        read_by="Mac",
                        identify_note="",
                        evidence=PROOF_MATCH,
                    ),
                    front_rotation=rot,
                    back_rotation=0,
                    suggestions=[],
                ),
            )

    return _Sess()


def _configure_sync_read_missing(api) -> None:
    api.mac_reader_only = False
    api.reader_state = lambda refresh=False: {"reachable": True}
    api.await_guide = lambda: None
    api.start = lambda name, work, **kw: work(app.Job(name, False))


def _kept_path(lib: Path, rel: str) -> Path:
    return lib / capture.ORIGINALS_DIR / Path(rel).relative_to("images")


def _link_peer(peer: dict, owner_id: str, link_kind: str) -> None:
    if link_kind == "rescan":
        peer.update(same_as=owner_id, duplicate=duplicates.RESCAN)
    else:
        assert link_kind == "suspended_transfer"
        peer.update(
            second_look=duplicates.SECOND_LOOK_REVIEW,
            rescan_target=owner_id,
            rescan_moved=json.dumps([owner_id, [{"own_grade": "8"}]]),
        )


def _apply_peer_conflict(lib: Path, peer: dict, conflict: str) -> None:
    if conflict == "pair_flagged":
        peer["capture_checks"] = json.dumps([{"code": "pair", "side": ""}])
    elif conflict == "pair_hold":
        peer["read_warning"] = identity_review.SIZE_WARNING
    else:
        assert conflict == "staged_dispute_draft"
        draft = {
            "signature": identity_drafts.signature(lib, peer),
            "reading": {
                "read_front": "PLAYER A",
                "read_back": "PLAYER B",
                "read_number": "1",
                "read_warning": identity_review.SIZE_WARNING,
            },
            "source": "Apple Vision",
            "suggestions": [],
            "front_rotation": 0,
            "back_rotation": 0,
        }
        catalogue.commit_review(lib, lambda db: identity_drafts.store(db, peer["card_id"], draft))


# ---------------------------------------------------------------------------
# Goal #4: Tampered legacy AI_MEDIA-only loose scans & intact positive controls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", [
    "decide_confirm",
    "decide_stage",
    "read_missing",
    "stage_device_pair",
    "device_read_rot0",
    "device_read_rot90",
    "local_reader_rot90",
    "identify_library_rot90",
    "rotate_card",
    "swap_card",
])
def test_tampered_legacy_ai_media_blocked_across_identity_reader_and_rotation_routes(tmp_path, action):
    lib = tmp_path / f"f4_{action}"
    _init_library(lib)
    identified = action in ("rotate_card", "swap_card")
    row = _legacy_ai_media_row(lib, "Box1-0001", identified=identified, tamper=True)
    orig_stamp = row[grader.AI_MEDIA]
    app.write_catalogue(lib, [], [row])
    before_snapshot = _snapshot(lib)
    front_before = (lib / row["front_file"]).read_bytes()
    back_before = (lib / row["back_file"]).read_bytes()

    cur_rows = app.read_catalogue(lib)[1]
    assert not app_cards.intact_sources(lib, cur_rows[0])
    assert evidence_checks.problem(lib, cur_rows, "Box1-0001", grading=True) == "missing"
    assert evidence_checks.problem(lib, cur_rows, "Box1-0001", grading=False) == "missing"

    if action == "identify_library_rot90":
        with patch.object(identify, "_identify_row", lambda *a, **kw: pytest.fail("Reader must not run")):
            with pytest.raises(identify.IdentifyError, match="Restore the original images"):
                identify.identify_library(lib, redo=True, workers=1, turn_images=True)
    else:
        with closing(_open_app(lib)) as api:
            lk = dashboard.source(lib)["key"]
            if action == "local_reader_rot90":
                api.mac_reader = lib / "stub"
                api.mac_reader_only = True
                api.start = lambda name, work, **kw: work(app.Job(name, False))
                state = api.state()
                item = next(i for i in state["identity_queue"]["items"] if i["card_id"] == "Box1-0001")
                assert item["can_read_local"] is False
                with patch.object(reader_pipe, "session", lambda *a, **kw: pytest.fail("Local reader must not run")):
                    with pytest.raises(app.ApiError) as exc:
                        local_reader.start(
                            api,
                            dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=item["version"])]),
                            lk,
                            rescan=False,
                        )
                    assert exc.value.status == 409
            else:
                with pytest.raises(app.ApiError) as exc:
                    if action == "decide_confirm":
                        det = identity_review.detail(api, "Box1-0001")
                        identity_review.decide(
                            api, dict(action="confirm", card_id="Box1-0001", version=det["version"], fields=CARD)
                        )
                    elif action == "decide_stage":
                        det = identity_review.detail(api, "Box1-0001")
                        identity_review.decide(
                            api,
                            dict(
                                action="stage",
                                card_id="Box1-0001",
                                version=det["version"],
                                reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH),
                                suggestions=[CARD],
                            ),
                        )
                    elif action == "read_missing":
                        _configure_sync_read_missing(api)
                        with patch.object(identify, "_identify_row", lambda *a, **kw: pytest.fail("Must not read")):
                            identity_review.read_missing(api, {"card_id": "Box1-0001"})
                    elif action == "stage_device_pair":
                        api.device_read_card("Box1-0001", _stage_body(lib, row), library_key=lk)
                    elif action == "device_read_rot0":
                        api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
                    elif action == "device_read_rot90":
                        api.device_read_card(
                            "Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH)
                        )
                    elif action == "rotate_card":
                        api.rotate_card("Box1-0001", "front", 90)
                    else:
                        api.swap_card("Box1-0001")
                assert exc.value.status == 409
                assert _snapshot(lib) == before_snapshot

    after = app.read_catalogue(lib)[1]
    if action == "identify_library_rot90":
        # Only the recovery instruction may be recorded. The reader never ran.
        saved, = after
        # The CLI may append empty columns to the catalogue.
        expected = cur_rows[0] | {
            "identify_note": ("The saved scan could not be opened unchanged. "
                              "Restore the original images before identifying.")
        }
        assert not {k for k in expected.keys() | saved.keys() if saved.get(k, "") != expected.get(k, "")}
    assert after[0][grader.AI_MEDIA] == orig_stamp
    assert after[0][MEDIA] == ""
    assert evidence_checks.problem(lib, after, "Box1-0001", grading=True) == "missing"
    assert evidence_checks.problem(lib, after, "Box1-0001", grading=False) == "missing"
    assert (lib / row["front_file"]).read_bytes() == front_before
    assert (lib / row["back_file"]).read_bytes() == back_before
    if not identified:
        assert after[0]["card_code"] == ""


@pytest.mark.parametrize("role", ["target", "linked_peer"])
@pytest.mark.parametrize("action", [
    "local_reader",
    "device_read_card",
    "stage_device_pair",
    "read_missing",
    "identify_library",
])
def test_tampered_legacy_ai_media_blocks_directed_target_and_linked_peer(tmp_path, role, action):
    lib = tmp_path / f"f4_{role}_{action}"
    _init_library(lib)
    tampered = _legacy_ai_media_row(lib, "Box1-0001", identified=(role == "target"), tamper=True)
    clean_unrelated = make_ind_row(lib, "Box1-0009", shade=28, read_by="")
    clean_unrelated.update(year="", brand="", card_number="", player="", card_code="")
    if role == "target":
        subject = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
        subject.update(
            year="", brand="", card_number="", player="", card_code="",
            second_look=duplicates.SECOND_LOOK_WAITING,
            rescan_target="Box1-0001",
            rescan_code=CARD_CODE,
            rescan_stamp=tampered["scanned_at"],
        )
        rows = [tampered, subject, clean_unrelated]
    else:
        subject = make_ind_row(lib, "Box1-0002", shade=18, read_by="")
        subject.update(year="", brand="", card_number="", player="", card_code="")
        tampered.update(same_as="Box1-0002", duplicate=duplicates.RESCAN)
        rows = [subject, tampered, clean_unrelated]
    cid = subject["card_id"]
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    if action == "identify_library":
        with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=False)
        after = _by_id(lib)
        assert after[cid]["card_code"] == ""
        assert after["Box1-0009"]["card_code"] == CARD_CODE
        return

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if action == "local_reader":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            if role == "target":
                assert not local_reader._rescan_versions(lib, app.read_catalogue(lib)[1], {cid})
            else:
                item = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == cid)
                assert item["can_read_local"] is False
            return
        with pytest.raises(app.ApiError) as exc:
            if action == "device_read_card":
                api.device_read_card(cid, CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            elif action == "stage_device_pair":
                api.device_read_card(cid, _stage_body(lib, subject), library_key=lk)
            else:
                _configure_sync_read_missing(api)
                with patch.object(identify, "_identify_row", lambda *a, **kw: pytest.fail("Must not read")):
                    identity_review.read_missing(api, {"card_id": cid})
        assert exc.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("action", [
    "decide_confirm",
    "read_missing",
    "device_read_rot90",
    "local_reader_rot90",
    "identify_library_rot90",
    "rotate_card",
    "directed_rescan_target",
])
def test_intact_legacy_ai_media_positive_controls_succeed(tmp_path, action):
    lib = tmp_path / f"f4_ok_{action}"
    _init_library(lib)
    identified = action in ("rotate_card", "directed_rescan_target")
    row = _legacy_ai_media_row(lib, "Box1-0001", identified=identified, tamper=False)
    rows = [row]
    if action == "directed_rescan_target":
        pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
        pend.update(
            year="", brand="", card_number="", player="", card_code="",
            second_look=duplicates.SECOND_LOOK_WAITING,
            rescan_target="Box1-0001",
            rescan_code=CARD_CODE,
            rescan_stamp=row["scanned_at"],
        )
        rows.append(pend)
    app.write_catalogue(lib, [], rows)
    front_before = (lib / row["front_file"]).read_bytes()

    assert app_cards.intact_sources(lib, app.read_catalogue(lib)[1][0])

    if action == "identify_library_rot90":
        with patch.object(identify, "_identify_row", _fake_identify_row(rot=90)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=True)
        saved = _by_id(lib)["Box1-0001"]
        assert saved["card_code"] == CARD_CODE
        assert (lib / row["front_file"]).read_bytes() != front_before
        return

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if action == "decide_confirm":
            det = identity_review.detail(api, "Box1-0001")
            res = identity_review.decide(
                api, dict(action="confirm", card_id="Box1-0001", version=det["version"], fields=CARD)
            )
            assert res["confirmed"] is True and _by_id(lib)["Box1-0001"]["card_code"] == CARD_CODE
        elif action == "read_missing":
            _configure_sync_read_missing(api)
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
                identity_review.read_missing(api, {"card_id": "Box1-0001"})
            assert "Box1-0001" in identity_drafts.records(lib)
        elif action == "device_read_rot90":
            api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            saved = _by_id(lib)["Box1-0001"]
            assert saved["card_code"] == CARD_CODE and saved[grader.AI_MEDIA] == ""
            assert (lib / row["front_file"]).read_bytes() != front_before
        elif action == "local_reader_rot90":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            api.start = lambda name, work, **kw: work(app.Job(name, False))
            ver = identity_review._item(lib, app.read_catalogue(lib)[1][0], {})["version"]
            with patch.object(reader_pipe, "session", return_value=_local_reader_session(rot=90)):
                local_reader.start(
                    api, dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=ver)]), lk, rescan=False
                )
            saved = _by_id(lib)["Box1-0001"]
            assert saved["card_code"] == CARD_CODE and saved[grader.AI_MEDIA] == ""
            assert (lib / row["front_file"]).read_bytes() != front_before
        elif action == "rotate_card":
            api.rotate_card("Box1-0001", "front", 90)
            saved = _by_id(lib)["Box1-0001"]
            assert saved[grader.AI_MEDIA] == "" and bool(saved[MEDIA])
            assert (lib / row["front_file"]).read_bytes() != front_before
        else:
            offered = local_reader._rescan_versions(lib, app.read_catalogue(lib)[1], {"Box1-0003"})
            assert "Box1-0003" in offered
            api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            saved = _by_id(lib)["Box1-0003"]
            assert saved["card_code"] == CARD_CODE and duplicates.pending(saved) and not saved.get("same_as")


# ---------------------------------------------------------------------------
# Goal #5: Conflicted linked peers, conflicted/protected targets, same-load rescans
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("link_kind", ["rescan", "suspended_transfer"])
@pytest.mark.parametrize("conflict", ["pair_flagged", "pair_hold", "staged_dispute_draft"])
@pytest.mark.parametrize("action", [
    "decide_confirm",
    "decide_stage",
    "device_read_card",
    "stage_device_pair",
    "read_missing",
    "local_reader",
    "identify_library",
])
def test_conflicted_linked_peer_blocks_identity_and_reader_routes(tmp_path, link_kind, conflict, action):
    lib = tmp_path / f"f5a_{link_kind}_{conflict}_{action}"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
    peer.update(year="", brand="", card_number="", player="", card_code="")
    _link_peer(peer, "Box1-0001", link_kind)
    clean = make_ind_row(lib, "Box1-0009", shade=28, read_by="")
    clean.update(year="", brand="", card_number="", player="", card_code="")
    app.write_catalogue(lib, [], [owner, peer, clean])
    _apply_peer_conflict(lib, peer, conflict)
    if conflict != "staged_dispute_draft":
        app.write_catalogue(lib, [], [owner, peer, clean])
    before = _snapshot(lib)

    if action == "identify_library":
        with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=False)
        after = _by_id(lib)
        assert after["Box1-0001"]["card_code"] == "" and after["Box1-0002"]["card_code"] == ""
        assert after["Box1-0009"]["card_code"] == CARD_CODE
        return

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if action == "local_reader":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            api.start = lambda name, work, **kw: work(app.Job(name, False))
            item = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == "Box1-0001")
            assert item["can_read_local"] is False
            with pytest.raises(app.ApiError) as exc:
                local_reader.start(
                    api, dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=item["version"])]), lk
                )
            assert exc.value.status == 409
            assert _snapshot(lib) == before
            return
        with pytest.raises(app.ApiError) as exc:
            if action == "decide_confirm":
                det = identity_review.detail(api, "Box1-0001")
                identity_review.decide(
                    api, dict(action="confirm", card_id="Box1-0001", version=det["version"], fields=CARD)
                )
            elif action == "decide_stage":
                det = identity_review.detail(api, "Box1-0001")
                identity_review.decide(
                    api,
                    dict(
                        action="stage",
                        card_id="Box1-0001",
                        version=det["version"],
                        reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH),
                        suggestions=[CARD],
                    ),
                )
            elif action == "device_read_card":
                api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            elif action == "stage_device_pair":
                api.device_read_card("Box1-0001", _stage_body(lib, owner), library_key=lk)
            else:
                _configure_sync_read_missing(api)
                with patch.object(identify, "_identify_row", lambda *a, **kw: pytest.fail("Must not read")):
                    identity_review.read_missing(api, {"card_id": "Box1-0001"})
        assert exc.value.status == 409
        assert _snapshot(lib) == before
        if action == "read_missing":
            # Bulk read_missing skips the conflicted group and still reads healthy Box1-0009.
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
                identity_review.read_missing(api, {"batch": "Box1"})
            drafts = identity_drafts.records(lib)
            assert "Box1-0009" in drafts and "Box1-0001" not in drafts


@pytest.mark.parametrize("tmode", [
    "pair_flagged_target",
    "pair_hold_target",
    "protected_manual_target",
    "protected_shared_target",
    "conflicted_target_peer",
    "same_load_pos1_pos2",
    "same_load_via_existing_peer",
    "uncertain_position",
])
@pytest.mark.parametrize("action", [
    "local_reader",
    "device_read_card",
    "device_read_conflict",
    "stage_device_pair",
    "read_missing",
    "identify_library",
])
def test_directed_rescan_blocks_conflicted_protected_and_same_load_targets(tmp_path, tmode, action):
    lib = tmp_path / f"f5b_{tmode}_{action}"
    _init_library(lib)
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
    clean = make_ind_row(lib, "Box1-0009", shade=28, read_by="")
    clean.update(year="", brand="", card_number="", player="", card_code="")
    rows = [target, pend, clean]
    pos_map = None

    if tmode == "pair_flagged_target":
        target["capture_checks"] = json.dumps([{"code": "pair", "side": ""}])
    elif tmode == "pair_hold_target":
        target["read_warning"] = identity_review.SIZE_WARNING
    elif tmode == "protected_manual_target":
        target["protection"] = protection.MANUAL
    elif tmode == "protected_shared_target":
        donor = make_ind_row(lib, "Box1-0005", shade=30, read_by="hand")
        donor.update(CARD, card_code=CARD_CODE, protection=protection.MANUAL)
        shared_bytes = (lib / donor["front_file"]).read_bytes()
        (lib / target["front_file"]).write_bytes(shared_bytes)
        shared_sha = hashlib.sha256(shared_bytes).hexdigest()
        donor["front_input_sha256"] = target["front_input_sha256"] = shared_sha
        rows.append(donor)
    elif tmode == "conflicted_target_peer":
        peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="")
        peer.update(year="", brand="", card_number="", player="", card_code="",
                    capture_checks=json.dumps([{"code": "pair", "side": ""}]))
        rows.append(peer)
    elif tmode == "same_load_pos1_pos2":
        pos_map = {
            "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
            "Box1-0003": acquisition_positions.Position(frozenset({"feed-1"}), 2),
        }
    elif tmode == "same_load_via_existing_peer":
        peer = make_ind_row(
            lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand"
        )
        peer.update(CARD, card_code=CARD_CODE)
        rows.append(peer)
        pos_map = {
            "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
            "Box1-0002": acquisition_positions.Position(frozenset({"feed-2"}), 1),
            "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 2),
        }
    else:
        assert tmode == "uncertain_position"
        pos_map = {
            "Box1-0001": acquisition_positions.Position(uncertain=True),
            "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 1),
        }

    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    def _resolve(_lib, rs):
        return {r["card_id"]: pos_map.get(r["card_id"], acquisition_positions.Position()) for r in rs}

    ctx = (
        patch.object(acquisition_positions, "resolve", side_effect=_resolve)
        if pos_map is not None
        else patch.object(capture, "scanner_installed", return_value=False)
    )
    with ctx:
        if action == "identify_library":
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
                identify.identify_library(lib, redo=True, workers=1, turn_images=False)
            after = _by_id(lib)
            assert after["Box1-0003"]["card_code"] == ""
            assert after["Box1-0009"]["card_code"] == CARD_CODE
            return

        with closing(_open_app(lib)) as api:
            lk = dashboard.source(lib)["key"]
            if action == "local_reader":
                assert not local_reader._rescan_versions(lib, app.read_catalogue(lib)[1], {"Box1-0003"})
                api.mac_reader = lib / "stub"
                api.mac_reader_only = True
                api.start = lambda name, work, **kw: work(app.Job(name, False))
                fake_ver = ".".join(
                    token for row in (pend, target)
                    for token in (activity.version(row), identity_drafts.signature(lib, row))
                )
                with pytest.raises(app.ApiError) as exc:
                    local_reader.start(
                        api, dict(batch="Box1", targets=[dict(card_id="Box1-0003", version=fake_ver)]), lk, rescan=True
                    )
                assert exc.value.status == 409
                assert _snapshot(lib) == before
                return

            with pytest.raises(app.ApiError) as exc:
                if action == "device_read_card":
                    api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
                elif action == "device_read_conflict":
                    api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_CONFLICT))
                elif action == "stage_device_pair":
                    api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
                else:
                    _configure_sync_read_missing(api)
                    with patch.object(identify, "_identify_row", lambda *a, **kw: pytest.fail("Must not read")):
                        identity_review.read_missing(api, {"card_id": "Box1-0003"})
            assert exc.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("route", ["device_read_card", "stage_device_pair", "read_missing"])
def test_directed_rescan_late_same_load_conflict_rolls_back_at_commit(tmp_path, monkeypatch, route):
    lib = tmp_path / f"f5c_late_{route}"
    _init_library(lib)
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
    app.write_catalogue(lib, [], [target, pend])
    before = _snapshot(lib)
    state = {"same_load": False}

    def _resolve(_lib, rs):
        if state["same_load"]:
            mapping = {
                "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
                "Box1-0003": acquisition_positions.Position(frozenset({"feed-1"}), 2),
            }
        else:
            mapping = {
                "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
                "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 1),
            }
        return {r["card_id"]: mapping.get(r["card_id"], acquisition_positions.Position()) for r in rs}

    monkeypatch.setattr(acquisition_positions, "resolve", _resolve)
    fired = []
    if route == "read_missing":
        orig_mark = catalogue._mark_changed

        def flip(conn):
            orig_mark(conn)
            if not fired:
                fired.append(True)
                state["same_load"] = True

        monkeypatch.setattr(catalogue, "_mark_changed", flip)
    else:
        orig_ev = activity._event

        def flip(*args, **kwargs):
            res = orig_ev(*args, **kwargs)
            if not fired:
                fired.append(True)
                state["same_load"] = True
            return res

        monkeypatch.setattr(activity, "_event", flip)

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        with pytest.raises(app.ApiError) as exc:
            if route == "device_read_card":
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            elif route == "stage_device_pair":
                api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
            else:
                _configure_sync_read_missing(api)
                with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)), \
                     patch.object(rescan_center, "join", lambda *a, **kw: pytest.fail("Must not join")):
                    identity_review.read_missing(api, {"card_id": "Box1-0003"})
        assert fired == [True] and exc.value.status == 409
    assert _snapshot(lib) == before


@pytest.mark.parametrize("action", [
    "decide_confirm",
    "decide_stage",
    "device_read_card",
    "stage_device_pair",
    "read_missing",
    "identify_library",
])
def test_single_protected_photo_identity_positive_control(tmp_path, action):
    lib = tmp_path / f"f5_protected_single_{action}"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(
        year="", brand="", card_number="", player="", card_code="",
        capture_source="photo", dpi="", card_size="", protection=protection.MANUAL,
    )
    app.write_catalogue(lib, [], [row])

    if action == "identify_library":
        with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=False)
        saved = _by_id(lib)["Box1-0001"]
        assert saved["card_code"] == CARD_CODE and saved["protection"] == protection.MANUAL
        return

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if action == "decide_confirm":
            det = identity_review.detail(api, "Box1-0001")
            res = identity_review.decide(
                api, dict(action="confirm", card_id="Box1-0001", version=det["version"], fields=CARD)
            )
            assert res["confirmed"] is True and _by_id(lib)["Box1-0001"]["card_code"] == CARD_CODE
        elif action == "decide_stage":
            det = identity_review.detail(api, "Box1-0001")
            res = identity_review.decide(
                api,
                dict(
                    action="stage",
                    card_id="Box1-0001",
                    version=det["version"],
                    reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH),
                    suggestions=[CARD],
                ),
            )
            assert res["activity_id"] and "Box1-0001" in identity_drafts.records(lib)
        elif action == "device_read_card":
            api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            saved = _by_id(lib)["Box1-0001"]
            assert saved["card_code"] == CARD_CODE and saved["protection"] == protection.MANUAL
        elif action == "stage_device_pair":
            res = api.device_read_card("Box1-0001", _stage_body(lib, row), library_key=lk)
            assert res["review_only"] is True and res["activity_id"]
        else:
            _configure_sync_read_missing(api)
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
                identity_review.read_missing(api, {"card_id": "Box1-0001"})
            assert "Box1-0001" in identity_drafts.records(lib)


def test_single_card_own_pair_hold_still_reviewable_and_confirmable_with_checked_pair(tmp_path):
    lib = tmp_path / "f5_own_pair_hold_positive"
    _init_library(lib)
    row = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    row.update(
        year="", brand="", card_number="", player="", card_code="",
        read_warning=identity_review.SIZE_WARNING,
    )
    app.write_catalogue(lib, [], [row])
    with closing(_open_app(lib)) as api:
        det = identity_review.detail(api, "Box1-0001")
        assert det["check_pair"] is True
        staged = identity_review.decide(
            api,
            dict(
                action="stage",
                card_id="Box1-0001",
                version=det["version"],
                reading=CARD | dict(read_by="Mac", identify_note="", evidence=PROOF_MATCH),
                suggestions=[CARD],
            ),
        )
        assert staged["activity_id"]
        det2 = identity_review.detail(api, "Box1-0001")
        res = identity_review.decide(
            api,
            dict(
                action="confirm",
                card_id="Box1-0001",
                version=det2["version"],
                fields=CARD,
                checked_pair=True,
            ),
        )
        assert res["confirmed"] is True and _by_id(lib)["Box1-0001"]["card_code"] == CARD_CODE


@pytest.mark.parametrize("action", ["local_reader", "device_read_card", "stage_device_pair", "read_missing"])
def test_good_different_load_directed_target_succeeds_without_auto_merge(tmp_path, monkeypatch, action):
    lib = tmp_path / f"f5_good_target_{action}"
    _init_library(lib)
    target = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    target.update(CARD, card_code=CARD_CODE)
    # Healthy protected linked peer on a loose target with distinct images must not falsely lock out the target.
    peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand")
    peer.update(CARD, card_code=CARD_CODE, protection=protection.MANUAL)
    pend = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    pend.update(
        year="", brand="", card_number="", player="", card_code="",
        second_look=duplicates.SECOND_LOOK_WAITING,
        rescan_target="Box1-0001",
        rescan_code=CARD_CODE,
        rescan_stamp=target["scanned_at"],
    )
    app.write_catalogue(lib, [], [target, peer, pend])
    pos_map = {
        "Box1-0001": acquisition_positions.Position(frozenset({"feed-1"}), 1),
        "Box1-0002": acquisition_positions.Position(frozenset({"feed-3"}), 1),
        "Box1-0003": acquisition_positions.Position(frozenset({"feed-2"}), 1),
    }
    monkeypatch.setattr(
        acquisition_positions,
        "resolve",
        lambda _l, rs: {r["card_id"]: pos_map.get(r["card_id"], acquisition_positions.Position()) for r in rs},
    )

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        offered = local_reader._rescan_versions(lib, app.read_catalogue(lib)[1], {"Box1-0003"})
        assert "Box1-0003" in offered
        if action == "local_reader":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            api.start = lambda name, work, **kw: work(app.Job(name, False))
            with patch.object(reader_pipe, "session", return_value=_local_reader_session(rot=0)):
                local_reader.start(
                    api,
                    dict(batch="Box1", targets=[dict(card_id="Box1-0003", version=offered["Box1-0003"])]),
                    lk,
                    rescan=True,
                )
            saved = _by_id(lib)["Box1-0003"]
            assert saved["card_code"] == CARD_CODE
            assert saved["second_look"] == duplicates.SECOND_LOOK_REVIEW
            assert not saved.get("duplicate") and not saved.get("same_as")
        elif action == "device_read_card":
            api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
            saved = _by_id(lib)["Box1-0003"]
            assert saved["card_code"] == CARD_CODE and duplicates.pending(saved)
            assert not saved.get("duplicate") and not saved.get("same_as")
        elif action == "stage_device_pair":
            res = api.device_read_card("Box1-0003", _stage_body(lib, pend), library_key=lk)
            assert res["review_only"] is True
            assert _by_id(lib)["Box1-0003"]["second_look"] == duplicates.SECOND_LOOK_REVIEW
        else:
            _configure_sync_read_missing(api)
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
                identity_review.read_missing(api, {"card_id": "Box1-0003"})
            saved = _by_id(lib)["Box1-0003"]
            assert saved["card_code"] == CARD_CODE and duplicates.pending(saved)
            assert not saved.get("duplicate") and not saved.get("same_as")


# ---------------------------------------------------------------------------
# Goal #6: identify.identify_library broken_reader_groups on linked peers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("link_kind", ["rescan", "suspended_transfer"])
@pytest.mark.parametrize("defect", [
    "corrupt_peer_face",
    "empty_peer_face",
    "corrupt_peer_kept",
    "symlink_peer_kept_ext",
    "hardlink_peer_kept",
    "broken_peer_archive",
])
def test_identify_library_blocks_preexisting_broken_linked_peer_and_reads_unrelated(tmp_path, link_kind, defect):
    lib = tmp_path / f"f6_pre_{link_kind}_{defect}"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    if defect == "broken_peer_archive":
        peer = _make_archived_card(lib, "Box1-0002")
        (lib / "originals/loads" / ("a" * 32) / "manifest.json").unlink()
    else:
        peer = make_ind_row(lib, "Box1-0002", shade=15, read_by="")
        peer.update(year="", brand="", card_number="", player="", card_code="")
        if defect == "corrupt_peer_face":
            (lib / peer["back_file"]).write_bytes(b"corrupt")
        elif defect == "empty_peer_face":
            (lib / peer["back_file"]).write_bytes(b"")
        elif defect == "corrupt_peer_kept":
            kept = _kept_path(lib, peer["front_file"])
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(b"corrupt-kept")
        elif defect == "symlink_peer_kept_ext":
            ext = lib / "outside_target.jpg"
            ext.write_bytes((lib / peer["front_file"]).read_bytes())
            kept = _kept_path(lib, peer["front_file"])
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.symlink_to(ext)
        else:
            assert defect == "hardlink_peer_kept"
            capture.keep_original(lib, peer["front_file"])
            os.link(_kept_path(lib, peer["front_file"]), lib / "extra_hardlink.jpg")
    _link_peer(peer, "Box1-0001", link_kind)

    unrelated = make_ind_row(lib, "Box1-0003", shade=22, read_by="")
    unrelated.update(year="", brand="", card_number="", player="", card_code="")
    sep_copy = make_ind_row(lib, "Box1-0004", shade=26, same_as="Box1-0001", duplicate=duplicates.COPY, read_by="")
    sep_copy.update(year="", brand="", card_number="", player="", card_code="")
    app.write_catalogue(lib, [], [owner, peer, unrelated, sep_copy])

    owner_front_before = (lib / owner["front_file"]).read_bytes()
    assert "Box1-0001" in identity_review.broken_reader_groups(lib, app.read_catalogue(lib)[1], {"Box1-0001"})

    seen = []
    fake_id = _fake_identify_row(rot=90, on_read=lambda r, _l: seen.append(r["card_id"]))
    with patch.object(identify, "_identify_row", fake_id):
        identify.identify_library(lib, redo=True, workers=1, turn_images=True)

    after = _by_id(lib)
    assert "Box1-0001" not in seen and "Box1-0002" not in seen
    assert after["Box1-0001"]["card_code"] == "" and after["Box1-0002"]["card_code"] == ""
    assert (lib / owner["front_file"]).read_bytes() == owner_front_before
    assert not _kept_path(lib, owner["front_file"]).exists()
    # Unrelated card and separate physical copy are unaffected and read cleanly.
    assert after["Box1-0003"]["card_code"] == CARD_CODE
    assert after["Box1-0004"]["card_code"] == CARD_CODE


@pytest.mark.parametrize("timing", ["mid_read", "late_commit_rot0", "late_commit_rot90"])
@pytest.mark.parametrize("defect", [
    "corrupt_peer_face",
    "empty_peer_face",
    "corrupt_peer_kept",
    "symlink_peer_kept_ext",
    "plant_rogue_peer_kept",
])
def test_identify_library_blocks_mid_read_and_late_commit_linked_peer_corruption(tmp_path, monkeypatch, timing, defect):
    lib = tmp_path / f"f6_{timing}_{defect}"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand")
    peer.update(CARD, card_code=CARD_CODE)
    if defect in ("corrupt_peer_kept", "symlink_peer_kept_ext"):
        capture.keep_original(lib, peer["front_file"])
    unrelated = make_ind_row(lib, "Box1-0003", shade=22, read_by="")
    unrelated.update(year="", brand="", card_number="", player="", card_code="")
    rows = [owner, peer, unrelated] if timing == "mid_read" else [owner, peer]
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)
    owner_front_before = (lib / owner["front_file"]).read_bytes()

    def mutate_peer() -> None:
        if defect == "corrupt_peer_face":
            (lib / peer["back_file"]).write_bytes(b"corrupt-late")
        elif defect == "empty_peer_face":
            (lib / peer["back_file"]).write_bytes(b"")
        elif defect == "corrupt_peer_kept":
            _kept_path(lib, peer["front_file"]).write_bytes(b"corrupt-kept-late")
        elif defect == "symlink_peer_kept_ext":
            ext = lib / "outside_late.jpg"
            ext.write_bytes((lib / peer["front_file"]).read_bytes())
            kept = _kept_path(lib, peer["front_file"])
            kept.unlink()
            kept.symlink_to(ext)
        else:
            assert defect == "plant_rogue_peer_kept"
            kept = _kept_path(lib, peer["front_file"])
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(b"rogue-kept")

    fired = []
    if timing == "mid_read":
        def on_read(record, _lib):
            if record["card_id"] == "Box1-0001" and not fired:
                fired.append(True)
                mutate_peer()

        with patch.object(identify, "_identify_row", _fake_identify_row(rot=90, on_read=on_read)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=True)
        assert fired == [True]
        after = _by_id(lib)
        assert after["Box1-0001"]["card_code"] == ""
        assert (lib / owner["front_file"]).read_bytes() == owner_front_before
        assert not _kept_path(lib, owner["front_file"]).exists()
        assert after["Box1-0003"]["card_code"] == CARD_CODE
        return

    rot = 90 if timing == "late_commit_rot90" else 0
    orig_mark = catalogue._mark_changed

    def inject_at_commit(conn):
        orig_mark(conn)
        if not fired:
            fired.append(True)
            mutate_peer()

    monkeypatch.setattr(catalogue, "_mark_changed", inject_at_commit)
    with patch.object(identify, "_identify_row", _fake_identify_row(rot=rot)):
        with pytest.raises(app.ApiError) as exc:
            identify.identify_library(lib, redo=True, workers=1, turn_images=bool(rot))
    assert fired == [True] and exc.value.status == 409
    assert _snapshot(lib) == before
    assert (lib / owner["front_file"]).read_bytes() == owner_front_before
    assert not _kept_path(lib, owner["front_file"]).exists()
    assert not catalogue.review_data(lib, "SELECT files FROM image_recovery")


def test_identify_library_healthy_linked_group_positive_control(tmp_path):
    lib = tmp_path / "f6_healthy_linked"
    _init_library(lib)
    owner = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    owner.update(year="", brand="", card_number="", player="", card_code="")
    peer = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="hand")
    peer.update(CARD, card_code=CARD_CODE)
    capture.keep_original(lib, peer["front_file"])
    app.write_catalogue(lib, [], [owner, peer])
    owner_front_before = (lib / owner["front_file"]).read_bytes()

    with patch.object(identify, "_identify_row", _fake_identify_row(rot=90)):
        read_rows, _ = identify.identify_library(lib, redo=True, workers=1, turn_images=True)

    assert [r["card_id"] for r in read_rows] == ["Box1-0001"]
    after = _by_id(lib)
    assert after["Box1-0001"]["card_code"] == CARD_CODE
    assert (lib / owner["front_file"]).read_bytes() != owner_front_before
    assert _kept_path(lib, owner["front_file"]).read_bytes() == owner_front_before
