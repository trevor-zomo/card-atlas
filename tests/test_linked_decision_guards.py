"""Linked evidence applies before recording a mark as well as before committing a decision."""

import json

import pytest

import test_quick_review
import test_returned_evidence
from card_grading import app, catalogue, evidence_checks, quick_review, specimens
from test_copy_positions import position, positions
from test_quick_review import request
from test_returned_evidence import ROSE, A, B, ledger, result
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

quick_api = test_quick_review.api
return_api = test_returned_evidence.api


def _link(service, problem, monkeypatch):
    columns, rows = app.read_catalogue(service.library)
    peer = rows[3]
    peer.update(duplicate="rescan", same_as="0")
    if problem == "pair":
        peer["capture_checks"] = json.dumps([{"code": "pair", "advice": "Check the back."}])
    if problem == "position":
        positions(monkeypatch, **{"0": position(1, "load"), "3": position(2, "load")})
    app.write_catalogue(service.library, columns, rows)
    if problem == "pair":
        assert evidence_checks.problem(service.library, rows, "0") == "pair"


@pytest.mark.parametrize("problem", ["pair", "position"])
@pytest.mark.parametrize("when", ["start", "mark", "finish"])
def test_quick_operations_block_the_affected_owner_only(quick_api, monkeypatch, problem, when):
    service = quick_api
    if when != "start":
        session = request(service, "start", size=25)
        assert {c["card_id"] for c in session["items"]} == {"0", "1", "5"}
        session = request(service, "mark", session, card_id="1", choice="confirm")
        if when == "finish":
            session = request(service, "mark", session, card_id="0", choice="confirm")
    _link(service, problem, monkeypatch)
    before = app.read_catalogue(service.library)
    if when != "start":
        with pytest.raises(app.ApiError) as err:
            if when == "mark":
                request(service, "mark", session, card_id="0", choice="confirm")
            else:
                request(service, "finish", session, choices={"0": "confirm", "1": "confirm"})
        assert err.value.status == 409
        assert quick_review._load(service.library) == session
        group = request(service, "open")
        assert {i["card_id"]: i["choice"] for i in group["items"]} == {"1": "confirm", "5": ""}
    else:
        group = request(service, "start", size=25)
        assert {c["card_id"] for c in group["items"]} == {"1", "5"}
    assert app.read_catalogue(service.library) == before


@pytest.mark.parametrize("field,value", [("player", "BOB J SMITH"), ("team", "Astros"), ("player_position", "P")])
def test_manual_identity_does_not_supersede_another_scans_pair_warning(quick_api, monkeypatch, field, value):
    _link(quick_api, "pair", monkeypatch)
    before = app.read_catalogue(quick_api.library)
    with pytest.raises(app.ApiError) as err:
        quick_api.update_card("0", {field: value})
    assert err.value.status == 409
    assert app.read_catalogue(quick_api.library) == before
    assert quick_api.update_card("0", {"note": "inspect"})["note"] == "inspect"


@pytest.mark.parametrize("mode", ["own", "triage", "bulk"])
def test_conflicting_returns_cannot_authorize_a_new_grade_or_submission(return_api, mode):
    service = return_api
    service.update_card(B, ROSE)
    service.update_card(B, {"duplicate": "copy"})
    result(service)
    result(service, B)
    catalogue.upsert_card(service.library, {"card_id": B, "duplicate": "rescan", "same_as": A})
    snapshot = app.read_catalogue(service.library)
    assert specimens.projections(service.library, snapshot[1])[A].conflict
    recorded = ledger(service)
    with pytest.raises(app.ApiError) as err:
        if mode == "bulk":
            service.set_triage(dict(card_ids=[A], triage="submit"))
        else:
            service.update_card(A, {"own_grade": "9"} if mode == "own" else {"triage": "submit"})
    assert err.value.status == 409
    assert app.read_catalogue(service.library) == snapshot and ledger(service) == recorded
    service.update_card(A, {"note": "Check returns"})
    assert ledger(service) == recorded
