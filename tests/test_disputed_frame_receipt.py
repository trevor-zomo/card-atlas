"""A bad seal invalidates both faces even if only one outline is disputed."""

import csv
import io
from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, duplicates, evidence_checks, grader, prices, protection, scan_backing
from test_clipped_centering import paper
from test_independent_decisions import CODE, FIELDS, OWNER, PEER, row
from test_protection_activity_restore import _open_app
from test_review_receipt_migration import prior_receipt
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id
from test_wide_scan_surround import page


def _capture(root, disputed):
    app.save_settings(root, {"auto": False, "notify": False})
    (root / "images/Box1").mkdir(parents=True)
    saved = dict(card_id=OWNER, batch="Box1", status="ok", read_by="hand", dpi="300", position="1",
                 scanned_at="2026-12-28T12:00:00", card_code=CODE, corners_seen="4", back_corners_seen="4",
                 scan_grade="9", condition_grade="9", centering_worst="50", centering_left_right="50/50",
                 centering_top_bottom="50/50", feed_edge_ceilings="[]", **FIELDS)
    for side in ("front", "back"):
        image = page(50, "flat") if side == disputed else paper(100, 100, reverse=side == "back").resize((750, 1050))
        name = f"images/Box1/{OWNER}_{side}.jpg"
        saved[side + "_file"] = name
        image.save(root / name, dpi=(300, 300), quality=95)
    saved[scan_backing.MEASURE_MEDIA] = prior_receipt(root, saved, "stock-frame-v13:")
    return saved


@pytest.mark.parametrize("disputed,other", [("front", "back"), ("back", "front")])
@pytest.mark.parametrize("change", ["intact", "other_image", "copied_seal", "malformed", "duplicate"])
def test_unaffected_face_requires_an_intact_receipt(tmp_path, disputed, other, change):
    saved = _capture(tmp_path, disputed)
    media = scan_backing.MEASURE_MEDIA
    cards = [saved]
    if change == "copied_seal":
        peer = row(tmp_path, PEER, shade=10, same_as=OWNER, duplicate=duplicates.RESCAN,
                   protection=protection.MANUAL, read_by="hand")
        saved[media] = peer[media] = "b" * 64
        cards.append(peer)
    elif change == "malformed":
        saved[media] = "unknown"
    elif change == "duplicate":
        saved[media] += "|" + saved[media]
    app.write_catalogue(tmp_path, [], cards)
    if change == "other_image":
        path = tmp_path / saved[other + "_file"]
        with Image.open(path) as image:
            altered = image.copy()
        altered.paste("navy", (228, 312, 256, 344))
        altered.save(path, quality=95, dpi=(300, 300))
    with closing(_open_app(tmp_path)) as service:
        if change == "copied_seal":
            service.delete_card(PEER)
        state = next(card for card in service.state()["cards"] if card["card_id"] == OWNER)
        edited = service.update_card(OWNER, {"note": "review"})
    current = _by_id(tmp_path)[OWNER]
    assert current[media] == saved[media]
    assert current["corners_seen"] == current["back_corners_seen"] == "4"
    hold = evidence_checks.problem(tmp_path, [current], OWNER, grading=True)
    if change == "intact":
        assert grader.measurement_binding(tmp_path, current) == (saved[media], True)
        assert scan_backing.FRAME_RECHECKS[hold] == {disputed}
        for view in (state, edited):
            assert view["back_corners_seen" if other == "back" else "corners_seen"] == "4"
        return
    assert scan_backing.UNBOUND_FRAME_RECHECKS[hold] == {disputed}
    for view in (state, edited):
        assert view.get("measurement_hold") and not view.get("measurement_history_only")
        assert not any(view.get(k) for k in ("corners_seen", "back_corners_seen", "centering_worst",
                                             "centering_left_right", "centering_top_bottom", "condition_grade",
                                             "scan_grade", "ai_grade", "grading_gain"))
        assert not any(view["grade_review"].get(key) for key in ("front_corners", "back_corners"))


