"""A low centering cap cannot hide the loss of prior condition evidence."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, catalogue, scans
from card_grading import measurement_review as review
from test_clipped_centering import _plain_passes
from test_independent_decisions import CODE, FIELDS, OWNER
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id


def _off_center(root, **fields):
    app.save_settings(root, {"auto": False, "notify": False})
    saved = _plain_passes(root, clipped=True)[0]
    front = Image.new("RGB", (1556, 2156), (198, 207, 215))
    front.paste((245, 245, 238), (28, 28, 1528, 2128))
    front.paste((190, 55, 65), (178, 128, 1478, 2028))
    front.paste((50, 165, 85), (700, 956, 1160, 1376))
    front.paste((240, 232, 210), (310, 1550, 860, 1690))
    front = front.crop((0, 98, front.width, front.height))
    scans.mark_edge(front, "top")
    front.save(root / saved["front_file"], quality=95, dpi=(600, 600), comment=front.info["comment"])
    saved.update(card_id=OWNER, batch="Box1", status="ok", read_by="hand", card_code=CODE, **FIELDS,
                 corners_seen="4", back_corners_seen="4", condition_grade="7", scan_grade="7",
                 centering_left_right="75/25", centering_top_bottom="50/50", centering_worst="75",
                 feed_edge_ceilings="[]", measurement_media_sha256="b" * 64)
    saved.update(fields)
    app.write_catalogue(root, [], [saved])
    return _by_id(root)[OWNER]


@pytest.mark.parametrize("old", [
    dict(corner_wear="0.31", condition_note="front bottom-left corner worn back 0.31 mm; "
         "front top-left corner worn back 0.25 mm"),
    dict(condition_grade="9", corner_wear="0.25"),
    dict(condition_grade="9", border_marks="0.40"),
    dict(condition_grade="9", condition_note="other damage; front top-right corner discoloured"),
    dict(condition_grade="9", condition_note="front bottom-left corner worn back 0.31 mm"),
    dict(condition_grade="9", condition_note="front bottom border marked"),
    dict(condition_grade="7"),
])
def test_corrective_preview_cannot_trade_missing_damage_for_worse_centering(tmp_path, old):
    saved = _off_center(tmp_path, **old)
    with closing(_open_app(tmp_path)) as service:
        summary = service.measure_card(OWNER)["measurement_run"]
        run = review._load(tmp_path, summary["id"])
        change, = run["changes"]
        assert change["new"] == 6 and change["after"]["condition_grade"] == "9"
        assert float(change["after"]["corner_wear"]) < 0.1
        assert summary["protected"] == 1 and not summary["saved"] and not summary["pending"]
        if "top-left" in saved["condition_note"]:
            assert "front top-left corner" in change["locations"]
        with pytest.raises(app.ApiError):
            review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    assert _by_id(tmp_path)[OWNER] == saved


def test_earlier_pending_change_is_checked_again_before_display_and_apply(tmp_path):
    saved = _off_center(tmp_path, corner_wear="0.25")
    with closing(_open_app(tmp_path)) as service:
        summary = service.measure_card(OWNER)["measurement_run"]
        change, = review._load(tmp_path, summary["id"])["changes"]
        # Recreate a pending change from the earlier review rules, retaining
        # the real receipt and leaving both images untouched.
        change.update(state="pending", reason="Previous method")
        run = review._new_run("Earlier comparison", 1, [change])
        catalogue.commit_review(tmp_path, lambda db: review._store(run, db))
    with closing(_open_app(tmp_path)) as service:
        preview, = review.history(tmp_path, run["id"])["changes"]
        assert preview.get("remeasure") and preview["new"] is None
        with pytest.raises(app.ApiError) as err:
            review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert err.value.status == 409
    assert _by_id(tmp_path)[OWNER] == saved
