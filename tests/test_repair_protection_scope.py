"""Protection of individual images during repairs and retakes.

Covers:
1. Three-card gap-shift repairs with displaced_id + missing_id (retiring only the
   displaced face, preserving its protection, and not retiring the moved back).
2. Real-API retakes on DETECTED/REUSED vs MANUAL cards (distinguishing fresh
   detection or explicit manual holds from attributes of retained faces, never
   overriding a manual hold on an unprotected-looking photo, and preserving
   scoping across multiple marked digests including retired sources).
3. Both-sides DETECTED imports, both-sides REUSED repeats, MANUAL exchanges,
   loose-side exchanges, legacy/journaled history, and conservative fallbacks
   for ambiguous or tampered originals.

Runs strictly offline on synthetic fixtures with hardware, scanner, network,
reader, and AI grader fully stubbed.
"""

from __future__ import annotations

import base64
import io
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from card_grading import (
    activity,
    app,
    backup,
    capture,
    capture_quality,
    evidence_checks,
    grader,
    identify,
    identity_review,
    page_history,
    page_identity,
    protection,
    repairs,
    sets,
)
from test_clipped_centering import paper
from test_protected_exchange import _exchange
from test_protected_exchange import photo as make_photo
from test_protection import page as plastic_page
from test_protection_activity_restore import _open_app
from test_repairs import AARON, ROSE
from test_repairs import encoded as encode_img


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


def _by_id(lib: Path) -> dict[str, dict]:
    return {r["card_id"]: r for r in app.read_catalogue(lib)[1]}


def _graded_loose(lib: Path, box: int, number: int, front: Image.Image, back: Image.Image | None = None) -> dict:
    row = make_photo(lib, box, number, front, back, status="")
    row.update(
        corners_seen="4",
        scan_grade="9",
        condition_grade="9",
        centering_worst="50",
        centering_left_right="50/50",
        centering_top_bottom="50/50",
    )
    return row


def _encode_png(img: Image.Image, *, dpi: tuple[int, int] | None = (300, 300)) -> str:
    buf = io.BytesIO()
    if dpi is not None:
        img.save(buf, format="PNG", dpi=dpi)
    else:
        img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_three_card_gap_load(
    tmp_path: Path,
    *,
    a_status: str = "",
    a_marked: str = "",
    b_status: str = "",
    b_marked: str = "",
    c_status: str = "",
    c_marked: str = "",
):
    lib = tmp_path / "lib"
    lib.mkdir()
    app.save_settings(lib, {"auto": False, "notify": False})
    sets.add_set(
        lib,
        "1975",
        "Topps",
        ["Pete Rose #320|2.50", "Hank Aaron #1|5.00", "George Brett #228|8.00"],
        "test",
    )
    a_f, a_b = paper(110), paper(130, reverse=True)
    b_f, b_b = paper(80), paper(95, reverse=True)
    c_f, c_b = paper(55), paper(68, reverse=True)
    row_a = make_photo(lib, 1, 1, a_f, a_b, marked=a_marked, status=a_status)
    row_b = make_photo(lib, 1, 2, b_f, b_b, marked=b_marked, status=b_status)
    row_c = make_photo(lib, 1, 3, c_f, c_b, marked=c_marked, status=c_status)
    for r in (row_a, row_b, row_c):
        r.update(year="", brand="", card_number="", player="", read_by="", card_code="", price_product="")
    row_a["note"] = capture.MISSING_PAGE
    app.write_catalogue(lib, [], [row_a, row_b, row_c])
    _stage_gap(lib, row_a, row_b, row_c)
    return lib, (row_a, row_b, row_c), (a_f, a_b, b_f, b_b, c_f, c_b)


def _stage_gap(lib, row_a, row_b, row_c):
    brett = ROSE | dict(player="GEORGE BRETT", card_number="228")
    with closing(_open_app(lib)) as api:
        for cid, front, back in (
            (row_a["card_id"], ROSE, {}),
            (row_b["card_id"], AARON, ROSE),
            (row_c["card_id"], brett, AARON),
        ):
            reading = front | {
                "evidence": dict(
                    front=front["player"],
                    back=back.get("player", ""),
                    number=back.get("card_number", ""),
                )
            }
            identity_review.decide(
                api,
                dict(
                    action="stage",
                    card_id=cid,
                    reading=reading,
                    version=identity_review.detail(api, cid)["version"],
                ),
            )


def _apply_gap_shift(api, row_a, row_b, row_c, photo_encoded: str) -> dict:
    detail_b = repairs.detail(api, row_b["card_id"])
    plan = detail_b["suggestion"]
    assert plan["displaced_id"] == row_a["card_id"]
    assert plan["missing_id"] == row_c["card_id"]
    req = dict(
        card_id=row_b["card_id"],
        side="back",
        version=detail_b["card"]["version"],
        plan=plan["key"],
        library_key=api.state()["home"]["source"]["key"],
        photo=photo_encoded,
    )
    shown = repairs.preview(api, req)
    return repairs.apply(
        api,
        req | dict(preview=shown["preview"], checked_ids=[m["target_id"] for m in plan["moves"]], verified=True),
    )


# ===========================================================================
# Three-card repairs with a displaced image and a missing image
# ===========================================================================


