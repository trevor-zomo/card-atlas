"""Changing links must not certify an unexplained change to a measured face."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    catalogue,
    duplicates,
    evidence_checks,
    measurement_review,
    protection,
    scan_backing,
)
from test_clipped_centering import _plain_passes
from test_delete_split_swap_guards import _setup_protected_peer_group
from test_independent_decisions import CODE, FIELDS, OWNER, PEER, row
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id

DONOR = "Box1-0003"
MEDIA = scan_backing.MEASURE_MEDIA


def _group(root, linked, revision, copied):
    app.save_settings(root, {"auto": False, "notify": False})
    owner, repeat = _plain_passes(root, clipped=False)
    owner.update(card_id=OWNER, batch="Box1", status="ok", read_by="hand", card_code=CODE, **FIELDS)
    repeat.update(card_id=PEER, batch="Box1", status="ok", read_by="hand", same_as=OWNER,
                  duplicate=duplicates.RESCAN, card_code=CODE, **FIELDS)
    loose = [owner, repeat] if linked else [owner]
    peer = row(root, DONOR, shade=10, same_as=OWNER, duplicate=duplicates.RESCAN,
               protection=protection.MANUAL, read_by="hand")
    if not revision:
        app_cards.measure_centering(root, loose, loose)
    app.write_catalogue(root, [], [*loose, peer])
    if revision:
        with closing(_open_app(root)) as api:
            assert api.measure_card(OWNER)["measurement_run"]["saved"] == 1
        if revision == "pruned":
            catalogue.commit_review(root, lambda db: db.execute("DELETE FROM measurement_runs"))
    columns, rows = app.read_catalogue(root)
    seal = rows[0][MEDIA]
    assert len(seal.split("|")) == len(loose) and all(r[MEDIA] == seal for r in rows[:-1])
    if copied:
        rows[-1][MEDIA] = seal
        app.write_catalogue(root, columns, rows)
    return seal


def _alter(path):
    with Image.open(path) as source:
        edited = source.copy()
    edited.paste((13, 15, 17), (810, 1010, 830, 1030))
    edited.save(path, quality=95, dpi=(600, 600))


def _detach(api, method):
    if method == "delete":
        api.delete_card(DONOR)
    elif method == "separate":
        api.update_card(DONOR, {"duplicate": duplicates.COPY})
    else:
        api.decide_duplicates({"card_ids": [DONOR], "duplicate": duplicates.COPY})


@pytest.mark.parametrize("method", ["delete", "separate", "bulk"])
@pytest.mark.parametrize("linked,revision,copied", [
    (False, "pruned", False), (False, "", True), (True, "", False), (True, "live", True),
])
def test_departure_does_not_measure_changed_pixels_as_a_new_scan(tmp_path, method, linked, revision, copied):
    seal = _group(tmp_path, linked, revision, copied)
    image = tmp_path / _by_id(tmp_path)[OWNER]["front_file"]
    _alter(image)
    changed = image.read_bytes()
    with closing(_open_app(tmp_path)) as api:
        _detach(api, method)
    with closing(_open_app(tmp_path)) as reopened:
        assert _by_id(tmp_path)[OWNER][MEDIA] == seal
        stages = ["remaining", "separate"] if linked else ["remaining"]
        for stage in stages:
            if stage == "separate":
                reopened.update_card(PEER, {"duplicate": duplicates.COPY})
            assert image.read_bytes() == changed
            rows = app.read_catalogue(tmp_path)[1]
            assert evidence_checks.problem(tmp_path, rows, OWNER, grading=True) in scan_backing.MEASUREMENT_RECHECKS
            shown = next(r for r in reopened.state()["cards"] if r["card_id"] == OWNER)
            assert not shown.get("ai_grade") and not shown.get("scan_grade")
            assert shown.get("measurement_hold")


def test_no_reappearance_of_uncertified_corners_when_protected_peer_leaves(tmp_path):
    _setup_protected_peer_group(tmp_path, peer_mode="manual")
    columns, rows = app.read_catalogue(tmp_path)
    for participant in rows:
        participant[MEDIA] = "b" * 64
        participant["measurement_revision"] = ""
    app.write_catalogue(tmp_path, columns, rows)
    with closing(_open_app(tmp_path)) as api:
        before = next(r for r in api.state()["cards"] if r["card_id"] == OWNER)
        assert not before["corners_seen"]
        api.delete_card(PEER)
    with closing(_open_app(tmp_path)) as api:
        state = api.state()
        shown = next(r for r in state["cards"] if r["card_id"] == OWNER)
        assert not any(shown.get(k) for k in ("scan_grade", "ai_grade", "corners_seen", "back_corners_seen",
                                             "centering_worst", "grade_value", "measured_sites"))
        assert shown.get("measurement_hold")
        assert state["submission"]["net"] == "-25.00"
        # An intentional remeasurement of the loose card can replace a disputed proposal.
        run = api.measure_card(OWNER)["measurement_run"]
        assert run["pending"] == 1 and not run["saved"]
        assert _by_id(tmp_path)[OWNER][MEDIA] == "b" * 64
        measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        fresh = _by_id(tmp_path)[OWNER]
        assert fresh[MEDIA] not in ("", "b" * 64) and fresh["scan_grade"] == "8"
        assert fresh["condition_grade"] == "9" and "earlier condition limit" in fresh["condition_note"]
        assert fresh["corners_seen"] == fresh["back_corners_seen"] == "4"
        assert not evidence_checks.problem(tmp_path, [fresh], OWNER, grading=True)
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert change["before"][OWNER][MEDIA] == "b" * 64
        assert change["before"][OWNER]["condition_grade"] == "9"
        assert "earlier condition limit" in change["reason"]
    with closing(_open_app(tmp_path)) as api:
        shown = next(r for r in api.state()["cards"] if r["card_id"] == OWNER)
        assert shown["scan_grade"] == "8" and shown["condition_grade"] == "9"
        assert not shown["ai_grade"] and not shown.get("measurement_hold")
        # On unchanged source pixels a second assessment must not shed the carried limit.
        replay = api.measure_card(OWNER)["measurement_run"]
        assert not replay["saved"]
        assert _by_id(tmp_path)[OWNER]["condition_grade"] == "9"
        if replay["pending"]:
            proposal, = measurement_review._load(tmp_path, replay["id"])["changes"]
            assert proposal["after"]["condition_grade"] == "9"


@pytest.mark.parametrize("field,value", [
    ("corner_wear", "0.82"),
    ("border_marks", "0.75"),
    ("condition_note", "back bottom-left corner worn back 0.42 mm"),
    ("condition_grade", "7"),
    ("condition_grade", "invalid"),
])
def test_tighter_centering_does_not_rehabilitate_an_earlier_adverse_reading(tmp_path, field, value):
    _setup_protected_peer_group(tmp_path, peer_mode="manual")
    columns, rows = app.read_catalogue(tmp_path)
    for participant in rows:
        participant[MEDIA] = "b" * 64
        participant["measurement_revision"] = ""
        participant[field] = value
    app.write_catalogue(tmp_path, columns, rows)
    with closing(_open_app(tmp_path)) as api:
        api.delete_card(PEER)
        original = _by_id(tmp_path)[OWNER]
        assert original[field] == value
        run = api.measure_card(OWNER)["measurement_run"]
        assert run["protected"] == 1 and not run["pending"] and not run["saved"]
        with pytest.raises(app.ApiError):
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert _by_id(tmp_path)[OWNER] == original
