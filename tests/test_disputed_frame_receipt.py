"""A bad seal invalidates both faces even if only one outline is disputed."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, duplicates, evidence_checks, grader, protection, scan_backing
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