def test_gap_shift_retains_displaced_detected_back_protection_and_keeps_moved_back_unretired(tmp_path):
    lib, (row_a, row_b, row_c), (a_f, a_b, _, b_b, _, c_b) = _make_three_card_gap_load(
        tmp_path, a_status=protection.DETECTED, a_marked="back"
    )
    reused_ab = make_photo(lib, 2, 1, paper(70), a_b, marked="back", status=protection.REUSED)
    u_af = _graded_loose(lib, 3, 1, a_f)
    u_bb = _graded_loose(lib, 3, 2, b_b)
    u_cb = _graded_loose(lib, 3, 3, c_b)
    cols, rows = app.read_catalogue(lib)
    app.write_catalogue(lib, cols, [*rows, reused_ab, u_af, u_bb, u_cb])

    with closing(_open_app(lib)) as api:
        result = _apply_gap_shift(api, row_a, row_b, row_c, encode_img(paper(120, reverse=True)))
        rows_after = app.read_catalogue(lib)[1]
        after = {r["card_id"]: r for r in rows_after}

        # Displaced DETECTED back A_b is retired on A and retains its protection.
        a_after = after[row_a["card_id"]]
        a_history = page_history.decode(a_after.get(page_history.COLUMN) or "")
        assert any(f.raw == row_a["back_input_sha256"] and f.retired for f in a_history)
        assert a_after["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(a_after) == {row_a["back_input_sha256"]}
        assert protection.shared(lib, rows_after) == {reused_ab["card_id"]: row_a["card_id"]}
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(reused_ab["card_id"], {"protection": ""})
        with pytest.raises(app.ApiError, match="paused for protected cards"):
            api.measure_card(row_a["card_id"])
        with pytest.raises(app.ApiError, match="paused for protected cards"):
            api.measure_card(reused_ab["card_id"])

        # Moved back C_b (C -> B) was NOT retired on C, so innocent B is neither disputed nor blocked.
        c_history = page_history.decode(after[row_c["card_id"]].get(page_history.COLUMN) or "")
        assert not any(f.raw == row_c["back_input_sha256"] and f.retired for f in c_history)
        assert row_b["card_id"] not in page_identity.disputed(lib, rows_after)
        assert evidence_checks.holds(lib, rows_after, grading=True).get(row_b["card_id"]) != "pair"
        measured_b = api.measure_card(row_b["card_id"])
        assert measured_b["measurement_run"]["protected"] == 0
        assert measured_b.get("centering_worst") != "" and measured_b.get("corners_seen") == "4"

        # Unrelated loose cards sharing A_f, B_b, C_b remain unpoisoned with live grades.
        for innocent in (u_af, u_bb, u_cb):
            cur = _by_id(lib)[innocent["card_id"]]
            assert cur["protection"] == "" and cur["scan_grade"] == "9"

        # Undo restores the entire gap shift cleanly while keeping reused_ab blocked.
        activity.undo(api, {"id": result["activity_id"]})
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(reused_ab["card_id"], {"protection": ""})


def test_gap_shift_displaced_and_incoming_detected_backs_preserve_both_without_poisoning_loose_front(tmp_path):
    lib, (row_a, row_b, row_c), (a_f, a_b, _, b_b, _, _) = _make_three_card_gap_load(
        tmp_path,
        a_status=protection.DETECTED,
        a_marked="back",
        b_status=protection.DETECTED,
        b_marked="back",
    )
    copy_ab = make_photo(lib, 2, 1, a_b, marked="front", status=protection.REUSED)
    copy_bb = make_photo(lib, 2, 2, b_b, marked="front", status=protection.REUSED)
    u_af = _graded_loose(lib, 3, 1, a_f)
    cols, rows = app.read_catalogue(lib)
    app.write_catalogue(lib, cols, [*rows, copy_ab, copy_bb, u_af])

    with closing(_open_app(lib)) as api:
        _apply_gap_shift(api, row_a, row_b, row_c, encode_img(paper(120, reverse=True)))
        rows_after = app.read_catalogue(lib)[1]
        after = {r["card_id"]: r for r in rows_after}

        assert page_identity.protected_inputs(after[row_a["card_id"]]) == {
            row_a["back_input_sha256"],
            row_b["back_input_sha256"],
        }
        assert after[row_b["card_id"]]["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(after[row_b["card_id"]]) == set()
        assert after[u_af["card_id"]]["protection"] == "" and after[u_af["card_id"]]["scan_grade"] == "9"

        for copy in (copy_ab, copy_bb):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})


