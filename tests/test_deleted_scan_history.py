"""An undoable deletion cannot erase a page conflict or revive an estimate."""

import pytest

from card_grading import activity, app, capture, capture_quality, evidence_checks, page_identity
from test_folder_integrity import local as local
from test_paper_pair_identity import flagged, payload
from test_retired_pages import pictures, rows
from test_saved_partner_evidence import add, alternative, retake


def delete(api, cid):
    current = next(r for r in rows(api) if r["card_id"] == cid)
    return api.delete_card(cid, version=activity.version(current))


@pytest.mark.parametrize("kind", ["paper", "photo"])
@pytest.mark.parametrize("change", ["original", "retired", "working", "both"])
@pytest.mark.parametrize("turn", [True, False])
def test_deleted_sources_keep_their_earlier_partners_and_crops(local, kind, change, turn):
    a, b, c, d, e = pictures()
    owner = add(local, (a, b), kind=kind)
    cid = owner["card_id"]
    data = local.image(owner["back_file"], None)[0] if change == "working" else b
    if change != "original":
        retake(local, cid, "back", c)
    if change == "both":
        retake(local, cid, "front", e)
    request = payload([(d, alternative(data, turn))], "named")
    assert flagged(capture_quality.check(local, request)["items"]) == [1]
    change = delete(local, cid)
    assert rows(local) == []
    assert flagged(capture_quality.check(local, request)["items"]) == [1]
    local.upload_cards(request, scan_folder=True)
    later, = rows(local)
    assert capture.pair_flagged(later) and not later.get("protection")
    activity.undo(local, {"id": change["activity_id"]})
    assert capture.pair_flagged(rows(local)[1])


@pytest.mark.parametrize("retake_first", [False, True])
def test_a_mixed_pair_remains_held_through_delete_restore_delete(local, retake_first):
    a, b, c, d, _ = pictures()
    owner = add(local, (a, b))["card_id"]
    if retake_first:
        retake(local, owner, "back", c)
    mixed = add(local, (d, alternative(b, True)))
    assert capture.pair_flagged(mixed)
    cid = mixed["card_id"]
    # Older imports could accept this pair without an intake flag.
    fields, both = app.read_catalogue(local.library)
    both[1].update(capture_checks="", note="")
    app.write_catalogue(local.library, fields, both)

    def held():
        present = rows(local)
        assert cid in page_identity.disputed(local.library, present)
        assert evidence_checks.problem(local.library, present, cid, grading=True) == "pair"

    held()
    for _ in range(2):
        event = delete(local, owner)
        held()
        assert not rows(local)[0].get("protection")
        activity.undo(local, {"id": event["activity_id"]})
        held()


def test_deletion_keeps_original_pair_and_independent_scans_usable(local):
    a, b, c, d, _ = pictures()
    owner = add(local, (a, b))["card_id"]
    delete(local, owner)
    request = payload([(alternative(a, True), b), (c, d)], "named")
    assert not flagged(capture_quality.check(local, request)["items"])
    local.upload_cards(request, scan_folder=True)
    assert not any(capture.pair_flagged(r) for r in rows(local))
    assert not page_identity.disputed(local.library, rows(local))
