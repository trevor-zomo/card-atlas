"""Earlier protected sources and rendered copies remain evidence after editing."""

import pytest

from card_grading import activity, app, capture, capture_quality, evidence_checks, page_identity, protection
from test_folder_integrity import local as local
from test_folder_integrity import photo
from test_paper_pair_identity import comment, flagged, payload
from test_saved_partner_evidence import add, alternative, retake


def pictures():
    return [photo(i, "JPEG") for i in range(1, 6)]


def rows(api):
    return app.read_catalogue(api.library)[1]


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("kind", ["turn", "replace"])
@pytest.mark.parametrize("wrapper", ["same", "metadata", "quarter"])
def test_earlier_side_with_a_different_partner_is_still_under_review(local, first, kind, wrapper):
    a, b, c, d, _ = pictures()
    saved = add(local, (a, b), kind="protected" if first else "paper")
    owner = saved["card_id"]
    if kind == "turn":
        b = local.image(saved["back_file"], None)[0]
        local.rotate_card(owner, "back", 180)
    else:
        retake(local, owner, "back", c)
    if not first:
        local.update_card(owner, {"protection": "manual"})
    replay = b if wrapper == "same" else alternative(b, wrapper == "quarter")
    request = payload([(d, replay)], "named")
    assert flagged(capture_quality.check(local, request)["items"]) == [1]
    local.upload_cards(request, scan_folder=True)
    donor, held = rows(local)
    assert not capture.pair_flagged(donor)
    assert capture.pair_flagged(held) and held["protection"] == protection.REUSED
    assert protection.shared(local.library, [donor, held]) == {held["card_id"]: owner}
    assert not page_identity.disputed(local.library, [donor, held])
    # Also protect an older catalogue without the import-time flags.
    stripped = held | dict(capture_checks="", note="", protection="")
    assert evidence_checks.problem(local.library, [donor, stripped], held["card_id"], grading=True) == "pair"


@pytest.mark.parametrize("change", ["turn", "replace"])
def test_both_previous_sides_require_explicit_release_even_after_both_change(local, change):
    a, b, c, d, _ = pictures()
    saved = add(local, (a, b), kind="protected")
    cid = saved["card_id"]
    if change == "turn":
        a, b = [local.image(saved[side + "_file"], None)[0] for side in ("front", "back")]
        for side in ("front", "back"):
            local.rotate_card(cid, side, 180)
    else:
        retake(local, cid, "back", c)
        retake(local, cid, "front", d)
    repeat = add(local, (comment(a), comment(b)), layout="alternating")
    assert repeat["protection"] == protection.REUSED
    with pytest.raises(app.ApiError, match="protected image"):
        local.update_card(repeat["card_id"], {"protection": ""})
    assert not page_identity.disputed(local.library, rows(local))
    local.update_card(cid, {"protection": ""})
    local.update_card(repeat["card_id"], {"protection": ""})
    assert not any(protection.held(row) for row in rows(local))
    assert capture.pair_flagged(repeat) == (change == "turn")


def test_undo_remembers_the_outgoing_photo_without_disputing_the_restored_one(local):
    a, b, c, d, _ = pictures()
    original = add(local, (a, b), kind="protected")
    cid = original["card_id"]
    action = retake(local, cid, "back", c)
    activity.undo(local, {"id": action["activity_id"]})
    assert rows(local)[0]["back_input_sha256"] == original["back_input_sha256"]
    replay = add(local, (d, comment(c)))
    assert replay["protection"] == protection.REUSED and capture.pair_flagged(replay)
    assert not page_identity.disputed(local.library, rows(local))


def test_retired_page_cannot_be_reintroduced_as_a_repair_of_another_card(local):
    a, b, c, d, e = pictures()
    donor = add(local, (a, b), kind="protected")
    target = add(local, (c, d))
    retake(local, donor["card_id"], "back", e)
    with pytest.raises(app.ApiError, match="reuses a page"):
        retake(local, target["card_id"], "back", comment(b))
    assert not page_identity.disputed(local.library, rows(local))


def test_retired_pages_do_not_invalidate_valid_corrections_and_distinct_copies(local):
    a, b, c, d, e = pictures()
    donor = add(local, (a, b), kind="protected")
    retake(local, donor["card_id"], "back", c)
    other = add(local, (d, e))
    assert not capture.pair_flagged(other) and not protection.held(other)
    assert not page_identity.disputed(local.library, rows(local))
    assert not protection.shared(local.library, rows(local))
