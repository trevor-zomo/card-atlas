"""A reader cannot adopt a directed rescan after its selected original has changed."""

from contextlib import closing

import pytest

from card_grading import app, duplicates, local_reader
from test_device_reader_guards import (
    CARD,
    CARD_CODE,
    PROOF_MATCH,
    _init_library,
    _open_app,
    _snapshot,
    make_ind_row,
)


def _directed(lib):
    _init_library(lib)
    original = make_ind_row(lib, "Box1-0001", shade=10, read_by="hand")
    original.update(CARD, card_code=CARD_CODE)
    scan = make_ind_row(lib, "Box1-0003", shade=20, read_by="")
    scan.update(year="", brand="", card_number="", player="", card_code="",
                second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=original["card_id"],
                rescan_code=CARD_CODE, rescan_stamp=original["scanned_at"])
    return original, scan


@pytest.mark.parametrize("mode", ["missing", "stale", "unstamped", "recoded", "pending", "self", "linked"])
@pytest.mark.parametrize("turn", [0, 90])
def test_reader_never_adopts_identity_price_or_turn_from_stale_comparison(tmp_path, mode, turn):
    target, scan = _directed(tmp_path)
    if mode == "missing":
        scan["rescan_target"] = "Box1-0099"
    elif mode == "stale":
        scan["rescan_stamp"] = "2023-01-01"
    elif mode == "unstamped":
        scan.pop("rescan_stamp")
    elif mode == "recoded":
        scan["rescan_code"] = "1981-TOPPS-10-OTHER"
    elif mode == "pending":
        target["second_look"] = duplicates.SECOND_LOOK_REVIEW
    elif mode == "self":
        scan["rescan_target"] = scan["card_id"]
    else:
        target.update(duplicate=duplicates.RESCAN, same_as="Box1-0050")
    app.write_catalogue(tmp_path, [], [target, scan])
    cid = scan["card_id"]
    with closing(_open_app(tmp_path)) as api:
        assert not local_reader._rescan_versions(tmp_path, app.read_catalogue(tmp_path)[1], {cid})
        before = _snapshot(tmp_path)
        front = (tmp_path / scan["front_file"]).read_bytes()
        reading = CARD | dict(read_by="Mac", evidence=PROOF_MATCH)
        if turn:
            reading["front_rotation"] = turn
        with pytest.raises(app.ApiError) as exc:
            api.device_read_card(cid, reading)
        assert exc.value.status == 409
        assert _snapshot(tmp_path) == before
        assert (tmp_path / scan["front_file"]).read_bytes() == front


@pytest.mark.parametrize("mode", ["target", "unassigned", "no_code_at_capture"])
def test_reading_does_not_decide_which_physical_card_was_rescanned(tmp_path, mode):
    original, scan = _directed(tmp_path)
    if mode == "unassigned":
        scan.update(rescan_target="", rescan_stamp="", rescan_code="")
    if mode == "no_code_at_capture":
        scan.update(rescan_code="")
    app.write_catalogue(tmp_path, [], [original, scan])
    cid = scan["card_id"]
    with closing(_open_app(tmp_path)) as api:
        assert bool(local_reader._rescan_versions(tmp_path, app.read_catalogue(tmp_path)[1], {cid})) == (
            mode != "unassigned")
        api.device_read_card(cid, CARD | dict(read_by="Mac", evidence=PROOF_MATCH))
    with closing(_open_app(tmp_path)):
        saved, pending = app.read_catalogue(tmp_path)[1]
        assert saved["card_id"] == original["card_id"] and duplicates.original(saved)
        assert pending["card_id"] == cid and pending["card_code"] == CARD_CODE
        assert pending["price_ungraded"] == "2.00"
        assert duplicates.pending(pending) and not pending.get("same_as")
        assert not duplicates.original(pending)
