"""Focused regressions for F59 scenarios #7, #8, and #10: protected peer withdrawal and owner shadowing."""

from __future__ import annotations

import base64
import io
import threading
from contextlib import closing
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    capture_quality,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    identify,
    match_evidence,
    measurement_review,
    page_identity,
    prices,
    protection,
    repairs,
    scan_backing,
)
from test_protection import page as plastic_page
from test_repairs import card as repair_card
from test_repairs import encoded as encode_card
from test_review_queue_freshness import _make_card_row, _strip_new_queue_fields


@pytest.fixture(autouse=True)
def _block_physical_and_network(monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", mock.Mock(side_effect=AssertionError("scanner")))
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(grader, "grade_for_model", mock.Mock(side_effect=AssertionError("grader")))


def _open_app(library: Path) -> app.CardApp:
    api = app.CardApp(library, "", "")
    api._go_on = lambda: None
    api.reader_state = lambda **kw: {"reachable": False}
    api.grader_state = lambda **kw: {"reachable": False}
    api.guide_version = lambda: ""
    return api


def _wait_preview(api: app.CardApp, **kwargs) -> dict:
    measurement_review.preview(api, kwargs)
    job = api.jobs["work"]
    for _ in range(500):
        if job.state != "running":
            break
        threading.Event().wait(0.01)
    assert job.state == "done", job.log
    return measurement_review.history(api.library, job.run_id)


def _ai_result(grade: int = 9) -> dict:
    probs = {str(g): (0.91 if g == grade else 0.01) for g in range(1, 11)}
    expected = sum(int(g) * p for g, p in probs.items())
    return {"grade": grade, "expected_grade": expected, "probs": probs, "model": "test-v1"}


def _stamp_ai_and_manual(library: Path, row: dict, *, grade: int = 9, own: str = "8", value: str = "42.00") -> None:
    grader.apply_grade_to_row(row, _ai_result(grade), media=grader.pair_digest(library, row))
    row.update(
        own_grade=own,
        value=value,
        note="; ".join(filter(None, (row.get("note") or "", "Collector note"))),
        price_ungraded="15.00",
        price_psa8="45.00",
        price_psa9="120.00",
        price_product=prices.BY_HAND,
        priced_at="2026-02-01",
    )


def _rewrap_jpeg(raw: bytes, comment: bytes = b"rewrapped-metadata") -> bytes:
    buf = io.BytesIO()
    with Image.open(io.BytesIO(raw)) as img:
        img.convert("RGB").save(buf, "JPEG", quality=95, comment=comment)
    return buf.getvalue()


def _setup_joint_pair(root: Path, *, with_donor: bool = False, with_other: bool = False) -> tuple[dict, list[dict]]:
    first = _make_card_row(root, "mr1", front_clip="top", back_clip="", upside_down=False)
    app_cards.measure_centering(root, [first])
    peer = _make_card_row(
        root, "mr2", front_clip="bottom", back_clip="", upside_down=False, shade=2,
        scanned_at="2026-02-02T10:00:02", duplicate="rescan", same_as="mr1",
    )
    rows = [first, peer]
    if with_donor:
        donor = _make_card_row(
            root, "mr3", front_clip="bottom", back_clip="", upside_down=False, shade=2,
            scanned_at="2026-02-03T10:00:03", player="OTHER PLAYER", card_number="99",
            card_code="1981-TOPPS-99-OTHER",
        )
        (root / donor["front_file"]).write_bytes((root / peer["front_file"]).read_bytes())
        donor["front_input_sha256"] = peer["front_input_sha256"]
        rows.append(donor)
    if with_other:
        other = _make_card_row(
            root, "other1", front_clip="", back_clip="", upside_down=False, shade=5,
            scanned_at="2026-02-04T10:00:04", player="UNRELATED PLAYER", card_number="55",
            card_code="1981-TOPPS-55-UNRELATED",
        )
        app_cards.measure_centering(root, [other])
        assert other["corners_seen"] == "4"
        _stamp_ai_and_manual(root, other, grade=8, own="7", value="20.00")
        rows.append(other)
    app.write_catalogue(root, [], rows)
    with closing(_open_app(root)) as api:
        run = _wait_preview(api, scope="card", card_id="mr1")
        measurement_review.decide(api, dict(run_id=run["id"], action="apply", card_ids=["mr1"]))
        cols, current = app.read_catalogue(root)
        by_id = {r["card_id"]: r for r in current}
        _stamp_ai_and_manual(root, by_id["mr1"], grade=9)
        grader.apply_grade_to_row(by_id["mr2"], _ai_result(9), media=grader.pair_digest(root, by_id["mr2"]))
        app.write_catalogue(root, cols, current)
    return run, app.read_catalogue(root)[1]


def _assert_withdrawn(row: dict) -> None:
    assert not any(row.get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision"))


def _file_bytes(root: Path, rows: list[dict]) -> dict[str, bytes]:
    out = {}
    for row in rows:
        for key in ("front_file", "back_file", "front_original", "back_original"):
            rel = row.get(key) or ""
            if rel and (root / rel).is_file():
                out[rel] = (root / rel).read_bytes()
    return out


# ---- Scenario #7: capture protected import withdrawal & atomicity


@pytest.mark.parametrize("variant", ["exact", "rewrapped"])
def test_capture_protected_folder_import_withdraws_reused_peer_and_linked_original(tmp_path, variant):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows_before = _setup_joint_pair(root, with_other=True)
    by_id_before = {r["card_id"]: r for r in rows_before}
    mr1_before, mr2_before, other_before = by_id_before["mr1"], by_id_before["mr2"], by_id_before["other1"]
    assert mr1_before["corners_seen"] == "4" and mr1_before["measurement_revision"] == run["id"]
    assert mr1_before["ai_grade"] == "9" and mr2_before["ai_grade"] == "9"

    # Persist a stale rescan_queue warning + physical pull-list state on mr1 and an unrelated request on other1.
    mr1_queue = {
        "stamp": mr1_before["scanned_at"], "pulled": True, "personal": True,
        "reason": "Re-check combined corners.", "locations": ["front top-left corner"],
        "priority": 0, "limit": 7, "revision": run["id"], "grading_hold": True,
        "hold_run": run["id"], "group": ["mr1", "mr2"],
    }
    other_queue = {
        "stamp": other_before["scanned_at"], "manual": True, "priority": 0,
        "reason": "Keep unrelated check.", "locations": ["front bottom-right corner"],
    }

    def seed_queue(db):
        measurement_review.save_record(db, "mr1", mr1_queue)
        measurement_review.save_record(db, "other1", other_queue)

    catalogue.commit_review(root, seed_queue)
    saved_bytes = _file_bytes(root, rows_before)

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    front_raw = (root / mr2_before["front_file"]).read_bytes()
    back_raw = (root / mr2_before["back_file"]).read_bytes()
    (incoming / "001.jpg").write_bytes(front_raw if variant == "exact" else _rewrap_jpeg(front_raw))
    (incoming / "001_b.jpg").write_bytes(back_raw)
    added = capture.import_folder(incoming, root, batch="Box2", protected=True)
    assert len(added) == 1 and added[0]["protection"] == protection.MANUAL

    # Reopen from SQLite/CSV to prove persistence across reopen.
    with closing(_open_app(root)) as reopened:
        rows_after = app.read_catalogue(root)[1]
        by_id = {r["card_id"]: r for r in rows_after}
        mr1, mr2, other, imported = by_id["mr1"], by_id["mr2"], by_id["other1"], by_id[added[0]["card_id"]]

        assert mr2["protection"] == protection.REUSED
        assert imported["protection"] == protection.MANUAL
        assert mr1["protection"] == ""
        _assert_withdrawn(mr2)
        _assert_withdrawn(mr1)

        # Grading & price projection holds enforced on both mr2 and withdrawn mr1.
        assert not grader.batch_eligible(mr2) and not grader.batch_eligible(mr1)
        assert prices.judged_grade(mr1) is None and prices.judged_grade(mr2) is None
        for cid in ("mr1", "mr2", imported["card_id"]):
            view = reopened._card_result(by_id[cid], rows_after)
            assert view["scan_grade"] == "" and view["ai_grade"] == ""
            assert view["grading_gain"] == "" and not view["worth_grading"] and not view["submission_eligible"]
            if cid != "mr1":
                assert view["judged_grade"] == ""
            else:
                # Owner's manual grade quote stays visible without any automatic grading gain or submission eligibility.
                assert view["judged_grade"] == "8"
        for blocked_cid in ("mr2", imported["card_id"]):
            with pytest.raises(app.ApiError, match="paused"):
                reopened.measure_card(blocked_cid)
            with pytest.raises(app.ApiError, match="paused"):
                reopened.ai_grade_card(blocked_cid)

        # mr1 is eligible for a fresh loose single-pass measurement; protected scans never enter measure/grade.
        waiting = reopened.waiting(rows_after)
        assert [r["card_id"] for r in waiting[app.STEP_MEASURE]] == ["mr1"]
        assert not any(r["card_id"] in {"mr1", "mr2", imported["card_id"]} for r in waiting[app.STEP_GRADE])

        # Manual collector information stays intact on mr1.
        assert mr1["own_grade"] == "8" and mr1["value"] == "42.00"
        assert mr1["price_ungraded"] == "15.00" and mr1["price_product"] == prices.BY_HAND
        assert "Collector note" in mr1["note"]

        # Stale rescan_queue warning retired on mr1 while physical pull-list state survives.
        records = measurement_review.queue_records(root)
        assert records["mr1"] == {"stamp": mr1["scanned_at"], "pulled": True, "personal": True}
        assert records["other1"] == other_queue

        # Unrelated card and all original image bytes untouched.
        for col in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision",
                    "protection", "own_grade", "value", "note", "price_ungraded", "price_psa8"):
            assert (other.get(col) or "") == (other_before.get(col) or ""), col
        for rel, data in saved_bytes.items():
            assert (root / rel).read_bytes() == data


def test_capture_protected_upload_with_upload_id_withdraws_atomically_and_rolls_back_on_commit_error(
    tmp_path, monkeypatch,
):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows_before = _setup_joint_pair(root, with_other=True)
    by_id_before = {r["card_id"]: r for r in rows_before}
    mr1_before, mr2_before = by_id_before["mr1"], by_id_before["mr2"]
    mr1_queue = {
        "stamp": mr1_before["scanned_at"], "pulled": True,
        "reason": "Combined warning.", "locations": ["front top-left corner"],
        "priority": 0, "limit": 7, "revision": run["id"], "grading_hold": True,
        "hold_run": run["id"], "group": ["mr1", "mr2"],
    }
    catalogue.commit_review(root, lambda db: measurement_review.save_record(db, "mr1", mr1_queue))
    saved_bytes = _file_bytes(root, rows_before)

    payload = {
        "batch": "Box2",
        "upload_id": "prot-upload-01",
        "protected": True,
        "preserve_sides": True,
        "cards": [{
            "front": base64.b64encode((root / mr2_before["front_file"]).read_bytes()).decode(),
            "back": base64.b64encode((root / mr2_before["back_file"]).read_bytes()).decode(),
        }],
    }

    with closing(_open_app(root)) as api:
        api.start = lambda title, fn, **kw: fn(app.Job(title, False))
        # Fault during SQLite commit must leave rows, rescan_queue, receipts, and disk unchanged.
        with monkeypatch.context() as patch:
            patch.setattr(catalogue, "mark_import", mock.Mock(side_effect=OSError("commit fault")))
            with pytest.raises(OSError, match="commit fault"):
                api.upload_cards(payload)
        assert app.read_catalogue(root)[1] == rows_before
        assert measurement_review.queue_records(root)["mr1"] == mr1_queue
        assert not catalogue.upload_receipt(root, "prot-upload-01")
        assert not catalogue.review_data(root, "SELECT slot FROM import_publications")

        # Clean retry succeeds atomically, withdraws both mr2 and mr1, clears stale queue, and replays cleanly.
        api.upload_cards(payload)
        rows_after = app.read_catalogue(root)[1]
        by_id = {r["card_id"]: r for r in rows_after}
        assert by_id["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(by_id["mr2"])
        _assert_withdrawn(by_id["mr1"])
        assert measurement_review.queue_records(root)["mr1"] == {"stamp": mr1_before["scanned_at"], "pulled": True}
        assert api.upload_cards(payload)["already_added"]
        for rel, data in saved_bytes.items():
            assert (root / rel).read_bytes() == data


def test_capture_detected_plastic_withdraws_matching_side_peer_and_keeps_unrelated_back_loose(tmp_path):
    pytest.importorskip("cv2")
    root = tmp_path / "lib"
    root.mkdir()
    holder_path = tmp_path / "holder_front.png"
    clean_back_path = tmp_path / "clean_back.png"
    plastic_page().save(holder_path, dpi=(300, 300))
    repair_card(44).save(clean_back_path, dpi=(300, 300))

    run, rows = _setup_joint_pair(root, with_other=True)
    by_id = {r["card_id"]: r for r in rows}
    # Give mr2 the exact holder front bytes/hash and other1 the clean back bytes/hash.
    holder_bytes = holder_path.read_bytes()
    clean_back_bytes = clean_back_path.read_bytes()
    holder_sha = capture.scanner_evidence.digest(holder_path)
    clean_back_sha = capture.scanner_evidence.digest(clean_back_path)
    orig_dir = root / capture.ORIGINALS_DIR / "Box"
    orig_dir.mkdir(parents=True, exist_ok=True)
    (orig_dir / "mr2_front.png").write_bytes(holder_bytes)
    (orig_dir / "other1_back.png").write_bytes(clean_back_bytes)
    by_id["mr2"].update(front_original="originals/Box/mr2_front.png", front_input_sha256=holder_sha)
    by_id["other1"].update(back_original="originals/Box/other1_back.png", back_input_sha256=clean_back_sha)
    # Recompute mr1/mr2 combined measurement so seals match current files.
    cols = list(rows[0])
    app.write_catalogue(root, cols, rows)

    added = capture.import_cards(
        [capture.CardScan(holder_path, clean_back_path)], root, "Box2", preserve_sides=True,
    )
    assert added[0]["protection"] == protection.DETECTED
    assert added[0]["protected_input_sha256"] == holder_sha

    after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    assert after["mr2"]["protection"] == protection.REUSED
    assert after["mr2"]["protected_input_sha256"] == holder_sha
    _assert_withdrawn(after["mr2"])
    _assert_withdrawn(after["mr1"])
    # other1 shared only the non-plastic back face and stays loose with its saved measurements & AI grade.
    assert after["other1"]["protection"] == ""
    assert after["other1"]["corners_seen"] == "4" and after["other1"]["ai_grade"] == "8"


def test_capture_protected_import_keeps_independent_single_pass_and_legacy_holds_intact(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()

    # Pair 1: single-pass measured src1 + uncontributed loose rescan src2 + manual request.
    src1 = _make_card_row(root, "src1", front_clip="", back_clip="")
    app_cards.measure_centering(root, [src1])
    _stamp_ai_and_manual(root, src1, grade=8, own="8", value="30.00")
    src2 = _make_card_row(
        root, "src2", shade=3, scanned_at="2026-02-02T10:00:02", duplicate="rescan", same_as="src1",
    )

    # Pair 2: legacy unsealed leg1 with independent legacy hold (before={'leg1'}) + uncontributed loose leg2.
    leg1 = _make_card_row(
        root, "leg1", front_clip="bottom", back_clip="", upside_down=True,
        player="LEGACY PLAYER", card_number="22", card_code="1981-TOPPS-22-LEGACY",
        centering_worst="52", condition_grade="9", scan_grade="9",
        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
        measured_sites="", measurement_revision="",
    )
    app.write_catalogue(root, [], [src1, src2, leg1])
    with closing(_open_app(root)) as api:
        leg_run = _wait_preview(api, scope="card", card_id="leg1")
        assert leg_run["protected"] == 1
        _strip_new_queue_fields(root, "leg1")
        cols, rows = app.read_catalogue(root)
        leg2 = _make_card_row(
            root, "leg2", shade=4, player="LEGACY PLAYER", card_number="22",
            card_code="1981-TOPPS-22-LEGACY", scanned_at="2026-02-03T10:00:03",
            duplicate="rescan", same_as="leg1",
        )
        app.write_catalogue(root, cols, [*rows, leg2])
        manual_req = {
            "stamp": src1["scanned_at"], "manual": True, "priority": 0,
            "reason": "Inspect front corner.", "locations": ["front top-left corner"],
        }
        catalogue.commit_review(root, lambda db: measurement_review.save_record(db, "src1", manual_req))

    before = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
    before_leg_req = measurement_review.queue_records(root)["leg1"]

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    (incoming / "001.jpg").write_bytes((root / src2["front_file"]).read_bytes())
    (incoming / "001_b.jpg").write_bytes((root / src2["back_file"]).read_bytes())
    (incoming / "002.jpg").write_bytes((root / leg2["front_file"]).read_bytes())
    (incoming / "002_b.jpg").write_bytes((root / leg2["back_file"]).read_bytes())
    capture.import_folder(incoming, root, batch="Box2", protected=True)

    after_rows = app.read_catalogue(root)[1]
    after = {r["card_id"]: r for r in after_rows}
    assert after["src2"]["protection"] == protection.REUSED
    assert after["leg2"]["protection"] == protection.REUSED
    keep_fields = (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision",
                   "own_grade", "value", "note", "price_ungraded", "price_psa8", "price_product")
    for cid in ("src1", "leg1"):
        for col in keep_fields:
            assert (after[cid].get(col) or "") == (before[cid].get(col) or ""), (cid, col)
    records = measurement_review.queue_records(root)
    assert records["src1"] == manual_req
    assert records["leg1"] == before_leg_req
    assert measurement_review.active(after["leg1"], records["leg1"], library=root)
    assert evidence_checks.holds(root, after_rows, grading=True).get("leg1") == "measurement_hold"


# ---- Scenario #8: update_card and repairs.apply protection withdrawal


@pytest.mark.parametrize("trigger", ["direct_peer", "shared_donor"])
@pytest.mark.parametrize("blocker", ["pair_hold", "shared_image"])
def test_update_card_protection_withdraws_derived_original_with_pair_hold_or_shared_image(
    tmp_path, trigger, blocker,
):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_joint_pair(root, with_donor=True, with_other=True)
    by_id = {r["card_id"]: r for r in rows}
    if blocker == "pair_hold":
        by_id["mr1"]["read_warning"] = match_evidence.PAIR_DISPUTED
    else:
        # Share mr1's working back path with another unrelated card so measure_centering skips mr1.
        by_id["other1"]["back_file"] = by_id["mr1"]["back_file"]
    app.write_catalogue(root, list(rows[0]), rows)
    saved_bytes = _file_bytes(root, rows)

    target = "mr2" if trigger == "direct_peer" else "mr3"
    with closing(_open_app(root)) as api:
        edit = api.update_card(target, {"protection": "manual"})
        after_rows = app.read_catalogue(root)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert after[target]["protection"] == protection.MANUAL
        assert after["mr2"]["protection"] == (protection.MANUAL if trigger == "direct_peer" else protection.REUSED)
        _assert_withdrawn(after["mr2"])
        _assert_withdrawn(after["mr1"])

        # Manual info and existing pair_hold stay intact.
        assert after["mr1"]["own_grade"] == "8" and after["mr1"]["value"] == "42.00"
        if blocker == "pair_hold":
            assert after["mr1"]["read_warning"] == match_evidence.PAIR_DISPUTED
        view = api._card_result(after["mr1"], after_rows)
        assert view["scan_grade"] == "" and view["ai_grade"] == ""
        assert view["judged_grade"] == "" and not view["worth_grading"] and not view["submission_eligible"]
        for rel, data in saved_bytes.items():
            assert (root / rel).read_bytes() == data

        # Undo restores exact pre-edit state.
        activity.undo(api, {"id": edit["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["mr1"]["corners_seen"] == "4" and restored["mr1"]["ai_grade"] == "9"
        assert restored["mr1"]["measurement_revision"] == run["id"]
        assert restored["mr2"]["protection"] == "" and restored[target]["protection"] == ""


@pytest.mark.parametrize("measurable_alone", [False, True])
def test_update_card_protection_clears_stale_revision_and_ai_grade_on_clean_original(
    tmp_path, measurable_alone,
):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_joint_pair(root, with_donor=True)
    saved_bytes = _file_bytes(root, rows)

    with closing(_open_app(root)) as api:
        if measurable_alone:
            edit = api.update_card("mr3", {"protection": "manual"})
        else:
            with mock.patch.object(app, "measured_row", return_value={}):
                edit = api.update_card("mr3", {"protection": "manual"})
        after_rows = app.read_catalogue(root)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert after["mr3"]["protection"] == protection.MANUAL
        assert after["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(after["mr3"])
        _assert_withdrawn(after["mr2"])
        assert after["mr1"]["ai_grade"] == "" and not any(after["mr1"].get(k) for k in grader.AI_GRADE_COLUMNS)
        assert after["mr1"]["measurement_revision"] == ""
        assert after["mr1"].get(scan_backing.MERGED_TIPS, "") == ""
        if measurable_alone:
            assert after["mr1"]["corners_seen"] == "2"
            assert "|" not in (after["mr1"].get(scan_backing.MEASURE_MEDIA) or "")
            assert after["mr1"].get(scan_backing.MEASURE_MEDIA)
        else:
            assert after["mr1"]["corners_seen"] == "" and after["mr1"]["scan_grade"] == ""
            assert [r["card_id"] for r in api.waiting(after_rows)[app.STEP_MEASURE]] == ["mr1"]
        assert not api.waiting(after_rows)[app.STEP_GRADE]
        assert prices.judged_grade(after["mr1"]) is None
        view = api._card_result(after["mr1"], after_rows)
        assert view["ai_grade"] == "" and view["grading_gain"] == ""
        assert not view["worth_grading"] and not view["submission_eligible"]
        if measurable_alone:
            assert view["judged_grade"] == ""
        for rel, data in saved_bytes.items():
            assert (root / rel).read_bytes() == data

        activity.undo(api, {"id": edit["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["mr1"]["corners_seen"] == "4" and restored["mr1"]["ai_grade"] == "9"
        assert restored["mr1"]["measurement_revision"] == run["id"]
        assert restored["mr2"]["protection"] == ""


@pytest.mark.parametrize("same_back", [True, False])
def test_update_card_detected_to_manual_upgrade_withdraws_second_face_peer_and_original(tmp_path, same_back):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_joint_pair(root, with_donor=True)
    by_id = {r["card_id"]: r for r in rows}
    # Detection marks only the back. Both scans always share the front.
    # The original same-shade fixture also created a byte-identical back.
    if not same_back:
        back = root / by_id["mr3"]["back_file"]
        back.write_bytes(capture_quality.jpeg(repair_card(41)))
        by_id["mr3"]["back_input_sha256"] = capture.scanner_evidence.digest(back)
    assert (by_id["mr3"]["back_input_sha256"] == by_id["mr2"]["back_input_sha256"]) == same_back
    by_id["mr3"]["protection"] = protection.DETECTED
    by_id["mr3"]["protected_input_sha256"] = by_id["mr3"]["back_input_sha256"]
    app.write_catalogue(root, list(rows[0]), rows)

    with closing(_open_app(root)) as api:
        edit = api.update_card("mr3", {"protection": "manual"})
        after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert after["mr3"]["protection"] == protection.MANUAL
        assert not after["mr3"].get("protected_input_sha256")
        assert after["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(after["mr2"])
        assert after["mr1"]["corners_seen"] == "2"
        assert after["mr1"]["ai_grade"] == "" and after["mr1"]["measurement_revision"] == ""
        if same_back:
            with pytest.raises(app.ApiError, match="protected image") as error:
                activity.undo(api, {"id": edit["activity_id"]})
            assert error.value.status == 409
            assert {r["card_id"]: r for r in app.read_catalogue(root)[1]} == after
            return
        activity.undo(api, {"id": edit["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["mr1"]["corners_seen"] == "4" and restored["mr1"]["measurement_revision"] == run["id"]
        assert restored["mr2"]["protection"] == "" and restored["mr3"]["protection"] == protection.DETECTED
        assert "mr2" not in protection.shared(root, list(restored.values()))


def test_update_card_original_becomes_protected_withdraws_derived_loose_rescan(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_joint_pair(root)
    donor = _make_card_row(
        root, "mr3", front_clip="top", back_clip="", upside_down=False, shade=0,
        scanned_at="2026-02-03T10:00:03", player="OTHER PLAYER", card_number="99",
        card_code="1981-TOPPS-99-OTHER",
    )
    (root / donor["front_file"]).write_bytes((root / rows[0]["front_file"]).read_bytes())
    donor["front_input_sha256"] = rows[0]["front_input_sha256"]
    rows.append(donor)
    # Put pair_hold on loose rescan mr2 so remeasure_groups would skip it without explicit withdrawal.
    rows[1]["read_warning"] = match_evidence.PAIR_DISPUTED
    app.write_catalogue(root, list(rows[0]), rows)

    with closing(_open_app(root)) as api:
        api.update_card("mr3", {"protection": "manual"})
        after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert after["mr1"]["protection"] == protection.REUSED
        _assert_withdrawn(after["mr1"])
        _assert_withdrawn(after["mr2"])
        assert after["mr2"]["protection"] == ""


def _setup_repair_env(root: Path, *, original_state: str = "clean", mode: str = "exchange"):
    run, rows = _setup_joint_pair(root, with_other=True)
    by_id = {r["card_id"]: r for r in rows}
    if original_state == "pair_hold":
        by_id["mr1"]["read_warning"] = match_evidence.PAIR_DISPUTED
    elif original_state == "shared_original":
        by_id["other1"]["back_file"] = by_id["mr1"]["back_file"]
    elif original_state == "shared_peer":
        by_id["other1"]["back_file"] = by_id["mr2"]["back_file"]

    stamp = "2026-02-05T10:00:05"
    if mode == "exchange":
        # Swapped backs in one load: repA is detected-protected on its front ONLY (clean back matches mr2's back),
        # while loose repB has mr2's front and repA's true back. Exchanging backs reunites (mr2_front, mr2_back)
        # on repB with zero partner conflict and transfers protection onto repB.
        rep_a = _make_card_row(
            root, "repA", front_clip="", back_clip="", shade=3, scanned_at=stamp,
            player="REPAIR A", card_number="71", card_code="1981-TOPPS-71-REPA",
            protection=protection.DETECTED,
        )
        (root / rep_a["front_file"]).write_bytes(capture_quality.jpeg(repair_card(81)))
        rep_a["front_input_sha256"] = capture.scanner_evidence.digest(root / rep_a["front_file"])
        rep_b = _make_card_row(
            root, "repB", front_clip="bottom", back_clip="", shade=2, scanned_at=stamp,
            player="REPAIR B", card_number="72", card_code="1981-TOPPS-72-REPB",
        )
        rep_a["protected_input_sha256"] = rep_a["front_input_sha256"]
        (root / rep_a["back_file"]).write_bytes((root / by_id["mr2"]["back_file"]).read_bytes())
        rep_a["back_input_sha256"] = by_id["mr2"]["back_input_sha256"]
        (root / rep_b["front_file"]).write_bytes((root / by_id["mr2"]["front_file"]).read_bytes())
        rep_b["front_input_sha256"] = by_id["mr2"]["front_input_sha256"]
        (root / rep_b["back_file"]).write_bytes(capture_quality.jpeg(repair_card(82)))
        rep_b["back_input_sha256"] = capture.scanner_evidence.digest(root / rep_b["back_file"])
        for row in (rep_a, rep_b):
            row["read_by"] = identify.BY_HAND
        all_rows = [*rows, rep_a, rep_b]
    else:
        # Legacy mr2 without a back input digest; loose repB shares mr2's front and takes a plastic-detected retake.
        by_id["mr2"]["back_input_sha256"] = ""
        rep_b = _make_card_row(
            root, "repB", front_clip="bottom", back_clip="", shade=2, scanned_at=stamp,
            player="REPAIR B", card_number="72", card_code="1981-TOPPS-72-REPB",
        )
        (root / rep_b["front_file"]).write_bytes((root / by_id["mr2"]["front_file"]).read_bytes())
        rep_b["front_input_sha256"] = by_id["mr2"]["front_input_sha256"]
        (root / rep_b["back_file"]).write_bytes(capture_quality.jpeg(repair_card(82)))
        rep_b["back_input_sha256"] = capture.scanner_evidence.digest(root / rep_b["back_file"])
        rep_b["read_by"] = identify.BY_HAND
        all_rows = [*rows, rep_b]
    app.write_catalogue(root, list(all_rows[0]), all_rows)
    return run, all_rows


def _apply_repair(api: app.CardApp, mode: str) -> dict:
    if mode == "exchange":
        detail = repairs.detail(api, "repB")
        other = repairs.detail(api, "repA")
        req = {
            "card_id": "repB",
            "other_id": "repA",
            "side": "back",
            "version": detail["card"]["version"],
            "other_version": other["card"]["version"],
        }
    else:
        detail = repairs.detail(api, "repB")
        raw = io.BytesIO()
        plastic_page().save(raw, "JPEG", quality=95, dpi=(300, 300))
        req = {
            "card_id": "repB",
            "side": "back",
            "version": detail["card"]["version"],
            "photo": base64.b64encode(raw.getvalue()).decode("ascii"),
        }
    shown = repairs.preview(api, req)
    return repairs.apply(api, req | {"preview": shown["preview"], "verified": True})


@pytest.mark.parametrize("mode", ["exchange", "detected_retake"])
@pytest.mark.parametrize("original_state", ["clean", "pair_hold", "unmeasurable", "shared_original", "shared_peer"])
def test_repairs_apply_protection_withdraws_shared_face_peer_and_linked_original(
    tmp_path, mode, original_state,
):
    if mode == "detected_retake":
        pytest.importorskip("cv2")
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_repair_env(root, original_state=original_state, mode=mode)
    mr_bytes = _file_bytes(root, [r for r in rows if r["card_id"] in ("mr1", "mr2")])

    with closing(_open_app(root)) as api:
        if original_state == "unmeasurable":
            with mock.patch.object(app, "measured_row", return_value={}):
                res = _apply_repair(api, mode)
        else:
            res = _apply_repair(api, mode)

        after_rows = app.read_catalogue(root)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert protection.held(after["repB"])
        assert after["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(after["repB"])
        _assert_withdrawn(after["mr2"])
        assert after["mr1"]["ai_grade"] == "" and not any(after["mr1"].get(k) for k in grader.AI_GRADE_COLUMNS)
        assert after["mr1"]["measurement_revision"] == ""
        assert after["mr1"].get(scan_backing.MERGED_TIPS, "") == ""

        if original_state in ("clean", "shared_peer"):
            assert after["mr1"]["corners_seen"] == "2"
            assert "|" not in (after["mr1"].get(scan_backing.MEASURE_MEDIA) or "")
        else:
            _assert_withdrawn(after["mr1"])
            if original_state == "unmeasurable":
                assert [r["card_id"] for r in api.waiting(after_rows)[app.STEP_MEASURE]] == ["mr1"]
        assert not any(r["card_id"] in {"mr1", "mr2", "repB"} for r in api.waiting(after_rows)[app.STEP_GRADE])
        for rel, data in mr_bytes.items():
            assert (root / rel).read_bytes() == data

        activity.undo(api, {"id": res["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["mr1"]["corners_seen"] == "4" and restored["mr1"]["ai_grade"] == "9"
        assert restored["mr1"]["measurement_revision"] == run["id"]
        assert restored["mr2"]["protection"] == "" and restored["repB"]["protection"] == ""


def test_repairs_apply_peer_toctou_recheck_guards_remeasured_derived_original(tmp_path, monkeypatch):
    """Matches #198-202 peer recheck: late tampering of a remeasured derived original aborts commit atomically."""
    root = tmp_path / "lib"
    root.mkdir()
    _setup_repair_env(root, original_state="clean", mode="exchange")
    before_rows = app.read_catalogue(root)[1]
    original_event = activity._event
    tampered = []

    def mutate_mr1_before_commit(*args, **kwargs):
        original_event(*args, **kwargs)
        if not tampered:
            target = root / "images/mr1_front.jpg"
            replacement = encode_card(repair_card(123))
            target.write_bytes(base64.b64decode(replacement))
            tampered.append(target.read_bytes())

    with closing(_open_app(root)) as api:
        monkeypatch.setattr(activity, "_event", mutate_mr1_before_commit)
        with pytest.raises(app.ApiError) as exc:
            _apply_repair(api, "exchange")
        assert exc.value.status == 409 and tampered
        assert app.read_catalogue(root)[1] == before_rows


def test_three_pass_group_withdraws_only_when_protected_pass_contributed(tmp_path):
    # Subcase A: {mr1, mr2} jointly measured (2 seals), uncontributed mr3_rescan protected -> {mr1, mr2} intact.
    root_indep = tmp_path / "indep"
    root_indep.mkdir()
    run_indep, rows_indep = _setup_joint_pair(root_indep)
    extra = _make_card_row(
        root_indep, "mr3", front_clip="top", back_clip="", shade=5,
        scanned_at="2026-02-04T10:00:04", duplicate="rescan", same_as="mr1",
    )
    app.write_catalogue(root_indep, list(rows_indep[0]), [*rows_indep, extra])
    with closing(_open_app(root_indep)) as api:
        api.update_card("mr3", {"protection": "manual"})
        after = {r["card_id"]: r for r in app.read_catalogue(root_indep)[1]}
        assert after["mr3"]["protection"] == protection.MANUAL
        assert after["mr1"]["corners_seen"] == "4" and after["mr1"]["ai_grade"] == "9"
        assert after["mr1"]["measurement_revision"] == run_indep["id"]
        assert after["mr2"]["corners_seen"] == "4" and after["mr2"]["ai_grade"] == "9"

    # Subcase B: all 3 {mr1, mr2, mr3} jointly measured (3 seals), protecting mr3 withdraws mr1, mr2, mr3.
    root_all = tmp_path / "all3"
    root_all.mkdir()
    first = _make_card_row(root_all, "mr1", front_clip="top", back_clip="", upside_down=False)
    app_cards.measure_centering(root_all, [first])
    second = _make_card_row(
        root_all, "mr2", front_clip="bottom", back_clip="", upside_down=False, shade=2,
        scanned_at="2026-02-02T10:00:02", duplicate="rescan", same_as="mr1",
    )
    third = _make_card_row(
        root_all, "mr3", front_clip="bottom", back_clip="", upside_down=False, shade=4,
        scanned_at="2026-02-03T10:00:03", duplicate="rescan", same_as="mr1",
    )
    app.write_catalogue(root_all, [], [first, second, third])
    with closing(_open_app(root_all)) as api:
        run3 = _wait_preview(api, scope="card", card_id="mr1")
        measurement_review.decide(api, dict(run_id=run3["id"], action="apply", card_ids=["mr1"]))
        cols, current = app.read_catalogue(root_all)
        for r in current:
            _stamp_ai_and_manual(root_all, r, grade=9)
        app.write_catalogue(root_all, cols, current)

        api.update_card("mr3", {"protection": "manual"})
        after_rows = app.read_catalogue(root_all)[1]
        after = {r["card_id"]: r for r in after_rows}
        _assert_withdrawn(after["mr3"])
        for cid in ("mr1", "mr2"):
            assert after[cid]["ai_grade"] == "" and after[cid]["measurement_revision"] == ""
            assert after[cid]["corners_seen"] == "2"
        # Surviving 2-pass group no longer has an approved joint measurement and is held until reviewed.
        assert evidence_checks.holds(root_all, after_rows, grading=True)["mr1"] == scan_backing.RECHECK


# ---- Scenario #10: protected_copies owner shadowing


@pytest.mark.parametrize("earlier_protection", [protection.REUSED, protection.MANUAL])
def test_protected_copies_and_mark_repeats_not_shadowed_by_earlier_protected_row(tmp_path, earlier_protection):
    root = tmp_path / "lib"
    root.mkdir()
    c0 = _make_card_row(root, "c0", shade=0, protection=earlier_protection)
    c1 = _make_card_row(root, "c1", shade=0, scanned_at="2026-02-02T10:00:02")
    c2 = _make_card_row(root, "c2", shade=0, scanned_at="2026-02-03T10:00:03")
    # c3 shares ONLY c1's unshared back face — must NOT become protected transitively!
    c3 = _make_card_row(
        root, "c3", shade=5, scanned_at="2026-02-04T10:00:04",
        player="UNRELATED BACK", card_number="88", card_code="1981-TOPPS-88-UNREL",
    )
    shared_front = (root / c0["front_file"]).read_bytes()
    for c in (c1, c2):
        (root / c["front_file"]).write_bytes(shared_front)
        c["front_input_sha256"] = c0["front_input_sha256"]
    # Give c0, c1, c2 distinct backs, and share c1's back with c3.
    for row, seed in ((c0, 11), (c1, 12), (c2, 13)):
        (root / row["back_file"]).write_bytes(capture_quality.jpeg(repair_card(seed)))
        row["back_input_sha256"] = capture.scanner_evidence.digest(root / row["back_file"])
    (root / c3["back_file"]).write_bytes((root / c1["back_file"]).read_bytes())
    c3["back_input_sha256"] = c1["back_input_sha256"]

    app_cards.measure_centering(root, [c1, c3])
    _stamp_ai_and_manual(root, c1, grade=9)
    _stamp_ai_and_manual(root, c3, grade=8)
    c1["measurement_revision"] = "rev-c1"
    app.write_catalogue(root, [], [c0, c1, c2, c3])

    with closing(_open_app(root)) as api:
        edit = api.update_card("c2", {"protection": "manual"})
        rows = app.read_catalogue(root)[1]
        by_id = {r["card_id"]: r for r in rows}

        assert by_id["c2"]["protection"] == protection.MANUAL
        assert by_id["c1"]["protection"] == protection.REUSED
        assert by_id["c1"]["protected_input_sha256"] == c0["front_input_sha256"]
        _assert_withdrawn(by_id["c1"])
        # Direct repeats only: c3 shares only c1's unshared back face and remains loose & graded.
        assert by_id["c3"]["protection"] == ""
        assert by_id["c3"]["corners_seen"] == "4" and by_id["c3"]["ai_grade"] == "8"

        # Without prefer, protected_copies(include_repeats=True) also prioritizes primary owners over reused.
        copies_all = page_identity.protected_copies(root, rows, include_repeats=True)
        if earlier_protection == protection.REUSED:
            assert copies_all["c0"][c0["front_input_sha256"]] == "c2"
            assert copies_all["c1"][c0["front_input_sha256"]] == "c2"
            assert protection.shared(root, rows) == {"c0": "c2", "c1": "c2"}
        else:
            # A second manual owner still excludes c1 even after unmarking c2.
            with pytest.raises(app.ApiError, match="protected image on c0") as error:
                activity.undo(api, {"id": edit["activity_id"]})
            assert error.value.status == 409
            assert app.read_catalogue(root)[1] == rows
            _assert_withdrawn(by_id["c1"])
            return

        activity.undo(api, {"id": edit["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["c1"]["protection"] == "" and restored["c1"]["corners_seen"] == "4"
        assert restored["c1"]["ai_grade"] == "9" and restored["c1"]["measurement_revision"] == "rev-c1"


def test_capture_protected_import_not_shadowed_by_earlier_reused_row_and_withdraws_linked_original(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_joint_pair(root)
    by_id = {r["card_id"]: r for r in rows}
    # Insert an earlier reused row c0 sharing mr2's front BEFORE mr1/mr2 in the catalogue.
    c0 = _make_card_row(
        root, "c0", shade=0, scanned_at="2026-01-01T10:00:00",
        player="EARLIER REUSED", card_number="1", card_code="1981-TOPPS-1-EARLIER",
        protection=protection.REUSED,
    )
    (root / c0["front_file"]).write_bytes((root / by_id["mr2"]["front_file"]).read_bytes())
    (root / c0["back_file"]).write_bytes((root / by_id["mr2"]["back_file"]).read_bytes())
    c0["front_input_sha256"] = by_id["mr2"]["front_input_sha256"]
    c0["back_input_sha256"] = by_id["mr2"]["back_input_sha256"]
    c0["protected_input_sha256"] = by_id["mr2"]["front_input_sha256"]
    app.write_catalogue(root, list(rows[0]), [c0, *rows])

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    (incoming / "001.jpg").write_bytes((root / by_id["mr2"]["front_file"]).read_bytes())
    (incoming / "001_b.jpg").write_bytes(capture_quality.jpeg(repair_card(65)))
    added = capture.import_folder(incoming, root, batch="Box2", protected=True)

    with closing(_open_app(root)) as reopened:
        after_rows = app.read_catalogue(root)[1]
        after = {r["card_id"]: r for r in after_rows}
        assert after[added[0]["card_id"]]["protection"] == protection.MANUAL
        assert after["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(after["mr2"])
        _assert_withdrawn(after["mr1"])
        assert [r["card_id"] for r in reopened.waiting(after_rows)[app.STEP_MEASURE]] == ["mr1"]


def test_unmarked_legacy_protected_repeat_is_never_measured_as_paper(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    donor = _make_card_row(root, "prot1", shade=0, protection=protection.MANUAL)
    unmarked = _make_card_row(
        root, "loose1", front_clip="bottom", back_clip="", shade=0,
        scanned_at="2026-02-02T10:00:02", duplicate=duplicates.RESCAN, same_as="orig1",
    )
    orig = _make_card_row(
        root, "orig1", front_clip="top", back_clip="", shade=3,
        scanned_at="2026-02-01T10:00:01",
    )
    (root / unmarked["front_file"]).write_bytes((root / donor["front_file"]).read_bytes())
    unmarked["front_input_sha256"] = donor["front_input_sha256"]
    rows = [donor, orig, unmarked]

    # Direct measure_centering and remeasure_groups must never measure unmarked as paper or pool it into orig1.
    app_cards.measure_centering(root, [orig, unmarked], rows)
    assert not unmarked.get("corners_seen") and not unmarked.get("scan_grade")
    assert orig.get("corners_seen") == "2"

    app_cards.remeasure_groups(root, rows, {"orig1", "loose1"})
    assert not unmarked.get("corners_seen") and not unmarked.get("scan_grade")
    assert orig.get("corners_seen") == "2"


def test_repairs_apply_not_shadowed_by_earlier_reused_row_and_withdraws_linked_original(tmp_path):
    """Combines #10 + #8: earlier reused c0 cannot shadow a newly protected repair card from marking mr2 & mr1."""
    root = tmp_path / "lib"
    root.mkdir()
    run, rows = _setup_repair_env(root, original_state="pair_hold", mode="exchange")
    by_id = {r["card_id"]: r for r in rows}
    c0 = _make_card_row(
        root, "c0", shade=0, scanned_at="2026-01-01T10:00:00",
        player="EARLIER REUSED", card_number="1", card_code="1981-TOPPS-1-EARLIER",
        protection=protection.REUSED,
    )
    (root / c0["front_file"]).write_bytes((root / by_id["mr2"]["front_file"]).read_bytes())
    (root / c0["back_file"]).write_bytes((root / by_id["mr2"]["back_file"]).read_bytes())
    c0["front_input_sha256"] = by_id["mr2"]["front_input_sha256"]
    c0["back_input_sha256"] = by_id["mr2"]["back_input_sha256"]
    c0["protected_input_sha256"] = by_id["mr2"]["front_input_sha256"]
    app.write_catalogue(root, list(rows[0]), [c0, *rows])

    with closing(_open_app(root)) as api:
        res = _apply_repair(api, "exchange")
        after = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert protection.held(after["repB"])
        assert after["mr2"]["protection"] == protection.REUSED
        _assert_withdrawn(after["mr2"])
        _assert_withdrawn(after["mr1"])
        assert after["mr1"]["read_warning"] == match_evidence.PAIR_DISPUTED
        activity.undo(api, {"id": res["activity_id"]})
        restored = {r["card_id"]: r for r in app.read_catalogue(root)[1]}
        assert restored["mr1"]["corners_seen"] == "4" and restored["mr1"]["measurement_revision"] == run["id"]
        assert restored["mr2"]["protection"] == ""
