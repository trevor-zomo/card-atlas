"""Regression guards for tampered media receipts, bulk local reader bindings, solo-seal merges, and pending targets."""

from __future__ import annotations

import hashlib
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import (
    app,
    app_cards,
    capture,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    identify,
    identity_review,
    local_reader,
    measurement_review,
    prices,
    reader_pipe,
    scan_backing,
    scans,
)
from test_clipped_centering import _plain_passes
from test_device_reader_guards import CARD, CARD_CODE, PROOF_MATCH, _init_library, _snapshot, _stage_body
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_independent_decisions import row as make_ind_row
from test_protection_activity_restore import _open_app
from test_review_receipt_migration import prior_receipt
from test_rim_holds import _archived_group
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


def _tweak(path: Path, delta: int = 17) -> None:
    with Image.open(path) as im:
        im.load()
        comment, dpi = im.info.get("comment", b""), im.info.get("dpi", (600, 600))
        rgb = im.convert("RGB")
        cx, cy = rgb.width // 2, rgb.height // 2
        for dx in range(-4, 5):
            for dy in range(-4, 5):
                r, g, b = rgb.getpixel((cx + dx, cy + dy))
                rgb.putpixel((cx + dx, cy + dy), ((r + delta) % 256, (g + 23) % 256, (b + 31) % 256))
        rgb.save(path, format="JPEG", quality=95, dpi=dpi, comment=comment)


def _kept_path(lib: Path, rel: str) -> Path:
    return lib / "originals" / Path(rel).relative_to("images")


def _fake_identify_row(rot: int = 0, *, side: str = "front_file"):
    def _fn(record, library, *a, decoded, **kw):
        for col in ("front_file", "back_file"):
            path = library / record[col]
            with Image.open(path) as im:
                im.load()
            decoded.digests[col] = hashlib.sha256(path.read_bytes()).hexdigest()
        turns = {side: (rot, decoded.digests[side])} if rot else {}
        return (dict(CARD, card_code=CARD_CODE, read_by="test", read_source="reader",
                     read_front="PLAYER A", read_back="PLAYER A", read_number="1",
                     identify_note="", read_warning=""), turns, "")

    return _fn


def _fake_rm_reading(row, library, *a, found=None, decoded=None, **kw):
    for col in ("front_file", "back_file"):
        decoded.digests[col] = hashlib.sha256((library / row[col]).read_bytes()).hexdigest()
    if found is not None:
        found[row["card_id"]] = (0, 0)
    return (dict(CARD, card_code=CARD_CODE, read_by="reader", read_source="reader",
                 read_front="PLAYER A", read_back="PLAYER A", read_number="1",
                 identify_note="", read_warning=""), {}, "")


def _measured_loose_row(lib: Path, cid: str, *, identified: bool = False, has_ai: bool = True,
                        harsh_wear: bool = True, legacy_seal: bool = False) -> dict:
    row = _plain_passes(lib, clipped=False)[0]
    row.update(
        card_id=cid, batch="Box1", status="ok", note="",
        read_by="hand" if identified else "",
        year=CARD["year"] if identified else "",
        brand=CARD["brand"] if identified else "",
        card_number=CARD["card_number"] if identified else "",
        player=CARD["player"] if identified else "",
        card_code=CARD_CODE if identified else "",
        price_product=prices.BY_HAND if identified else "",
        price_ungraded="2.00" if identified else "",
        price_psa8="80.00" if identified else "",
        own_grade="8" if identified else "",
    )
    app_cards.measure_centering(lib, [row], [row])
    if harsh_wear:
        row.update(condition_grade="5", scan_grade="5", corner_wear="0.35", border_marks="0.40",
                   condition_note="front bottom-left corner worn back 0.35 mm")
        row[MEDIA] = (prior_receipt(lib, row, "stock-frame-v13:") if legacy_seal
                      else grader.measurement_seal(grader.measurement_source(lib, row), row, row))
    elif legacy_seal:
        row[MEDIA] = prior_receipt(lib, row, "stock-frame-v13:")
    if has_ai:
        g = "5" if harsh_wear else "8"
        row.update(ai_media_sha256=grader.pair_digest(lib, row), ai_grade=g, ai_expected=f"{g}.00",
                   ai_model="prev", ai_probs=grader.format_probs({int(g): 1.0}))
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    return row


