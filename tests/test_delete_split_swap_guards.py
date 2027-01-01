"""Focused regressions for F73 #1 and #2 delete, split, and swap protection and commit guards.

Verifies:
1. Deleting, splitting (single or bulk), relabeling, or swapping a protected or protected-reuse
   rescan withdraws stale/derived grades, AI estimates, and queue bindings on the surviving loose
   card (with live or deleted protected owners) without disturbing genuinely independent seals,
   manual holds, or tampered-file RECHECK holds.
2. Delete, split, and swap skip remeasuring already-disputed originals (keeping repair operations
   available without certifying disputed pairs) while guarding healthy surviving originals against
   late shared-file aliases, late page disputes, and late file/archive corruption before commit.

Runs strictly offline on synthetic fixtures with hardware, scanner, network, reader, and grader
calls fully stubbed.
"""

from __future__ import annotations

import hashlib
import shutil
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    grading_center,
    grading_plan,
    identify,
    identify_media,
    measurement_review,
    prices,
    protection,
    scan_backing,
)
from test_clipped_centering import _plain_passes
from test_disputed_manual_edits import OWNER as D_OWNER
from test_disputed_manual_edits import _measurable_owner
from test_independent_decisions import OWNER as I_OWNER
from test_independent_decisions import PEER as I_PEER
from test_independent_decisions import row as make_ind_row
from test_late_shared_ownership import _inject_alias, _make_library, _snapshot
from test_protection_activity_restore import _make_face, _open_app
from test_set_page_review import _by_id, _wait_preview


