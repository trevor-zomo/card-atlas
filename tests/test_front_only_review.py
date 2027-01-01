"""Archived single-face proposals only apply when the current reading agrees in full."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, catalogue, evidence_checks
from card_grading import measurement_review as review
from test_clipped_centering import _plain_passes
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_wide_scan_surround import page


def save(root, row, *, state="pending", mutate=None):
    app.save_settings(root, {"auto": False, "notify": False})
    app.write_catalogue(root, [], [row])
    rows = app.read_catalogue(root)[1]
    current, = rows
    cid = current["card_id"]
    change = dict(card_id=cid, batch=current["batch"], player="", old=8, new=9, previous_level="moderate",
                  reason="Previous method", previous_reason="", locations=[], level="moderate", state=state,
                  old_front="4", old_back="", front="4", back="", before={cid: review._snapshot(current)},
                  after={k: current.get(k) or "" for k in app_cards.MEASURE_COLUMNS},
                  signature=review._signature(root, rows), _restrictions=review.restrictions(rows))
    if mutate:
        mutate(change)
    run = review._new_run("Reading", 1, [change])
    catalogue.commit_review(root, lambda db: review._store(run, db))
    return rows, run["id"]


@pytest.mark.parametrize("state", ["pending", "dismissed", "undone"])
def test_old_single_face_preview_cannot_reaffirm_a_printed_frame(tmp_path, state):
    (tmp_path / "images").mkdir()
    page(50, "flat").save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=95)
    row = dict(card_id="first", batch="Box", front_file="images/f.jpg", back_file="", dpi="300", status="ok",
               corners_seen="4", condition_grade="9", centering_left_right="50/50", centering_top_bottom="50/50",
               centering_worst="50", scan_grade="9", feed_edge_ceilings="[]")
    rows, rid = save(tmp_path, row, state=state)
    held = evidence_checks.holds(tmp_path, rows, grading=True)
    assert held == {"first": "front_frame_recheck"}
    if state == "pending":
        shown, = review.history(tmp_path, rid)["changes"]
        assert shown["remeasure"] and shown["new"] is None
        with closing(app.CardApp(tmp_path, "", "")) as api:
            with pytest.raises(app.ApiError) as err:
                review.decide(api, dict(action="apply", card_ids=["first"], run_id=rid))
            assert err.value.status == 409
            assert review._load(tmp_path, rid)["changes"][0]["state"] == "pending"
    else:
        assert review.review_ids(tmp_path, rows, {}, held) == {"first"}
    assert app.read_catalogue(tmp_path)[1] == rows


def test_matching_single_face_preview_can_still_be_reviewed_and_undone(tmp_path):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row.update(status="ok", back_file="")
    app_cards.measure_centering(tmp_path, [row], [row])
    assert row.get("corners_seen")
    rows, rid = save(tmp_path, row)
    assert not review.history(tmp_path, rid)["changes"][0].get("remeasure")
    req = dict(run_id=rid, card_ids=[row["card_id"]])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert review.decide(api, req | {"action": "apply"})["saved"] == 1
        assert review.decide(api, req | {"action": "undo"})["undone"] == 1
    restored, = app.read_catalogue(tmp_path)[1]
    assert review._snapshot(restored) == review._snapshot(rows[0])


@pytest.mark.parametrize("problem", ["null", "list", "sites", "grade", "metadata", "invalid prior", "wrong prior",
                                     "blank", "omit scan_grade", "omit condition_grade", "omit back_corners_seen"])
def test_malformed_review_never_applies_or_overwrites_other_fields(tmp_path, problem):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row.update(status="ok")
    cid = row["card_id"]
    app_cards.measure_centering(tmp_path, [row], [row])

    def mutate(change):
        if problem in ("null", "list"):
            change["after"] = None if problem == "null" else ["scan_grade"]
        elif problem == "blank":
            assert change["after"]["scan_grade"] == "8"
            change["after"]["scan_grade"] = ""
        elif problem == "invalid prior":
            change["before"][cid] = None
        elif problem == "wrong prior":
            change["before"][cid]["player"] = "WRONG"
        elif problem.startswith("omit "):
            del change["after"][problem.removeprefix("omit ")]
        else:
            change["after"].update({"sites": {"backing_sites": ["front top-left"]},
                                    "grade": {"scan_grade": 10}, "metadata": {"player": "WRONG"}}[problem])

    rows, rid = save(tmp_path, row, mutate=mutate)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        before = review._load(tmp_path, rid)
        if "prior" not in problem:
            shown, = review.history(tmp_path, rid)["changes"]
            assert shown.get("remeasure") and shown["new"] is None
        with pytest.raises(app.ApiError) as err:
            review.decide(api, dict(action="apply", run_id=rid, card_ids=[cid]))
        assert err.value.status == 409
        assert review._load(tmp_path, rid) == before
        assert app.read_catalogue(tmp_path)[1] == rows
        assert review.decide(api, dict(action="dismiss", run_id=rid, card_ids=[cid]))["dismissed"] == 1


@pytest.mark.parametrize("problem", ["owner", "missing", "notice", "nested", "unknown"])
def test_damaged_saved_prior_cannot_rewrite_the_card_on_undo(tmp_path, problem):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row.update(status="ok", back_file="", player="PRESERVED")
    cid = row["card_id"]
    app_cards.measure_centering(tmp_path, [row], [row])
    _, rid = save(tmp_path, row)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        req = dict(run_id=rid, card_ids=[cid])
        review.decide(api, req | {"action": "apply"})
        rows = app.read_catalogue(tmp_path)[1]
        broken = review._load(tmp_path, rid)
        change = broken["changes"][0]
        if problem == "owner":
            change["before"][cid]["player"] = "WRONG"
        elif problem == "missing":
            change["before"][cid].pop("scan_grade")
        elif problem == "notice":
            change["before"][cid]["condition_note"] = ["invalid"]
        elif problem == "nested":
            change["before"] = None
        else:
            change["after"] = ["no readings"]
        catalogue.commit_review(tmp_path, lambda db: review._store(broken, db))
        with pytest.raises(app.ApiError) as err:
            review.decide(api, req | {"action": "undo"})
        assert err.value.status == 409
        assert review._load(tmp_path, rid) == broken
        assert app.read_catalogue(tmp_path)[1] == rows