def _textured_pair(left: int, seed: int) -> tuple[Image.Image, Image.Image]:
    rng = np.random.default_rng(seed)
    w, h, m = 1612, 2212, 56
    bg = np.clip(np.array([198, 207, 215], dtype=np.int16) + rng.integers(-6, 7, size=(h, w, 3)), 0, 255).astype(
        np.uint8)
    front = Image.fromarray(bg.copy(), "RGB")
    front.paste((245, 245, 238), (m, m, m + 1500, m + 2100))
    front.paste((190, 55, 65), (m + left, m + 100, m + left + 1300, m + 2000))
    back = Image.fromarray(bg.copy(), "RGB")
    back.paste((245, 245, 238), (m, m, m + 1500, m + 2100))
    back.paste((65, 115, 190), (m + 100, m + 100, m + 1400, m + 2000))
    c = (198, 207, 215)
    for pt in ([(m, m + 2100), (m, m + 2096), (m + 4, m + 2100)], [(m, m), (m, m + 4), (m + 4, m)]):
        ImageDraw.Draw(front).polygon(pt, fill=c)
    for img in (front, back):
        img.paste((50, 165, 85), (m + 672, m + 928, m + 1132, m + 1348))
        img.paste((240, 232, 210), (m + 282, m + 1522, m + 832, m + 1662))
    return front, back


@pytest.mark.parametrize("has_ai", [True, False])
@pytest.mark.parametrize("action", ["rotate_card", "swap_card", "device_read_rot90",
                                    "local_reader_rot90", "identify_library_rot90"])