def test_gap_shift_missing_id_detected_back_transfers_to_recipient_without_poisoning_retake(tmp_path):
    lib, (row_a, row_b, row_c), (_, _, b_f, _, c_f, c_b) = _make_three_card_gap_load(
        tmp_path, c_status=protection.DETECTED, c_marked="back"
    )
    copy_cb = make_photo(lib, 2, 1, c_b, marked="front", status=protection.REUSED)
    u_bf = _graded_loose(lib, 3, 1, b_f)
    u_cf = _graded_loose(lib, 3, 2, c_f)
    repl = paper(120, reverse=True)
    u_repl = _graded_loose(lib, 3, 3, repl)
    cols, rows = app.read_catalogue(lib)
    app.write_catalogue(lib, cols, [*rows, copy_cb, u_bf, u_cf, u_repl])

    with closing(_open_app(lib)) as api:
        _apply_gap_shift(api, row_a, row_b, row_c, encode_img(repl))
        rows_after = app.read_catalogue(lib)[1]
        after = {r["card_id"]: r for r in rows_after}

        # C_b moved to B -> B protects C_b, C stays paused with transferred=True, no loose face poisoned.
        assert after[row_b["card_id"]]["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(after[row_b["card_id"]]) == {row_c["back_input_sha256"]}
        assert after[row_c["card_id"]]["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(after[row_c["card_id"]]) == set()
        assert protection.shared(lib, rows_after) == {copy_cb["card_id"]: row_b["card_id"]}
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy_cb["card_id"], {"protection": ""})
        for innocent in (u_bf, u_cf, u_repl):
            assert after[innocent["card_id"]]["protection"] == ""
            assert after[innocent["card_id"]]["scan_grade"] == "9"


def test_gap_shift_displaced_manual_card_keeps_front_and_retired_back_protected_without_poisoning_incoming(tmp_path):
    lib, (row_a, row_b, row_c), (a_f, a_b, _, b_b, _, _) = _make_three_card_gap_load(
        tmp_path, a_status=protection.MANUAL
    )
    copy_af = make_photo(lib, 2, 1, a_f, marked="front", status=protection.REUSED)
    copy_ab = make_photo(lib, 2, 2, paper(70), a_b, marked="back", status=protection.REUSED)
    u_bb = _graded_loose(lib, 3, 1, b_b)
    cols, rows = app.read_catalogue(lib)
    app.write_catalogue(lib, cols, [*rows, copy_af, copy_ab, u_bb])

    with closing(_open_app(lib)) as api:
        _apply_gap_shift(api, row_a, row_b, row_c, encode_img(paper(120, reverse=True)))
        after = _by_id(lib)
        a_after = after[row_a["card_id"]]
        assert a_after["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(a_after) == {row_a["front_input_sha256"], row_a["back_input_sha256"]}
        assert after[u_bb["card_id"]]["protection"] == "" and after[u_bb["card_id"]]["scan_grade"] == "9"
        for copy in (copy_af, copy_ab):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})


# ===========================================================================
# Retakes and protected inputs, including retired images
# ===========================================================================


def test_loose_retake_of_detected_front_keeps_retired_protection_and_does_not_poison_loose_faces(tmp_path):
    lib = tmp_path / "lib"
    old_f, back, repl_f = paper(110), paper(95, reverse=True), paper(80)
    card_a = make_photo(lib, 1, 1, old_f, back, marked="front", status=protection.DETECTED)
    u_back = _graded_loose(lib, 2, 1, back)
    u_repl = _graded_loose(lib, 2, 2, repl_f)
    copy_old = make_photo(lib, 2, 3, old_f, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [card_a, u_back, u_repl, copy_old])

    with closing(_open_app(lib)) as api:
        det = repairs.detail(api, card_a["card_id"])["card"]
        req = dict(card_id=card_a["card_id"], side="front", version=det["version"], photo=encode_img(repl_f))
        prop = repairs._prepare(api, req)
        assert prop.protected is False
        repairs.apply(api, req | dict(preview=prop.key, verified=True))

        after = _by_id(lib)
        a_after = after[card_a["card_id"]]
        assert a_after["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(a_after) == {card_a["front_input_sha256"]}
        with pytest.raises(app.ApiError, match="paused for protected cards"):
            api.measure_card(card_a["card_id"])
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy_old["card_id"], {"protection": ""})
        for innocent in (u_back, u_repl):
            assert after[innocent["card_id"]]["protection"] == ""
            assert after[innocent["card_id"]]["scan_grade"] == "9"


def test_retake_of_reused_back_distinguishes_loose_photo_from_fresh_plastic_detection(tmp_path):
    # Subcase A: loose retake of REUSED card's loose back keeps REUSED and does not bind loose retake.
    lib_loose = tmp_path / "loose"
    pf, lb, repl_loose = paper(110), paper(95, reverse=True), paper(80, reverse=True)
    owner = make_photo(lib_loose, 1, 1, pf, marked="front", status=protection.DETECTED)
    reused = make_photo(lib_loose, 1, 2, pf, lb, marked="front", status=protection.REUSED)
    u_repl = _graded_loose(lib_loose, 2, 1, repl_loose)
    app.save_settings(lib_loose, {"auto": False, "notify": False})
    app.write_catalogue(lib_loose, [], [owner, reused, u_repl])

    with closing(_open_app(lib_loose)) as api:
        det = repairs.detail(api, reused["card_id"])["card"]
        req = dict(card_id=reused["card_id"], side="back", version=det["version"], photo=encode_img(repl_loose))
        prop = repairs._prepare(api, req)
        assert prop.protected is False
        repairs.apply(api, req | dict(preview=prop.key, verified=True))
        after = _by_id(lib_loose)
        r_after = after[reused["card_id"]]
        assert r_after["protection"] == protection.REUSED
        assert page_identity.protected_inputs(r_after) == {pf_sha := reused["front_input_sha256"]}
        assert r_after["back_input_sha256"] not in {pf_sha}
        assert after[u_repl["card_id"]]["protection"] == "" and after[u_repl["card_id"]]["scan_grade"] == "9"

    # Subcase B: genuine plastic-detected retake (300 DPI) DOES promote REUSED to DETECTED and protects both.
    lib_plastic = tmp_path / "plastic"
    owner2 = make_photo(lib_plastic, 1, 1, pf, marked="front", status=protection.DETECTED)
    reused2 = make_photo(lib_plastic, 1, 2, pf, lb, marked="front", status=protection.REUSED)
    app.save_settings(lib_plastic, {"auto": False, "notify": False})
    app.write_catalogue(lib_plastic, [], [owner2, reused2])

    with closing(_open_app(lib_plastic)) as api:
        det = repairs.detail(api, reused2["card_id"])["card"]
        req = dict(
            card_id=reused2["card_id"],
            side="back",
            version=det["version"],
            photo=_encode_png(plastic_page(), dpi=(300, 300)),
        )
        prop = repairs._prepare(api, req)
        assert prop.protected is True
        repairs.apply(api, req | dict(preview=prop.key, verified=True))
        r_after = _by_id(lib_plastic)[reused2["card_id"]]
        assert r_after["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(r_after) == {
            r_after["front_input_sha256"],
            r_after["back_input_sha256"],
        }


