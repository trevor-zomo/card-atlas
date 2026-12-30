"""Receipt ownership follows the original pixels, readings and participating loose scans."""

from contextlib import closing

import pytest

from card_grading import (
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    protection,
    scan_backing,
)
from test_calibration_trial_import import restored_pair
from test_clipped_centering import _plain_passes
from test_delete_split_swap_guards import _setup_protected_peer_group
from test_independent_decisions import row
from test_protection_activity_restore import _open_app
from test_review_receipt_migration import prior_receipt


def _identified(source, idx):
    return source | dict(card_id=f"Box1-{idx:04}", batch="Box1", status="ok", read_by="hand",
                         year="1989", brand="TOPPS", card_number="1", player="PLAYER A",
                         card_code="1989-TOPPS-1-PLAYERA")


@pytest.mark.parametrize("kind", ["backing", "prior", "two"])
def test_a_nonparticipant_cannot_invalidate_separately_bound_scans(tmp_path, kind):
    library = tmp_path / "collection"
    library.mkdir()
    app.save_settings(library, {"auto": False, "notify": False})
    key = scan_backing.MEASURE_MEDIA
    if kind == "backing":
        spool = tmp_path / "spool"
        restored_pair(spool, [-50, -50])
        capture.import_folder(spool, library, "Box1")
        owner = _identified(app.read_catalogue(library)[1][0], 1)
        loose = [owner]
        app_cards.measure_centering(library, loose, loose)
        assert not owner.get(key)
        key = scan_backing.ASSESSMENT
    else:
        first, second = _plain_passes(library, clipped=False)
        owner = _identified(first, 1)
        loose = [owner]
        if kind == "two":
            loose.append(_identified(second, 2) | dict(same_as=owner["card_id"], duplicate=duplicates.RESCAN))
        else:
            app_cards.measure_centering(library, loose, loose)
            owner[key] = prior_receipt(library, owner, "stock-frame-v13:")
    peer = row(library, "Box1-0003", shade=10, same_as=owner["card_id"], duplicate=duplicates.RESCAN,
               protection=protection.MANUAL, read_by="hand")
    app.write_catalogue(library, [], [*loose, peer])
    cid = owner["card_id"]
    with closing(_open_app(library)) as api:
        if kind == "two":
            assert api.measure_card(cid)["measurement_run"]["saved"] == 1
        columns, rows = app.read_catalogue(library)
        seal = next(r[key] for r in rows if r["card_id"] == cid)
        assert seal and seal.count("|") == int(kind == "two")
        assert not evidence_checks.problem(library, rows, cid, grading=True)
        next(r for r in rows if r["card_id"] == peer["card_id"])[key] = seal
        app.write_catalogue(library, columns, rows)
        assert not evidence_checks.problem(library, app.read_catalogue(library)[1], cid, grading=True)
        assert not protection.derived_peers(library, rows, {peer["card_id"]})
        api.delete_card(peer["card_id"])
    after = app.read_catalogue(library)[1]
    assert len(after) == len(loose) and all(r[key] == seal for r in after)


@pytest.mark.parametrize("side", ["front", "back"])
def test_one_disputed_frame_cannot_leave_the_other_faces_unverified_tips(tmp_path, monkeypatch, side):
    owner, _, _ = _setup_protected_peer_group(tmp_path, peer_mode="manual")
    rows = app.read_catalogue(tmp_path)[1]
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: {scan_backing.PRINT_CONFLICT: side})
    hold = evidence_checks.problem(tmp_path, rows, owner["card_id"], grading=True)
    assert hold == scan_backing.PROTECTED_PEER
    view = app_cards.card_view(owner, hold=hold)
    assert not any(view.get(k) for k in ("corners_seen", "back_corners_seen", "scan_grade", "ai_grade"))
    assert "protected" in view["grade_review"]["advice"].lower()