def test_tampered_ai_and_measure_media_blocked_on_turn_swap_and_readers(tmp_path, has_ai, action):
    lib = tmp_path / "lib"
    _init_library(lib)
    identified = action in ("rotate_card", "swap_card")
    row = _measured_loose_row(lib, "Box1-0001", identified=identified, has_ai=has_ai, harsh_wear=True)
    app.write_catalogue(lib, [], [row])
    _tweak(lib / row["front_file"])
    before = _snapshot(lib)
    cur0 = app.read_catalogue(lib)[1]
    assert app_cards.intact_measure_media(lib, cur0[0]) is False
    assert evidence_checks.problem(lib, cur0, "Box1-0001", grading=True) == scan_backing.RECHECK

    if action == "identify_library_rot90":
        with pytest.raises(identify.IdentifyError):
            with patch.object(identify, "_identify_row", _fake_identify_row(rot=90)):
                identify.identify_library(lib, redo=True, workers=1, turn_images=True)
        cur1 = app.read_catalogue(lib)[1]
        assert cur1[0]["card_code"] == "" and cur1[0]["scan_grade"] == "5"
        assert evidence_checks.problem(lib, cur1, "Box1-0001", grading=True)
        return

    with closing(_open_app(lib)) as api:
        if action == "local_reader_rot90":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            st = api.state()
            item = next(i for i in st["identity_queue"]["items"] if i["card_id"] == "Box1-0001")
            assert item["can_read_local"] is False
            with pytest.raises(app.ApiError) as err:
                local_reader.start(
                    api, dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=item["version"])]),
                    st["home"]["source"]["key"], rescan=False)
            assert err.value.status == 409
        else:
            with pytest.raises(app.ApiError) as err:
                if action == "rotate_card":
                    api.rotate_card("Box1-0001", "front", 90)
                elif action == "swap_card":
                    api.swap_card("Box1-0001")
                else:
                    api.device_read_card(
                        "Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            assert err.value.status == 409
        assert _snapshot(lib) == before


@pytest.mark.parametrize("has_ai", [True, False])
@pytest.mark.parametrize("role,action", [
    ("peer", "decide_confirm"),
    ("peer", "device_read_card"),
    ("peer", "local_reader"),
    ("peer", "identify_library"),
    ("target", "local_reader_offer"),
    ("target", "device_read_card"),
    ("target", "stage_device_pair"),
    ("target", "read_missing"),
    ("target", "identify_library"),
])
def test_tampered_measure_media_peer_and_directed_target_blocked(tmp_path, has_ai, role, action):
    lib = tmp_path / "lib"
    _init_library(lib)
    bad = _measured_loose_row(lib, "Box1-0001", identified=True, has_ai=has_ai, harsh_wear=False)
    _tweak(lib / bad["front_file"])
    if role == "peer":
        subj = make_ind_row(lib, "Box1-0002", shade=18, read_by="")
        subj.update(year="", brand="", card_number="", player="", card_code="")
        bad.update(same_as="Box1-0002", duplicate=duplicates.RESCAN)
        rows, cid = [subj, bad], "Box1-0002"
    else:
        subj = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
        subj.update(year="", brand="", card_number="", player="", card_code="",
                    second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="Box1-0001",
                    rescan_code=CARD_CODE, rescan_stamp=bad["scanned_at"])
        rows, cid = [bad, subj], "Box1-0003"
    app.write_catalogue(lib, [], rows)
    before = _snapshot(lib)

    if action == "local_reader_offer":
        assert not local_reader._rescan_versions(lib, app.read_catalogue(lib)[1], {cid})
        return
    if action == "identify_library":
        with patch.object(identify, "_identify_row", _fake_identify_row(rot=0)):
            identify.identify_library(lib, redo=True, workers=1, turn_images=False)
        assert _by_id(lib)[cid]["card_code"] == ""
        return

    with closing(_open_app(lib)) as api:
        lk = dashboard.source(lib)["key"]
        if action == "local_reader":
            api.mac_reader = lib / "stub"
            api.mac_reader_only = True
            item = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == cid)
            assert item["can_read_local"] is False
            with pytest.raises(app.ApiError) as err:
                local_reader.start(
                    api, dict(batch="Box1", targets=[dict(card_id=cid, version=item["version"])]), lk, rescan=False)
            assert err.value.status == 409
        else:
            with pytest.raises(app.ApiError) as err:
                if action == "decide_confirm":
                    det = identity_review.detail(api, cid)
                    identity_review.decide(api, dict(action="confirm", card_id=cid, version=det["version"],
                                                     fields=CARD))
                elif action == "device_read_card":
                    api.device_read_card(cid, CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
                elif action == "stage_device_pair":
                    api.device_read_card(cid, _stage_body(lib, subj), library_key=lk)
                else:
                    api.mac_reader_only = False
                    api.reader_state = lambda refresh=False: {"reachable": True}
                    api.await_guide = lambda: None
                    api.start = lambda name, work, **kw: work(app.Job(name, False))
                    with patch.object(identify, "_identify_row", _fake_rm_reading):
                        identity_review.read_missing(api, {"card_id": cid})
            assert err.value.status == 409
        assert _snapshot(lib) == before


@pytest.mark.parametrize("has_ai", [True, False])
@pytest.mark.parametrize("legacy_seal", [False, True])
def test_intact_measure_media_positive_controls_still_rotate_and_read(tmp_path, has_ai, legacy_seal):
    lib = tmp_path / "lib"
    _init_library(lib)
    row = _measured_loose_row(lib, "Box1-0001", identified=False, has_ai=has_ai, harsh_wear=False,
                              legacy_seal=legacy_seal)
    app.write_catalogue(lib, [], [row])
    orig_front = (lib / row["front_file"]).read_bytes()
    with closing(_open_app(lib)) as api:
        api.device_read_card("Box1-0001", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
    saved = _by_id(lib)["Box1-0001"]
    assert saved["card_code"] == CARD_CODE
    assert (lib / row["front_file"]).read_bytes() != orig_front
    assert _kept_path(lib, row["front_file"]).read_bytes() == orig_front


@pytest.mark.parametrize("change", ["peer_face", "peer_kept", "peer_record", "target_kept",
                                    "add_peer", "unlink_peer", "unrelated"])
def test_bulk_local_reader_rejects_late_peer_and_kept_original_mutations(tmp_path, change):
    lib = tmp_path / "lib"
    _init_library(lib)
    a = make_ind_row(lib, "Box1-0001", shade=10, read_by="")
    a.update(year="", brand="", card_number="", player="", card_code="", note="")
    r = make_ind_row(lib, "Box1-0002", shade=15, same_as="Box1-0001", duplicate=duplicates.RESCAN, read_by="")
    r.update(year="", brand="", card_number="", player="", card_code="", note="")
    other = make_ind_row(lib, "Box1-0009", shade=28, read_by="")
    other.update(year="", brand="", card_number="", player="", card_code="", note="")
    if change == "target_kept":
        capture.keep_original(lib, a["front_file"])
    elif change == "peer_kept":
        capture.keep_original(lib, r["front_file"])
    elif change == "unrelated":
        capture.keep_original(lib, other["front_file"])
    app.write_catalogue(lib, [], [a, other] if change == "add_peer" else [a, r, other])

    with closing(_open_app(lib)) as api:
        api.mac_reader = lib / "stub"
        api.mac_reader_only = True
        api.start = lambda name, work, **kw: (work(j := app.Job(name, False)), j)[1]
        st = api.state()
        item = next(i for i in st["identity_queue"]["items"] if i["card_id"] == "Box1-0001")
        det = identity_review.detail(api, "Box1-0001")
        assert item["version"] == det["version"]
        assert item["can_read_local"] is True
        selected_ver = item["version"]

        if change == "peer_face":
            _tweak(lib / r["front_file"], delta=55)
        elif change == "peer_kept":
            _tweak(_kept_path(lib, r["front_file"]), delta=55)
        elif change == "target_kept":
            _tweak(_kept_path(lib, a["front_file"]), delta=55)
        elif change == "unrelated":
            _tweak(_kept_path(lib, other["front_file"]), delta=55)
        elif change == "peer_record":
            cols, cur = app.read_catalogue(lib)
            next(x for x in cur if x["card_id"] == "Box1-0002")["note"] = "late peer edit"
            app.write_catalogue(lib, cols, cur)
        elif change == "add_peer":
            cols, cur = app.read_catalogue(lib)
            cur.append(r)
            app.write_catalogue(lib, cols, cur)
        elif change == "unlink_peer":
            cols, cur = app.read_catalogue(lib)
            next(x for x in cur if x["card_id"] == "Box1-0002").update(same_as="", duplicate="")
            app.write_catalogue(lib, cols, cur)

        reads = []

        class Sess:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, f, b):
                reads.append("Box1-0001")
                return ("identify", dict(
                    reading=CARD | dict(team="", player_position="", read_by="Mac",
                                        identify_note="", evidence=PROOF_MATCH),
                    front_rotation=0, back_rotation=0, suggestions=[],
                ))

        body = dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=selected_ver)])
        if change == "unrelated":
            with patch.object(reader_pipe, "session", return_value=Sess()):
                job = local_reader.start(api, body, st["home"]["source"]["key"], rescan=False)
            assert job.card_ids == ["Box1-0001"] and reads == ["Box1-0001"]
        else:
            with pytest.raises(app.ApiError) as err:
                with patch.object(reader_pipe, "session", return_value=Sess()):
                    local_reader.start(api, body, st["home"]["source"]["key"], rescan=False)
            assert err.value.status == 409
            assert not reads and _by_id(lib)["Box1-0001"]["card_code"] == ""