def test_two_protected_digests_with_retired_source_preserve_scoping_across_exchange_and_retake(tmp_path):
    # Exchange a loose back for a detected one after replacing the front.
    lib = tmp_path / "ex"
    f1, b1, f2 = paper(110), paper(95, reverse=True), paper(72)
    df, b2 = paper(80), paper(130, reverse=True)
    card_a = make_photo(lib, 1, 1, f1, b1, marked="front", status=protection.DETECTED)
    donor = make_photo(lib, 1, 2, df, b2, marked="back", status=protection.DETECTED)
    u_f2 = _graded_loose(lib, 2, 1, f2)
    copy_f1 = make_photo(lib, 2, 2, f1, marked="front", status=protection.REUSED)
    copy_b2 = make_photo(lib, 2, 3, b2, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [card_a, donor, u_f2, copy_f1, copy_b2])

    with closing(_open_app(lib)) as api:
        # First retake DETECTED front F1 with loose F2 via real API.
        det = repairs.detail(api, card_a["card_id"])["card"]
        req = dict(card_id=card_a["card_id"], side="front", version=det["version"], photo=encode_img(f2))
        shown = repairs.preview(api, req)
        repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
        # Now exchange loose back B1 with donor's DETECTED back B2.
        _exchange(api, _by_id(lib)[card_a["card_id"]], _by_id(lib)[donor["card_id"]], side="back")

        after = _by_id(lib)
        a_after = after[card_a["card_id"]]
        assert page_identity.protected_inputs(a_after) == {
            card_a["front_input_sha256"],
            donor["back_input_sha256"],
        }
        assert after[u_f2["card_id"]]["protection"] == "" and after[u_f2["card_id"]]["scan_grade"] == "9"
        for copy in (copy_f1, copy_b2):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})

    # Case 2: Consecutive plastic-detected front retake (F1 retired + F2 current) keeps loose back B1 clear.
    lib2 = tmp_path / "plastic_retake"
    card_p = make_photo(lib2, 1, 1, f1, b1, marked="front", status=protection.DETECTED)
    u_b1 = _graded_loose(lib2, 2, 1, b1)
    copy_f1_2 = make_photo(lib2, 2, 2, f1, marked="front", status=protection.REUSED)
    app.save_settings(lib2, {"auto": False, "notify": False})
    app.write_catalogue(lib2, [], [card_p, u_b1, copy_f1_2])

    with closing(_open_app(lib2)) as api:
        det = repairs.detail(api, card_p["card_id"])["card"]
        req = dict(
            card_id=card_p["card_id"],
            side="front",
            version=det["version"],
            photo=_encode_png(plastic_page(), dpi=(300, 300)),
        )
        prop = repairs._prepare(api, req)
        assert prop.protected is True
        repairs.apply(api, req | dict(preview=prop.key, verified=True))
        after2 = _by_id(lib2)
        p_after = after2[card_p["card_id"]]
        assert page_identity.protected_inputs(p_after) == {
            card_p["front_input_sha256"],
            p_after["front_input_sha256"],
        }
        assert after2[u_b1["card_id"]]["protection"] == "" and after2[u_b1["card_id"]]["scan_grade"] == "9"
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy_f1_2["card_id"], {"protection": ""})