@pytest.fixture(autouse=True)
def _stub_external(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected hardware, scanner, network, reader, or grader call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _setup_protected_peer_group(
    lib: Path,
    *,
    peer_mode: str = "reused_live",
    merged_tips: bool = False,
    protected_owner_is_original: bool = False,
) -> tuple[dict, dict, dict | None]:
    """Create a loose card with stale legacy grade=9/AI=9 linked to a protected peer.

    ``_plain_passes`` images genuinely measure scan_grade=8, so retaining 9 proves
    a stale derived-grade leak.
    """
    lib.mkdir(parents=True, exist_ok=True)
    app.save_settings(lib, {"auto": False, "notify": False})
    owner = _plain_passes(lib, clipped=False)[0]
    owner.update(
        card_id="Box1-0001",
        batch="Box1",
        status="ok",
        year="1989",
        brand="TOPPS",
        card_number="1",
        player="PLAYER A",
        card_code="1989-TOPPS-1-PLAYERA",
        read_by="hand",
        own_grade="7",
        note="Keep collector note",
        price_product=prices.BY_HAND,
        price_ungraded="2.00",
        price_psa8="80.00",
        price_psa9="200.00",
        price_psa10="500.00",
        triage="submit",
        corners_seen="4",
        back_corners_seen="4",
        condition_grade="9",
        centering_left_right="50/50",
        centering_top_bottom="50/50",
        centering_worst="50",
        scan_grade="9",
        feed_edge_ceilings="[]",
        front_input_sha256="",
        back_input_sha256="",
        measurement_media_sha256="",
        backing_assessment_sha256="",
    )
    if merged_tips:
        owner[scan_backing.MERGED_TIPS] = "front top-left"
    else:
        grader.apply_grade_to_row(
            owner,
            dict(grade=9, expected_grade=9.0, probs={9: 1.0}, model="stub"),
            media=grader.pair_digest(lib, owner),
        )

    peer = dict(owner)
    grader.clear_grade_from_row(peer)
    peer.update(card_id="Box1-0002", same_as="Box1-0001", duplicate=duplicates.RESCAN, triage="", own_grade="", note="")
    (lib / "images/Box1").mkdir(parents=True, exist_ok=True)
    p_front = lib / "images/Box1/Box1-0002_front.jpg"
    p_back = lib / "images/Box1/Box1-0002_back.jpg"
    _make_face(77).save(p_front, dpi=(600, 600), quality=95)
    _make_face(78).save(p_back, dpi=(600, 600), quality=95)
    sha_fp = hashlib.sha256(p_front.read_bytes()).hexdigest()
    sha_bp = hashlib.sha256(p_back.read_bytes()).hexdigest()
    peer.update(
        front_file="images/Box1/Box1-0002_front.jpg",
        back_file="images/Box1/Box1-0002_back.jpg",
        front_input_sha256=sha_fp,
        back_input_sha256=sha_bp,
    )

    p3 = None
    if protected_owner_is_original:
        # Swap roles: Box1-0001 is MANUAL, Box1-0002 is the loose rescan holding stale grades.
        owner_front, owner_back = owner["front_file"], owner["back_file"]
        owner.update(
            protection=protection.MANUAL,
            front_file="images/Box1/Box1-0002_front.jpg",
            back_file="images/Box1/Box1-0002_back.jpg",
            front_input_sha256=sha_fp,
            back_input_sha256=sha_bp,
            triage="",
        )
        grader.clear_grade_from_row(owner)
        for col in app_cards.MEASURE_COLUMNS:
            owner[col] = ""
        peer.update(
            front_file=owner_front,
            back_file=owner_back,
            front_input_sha256="",
            back_input_sha256="",
            triage="submit",
            own_grade="7",
            note="Keep collector note",
        )
        grader.apply_grade_to_row(
            peer,
            dict(grade=9, expected_grade=9.0, probs={9: 1.0}, model="stub"),
            media=grader.pair_digest(lib, peer),
        )
        rows = [owner, peer]
    elif peer_mode == "manual":
        peer["protection"] = protection.MANUAL
        grader.clear_grade_from_row(peer)
        for col in app_cards.MEASURE_COLUMNS:
            peer[col] = ""
        rows = [owner, peer]
    else:
        p3 = dict(owner)
        p3.update(
            card_id="Box1-0003",
            same_as="",
            duplicate="",
            protection=protection.MANUAL,
            triage="",
            own_grade="",
            note="",
            year="1989",
            brand="TOPPS",
            card_number="2",
            player="PLAYER B",
            card_code="1989-TOPPS-2-PLAYERB",
        )
        grader.clear_grade_from_row(p3)
        for col in app_cards.MEASURE_COLUMNS:
            p3[col] = ""
        p3_front = lib / "images/Box1/Box1-0003_front.jpg"
        p3_back = lib / "images/Box1/Box1-0003_back.jpg"
        shutil.copy2(p_front, p3_front)
        _make_face(79).save(p3_back, dpi=(600, 600), quality=95)
        p3.update(
            front_file="images/Box1/Box1-0003_front.jpg",
            back_file="images/Box1/Box1-0003_back.jpg",
            front_input_sha256=sha_fp,
            back_input_sha256=hashlib.sha256(p3_back.read_bytes()).hexdigest(),
        )
        rows = [owner, peer, p3]

    app.write_catalogue(lib, [], rows)
    if peer_mode == "reused_deleted":
        with closing(_open_app(lib)) as api:
            api.delete_card("Box1-0003")
    return owner, peer, p3


# ===========================================================================
# F73 #1: Departing protected/reused peer withdraws derived grades on survivor
# ===========================================================================


@pytest.mark.parametrize(
    "scenario",
    [
        "live_owner_delete_card",
        "live_owner_delete_cards_bulk",
        "live_owner_delete_both_bulk",
        "deleted_owner_reopen_delete",
        "deleted_owner_reopen_split_update",
        "deleted_owner_reopen_split_clear",
        "deleted_owner_reopen_split_bulk",
        "deleted_owner_reopen_swap",
        "live_owner_swap",
        "merged_tips_delete_peer",
        "manual_peer_delete",
        "manual_peer_split_update",
        "manual_peer_split_bulk",
        "manual_peer_unprotect_and_split",
        "manual_peer_swap",
        "manual_peer_relabel_detach",
        "manual_owner_deleted_loose_rescan_survives",
    ],
)
def test_protected_peer_departure_withdraws_derived_legacy_grades_and_submission_value(tmp_path, scenario):
    lib = tmp_path / scenario
    if scenario == "manual_owner_deleted_loose_rescan_survives":
        _setup_protected_peer_group(lib, peer_mode="manual", protected_owner_is_original=True)
        survivor_id = "Box1-0002"
    elif scenario.startswith("manual_peer_"):
        _setup_protected_peer_group(lib, peer_mode="manual")
        survivor_id = "Box1-0001"
    elif scenario.startswith("deleted_owner_"):
        _setup_protected_peer_group(lib, peer_mode="reused_deleted")
        survivor_id = "Box1-0001"
    else:
        _setup_protected_peer_group(lib, peer_mode="reused_live", merged_tips=scenario == "merged_tips_delete_peer")
        survivor_id = "Box1-0001"

    with closing(_open_app(lib)) as api:
        if scenario in ("live_owner_delete_card", "deleted_owner_reopen_delete",
                        "merged_tips_delete_peer", "manual_peer_delete"):
            api.delete_card("Box1-0002")
        elif scenario == "live_owner_delete_cards_bulk":
            st = api.state()
            ver = next(c["edit_version"] for c in st["cards"] if c["card_id"] == "Box1-0002")
            api.delete_cards({
                "card_ids": ["Box1-0002"],
                "_versions": {"Box1-0002": ver},
                "library_key": st["home"]["source"]["key"],
            })
        elif scenario == "live_owner_delete_both_bulk":
            st = api.state()
            vers = {c["card_id"]: c["edit_version"] for c in st["cards"] if c["card_id"] in ("Box1-0002", "Box1-0003")}
            api.delete_cards({
                "card_ids": ["Box1-0002", "Box1-0003"],
                "_versions": vers,
                "library_key": st["home"]["source"]["key"],
            })
        elif scenario in ("deleted_owner_reopen_split_update", "manual_peer_split_update"):
            api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        elif scenario == "deleted_owner_reopen_split_clear":
            api.update_card("Box1-0002", {"duplicate": ""})
        elif scenario in ("deleted_owner_reopen_split_bulk", "manual_peer_split_bulk"):
            api.decide_duplicates({"card_ids": ["Box1-0002"], "duplicate": duplicates.COPY})
        elif scenario == "manual_peer_unprotect_and_split":
            api.update_card("Box1-0002", {"protection": "", "duplicate": duplicates.COPY})
        elif scenario in ("deleted_owner_reopen_swap", "live_owner_swap", "manual_peer_swap"):
            api.swap_card("Box1-0002")
        elif scenario == "manual_peer_relabel_detach":
            api.update_card("Box1-0002", {"player": "OTHER PLAYER"})
        elif scenario == "manual_owner_deleted_loose_rescan_survives":
            api.delete_card("Box1-0001")
        else:
            raise AssertionError(f"Unhandled scenario: {scenario}")

    # Reopen fresh CardApp to prove persistence across restart.
    with closing(_open_app(lib)) as api:
        saved = _by_id(lib)[survivor_id]
        state = api.state()
        view = next(c for c in state["cards"] if c["card_id"] == survivor_id)

        assert view["scan_grade"] == "8"
        assert view["ai_grade"] == ""
        assert saved["scan_grade"] == "8"
        assert not any(saved.get(col) for col in grader.AI_GRADE_COLUMNS)
        assert not saved.get(scan_backing.MERGED_TIPS)
        assert saved.get(scan_backing.MEASURE_MEDIA) and "|" not in saved[scan_backing.MEASURE_MEDIA]
        assert state["submission"]["net"] == "-25.00"
        # Collector metadata stays intact.
        assert saved["own_grade"] == "7"
        assert saved["note"] == "Keep collector note"
        assert saved["price_ungraded"] == "2.00"

        if scenario != "merged_tips_delete_peer":
            api.set_triage({"card_ids": [survivor_id], "triage": ""})
            lk = dashboard.source(lib)["key"]
            plan = grading_center.update(api, {"action": "open", "library_key": lk})
            plan = grading_center.update(api, dict(
                action="inspect", library_key=lk, version=plan["version"], card_id=survivor_id,
                checks=dict.fromkeys(grading_plan.CHECKS, "ok"), note="ok",
            ))
            plan = grading_center.update(api, dict(
                action="costs", library_key=lk, version=plan["version"], budget=50000, shipping=0, insurance=0,
            ))
            item = next(i for i in plan["items"] if i["card_id"] == survivor_id)
            assert item["group"] != "ready"
            assert item["gain"] is None
            assert survivor_id not in plan["plan"]["proposed"]


@pytest.mark.parametrize("action", ["delete", "split_update", "split_bulk", "swap"])
def test_protected_peer_departure_preserves_independent_seal_and_ai_grade(tmp_path, action):
    lib = tmp_path / action
    lib.mkdir()
    app.save_settings(lib, {"auto": False, "notify": False})
    owner = _plain_passes(lib, clipped=False)[0]
    owner.update(
        card_id="Box1-0001", batch="Box1", status="ok",
        year="1989", brand="TOPPS", card_number="1", player="PLAYER A",
        card_code="1989-TOPPS-1-PLAYERA", read_by="hand",
    )
    app_cards.measure_centering(lib, [owner], [owner])
    sg = int(owner["scan_grade"])
    assert sg == 8 and owner[scan_backing.MEASURE_MEDIA]
    grader.apply_grade_to_row(
        owner, dict(grade=sg, expected_grade=float(sg), probs={sg: 1.0}, model="stub"),
        media=grader.pair_digest(lib, owner),
    )
    peer = dict(owner)
    peer.update(card_id="Box1-0002", same_as="Box1-0001", duplicate=duplicates.RESCAN, protection=protection.MANUAL)
    grader.clear_grade_from_row(peer)
    for col in app_cards.MEASURE_COLUMNS:
        peer[col] = ""
    (lib / "images/Box1").mkdir(parents=True, exist_ok=True)
    _make_face(77).save(lib / "images/Box1/Box1-0002_front.jpg", dpi=(600, 600), quality=95)
    _make_face(78).save(lib / "images/Box1/Box1-0002_back.jpg", dpi=(600, 600), quality=95)
    peer.update(front_file="images/Box1/Box1-0002_front.jpg", back_file="images/Box1/Box1-0002_back.jpg")
    app.write_catalogue(lib, [], [owner, peer])

    before_seal = owner[scan_backing.MEASURE_MEDIA]
    with closing(_open_app(lib)) as api:
        if action == "delete":
            api.delete_card("Box1-0002")
        elif action == "split_update":
            api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        elif action == "split_bulk":
            api.decide_duplicates({"card_ids": ["Box1-0002"], "duplicate": duplicates.COPY})
        else:
            api.swap_card("Box1-0002")

    saved = _by_id(lib)["Box1-0001"]
    assert saved[scan_backing.MEASURE_MEDIA] == before_seal
    assert saved["scan_grade"] == "8" and saved["ai_grade"] == "8"


@pytest.mark.parametrize("action", ["delete", "split_update", "split_bulk"])
def test_protected_peer_departure_preserves_independent_manual_hold_and_clears_stale_group_hold(tmp_path, action):
    # Part 1: Independent manual hold on [I_OWNER] alone stays active when MANUAL peer departs.
    lib_ind = tmp_path / f"ind_{action}"
    lib_ind.mkdir()
    owner = make_ind_row(lib_ind, I_OWNER, front_clip="bottom", note=capture.NOTE_CUT_OFF, read_by="hand")
    owner.update(
        price_product=prices.BY_HAND, price_ungraded="2.00", price_psa9="200.00", triage="submit",
        corners_seen="4", back_corners_seen="4", scan_grade="9", condition_grade="9",
        centering_worst="52", centering_left_right="52/48", centering_top_bottom="51/49",
        feed_edge_ceilings="[]",
    )
    app.write_catalogue(lib_ind, [], [owner])
    reason = dict(
        stamp=owner["scanned_at"], manual=True, priority=0, pulled=True, personal=True,
        reason="Check this corner.", locations=["front top-left corner"], revision="",
    )
    catalogue.commit_review(lib_ind, lambda db: measurement_review.save_record(db, I_OWNER, reason))
    with closing(_open_app(lib_ind)) as api:
        with patch.object(app, "measured_row", return_value={scan_backing.COLUMN: "alignment"}):
            run = _wait_preview(api, scope="card", card_id=I_OWNER)
        assert run["protected"] == 1
        cols, rows = app.read_catalogue(lib_ind)
        peer = make_ind_row(
            lib_ind, I_PEER, shade=10, same_as=I_OWNER, duplicate=duplicates.RESCAN,
            protection=protection.MANUAL, read_by="hand",
        )
        app.write_catalogue(lib_ind, cols, [*rows, peer])
        if action == "delete":
            api.delete_card(I_PEER)
        elif action == "split_update":
            api.update_card(I_PEER, {"duplicate": duplicates.COPY})
        else:
            api.decide_duplicates({"card_ids": [I_PEER], "duplicate": duplicates.COPY})
    with closing(_open_app(lib_ind)) as api:
        st = api.state()
        card = next(c for c in st["cards"] if c["card_id"] == I_OWNER)
        assert card["scan_grade"] == "" and card["measurement_hold"] == "yes"
        assert st["submission"]["net"] == "-25.00"

    # Part 2: Stale manual hold referencing the departed protected peer strips derived fields
    # while keeping the collector's pull note.
    lib_stale = tmp_path / f"stale_{action}"
    _setup_protected_peer_group(lib_stale, peer_mode="manual")
    o_row = _by_id(lib_stale)["Box1-0001"]
    stale_rec = {
        "stamp": o_row["scanned_at"], "manual": True, "pulled": True, "personal": True,
        "reason": "Keep manual pull note", "locations": ["front top-left corner"],
        "grading_hold": True, "hold_run": "run-old", "group": ["Box1-0001", "Box1-0002"],
    }
    catalogue.commit_review(lib_stale, lambda db: measurement_review.save_record(db, "Box1-0001", stale_rec))
    with closing(_open_app(lib_stale)) as api:
        if action == "delete":
            api.delete_card("Box1-0002")
        elif action == "split_update":
            api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        else:
            api.decide_duplicates({"card_ids": ["Box1-0002"], "duplicate": duplicates.COPY})
    rec_after = measurement_review.queue_records(lib_stale)["Box1-0001"]
    assert rec_after["manual"] is True and rec_after["pulled"] is True
    assert rec_after["reason"] == "Keep manual pull note"
    assert "grading_hold" not in rec_after and "hold_run" not in rec_after and "group" not in rec_after


@pytest.mark.parametrize("action", ["delete", "split_update", "split_bulk", "swap"])
@pytest.mark.parametrize("copy_seal", [True, False])
def test_protected_peer_departure_does_not_reaffirm_tampered_independently_sealed_owner(tmp_path, action, copy_seal):
    lib = tmp_path / action
    lib.mkdir()
    app.save_settings(lib, {"auto": False, "notify": False})
    owner = _plain_passes(lib, clipped=False)[0]
    owner.update(
        card_id="Box1-0001", batch="Box1", status="ok", read_by="hand",
        year="1989", brand="TOPPS", card_number="1", player="PLAYER A", card_code="1989 TOPPS #1 PLAYER A",
    )
    peer = make_ind_row(
        lib, "Box1-0002", shade=10, same_as="Box1-0001", duplicate=duplicates.RESCAN,
        protection=protection.MANUAL, read_by="hand",
    )
    app.write_catalogue(lib, [], [owner, peer])
    with closing(_open_app(lib)) as api:
        assert api.measure_card("Box1-0001")["measurement_run"]["saved"] == 1
        before_seal = _by_id(lib)["Box1-0001"][scan_backing.MEASURE_MEDIA]
        assert before_seal and "|" not in before_seal
        if copy_seal:
            cols, rows = app.read_catalogue(lib)
            next(r for r in rows if r["card_id"] == peer["card_id"])[scan_backing.MEASURE_MEDIA] = before_seal
            app.write_catalogue(lib, cols, rows)
        # Tamper owner's working JPEG on disk with a different valid image.
        _make_face(91).save(lib / owner["front_file"], dpi=(600, 600), quality=95)
        if action == "delete":
            api.delete_card("Box1-0002")
        elif action == "swap":
            if copy_seal:
                with pytest.raises(app.ApiError) as err:
                    api.swap_card("Box1-0002")
                assert err.value.status == 409
            else:
                api.swap_card("Box1-0002")
        elif action == "split_update":
            api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        else:
            api.decide_duplicates({"card_ids": ["Box1-0002"], "duplicate": duplicates.COPY})
    after_rows = app.read_catalogue(lib)[1]
    after_owner = _by_id(lib)["Box1-0001"]
    assert after_owner[scan_backing.MEASURE_MEDIA] == before_seal
    assert evidence_checks.holds(lib, after_rows, grading=True)["Box1-0001"] == scan_backing.RECHECK


def test_three_card_group_preserves_valid_two_pass_seal_and_withdraws_legacy_derived(tmp_path):
    # Subcase A: 2-pass sealed [owner, peer1] is preserved when MANUAL peer2 is deleted.
    lib_keep = tmp_path / "keep_two_pass"
    lib_keep.mkdir()
    app.save_settings(lib_keep, {"auto": False, "notify": False})
    p1, p2 = _plain_passes(lib_keep, clipped=False)
    p1.update(card_id="Box1-0001", batch="Box1", status="ok", read_by="hand",
              year="1989", brand="TOPPS", card_number="1", player="PLAYER A", card_code="1989 TOPPS #1 PLAYER A")
    p2.update(card_id="Box1-0002", batch="Box1", status="ok", read_by="hand",
              same_as="Box1-0001", duplicate=duplicates.RESCAN,
              year="1989", brand="TOPPS", card_number="1", player="PLAYER A", card_code="1989 TOPPS #1 PLAYER A")
    p3 = make_ind_row(lib_keep, "Box1-0003", shade=10, same_as="Box1-0001", duplicate=duplicates.RESCAN,
                      protection=protection.MANUAL, read_by="hand")
    app.write_catalogue(lib_keep, [], [p1, p2, p3])
    with closing(_open_app(lib_keep)) as api:
        assert api.measure_card("Box1-0001")["measurement_run"]["saved"] == 1
        before_by_id = _by_id(lib_keep)
        seal_1 = before_by_id["Box1-0001"][scan_backing.MEASURE_MEDIA]
        assert seal_1 and seal_1.count("|") == 1
        api.delete_card("Box1-0003")
        after_by_id = _by_id(lib_keep)
        assert after_by_id["Box1-0001"][scan_backing.MEASURE_MEDIA] == seal_1
        assert after_by_id["Box1-0002"][scan_backing.MEASURE_MEDIA] == seal_1

    # Subcase B: Loose peer1 holding unsealed legacy grade=9/AI=9 split off [owner, peer1, MANUAL peer2]
    # has its derived grades withdrawn.
    lib_split = tmp_path / "split_loose_from_manual_group"
    lib_split.mkdir()
    app.save_settings(lib_split, {"auto": False, "notify": False})
    o1, o2 = _plain_passes(lib_split, clipped=False)
    for row_i, cid in ((o1, "Box1-0001"), (o2, "Box1-0002")):
        row_i.update(
            card_id=cid, batch="Box1", status="ok", read_by="hand",
            year="1989", brand="TOPPS", card_number="1", player="PLAYER A", card_code="1989 TOPPS #1 PLAYER A",
            corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9",
            centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
            feed_edge_ceilings="[]", measurement_media_sha256="", backing_assessment_sha256="",
        )
        grader.apply_grade_to_row(
            row_i, dict(grade=9, expected_grade=9.0, probs={9: 1.0}, model="stub"),
            media=grader.pair_digest(lib_split, row_i),
        )
    o2.update(same_as="Box1-0001", duplicate=duplicates.RESCAN)
    # Use matching artwork on MANUAL o3 so check_separate does not pair-flag o2,
    # proving derived_peers withdraws o2's stale 9/AI=9 and remeasures cleanly to 8.
    o3 = dict(o2)
    o3.update(card_id="Box1-0003", protection=protection.MANUAL)
    grader.clear_grade_from_row(o3)
    for col in app_cards.MEASURE_COLUMNS:
        o3[col] = ""
    (lib_split / "images/Box1").mkdir(parents=True, exist_ok=True)
    for side in ("front", "back"):
        dst = f"images/Box1/Box1-0003_{side}.jpg"
        shutil.copy2(lib_split / o2[side + "_file"], lib_split / dst)
        o3[side + "_file"] = dst
    app.write_catalogue(lib_split, [], [o1, o2, o3])
    with closing(_open_app(lib_split)) as api:
        api.update_card("Box1-0002", {"duplicate": duplicates.COPY})
        after_o2 = _by_id(lib_split)["Box1-0002"]
        assert after_o2["scan_grade"] == "8" and after_o2["ai_grade"] == ""


# ===========================================================================
# F73 #2: Delete, split, and swap commit guards & already-disputed repairs
# ===========================================================================


@pytest.mark.parametrize("had_stale_joint", [False, True])
def test_delete_rescan_of_already_disputed_original_succeeds_without_remeasuring(tmp_path, had_stale_joint):
    lib = tmp_path / f"disputed_{had_stale_joint}"
    lib.mkdir()
    _measurable_owner(lib, delayed=False)
    cols, rows = app.read_catalogue(lib)
    owner = next(r for r in rows if r["card_id"] == D_OWNER)
    owner["own_grade"] = "7"
    if had_stale_joint:
        owner.update(corners_seen="4", back_corners_seen="4", scan_grade="9", condition_grade="9")
    rescan = dict(owner)
    rescan.update(card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER, own_grade="")
    for side in ("front", "back"):
        dst = f"images/{rescan['batch']}/Box1-0099_{side}.jpg"
        (lib / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(lib / owner[side + "_file"], lib / dst)
        rescan[side + "_file"] = dst
    rows.append(rescan)
    app.write_catalogue(lib, cols, rows)
    assert D_OWNER in identify_media.disputed_pages(lib, app.read_catalogue(lib)[1])

    with closing(_open_app(lib)) as api:
        api.delete_card("Box1-0099")
        after = _by_id(lib)[D_OWNER]
        assert "Box1-0099" not in _by_id(lib)
        assert after["corners_seen"] == ""
        assert after["scan_grade"] == ""
        assert not after.get(scan_backing.MEASURE_MEDIA)
        assert not any(after.get(k) for k in grader.AI_GRADE_COLUMNS)
        assert after["own_grade"] == "7"


@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("attack", ["hardlink", "symlink", "disputed", "corrupt", "truncated", "deleted_file"])
def test_delete_rescan_rolls_back_on_late_shared_disputed_or_corrupt_original(tmp_path, monkeypatch, bulk, attack):
    lib = tmp_path / f"{bulk}_{attack}"
    lib.mkdir()
    if attack == "disputed":
        path_d, payload_d = _measurable_owner(lib, delayed=True)
        cols, rows = app.read_catalogue(lib)
        orig = next(r for r in rows if r["card_id"] == D_OWNER)
        resc = dict(orig)
        resc.update(card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER)
        for side in ("front", "back"):
            dst = f"images/{resc['batch']}/Box1-0099_{side}.jpg"
            (lib / dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lib / orig[side + "_file"], lib / dst)
            resc[side + "_file"] = dst
        rows.append(resc)
        app.write_catalogue(lib, cols, rows)
        root = lib
    else:
        root, rows = _make_library(lib, monkeypatch)
        orig, resc, byst = rows[:3]
        resc.update(duplicate=duplicates.RESCAN, same_as=orig["card_id"])
        app.write_catalogue(root, [], rows)

    before = _snapshot(root)
    resc_front_bytes = (root / resc["front_file"]).read_bytes()
    resc_back_bytes = (root / resc["back_file"]).read_bytes()
    orig_event = activity._event
    fired = []

    def inject(*args, **kwargs):
        orig_event(*args, **kwargs)
        if not fired:
            fired.append(True)
            if attack in ("hardlink", "symlink"):
                _inject_alias(root, orig["front_file"], byst["back_file"], attack)
            elif attack == "disputed":
                path_d.write_bytes(payload_d)
            elif attack == "corrupt":
                (root / orig["front_file"]).write_bytes(b"corrupt")
            elif attack == "truncated":
                raw = (root / orig["front_file"]).read_bytes()
                (root / orig["front_file"]).write_bytes(raw[: len(raw) // 2])
            elif attack == "deleted_file":
                (root / orig["front_file"]).unlink()

    monkeypatch.setattr(activity, "_event", inject)
    with closing(_open_app(root)) as api:
        with pytest.raises(app.ApiError) as caught:
            if bulk:
                st = api.state()
                ver = next(c["edit_version"] for c in st["cards"] if c["card_id"] == resc["card_id"])
                api.delete_cards({
                    "card_ids": [resc["card_id"]],
                    "_versions": {resc["card_id"]: ver},
                    "library_key": st["home"]["source"]["key"],
                })
            else:
                api.delete_card(resc["card_id"])
        assert fired and caught.value.status == 409

    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    assert _snapshot(root)[:4] == before[:4]
    # Deleted rescan's unlinked files must be restored byte-for-byte on rollback.
    assert (root / resc["front_file"]).read_bytes() == resc_front_bytes
    assert (root / resc["back_file"]).read_bytes() == resc_back_bytes


def test_delete_rescan_keeps_legitimate_repairs_available_for_already_shared_or_missing_original(tmp_path, monkeypatch):
    # 1. Original already shared with a surviving bystander -> deleting rescan still succeeds.
    root1, rows1 = _make_library(tmp_path / "already_shared", monkeypatch)
    orig1, resc1, byst1 = rows1[:3]
    resc1.update(duplicate=duplicates.RESCAN, same_as=orig1["card_id"])
    byst1["back_file"] = "./" + orig1["front_file"]
    app.write_catalogue(root1, [], rows1)
    with closing(_open_app(root1)) as api:
        api.delete_card(resc1["card_id"])
    assert resc1["card_id"] not in _by_id(root1)

    # 2. Original already missing its working front file -> deleting rescan still succeeds.
    root2, rows2 = _make_library(tmp_path / "already_missing", monkeypatch)
    orig2, resc2 = rows2[:2]
    resc2.update(duplicate=duplicates.RESCAN, same_as=orig2["card_id"])
    app.write_catalogue(root2, [], rows2)
    (root2 / orig2["front_file"]).unlink()
    with closing(_open_app(root2)) as api:
        api.delete_card(resc2["card_id"])
    assert resc2["card_id"] not in _by_id(root2)


@pytest.mark.parametrize("bulk", [False, True])
def test_split_of_already_disputed_original_succeeds_without_remeasuring_and_guards_late_corruption(
    tmp_path, monkeypatch, bulk,
):
    # 1. Already-disputed original -> split succeeds without certifying disputed original.
    lib1 = tmp_path / f"split_already_disputed_{bulk}"
    lib1.mkdir()
    _measurable_owner(lib1, delayed=False)
    cols, rows = app.read_catalogue(lib1)
    owner = next(r for r in rows if r["card_id"] == D_OWNER)
    rescan = dict(owner)
    rescan.update(card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER)
    for side in ("front", "back"):
        dst = f"images/{rescan['batch']}/Box1-0099_{side}.jpg"
        (lib1 / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(lib1 / owner[side + "_file"], lib1 / dst)
        rescan[side + "_file"] = dst
    rows.append(rescan)
    app.write_catalogue(lib1, cols, rows)
    with closing(_open_app(lib1)) as api:
        if bulk:
            assert api.decide_duplicates({"card_ids": ["Box1-0099"], "duplicate": duplicates.COPY})["changed"] == 1
        else:
            assert api.update_card("Box1-0099", {"duplicate": duplicates.COPY})["duplicate"] == duplicates.COPY
        after = _by_id(lib1)[D_OWNER]
        assert after["corners_seen"] == "" and after["scan_grade"] == "" and not after.get(scan_backing.MEASURE_MEDIA)

    # 2. Healthy original turning late-disputed or late-corrupt before split commit -> 409 rollback.
    for attack in ("disputed", "corrupt"):
        lib2 = tmp_path / f"split_late_{attack}_{bulk}"
        lib2.mkdir()
        path_d, payload_d = _measurable_owner(lib2, delayed=True)
        cols2, rows2 = app.read_catalogue(lib2)
        owner2 = next(r for r in rows2 if r["card_id"] == D_OWNER)
        rescan2 = dict(owner2)
        rescan2.update(card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER)
        for side in ("front", "back"):
            dst = f"images/{rescan2['batch']}/Box1-0099_{side}.jpg"
            (lib2 / dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lib2 / owner2[side + "_file"], lib2 / dst)
            rescan2[side + "_file"] = dst
        rows2.append(rescan2)
        app.write_catalogue(lib2, cols2, rows2)
        before2 = _snapshot(lib2)
        orig_event = activity._event
        fired = []

        def inject(
            *args,
            _orig_event=orig_event,
            _fired=fired,
            _attack=attack,
            _path=path_d,
            _payload=payload_d,
            _lib=lib2,
            _owner=owner2,
            **kwargs,
        ):
            _orig_event(*args, **kwargs)
            if not _fired:
                _fired.append(True)
                if _attack == "disputed":
                    _path.write_bytes(_payload)
                else:
                    (_lib / _owner["front_file"]).write_bytes(b"corrupt")

        with monkeypatch.context() as mp:
            mp.setattr(activity, "_event", inject)
            with closing(_open_app(lib2)) as api:
                with pytest.raises(app.ApiError) as caught:
                    if bulk:
                        api.decide_duplicates({"card_ids": ["Box1-0099"], "duplicate": duplicates.COPY})
                    else:
                        api.update_card("Box1-0099", {"duplicate": duplicates.COPY})
                assert fired and caught.value.status == 409
        assert _snapshot(lib2)[:4] == before2[:4]


@pytest.mark.parametrize("kind", ["pair_flagged", "manual_protected", "protected_reuse"])
@pytest.mark.parametrize("attack", ["hardlink", "symlink", "corrupt", "none"])
def test_swap_card_of_held_rescan_keeps_original_in_guards_and_allows_clean_swap(tmp_path, monkeypatch, kind, attack):
    root, rows = _make_library(tmp_path / f"{kind}_{attack}", monkeypatch)
    orig, resc, byst, fourth = rows
    resc.update(duplicate=duplicates.RESCAN, same_as=orig["card_id"])
    if kind == "pair_flagged":
        resc["capture_checks"] = '[{"code":"pair","side":""}]'
    elif kind == "manual_protected":
        resc["protection"] = protection.MANUAL
    else:
        # Unmarked protected reuse matching live MANUAL fourth.
        shutil.copy2(root / resc["front_file"], root / fourth["front_file"])
        sha = hashlib.sha256((root / resc["front_file"]).read_bytes()).hexdigest()
        resc["front_input_sha256"] = sha
        fourth["front_input_sha256"] = sha
        fourth["protection"] = protection.MANUAL
    app.write_catalogue(root, [], rows)

    before = _snapshot(root)
    orig_event = activity._event
    fired = []

    def inject(*args, **kwargs):
        orig_event(*args, **kwargs)
        if not fired and attack != "none":
            fired.append(True)
            if attack in ("hardlink", "symlink"):
                _inject_alias(root, orig["front_file"], byst["back_file"], attack)
            elif attack == "corrupt":
                (root / orig["front_file"]).write_bytes(b"corrupt")

    monkeypatch.setattr(activity, "_event", inject)
    with closing(_open_app(root)) as api:
        if attack == "none":
            res = api.swap_card(resc["card_id"])
            assert res["activity_id"]
            assert _by_id(root)[resc["card_id"]]["same_as"] == ""
            return
        with pytest.raises(app.ApiError) as caught:
            api.swap_card(resc["card_id"])
        assert fired and caught.value.status == 409

    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")
    assert _snapshot(root)[:4] == before[:4]
    assert (root / resc["front_file"]).read_bytes() == before[4][Path(resc["front_file"])]
    assert (root / resc["back_file"]).read_bytes() == before[4][Path(resc["back_file"])]


def test_swap_card_of_held_rescan_rolls_back_on_late_disputed_original_and_allows_already_disputed_original(
    tmp_path, monkeypatch,
):
    # 1. Healthy original turning late-disputed during swap_card(pair_flagged rescan) -> 409 rollback.
    lib1 = tmp_path / "swap_late_disputed"
    lib1.mkdir()
    path1, payload1 = _measurable_owner(lib1, delayed=True)
    cols1, rows1 = app.read_catalogue(lib1)
    owner1 = next(r for r in rows1 if r["card_id"] == D_OWNER)
    rescan1 = dict(owner1)
    rescan1.update(
        card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER,
        capture_checks='[{"code":"pair","side":""}]',
    )
    for side in ("front", "back"):
        dst = f"images/{rescan1['batch']}/Box1-0099_{side}.jpg"
        (lib1 / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(lib1 / owner1[side + "_file"], lib1 / dst)
        rescan1[side + "_file"] = dst
    rows1.append(rescan1)
    app.write_catalogue(lib1, cols1, rows1)
    before1 = _snapshot(lib1)
    orig_event = activity._event
    fired = []

    def inject(*args, **kwargs):
        orig_event(*args, **kwargs)
        if not fired:
            fired.append(True)
            path1.write_bytes(payload1)

    with monkeypatch.context() as mp:
        mp.setattr(activity, "_event", inject)
        with closing(_open_app(lib1)) as api:
            with pytest.raises(app.ApiError) as caught:
                api.swap_card("Box1-0099")
            assert fired and caught.value.status == 409
    assert _snapshot(lib1)[:4] == before1[:4]

    # 2. Already-disputed original -> swap_card(rescan) succeeds without remeasuring disputed original.
    lib2 = tmp_path / "swap_already_disputed"
    lib2.mkdir()
    _measurable_owner(lib2, delayed=False)
    cols2, rows2 = app.read_catalogue(lib2)
    owner2 = next(r for r in rows2 if r["card_id"] == D_OWNER)
    rescan2 = dict(owner2)
    rescan2.update(card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER)
    for side in ("front", "back"):
        dst = f"images/{rescan2['batch']}/Box1-0099_{side}.jpg"
        (lib2 / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(lib2 / owner2[side + "_file"], lib2 / dst)
        rescan2[side + "_file"] = dst
    rows2.append(rescan2)
    app.write_catalogue(lib2, cols2, rows2)
    with closing(_open_app(lib2)) as api:
        assert api.swap_card("Box1-0099")["activity_id"]
        after_o = _by_id(lib2)[D_OWNER]
        assert after_o["corners_seen"] == "" and after_o["scan_grade"] == ""
        assert not after_o.get(scan_backing.MEASURE_MEDIA)


@pytest.mark.parametrize("attack", ["hardlink", "disputed", "corrupt"])
def test_delete_pair_flagged_rescan_still_guards_healthy_original_at_commit(tmp_path, monkeypatch, attack):
    lib = tmp_path / f"del_pf_{attack}"
    lib.mkdir()
    if attack == "disputed":
        path_d, payload_d = _measurable_owner(lib, delayed=True)
        cols, rows = app.read_catalogue(lib)
        orig = next(r for r in rows if r["card_id"] == D_OWNER)
        resc = dict(orig)
        resc.update(
            card_id="Box1-0099", position="99", duplicate=duplicates.RESCAN, same_as=D_OWNER,
            capture_checks='[{"code":"pair","side":""}]',
        )
        for side in ("front", "back"):
            dst = f"images/{resc['batch']}/Box1-0099_{side}.jpg"
            (lib / dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lib / orig[side + "_file"], lib / dst)
            resc[side + "_file"] = dst
        rows.append(resc)
        app.write_catalogue(lib, cols, rows)
        root = lib
    else:
        root, rows = _make_library(lib, monkeypatch)
        orig, resc, byst = rows[:3]
        resc.update(duplicate=duplicates.RESCAN, same_as=orig["card_id"], capture_checks='[{"code":"pair","side":""}]')
        app.write_catalogue(root, [], rows)

    before = _snapshot(root)
    resc_front_bytes = (root / resc["front_file"]).read_bytes()
    orig_event = activity._event
    fired = []

    def inject(*args, **kwargs):
        orig_event(*args, **kwargs)
        if not fired:
            fired.append(True)
            if attack == "hardlink":
                _inject_alias(root, orig["front_file"], byst["back_file"], "hardlink")
            elif attack == "disputed":
                path_d.write_bytes(payload_d)
            else:
                (root / orig["front_file"]).write_bytes(b"corrupt")

    monkeypatch.setattr(activity, "_event", inject)
    with closing(_open_app(root)) as api:
        with pytest.raises(app.ApiError) as caught:
            api.delete_card(resc["card_id"])
        assert fired and caught.value.status == 409

    assert _snapshot(root)[:4] == before[:4]
    assert (root / resc["front_file"]).read_bytes() == resc_front_bytes


def test_delete_rescan_sharing_front_with_different_back_does_not_remeasure_owner(tmp_path):
    lib = tmp_path / "direct_dispute_delete"
    lib.mkdir()
    app.save_settings(lib, {"auto": False, "notify": False})
    owner = _plain_passes(lib, clipped=False)[0]
    owner.update(
        card_id="Box1-0001", batch="Box1", status="ok", read_by="hand",
        year="1989", brand="TOPPS", card_number="1", player="PLAYER A", card_code="1989-TOPPS-1-PLAYERA",
    )
    owner.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
    (lib / "originals/Box1").mkdir(parents=True, exist_ok=True)
    # Give owner and peer archived originals with identical front and different backs (direct page dispute).
    o_front = lib / owner["front_file"]
    o_back = lib / owner["back_file"]
    shutil.copy2(o_front, lib / "originals/Box1/Box1-0001_source_1.jpg")
    shutil.copy2(o_back, lib / "originals/Box1/Box1-0001_source_2.jpg")
    sha_f = hashlib.sha256(o_front.read_bytes()).hexdigest()
    sha_ob = hashlib.sha256(o_back.read_bytes()).hexdigest()
    owner.update(
        folder_originals="yes", scan_pairing="named",
        front_original="originals/Box1/Box1-0001_source_1.jpg",
        back_original="originals/Box1/Box1-0001_source_2.jpg",
        front_input_sha256=sha_f, back_input_sha256=sha_ob,
        front_crop_sha256=sha_f, back_crop_sha256=sha_ob,
    )
    peer = dict(owner)
    (lib / "images/Box1").mkdir(parents=True, exist_ok=True)
    p_front = lib / "images/Box1/Box1-0002_front.jpg"
    p_back = lib / "images/Box1/Box1-0002_back.jpg"
    shutil.copy2(o_front, p_front)
    _make_face(88).save(p_back, dpi=(600, 600), quality=95)
    shutil.copy2(p_front, lib / "originals/Box1/Box1-0002_source_1.jpg")
    shutil.copy2(p_back, lib / "originals/Box1/Box1-0002_source_2.jpg")
    sha_pb = hashlib.sha256(p_back.read_bytes()).hexdigest()
    peer.update(
        card_id="Box1-0002", same_as="Box1-0001", duplicate=duplicates.RESCAN,
        front_file="images/Box1/Box1-0002_front.jpg", back_file="images/Box1/Box1-0002_back.jpg",
        front_original="originals/Box1/Box1-0002_source_1.jpg",
        back_original="originals/Box1/Box1-0002_source_2.jpg",
        front_input_sha256=sha_f, back_input_sha256=sha_pb,
        front_crop_sha256=sha_f, back_crop_sha256=sha_pb,
    )
    app.write_catalogue(lib, [], [owner, peer])
    assert "Box1-0001" in identify_media.disputed_pages(lib, app.read_catalogue(lib)[1])

    with closing(_open_app(lib)) as api:
        api.delete_card("Box1-0002")
        after = _by_id(lib)["Box1-0001"]
        assert after["corners_seen"] == "" and after["scan_grade"] == ""
        assert not after.get(scan_backing.MEASURE_MEDIA)
    # Deleting the conflicting rescan does not clear the page dispute on the surviving owner.
    assert "Box1-0001" in identify_media.disputed_pages(lib, app.read_catalogue(lib)[1])