def test_bulk_local_reader_rejects_measured_two_pass_late_peer_face_mutation(tmp_path):
    lib = tmp_path / "lib"
    _init_library(lib)
    l1, l2 = _plain_passes(lib, clipped=False)
    l1.update(card_id="Box1-0001", batch="Box1", status="ok", read_by="",
              year="", brand="", card_number="", player="", card_code="")
    l2.update(card_id="Box1-0002", batch="Box1", status="ok", read_by="",
              year="", brand="", card_number="", player="", card_code="",
              same_as="Box1-0001", duplicate=duplicates.RESCAN)
    app_cards.measure_centering(lib, [l1, l2], [l1, l2])
    orig_seal = l1[MEDIA]
    app.write_catalogue(lib, [], [l1, l2])

    with closing(_open_app(lib)) as api:
        api.mac_reader = lib / "stub"
        api.mac_reader_only = True
        st = api.state()
        item = next(i for i in st["identity_queue"]["items"] if i["card_id"] == "Box1-0001")
        _tweak(lib / l2["front_file"], delta=55)
        with pytest.raises(app.ApiError) as err:
            local_reader.start(
                api, dict(batch="Box1", targets=[dict(card_id="Box1-0001", version=item["version"])]),
                st["home"]["source"]["key"], rescan=False)
        assert err.value.status == 409
        cur = app.read_catalogue(lib)[1]
        assert cur[0][MEDIA] == orig_seal and cur[0]["card_code"] == ""