def test_manual_retake_preserves_manual_hold_without_image_override_and_keeps_inner_crop(tmp_path):
    # Subcase A: Loose-looking photo on a MANUAL card (with no explicit field) NEVER overrides MANUAL.
    lib = tmp_path / "manual_loose_retake"
    f1, b1, repl = paper(110), paper(95, reverse=True), paper(80)
    card_m = make_photo(lib, 1, 1, f1, b1, status=protection.MANUAL)
    u_repl = _graded_loose(lib, 2, 1, repl)
    copy_f1 = make_photo(lib, 2, 2, f1, marked="front", status=protection.REUSED)
    copy_b1 = make_photo(lib, 2, 3, b1, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [card_m, u_repl, copy_f1, copy_b1])

    with closing(_open_app(lib)) as api:
        det = repairs.detail(api, card_m["card_id"])["card"]
        req = dict(card_id=card_m["card_id"], side="front", version=det["version"], photo=encode_img(repl))
        prop = repairs._prepare(api, req)
        assert prop.protected is True
        repairs.apply(api, req | dict(preview=prop.key, verified=True))

        after = _by_id(lib)
        m_after = after[card_m["card_id"]]
        assert m_after["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(m_after) is None
        with pytest.raises(app.ApiError, match="paused for protected cards"):
            api.measure_card(card_m["card_id"])
        # The new retake acquired under the manual hold is protected, and retired f1 & retained b1 stay protected.
        assert after[u_repl["card_id"]]["protection"] == protection.REUSED
        assert after[u_repl["card_id"]].get("scan_grade") == ""
        for copy in (copy_f1, copy_b1):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})

    # Subcase B: DPI-less holder photo on a MANUAL card still gets the inner card crop.
    lib_crop = tmp_path / "manual_inner_crop"
    card_c = make_photo(lib_crop, 1, 1, f1, b1, status=protection.MANUAL)
    app.save_settings(lib_crop, {"auto": False, "notify": False})
    app.write_catalogue(lib_crop, [], [card_c])
    holder_no_dpi = capture_quality.jpeg(plastic_page())  # jpeg() without dpi strips DPI
    encoded_holder = base64.b64encode(holder_no_dpi).decode("ascii")
    with closing(_open_app(lib_crop)) as api:
        det = repairs.detail(api, card_c["card_id"])["card"]
        req = dict(card_id=card_c["card_id"], side="front", version=det["version"], photo=encoded_holder)
        prop = repairs._prepare(api, req)
        assert prop.protected is True
        with Image.open(io.BytesIO(prop.pictures[card_c["card_id"]]["front"])) as cropped:
            assert 740 <= cropped.width <= 760 and 1040 <= cropped.height <= 1060

    # Subcase C: Scoped MANUAL card (after loose exchange) retaken on front protects retired + new without
    # poisoning the untouched loose back.
    lib_sc = tmp_path / "manual_scoped_retake"
    af, ab, df, db, new_f = paper(72), paper(74, reverse=True), paper(110), paper(130, reverse=True), paper(62)
    row_a = make_photo(lib_sc, 1, 1, af, ab, status="")
    row_d = make_photo(lib_sc, 1, 2, df, db, status=protection.MANUAL)
    u_ab = _graded_loose(lib_sc, 2, 1, ab)
    u_new = _graded_loose(lib_sc, 2, 2, new_f)
    app.save_settings(lib_sc, {"auto": False, "notify": False})
    app.write_catalogue(lib_sc, [], [row_a, row_d, u_ab, u_new])

    with closing(_open_app(lib_sc)) as api:
        _exchange(api, row_a, row_d, side="back")
        det = repairs.detail(api, row_d["card_id"])["card"]
        req = dict(card_id=row_d["card_id"], side="front", version=det["version"], photo=encode_img(new_f))
        prop = repairs._prepare(api, req)
        assert prop.protected is True
        repairs.apply(api, req | dict(preview=prop.key, verified=True))
        after_sc = _by_id(lib_sc)
        d_after = after_sc[row_d["card_id"]]
        assert d_after["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(d_after) == {
            row_d["front_input_sha256"],
            d_after["front_input_sha256"],
        }
        assert after_sc[u_new["card_id"]]["protection"] == protection.REUSED
        assert after_sc[u_ab["card_id"]]["protection"] == "" and after_sc[u_ab["card_id"]]["scan_grade"] == "9"


# ===========================================================================
# Both faces held, manual protection and exchange of a loose face
# ===========================================================================


def test_both_sides_detected_at_import_scopes_pair_and_keeps_loose_faces_clear_across_exchange_and_retake(tmp_path):
    lib = tmp_path / "lib"
    p_front = tmp_path / "p_front.png"
    p_back = tmp_path / "p_back.png"
    plastic_page().save(p_front, dpi=(300, 300))
    pb = plastic_page()
    ImageDraw.Draw(pb).rectangle((420, 420, 520, 520), fill=(40, 90, 160))
    pb.save(p_back, dpi=(300, 300))

    donor, = capture.import_cards([capture.CardScan(p_front, p_back)], lib, "Box1", preserve_sides=True)
    assert donor["protection"] == protection.DETECTED
    assert not donor.get("protected_input_sha256")
    assert donor.get("protected_pair_sha256") == page_identity.protected_pair_key(donor)
    assert page_identity.protected_inputs(donor) == {donor["front_input_sha256"], donor["back_input_sha256"]}

    af, ab = paper(72), paper(74, reverse=True)
    row_a = make_photo(lib, 1, 2, af, ab, status="")
    row_a["load_id"] = donor["load_id"]
    u_af = _graded_loose(lib, 2, 1, af)
    u_ab = _graded_loose(lib, 2, 2, ab)
    cols, rows = app.read_catalogue(lib)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, cols, [*rows, row_a, u_af, u_ab])

    with closing(_open_app(lib)) as api:
        _exchange(api, row_a, donor, side="back")
        after = _by_id(lib)
        assert page_identity.protected_inputs(after[donor["card_id"]]) == {donor["front_input_sha256"]}
        assert page_identity.protected_inputs(after[row_a["card_id"]]) == {donor["back_input_sha256"]}
        for innocent in (u_af, u_ab):
            assert after[innocent["card_id"]]["protection"] == ""
            assert after[innocent["card_id"]]["scan_grade"] == "9"

        # Retaking the detected front of donor with a loose photo also preserves retired front without poisoning ab.
        repl_loose = paper(63)
        det = repairs.detail(api, donor["card_id"])["card"]
        req = dict(card_id=donor["card_id"], side="front", version=det["version"], photo=encode_img(repl_loose))
        shown = repairs.preview(api, req)
        repairs.apply(api, req | dict(preview=shown["preview"], verified=True))
        after2 = _by_id(lib)
        assert page_identity.protected_inputs(after2[donor["card_id"]]) == {donor["front_input_sha256"]}
        assert after2[u_ab["card_id"]]["protection"] == "" and after2[u_ab["card_id"]]["scan_grade"] == "9"


