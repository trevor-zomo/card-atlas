"""Changing a print identity can separate a physical group without changing its loose-pass subset."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    identity_review,
    scan_backing,
    sets,
)
from test_delete_split_swap_guards import _setup_protected_peer_group
from test_protection_activity_restore import _open_app
from test_set_page_review import _by_id


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected physical capture or service call")

    for name in ("find_scanner", "list_scanners", "inspect_scanner", "scan_into_library", "scan_pages"):
        monkeypatch.setattr(capture, name, forbidden)


@pytest.mark.parametrize("route", ["confirm", "device"])
@pytest.mark.parametrize("independent", [False, True])
def test_identity_change_cannot_release_a_grade_from_a_protected_rescan(tmp_path, route, independent):
    lib = tmp_path / "library"
    owner, peer, _ = _setup_protected_peer_group(lib, peer_mode="manual")
    cid = owner["card_id"]
    fields = dict(year="1989", brand="TOPPS", card_number="1", player="PLAYER A")
    columns, rows = app.read_catalogue(lib)
    for record in rows:
        record.update(dict.fromkeys(fields, ""))
        record.update(card_code="", read_by="", own_grade="", price_product="", triage="")
    owner = next(r for r in rows if r["card_id"] == cid)
    if independent:
        app_cards.measure_centering(lib, [owner], [owner])
        assert owner[scan_backing.MEASURE_MEDIA] and owner["scan_grade"] == "8"
    sets.add_set(lib, "1989", "TOPPS", ["PLAYER A #1|2.00|80.00|200.00"], "test")
    app.write_catalogue(lib, columns, rows)
    activity.added(lib, [owner])
    initial = evidence_checks.problem(lib, rows, cid, grading=True)
    if independent:
        assert not initial
    else:
        assert initial == scan_backing.PROTECTED_PEER
    with closing(_open_app(lib)) as api:
        if route == "confirm":
            detail = identity_review.detail(api, cid)
            identity_review.decide(api, dict(action="confirm", card_id=cid, version=detail["version"], fields=fields))
        else:
            api.device_read_card(cid, fields | dict(read_by="Mac", identify_note="", evidence=dict(
                front="PLAYER A", back="PLAYER A", number="1", warning="", sure=True, twin=False)))
        after = _by_id(lib)
        assert duplicates.pending(after[peer["card_id"]]) and not after[peer["card_id"]]["same_as"]
        assert after[cid]["card_code"]
        if independent:
            assert after[cid][scan_backing.MEASURE_MEDIA] == owner[scan_backing.MEASURE_MEDIA]
        else:
            assert not after[cid]["ai_grade"]
        assert after[cid]["scan_grade"] == "8" and after[cid]["note"] == "Keep collector note"
        state = api.state()
        assert state["submission"]["net"] != "173.00"
        view = next(r for r in state["cards"] if r["card_id"] == cid)
        assert view["scan_grade"] != "9" and view["ai_grade"] != "9"
    assert _by_id(lib)[cid]["scan_grade"] == "8"