@pytest.mark.parametrize("order", [(132, 144), (144, 132)])
def test_two_incomplete_solo_seals_cannot_autosave_or_raise_stricter_pass(tmp_path, order):
    lib = tmp_path / "lib"
    (lib / "images/box").mkdir(parents=True)
    app.save_settings(lib, {"auto": False, "notify": False})
    rows = []
    for i, (cid, left) in enumerate(((OWNER, order[0]), (PEER, order[1])), 1):
        r = dict(card_id=cid, batch="Box1", status="ok", read_by="hand", dpi="600",
                 card_code=CODE, scanned_at=f"2026-01-0{i}", note=capture.NOTE_CUT_OFF, **FIELDS)
        front, back = _textured_pair(left, seed=10 + i)
        for side, img in (("front", front), ("back", back)):
            img = img.crop((0, 42, img.width, img.height)) if i == 1 else img.crop((0, 0, img.width, img.height - 42))
            scans.mark_edge(img, "top" if i == 1 else "bottom")
            name = f"images/box/{i}_{side}.jpg"
            img.save(lib / name, quality=95, dpi=(600, 600), comment=img.info.get("comment", b""))
            r[side + "_file"] = name
        app_cards.measure_centering(lib, [r], [r])
        rows.append(r)
    assert {rows[0]["scan_grade"], rows[1]["scan_grade"]} == {"7", "8"}
    rows[1].update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app.write_catalogue(lib, [], rows)
    before = app.read_catalogue(lib)[1]

    with closing(_open_app(lib)) as api:
        run = api.measure_card(OWNER)["measurement_run"]
        change = measurement_review._load(lib, run["id"])["changes"][0]
        assert run["protected"] == 1 and run["saved"] == run["pending"] == 0
        assert change["unverified_prior"] is True
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert err.value.status == 409
    assert app.read_catalogue(lib)[1] == before


@pytest.mark.parametrize("mode", ["archived_5to9_apply", "archived_peer5_autosave"])
def test_unsealed_archived_rescan_step_blank_note_cannot_raise_prior_limit(tmp_path, mode):
    lib = tmp_path / "lib"
    lib.mkdir(parents=True)
    app.save_settings(lib, {"auto": False, "notify": False})
    a1, a2 = _archived_group(lib, "", "front", False)
    a1.update(
        corners_seen="2", back_corners_seen="2",
        condition_grade="5" if mode == "archived_5to9_apply" else "9",
        scan_grade="5" if mode == "archived_5to9_apply" else "9",
        corner_wear="", border_marks="", condition_note="",
        centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
        feed_edge_ceilings="[]", measurement_media_sha256="", backing_assessment_sha256="",
        backing_sites="|".join(sorted(scan_backing.SITES)),
    )
    scan_backing.bind_assessment([a1], a1)
    a2.update(
        rescan_step="1",
        corners_seen="2" if mode == "archived_peer5_autosave" else "",
        back_corners_seen="2" if mode == "archived_peer5_autosave" else "",
        condition_grade="5" if mode == "archived_peer5_autosave" else "",
        scan_grade="5" if mode == "archived_peer5_autosave" else "",
        corner_wear="", border_marks="", condition_note="",
        measurement_media_sha256="", backing_assessment_sha256="",
        backing_sites="|".join(sorted(scan_backing.SITES)) if mode == "archived_peer5_autosave" else "",
    )
    if mode == "archived_peer5_autosave":
        scan_backing.bind_assessment([a2], a2)
    app.write_catalogue(lib, [], [a1, a2])
    before = app.read_catalogue(lib)[1]
    cid = a1["card_id"]

    with closing(_open_app(lib)) as api:
        run = api.measure_card(cid)["measurement_run"]
        change = measurement_review._load(lib, run["id"])["changes"][0]
        assert run["protected"] == 1 and run["saved"] == run["pending"] == 0
        assert change["unverified_prior"] is True
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[cid]))
        assert err.value.status == 409
    assert app.read_catalogue(lib)[1] == before


@pytest.mark.parametrize("broken_field", ["rescan_stamp", "rescan_code", "none"])
def test_device_read_card_rejects_empty_rescan_target_with_stamp_or_code(tmp_path, broken_field):
    lib = tmp_path / "lib"
    _init_library(lib)
    p = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    p.update(
        year="", brand="", card_number="", player="", card_code="", note="",
        second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="",
        rescan_code=CARD_CODE if broken_field == "rescan_code" else "",
        rescan_stamp="2026-01-01" if broken_field == "rescan_stamp" else "",
    )
    app.write_catalogue(lib, [], [p])
    before = _snapshot(lib)
    with closing(_open_app(lib)) as api:
        if broken_field == "none":
            api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            assert _by_id(lib)["Box1-0003"]["card_code"] == CARD_CODE
        else:
            with pytest.raises(app.ApiError) as err:
                api.device_read_card("Box1-0003", CARD | dict(read_by="Mac", front_rotation=90, evidence=PROOF_MATCH))
            assert err.value.status == 409
            assert _snapshot(lib) == before