@pytest.mark.parametrize("legacy_blank_markers", [False, True])
def test_both_sides_reused_exchange_keeps_loose_faces_clear(tmp_path, legacy_blank_markers):
    lib = tmp_path / "lib"
    pf, pb = paper(110), paper(130, reverse=True)
    af, ab = paper(72), paper(74, reverse=True)
    o1 = make_photo(lib, 3, 1, pf, status=protection.MANUAL)
    o2 = make_photo(lib, 3, 2, pb, status=protection.MANUAL)
    reused = make_photo(lib, 1, 1, pf, pb, status="")
    row_a = make_photo(lib, 1, 2, af, ab, status="")
    u_af = _graded_loose(lib, 2, 1, af)
    u_ab = _graded_loose(lib, 2, 2, ab)
    rows = [o1, o2, reused, row_a, u_af, u_ab]
    assert protection.mark_repeats(lib, rows, {o1["card_id"], o2["card_id"]}) == {reused["card_id"]}
    assert reused["protection"] == protection.REUSED
    assert reused.get("protected_pair_sha256") == page_identity.protected_pair_key(reused)
    if legacy_blank_markers:
        reused["protected_input_sha256"] = ""
        reused["protected_pair_sha256"] = ""
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], rows)

    with closing(_open_app(lib)) as api:
        _exchange(api, row_a, reused, side="back")
        after = _by_id(lib)
        assert after[reused["card_id"]]["protection"] == protection.REUSED
        assert page_identity.protected_inputs(after[reused["card_id"]]) == {reused["front_input_sha256"]}
        assert after[row_a["card_id"]]["protection"] == protection.REUSED
        assert page_identity.protected_inputs(after[row_a["card_id"]]) == {reused["back_input_sha256"]}
        for innocent in (u_af, u_ab):
            assert after[innocent["card_id"]]["protection"] == ""
            assert after[innocent["card_id"]]["scan_grade"] == "9"


