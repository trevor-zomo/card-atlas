"""Repair removes a wrong partner. It must not make the retained earlier image unusable."""

import pytest

from card_grading import activity, app, capture, evidence_checks, page_history, page_identity
from test_folder_integrity import local as local
from test_retired_pages import pictures, rows
from test_saved_partner_evidence import add, alternative, retake


@pytest.mark.parametrize("old", [True, False])
@pytest.mark.parametrize("turn", [True, False])
def test_the_earlier_page_survives_a_verified_replacement_and_undo_restores_the_dispute(local, monkeypatch, old, turn):
    if old:
        monkeypatch.setattr(page_history, "remember", lambda *args, **options: None)
    a, b, c, d, e = pictures()
    first = add(local, (a, b))
    second = add(local, (c, alternative(b, turn)))
    assert capture.pair_flagged(second)
    columns, earlier = app.read_catalogue(local.library)
    earlier[1].update(capture_checks="", note="")
    app.write_catalogue(local.library, columns, earlier)
    ids = {first["card_id"], second["card_id"]}
    assert page_identity.disputed(local.library, rows(local)) == ids
    action = retake(local, second["card_id"], "back", d)
    fixed = rows(local)
    assert not any(capture.pair_flagged(r) for r in fixed)
    assert not page_identity.disputed(local.library, fixed)
    assert evidence_checks.problem(local.library, fixed, first["card_id"]) != "pair"
    # A previously known ID alone is insufficient if the surviving original is missing.
    path = local.library / first["front_original"]
    saved = path.read_bytes()
    path.unlink()
    assert page_identity.disputed(local.library, fixed) == {first["card_id"]}
    path.write_bytes(saved)
    assert not page_identity.disputed(local.library, fixed)
    activity.undo(local, {"id": action["activity_id"]})
    assert page_identity.disputed(local.library, rows(local)) == ids
    retake(local, second["card_id"], "back", e)
    assert not page_identity.disputed(local.library, rows(local))


@pytest.mark.parametrize("old", [True, False])
def test_a_later_wrong_partner_is_not_a_survivor_of_the_correction(local, monkeypatch, old):
    if old:
        monkeypatch.setattr(page_history, "remember", lambda *args, **options: None)
    a, b, c, d, _ = pictures()
    first = add(local, (a, b))
    retake(local, first["card_id"], "back", c)
    later = add(local, (d, alternative(b, True)))
    assert capture.pair_flagged(later)
    columns, records = app.read_catalogue(local.library)
    records[1].update(capture_checks="", note="")
    app.write_catalogue(local.library, columns, records)
    assert page_identity.disputed(local.library, rows(local)) == {later["card_id"]}
