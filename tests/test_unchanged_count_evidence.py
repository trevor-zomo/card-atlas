"""Corrective reviews must protect earlier evidence even when the count did not change."""

from contextlib import closing

import pytest

from card_grading import (
    app,
    app_cards,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    prices,
    protection,
    scan_backing,
)
from card_grading import measurement_review as review
from test_changed_measurement_sources import _alter
from test_clipped_centering import _plain_passes
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_protection_activity_restore import _open_app
from test_rim_holds import _archived_group
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

MEDIA = scan_backing.MEASURE_MEDIA


def _scans(library, route):
    app.save_settings(library, {"auto": False, "notify": False})
    if route == "archive":
        rows = _archived_group(library, "", "front", False)[:1]
    else:
        rows = _plain_passes(library, clipped=False)[:2 if route == "two" else 1]
    for i, row in enumerate(rows):
        row.update(card_id=PEER if i else OWNER, same_as=OWNER if i else "",
                   duplicate=duplicates.RESCAN if i else "", batch="Box1", status="ok", read_by="hand",
                   card_code=CODE, **FIELDS, price_product=prices.BY_HAND, price_ungraded="2.00", price_psa8="80.00")
    return rows


@pytest.mark.parametrize("route", ["unsealed", "two", "archive"])
@pytest.mark.parametrize("grade", ["5", "8"])
def test_unchanged_count_cannot_authorize_lost_wear_or_a_higher_grade(tmp_path, route, grade):
    rows = _scans(tmp_path, route)
    for row in rows:
        row.update(corners_seen="4", back_corners_seen="4", condition_grade=grade, scan_grade=grade,
                   centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
                   corner_wear="0.35", border_marks="0.40", feed_edge_ceilings="[]",
                   condition_note="front bottom-left corner worn back 0.35 mm",
                   measurement_media_sha256="" if route == "unsealed" else "b" * 64)
        if route == "archive":
            row[scan_backing.COLUMN] = "|".join(sorted(scan_backing.SITES))
            scan_backing.bind_assessment([row], row)
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        change, = review._load(tmp_path, run["id"])["changes"]
        assert change["after"]["corners_seen"] == change["after"]["back_corners_seen"] == "4"
        assert run["protected"] == 1 and not run["saved"] and not run["pending"]
        assert app.read_catalogue(tmp_path)[1] == before
        # Exercise old, previously actionable previews which predate the dispute flag.
        change.update(state="pending", reason="Earlier proposal")
        change.pop("unverified_prior", None)
        earlier = review._new_run("Earlier method", 1, [change])
        catalogue.commit_review(tmp_path, lambda db: review._store(earlier, db))
    with closing(_open_app(tmp_path)) as service:
        pending, = review.history(tmp_path, earlier["id"])["changes"]
        assert pending["remeasure"] and pending["new"] is None
        with pytest.raises(app.ApiError) as error:
            review.decide(service, dict(action="apply", run_id=earlier["id"], card_ids=[OWNER]))
        assert error.value.status == 409
        assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("index", [0, 1])
def test_changed_face_of_a_linked_pair_requires_deliberate_review(tmp_path, index):
    rows = _scans(tmp_path, "two")
    app_cards.measure_centering(tmp_path, rows, rows)
    assert evidence_checks.joint_measurement(tmp_path, rows)
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    _alter(tmp_path / rows[index]["front_file"])
    assert evidence_checks.problem(tmp_path, before, OWNER, grading=True)
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        assert not run["saved"] and run["pending"] + run["protected"] == 1
        assert app.read_catalogue(tmp_path)[1] == before
    with closing(_open_app(tmp_path)) as service:
        card = next(c for c in service.state()["cards"] if c["card_id"] == OWNER)
        assert card["measurement_hold"] and not card["submission_eligible"] and not card["scan_grade"]


@pytest.mark.parametrize("peer", [False, True])
def test_old_model_pair_disagreement_cannot_be_cleared_by_measuring(tmp_path, peer):
    owner, repeat = _scans(tmp_path, "two")
    app_cards.measure_centering(tmp_path, [owner], [owner])
    owner[MEDIA] = ""
    owner.update(ai_media_sha256=grader.pair_digest(tmp_path, owner), ai_grade="8", ai_expected="8.00",
                 ai_model="earlier", ai_probs=grader.format_probs({8: 1.0}))
    owner[grader.AI_EVIDENCE] = grader._evidence(owner, result=True)
    repeat.update(protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [owner, repeat] if peer else [owner])
    _alter(tmp_path / owner["front_file"])
    with closing(_open_app(tmp_path)) as service:
        if peer:
            service.delete_card(PEER)
        before = app.read_catalogue(tmp_path)[1]
        assert evidence_checks.problem(tmp_path, before, OWNER, grading=True) == "missing"
        assert evidence_checks.problem(tmp_path, before, OWNER) == "missing"
        run = service.measure_card(OWNER)["measurement_run"]
        assert run["protected"] == 1 and not run["pending"] and not run["saved"]
        with pytest.raises(app.ApiError):
            review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    with closing(_open_app(tmp_path)) as service:
        assert app.read_catalogue(tmp_path)[1] == before
        assert not service.state()["cards"][0]["submission_eligible"]
