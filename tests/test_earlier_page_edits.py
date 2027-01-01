"""Recover earlier edits without rewriting the older catalogue or activity guards."""

import pytest

from card_grading import (
    activity,
    capture,
    capture_quality,
    evidence_checks,
    page_history,
    page_identity,
    protection,
)
from test_folder_integrity import local as local
from test_paper_pair_identity import comment, flagged, payload
from test_retired_pages import pictures, rows
from test_saved_partner_evidence import add, alternative, retake


@pytest.fixture
def earlier(monkeypatch, local):
    # Exercise the old journal format. The edits, stored photos and recovery
    # transactions are genuine. Only the new outgoing page stamp is absent.
    monkeypatch.setattr(page_history, "remember", lambda *args, **options: None)
    return local


@pytest.mark.parametrize("turn", [True, False])
@pytest.mark.parametrize("route", ["named", "alternating"])
@pytest.mark.parametrize("when", ["before", "later"])
def test_recover_former_partner_and_protection_without_mutating_a_prior_record(earlier, turn, route, when):
    api = earlier
    a, b, c, d, _ = pictures()
    first = add(api, (a, b), kind="protected" if when == "before" else "paper")
    cid = first["card_id"]
    if turn:
        b = api.image(first["back_file"], None)[0]
        api.rotate_card(cid, "back", 180)
    else:
        retake(api, cid, "back", c)
    if when == "later":
        api.update_card(cid, {"protection": "manual"})
    saved = rows(api), activity.history(api.library)
    assert not saved[0][0].get(page_history.COLUMN)
    replay = (d, alternative(b, route == "named"))
    assert flagged(capture_quality.check(api, payload([replay], route))["items"]) == [1]
    assert saved == (rows(api), activity.history(api.library))
    second = add(api, replay, layout=route)
    assert second["protection"] == protection.REUSED and capture.pair_flagged(second)
    stripped = second | dict(capture_checks="", note="", protection="")
    original = rows(api)[0]
    older = [original, stripped]
    assert protection.shared(api.library, older) == {second["card_id"]: cid}
    assert page_identity.disputed(api.library, older) == {second["card_id"]}
    assert evidence_checks.problem(api.library, older, second["card_id"], grading=True) == "pair"


def test_recover_both_originals_through_two_replacements(earlier):
    a, b, c, d, _ = pictures()
    cid = add(earlier, (a, b), kind="protected")["card_id"]
    retake(earlier, cid, "front", c)
    change = retake(earlier, cid, "back", d)
    assert not rows(earlier)[0].get(page_history.COLUMN)
    assert protection.held(add(earlier, (comment(a), comment(b))))
    assert not page_identity.disputed(earlier.library, rows(earlier))
    assert change["activity_id"]


def test_a_reversed_old_correction_remembers_an_outgoing_source(earlier):
    a, b, c, d, _ = pictures()
    cid = add(earlier, (a, b), kind="protected")["card_id"]
    act = retake(earlier, cid, "back", c)
    activity.undo(earlier, {"id": act["activity_id"]})
    repeated = add(earlier, (d, comment(c)))
    assert capture.pair_flagged(repeated) and repeated["protection"] == protection.REUSED


def test_deleted_protected_pages_do_not_return_as_loose_inputs(local):
    a, b, c, _, _ = pictures()
    cid = add(local, (a, b), kind="protected")["card_id"]
    local.delete_card(cid)
    new = add(local, (c, comment(b)))
    assert new["card_id"] != cid
    assert new["protection"] == protection.REUSED and capture.pair_flagged(new)
