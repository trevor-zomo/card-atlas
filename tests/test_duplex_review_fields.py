"""Projected grades must be reproducible from the recorded faces and measurements."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, evidence_checks, prices, scan_backing
from card_grading import measurement_review as review
from test_clipped_centering import _plain_passes
from test_front_only_review import save
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _open_app


@pytest.mark.parametrize("missing", ["front", "both", "back"])
def test_legacy_scan_cannot_claim_measurements_from_absent_faces(tmp_path, missing):
    row = _plain_passes(tmp_path, clipped=False)[0]
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row.update(status="ok", year="1989", brand="TOPPS", card_number="1", player="PLAYER A",
               card_code="1989-TOPPS-1-PLAYERA", read_by="hand", price_product=prices.BY_HAND,
               price_ungraded="2.00", price_psa9="200.00", triage="submit",
               corners_seen="4", back_corners_seen="4", condition_grade="9", centering_worst="50",
               centering_left_right="50/50", centering_top_bottom="50/50", scan_grade="9",
               feed_edge_ceilings="[]")
    for side in ("front", "back"):
        if missing in (side, "both"):
            row[side + "_file"] = ""
    app.write_catalogue(tmp_path, [], [row])
    before = app.read_catalogue(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        shown, = api.state()["cards"]
        assert not any(shown.get(k) for k in ("scan_grade", "condition_grade", "centering_worst", "back_corners_seen"))
        assert not shown["submission_eligible"]
        assert "At most 9" not in api.submission_csv().decode()
        assert evidence_checks.holds(tmp_path, before[1], grading=True)[row["card_id"]] == "missing"
    assert app.read_catalogue(tmp_path) == before


@pytest.mark.parametrize("damage", ["absent", "empty", "wrong_type", "grade", "zero"])
def test_malformed_duplex_preview_cannot_publish_or_apply_a_limit(tmp_path, damage):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row["status"] = "ok"
    app_cards.measure_centering(tmp_path, [row], [row])
    assert row["scan_grade"] == "8"

    def mutate(change):
        if damage == "absent":
            change.pop("signature")
        elif damage in ("empty", "wrong_type"):
            change["signature"] = "" if damage == "empty" else ["signature"]
        else:
            change["after"]["scan_grade"] = "10" if damage == "grade" else "0"

    saved, rid = save(tmp_path, row, mutate=mutate)
    shown, = review.history(tmp_path, rid)["changes"]
    assert shown["remeasure"] and shown["new"] is None
    with closing(_open_app(tmp_path)) as api:
        with pytest.raises(app.ApiError) as error:
            review.decide(api, dict(action="apply", run_id=rid, card_ids=[row["card_id"]]))
        assert error.value.status == 409
        assert review._load(tmp_path, rid)["changes"][0]["state"] == "pending"
    assert app.read_catalogue(tmp_path)[1] == saved


@pytest.mark.parametrize("field", [scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA])
@pytest.mark.parametrize("bad", [["x"], 9, {}, False])
def test_non_text_group_receipt_cannot_approve_otherwise_valid_evidence(tmp_path, field, bad):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row["status"] = "ok"
    app_cards.measure_centering(tmp_path, [row], [row])
    assert evidence_checks.joint_measurement(tmp_path, [row])
    assert not evidence_checks.joint_measurement(tmp_path, [row | {field: bad}])