def test_manual_exchange_preserves_manual_holds_across_swap_backup_delete_second_exchange_and_undo(tmp_path):
    lib = tmp_path / "lib"
    af, ab = paper(72), paper(74, reverse=True)
    df, db = paper(110), paper(130, reverse=True)
    ef, eb = paper(62), paper(64, reverse=True)
    row_a = make_photo(lib, 1, 1, af, ab, status="")
    row_d = make_photo(lib, 1, 2, df, db, status=protection.MANUAL)
    row_e = make_photo(lib, 1, 3, ef, eb, status="")
    u_af = _graded_loose(lib, 2, 1, af)
    u_ab = _graded_loose(lib, 2, 2, ab)
    u_ef = _graded_loose(lib, 2, 3, ef)
    copy_df = make_photo(lib, 3, 1, df, marked="front", status=protection.REUSED)
    copy_db = make_photo(lib, 3, 2, db, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [row_a, row_d, row_e, u_af, u_ab, u_ef, copy_df, copy_db])

    with closing(_open_app(lib)) as api:
        ex1 = _exchange(api, row_a, row_d, side="back")
        after = _by_id(lib)
        assert after[row_a["card_id"]]["protection"] == protection.MANUAL
        assert after[row_d["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after[row_a["card_id"]]) == {row_d["back_input_sha256"]}
        assert page_identity.protected_inputs(after[row_d["card_id"]]) == {row_d["front_input_sha256"]}
        for cid in (row_a["card_id"], row_d["card_id"]):
            with pytest.raises(app.ApiError, match="paused for protected cards"):
                api.measure_card(cid)
        for copy in (copy_df, copy_db):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})
        for innocent in (u_af, u_ab, u_ef):
            assert after[innocent["card_id"]]["protection"] == ""
            assert after[innocent["card_id"]]["scan_grade"] == "9"

        # Swapping front/back on a scoped MANUAL card preserves scoping and does not poison loose faces.
        ev_swap = api.swap_card(row_a["card_id"])["activity_id"]
        assert page_identity.protected_inputs(_by_id(lib)[row_a["card_id"]]) == {row_d["back_input_sha256"]}
        assert not protection.shared(lib, [r for r in app.read_catalogue(lib)[1] if r["card_id"] not in (
            copy_df["card_id"], copy_db["card_id"])])
        activity.undo(api, {"id": ev_swap})

        # Second exchange moving df off row_d to row_e leaves row_d paused (MANUAL, empty scope) and no poison.
        ex2 = _exchange(api, _by_id(lib)[row_d["card_id"]], _by_id(lib)[row_e["card_id"]], side="front")
        after2 = _by_id(lib)
        assert after2[row_d["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after2[row_d["card_id"]]) == set()
        assert after2[row_e["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after2[row_e["card_id"]]) == {row_d["front_input_sha256"]}
        for copy in (copy_df, copy_db):
            with pytest.raises(app.ApiError, match="Check the protected image"):
                api.update_card(copy["card_id"], {"protection": ""})
        for innocent in (u_af, u_ab, u_ef):
            assert after2[innocent["card_id"]]["protection"] == ""
            assert after2[innocent["card_id"]]["scan_grade"] == "9"

        # Backup + reopen preserves scoped manual holds and keeps loose cards clean.
        bak_dir = tmp_path / "backup"
        bak_dir.mkdir()
        backup.back_up(lib, bak_dir)
        with closing(_open_app(bak_dir / lib.name)) as reopened:
            for cid in (row_a["card_id"], row_d["card_id"], row_e["card_id"]):
                with pytest.raises(app.ApiError, match="paused for protected cards"):
                    reopened.measure_card(cid)
            for copy in (copy_df, copy_db):
                with pytest.raises(app.ApiError, match="Check the protected image"):
                    reopened.update_card(copy["card_id"], {"protection": ""})
            reopened_by_id = _by_id(bak_dir / lib.name)
            for innocent in (u_af, u_ab, u_ef):
                assert reopened_by_id[innocent["card_id"]]["protection"] == ""
                assert reopened_by_id[innocent["card_id"]]["scan_grade"] == "9"

        # Deleting scoped MANUAL row_a still blocks copy_db without poisoning u_af.
        a_ver = activity.version(_by_id(lib)[row_a["card_id"]])
        ev_del = api.delete_card(row_a["card_id"], version=a_ver)["activity_id"]
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy_db["card_id"], {"protection": ""})
        assert u_af["card_id"] not in protection.shared(lib, app.read_catalogue(lib)[1])
        activity.undo(api, {"id": ev_del})

        # Undoing both exchanges cleanly restores original unscoped MANUAL and loose state.
        activity.undo(api, {"id": ex2["activity_id"]})
        activity.undo(api, {"id": ex1["activity_id"]})
        restored = _by_id(lib)
        assert restored[row_a["card_id"]]["protection"] == ""
        assert restored[row_d["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(restored[row_d["card_id"]]) is None


def test_edit_after_manual_exchange_preserves_scope_until_explicit_reclassification(tmp_path):
    first = make_photo(tmp_path, 1, 1, paper(72), paper(74, reverse=True))
    donor = make_photo(tmp_path, 1, 2, paper(110), paper(130, reverse=True), status=protection.MANUAL)
    loose = _graded_loose(tmp_path, 2, 1, paper(72))
    cid = first["card_id"]
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    app.write_catalogue(tmp_path, [], [first, donor, loose])
    with closing(_open_app(tmp_path)) as api:
        _exchange(api, first, donor)
        saved = _by_id(tmp_path)
        assert page_identity.protected_inputs(saved[cid]) == {donor["back_input_sha256"]}
        assert not protection.held(saved[loose["card_id"]])
        api.update_card(cid, {"note": "Retained in album"})
        updated = _by_id(tmp_path)
        assert page_identity.protected_inputs(updated[cid]) == {donor["back_input_sha256"]}
        assert not protection.shared(tmp_path, list(updated.values())).get(loose["card_id"])
        assert not protection.held(updated[loose["card_id"]])
        assert updated[loose["card_id"]]["scan_grade"] == "9"
        api.update_card(cid, {"protection": protection.MANUAL})
        held = _by_id(tmp_path)
        assert page_identity.protected_inputs(held[cid]) is None
        assert held[loose["card_id"]]["protection"] == protection.REUSED
        assert not held[loose["card_id"]]["scan_grade"]


def test_manual_exchange_preserves_journaled_retired_face_from_undone_retake(tmp_path):
    lib = tmp_path / "lib"
    af, ab = paper(72), paper(74, reverse=True)
    df, db, undone_p = paper(110), paper(130, reverse=True), paper(88, reverse=True)
    row_a = make_photo(lib, 1, 1, af, ab, status="")
    row_d = make_photo(lib, 1, 2, df, db, status=protection.MANUAL)
    u_ab = _graded_loose(lib, 2, 1, ab)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [row_a, row_d, u_ab])

    with closing(_open_app(lib)) as api:
        # Retake D's back with undone_p, then undo so undone_p lives only in the undo journal.
        det = repairs.detail(api, row_d["card_id"])["card"]
        req = dict(card_id=row_d["card_id"], side="back", version=det["version"], photo=encode_img(undone_p))
        shown = repairs.preview(api, req)
        ev_ret = repairs.apply(api, req | dict(preview=shown["preview"], verified=True))["activity_id"]
        undone_digest = _by_id(lib)[row_d["card_id"]]["back_input_sha256"]
        activity.undo(api, {"id": ev_ret})
        assert not _by_id(lib)[row_d["card_id"]].get(page_history.COLUMN)

        # Exchange D's back with loose A: D must retain protection on BOTH df AND journaled undone_p,
        # without poisoning incoming loose ab.
        _exchange(api, _by_id(lib)[row_a["card_id"]], _by_id(lib)[row_d["card_id"]], side="back")
        after = _by_id(lib)
        d_after = after[row_d["card_id"]]
        assert page_identity.protected_inputs(d_after) == {row_d["front_input_sha256"], undone_digest}
        assert after[u_ab["card_id"]]["protection"] == "" and after[u_ab["card_id"]]["scan_grade"] == "9"

        # A loose card carrying undone_p is still caught as protected.
        copy_undone = make_photo(lib, 3, 1, paper(55), undone_p, status="")
        cols, rows = app.read_catalogue(lib)
        assert copy_undone["card_id"] in protection.shared(lib, [*rows, copy_undone])


def test_exchanging_verified_loose_side_of_detected_donor_keeps_loose_recipient_measurable(tmp_path):
    lib = tmp_path / "lib"
    af, ab = paper(72), paper(74, reverse=True)
    df, db = paper(110), paper(130, reverse=True)
    row_a = make_photo(lib, 1, 1, af, ab, status="")
    row_d = make_photo(lib, 1, 2, df, db, marked="front", status=protection.DETECTED)
    copy_df = make_photo(lib, 2, 1, df, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [row_a, row_d, copy_df])

    with closing(_open_app(lib)) as api:
        _exchange(api, row_a, row_d, side="back")
        after = _by_id(lib)
        assert after[row_a["card_id"]]["protection"] == ""
        measured_a = api.measure_card(row_a["card_id"])
        assert measured_a["measurement_run"]["protected"] == 0
        assert measured_a.get("centering_worst") != "" and measured_a.get("corners_seen") == "4"
        assert after[row_d["card_id"]]["protection"] == protection.DETECTED
        assert page_identity.protected_inputs(after[row_d["card_id"]]) == {row_d["front_input_sha256"]}
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy_df["card_id"], {"protection": ""})


def test_ambiguous_originals_and_tampered_scoped_receipts_fall_back_conservatively(tmp_path):
    # Case 1: Front-only DETECTED donor whose back lacks a verified source (legacy JPEG) conservatively holds A.
    lib = tmp_path / "ambiguous_donor"
    af, ab = paper(72), paper(74, reverse=True)
    df, db = paper(110), paper(130, reverse=True)
    row_a = make_photo(lib, 1, 1, af, ab, status="")
    row_d = make_photo(lib, 1, 2, df, db, marked="front", status=protection.DETECTED)
    row_d["back_page_pixels"] = ""
    row_d["back_original"] = ""
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [row_a, row_d])

    with closing(_open_app(lib)) as api:
        _exchange(api, row_a, row_d, side="back")
        after = _by_id(lib)
        assert after[row_a["card_id"]]["protection"] == protection.DETECTED
        with pytest.raises(app.ApiError, match="paused for protected cards"):
            api.measure_card(row_a["card_id"])

    # Case 2: Unscoped MANUAL donor with an unverified face stays unscoped on exchange.
    lib2 = tmp_path / "ambiguous_manual"
    row_a2 = make_photo(lib2, 1, 1, af, ab, status="")
    row_d2 = make_photo(lib2, 1, 2, df, db, status=protection.MANUAL)
    row_d2["front_page_pixels"] = ""
    row_d2["front_original"] = ""
    app.save_settings(lib2, {"auto": False, "notify": False})
    app.write_catalogue(lib2, [], [row_a2, row_d2])

    with closing(_open_app(lib2)) as api:
        _exchange(api, row_a2, row_d2, side="back")
        after2 = _by_id(lib2)
        assert after2[row_d2["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after2[row_d2["card_id"]]) is None

    # Case 3: Tampering with a scoped receipt always falls back to None (full hold).
    d1, d2, d3 = "1" * 64, "2" * 64, "3" * 64
    prior = f'[["{d3}","{d3}","","",true]]'
    scoped = dict(
        protection=protection.DETECTED,
        front_input_sha256=d1,
        back_input_sha256=d2,
        prior_pages=prior,
    )
    pair_key = page_identity.protected_pair_key(scoped, marked={d1, d3})
    scoped["protected_input_sha256"] = "|".join(sorted({d1, d3}))
    scoped["protected_pair_sha256"] = pair_key
    assert page_identity.protected_inputs(scoped) == {d1, d3}

    for tamper in (
        {"protection": protection.MANUAL},
        {"front_input_sha256": "4" * 64},
        {"back_input_sha256": ""},
        {"protected_pair_sha256": "corrupt"},
        {"protected_pair_sha256": ""},
        {"protected_input_sha256": f"{d3}|{d1}"},  # unsorted
        {"protected_input_sha256": f"{d1}|{d1}"},  # duplicate
        {"prior_pages": ""},  # retired d3 stripped
        {"prior_pages": "not-json"},  # corrupt prior_pages
    ):
        assert page_identity.protected_inputs(scoped | tamper) is None


@pytest.mark.parametrize("empty", [False, True])
def test_manual_exchange_does_not_declare_a_replacement_of_a_loose_side_protected(tmp_path, empty):
    lib = tmp_path
    app.save_settings(lib, {"auto": False, "notify": False})
    a = make_photo(lib, 1, 1, paper(72), paper(74, reverse=True))
    donor = make_photo(lib, 1, 2, paper(110), paper(130, reverse=True), status=protection.MANUAL)
    b = make_photo(lib, 1, 3, paper(62), paper(64, reverse=True))
    fresh = paper(90)
    loose = _graded_loose(lib, 2, 1, fresh)
    app.write_catalogue(lib, [], [a, donor, b, loose])
    with closing(_open_app(lib)) as api:
        _exchange(api, a, donor, side="back")
        if empty:
            _exchange(api, donor, b, side="front")
        cid = (donor if empty else a)["card_id"]
        scope = set() if empty else {donor["back_input_sha256"]}
        assert page_identity.protected_inputs(_by_id(lib)[cid]) == scope
        version = repairs.detail(api, cid)["card"]["version"]
        request = dict(card_id=cid, side="front", version=version, photo=encode_img(fresh))
        proposal = repairs._prepare(api, request)
        assert not proposal.protected
        repairs.apply(api, request | dict(preview=proposal.key, verified=True))
        after = _by_id(lib)
        assert after[cid]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after[cid]) == scope
        assert not after[loose["card_id"]]["protection"]
        assert after[loose["card_id"]]["scan_grade"] == "9"


def test_manual_hold_moves_with_outgoing_back_without_marking_gap_replacement(tmp_path):
    lib, (a, b, c), _ = _make_three_card_gap_load(tmp_path)
    donor = make_photo(lib, 1, 4, paper(121), paper(122, reverse=True), status=protection.MANUAL)
    fresh = paper(120, reverse=True)
    loose = _graded_loose(lib, 2, 1, fresh)
    cols, rows = app.read_catalogue(lib)
    app.write_catalogue(lib, cols, [*rows, donor, loose])
    with closing(_open_app(lib)) as api:
        _exchange(api, c, donor, side="back")
    _stage_gap(lib, a, b, _by_id(lib)[c["card_id"]])
    with closing(_open_app(lib)) as api:
        _apply_gap_shift(api, a, b, _by_id(lib)[c["card_id"]], encode_img(fresh))
        after = _by_id(lib)
        assert page_identity.protected_inputs(after[b["card_id"]]) == {donor["back_input_sha256"]}
        assert after[c["card_id"]]["protection"] == protection.MANUAL
        assert page_identity.protected_inputs(after[c["card_id"]]) == set()
        assert not after[loose["card_id"]]["protection"]
        assert after[loose["card_id"]]["scan_grade"] == "9"