@pytest.mark.parametrize("disputed", ["front", "back"])
@pytest.mark.parametrize("receipts", ["none", "solo_and_missing", "two_solo", "one_intact"])
def test_only_bound_measurements_on_the_other_face_can_reach_catalogue_and_export(tmp_path, disputed, receipts):
    owner = _capture(tmp_path, disputed)
    owner.update(triage="submit", price_product=prices.BY_HAND, price_psa9="200.00", price_ungraded="2.00")
    cards = [owner]
    key = scan_backing.MEASURE_MEDIA
    if receipts == "none":
        owner[key] = ""
        other = "back" if disputed == "front" else "front"
        Image.new("RGB", (750, 1050), (30, 30, 30)).save(tmp_path / owner[other + "_file"], dpi=(300, 300))
    elif receipts != "one_intact":
        peer = dict(owner, card_id=PEER, position="2", same_as=OWNER, duplicate=duplicates.RESCAN,
                    scanned_at="2026-12-28T13:00:00", triage="")
        for side in ("front_file", "back_file"):
            peer[side] = owner[side].replace(OWNER, PEER)
            with Image.open(tmp_path / owner[side]) as image:
                repeat = image.convert("RGB").point(lambda x: max(0, x - 2))
            repeat.save(tmp_path / peer[side], dpi=(300, 300), quality=95)
        peer[key] = prior_receipt(tmp_path, peer, "stock-frame-v13:") if receipts == "two_solo" else ""
        cards.append(peer)
    app.write_catalogue(tmp_path, [], cards)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        state = next(card for card in service.state()["cards"] if card["card_id"] == OWNER)
        edited = service.update_card(OWNER, {"note": "review"})
    with closing(_open_app(tmp_path)) as service:
        reopened = next(card for card in service.state()["cards"] if card["card_id"] == OWNER)
        exported, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    after = app.read_catalogue(tmp_path)[1]
    for rows in (before, after):
        hold = evidence_checks.problem(tmp_path, rows, OWNER, grading=True)
        expected = scan_backing.OUTLINE_RECHECKS if receipts == "one_intact" else scan_backing.UNBOUND_FRAME_RECHECKS
        assert expected[hold] == {disputed}
        assert [r[key] for r in rows] == [r[key] for r in cards]
        assert all(r["corners_seen"] == r["back_corners_seen"] == "4" for r in rows)
    front = receipts == "one_intact" and disputed == "back"
    for view in (state, edited, reopened):
        assert not view.get("scan_grade") and not view.get("condition_grade")
        assert (view.get("corners_seen") or "") == ("4" if front else "")
        back = receipts == "one_intact" and disputed == "front"
        assert (view.get("back_corners_seen") or "") == ("4" if back else "")
    assert exported["centering_left_right"] == exported["centering_top_bottom"] == ("50/50" if front else "")
    assert not exported["scan_grade"] and not exported["judged_grade"] and not exported["est_net_gain"]


@pytest.mark.parametrize("disputed", ["front", "back"])
@pytest.mark.parametrize("conflict", [
    "corner_count", "centering", "damage", "linked_and_solo", "two_versions", "intact",
])
def test_joint_legacy_receipts_require_one_consistent_reading(tmp_path, disputed, conflict):
    owner = _capture(tmp_path, disputed)
    other = "back" if disputed == "front" else "front"
    if conflict in ("corner_count", "linked_and_solo", "two_versions"):
        Image.new("RGB", (750, 1050), (30, 30, 30)).save(tmp_path / owner[other + "_file"], dpi=(300, 300))
    peer = dict(owner, card_id=PEER, position="2", same_as=OWNER, duplicate=duplicates.RESCAN,
                scanned_at="2026-12-28T13:00:00")
    for side in ("front_file", "back_file"):
        peer[side] = owner[side].replace(OWNER, PEER)
        with Image.open(tmp_path / owner[side]) as image:
            repeat = image.convert("RGB").point(lambda x: min(255, x + 3))
        repeat.save(tmp_path / peer[side], dpi=(300, 300), quality=95)
    if conflict == "corner_count":
        peer.update(corners_seen="2", back_corners_seen="2", condition_grade="7", scan_grade="7")
    elif conflict == "centering":
        peer.update(centering_left_right="45/55", centering_worst="55")
    elif conflict == "damage":
        peer.update(corner_wear="0.35", condition_note="front bottom-left corner worn back 0.35 mm")
    media = scan_backing.MEASURE_MEDIA
    first = (grader.measurement_seal(grader.measurement_source(tmp_path, owner), owner, owner, linked=True)
             if conflict == "linked_and_solo" else prior_receipt(tmp_path, owner, "stock-frame-v13:"))
    version = "stock-frame-v14:" if conflict == "two_versions" else "stock-frame-v13:"
    seal = "|".join(sorted((first, prior_receipt(tmp_path, peer, version))))
    owner[media] = peer[media] = seal
    app.write_catalogue(tmp_path, [], [peer, owner])
    rows = app.read_catalogue(tmp_path)[1]
    for ordered in (rows, rows[::-1]):
        assert all(grader.measurement_binding(tmp_path, r)[0] in seal.split("|") for r in ordered)
        hold = evidence_checks.problem(tmp_path, ordered, OWNER, grading=True)
        expected = scan_backing.OUTLINE_RECHECKS if conflict == "intact" else scan_backing.UNBOUND_FRAME_RECHECKS
        assert expected.get(hold) == {disputed}, hold
    with closing(_open_app(tmp_path)) as service:
        state = next(card for card in service.state()["cards"] if card["card_id"] == OWNER)
        assert not state.get("scan_grade") and not state.get("condition_grade")
        count = "back_corners_seen" if disputed == "front" else "corners_seen"
        assert (state.get(count) or "") == ("4" if conflict == "intact" else "")
    assert app.read_catalogue(tmp_path)[1] == rows
