"""Only review decisions and actual source changes can retire a single-pass check."""

import hashlib
from contextlib import closing

import pytest

from card_grading import (
    app,
    app_cards,
    capture,
    duplicates,
    identify,
    identity_review,
    measurement_review,
    protection,
    scans,
)
from test_review_queue_freshness import _make_card_row
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id, _open_app, _wait_preview

OWNER, PEER = "Box1-0001", "Box1-0002"
FIELDS = dict(year="1989", brand="TOPPS", card_number="1", player="PLAYER A")
CODE = "1989 TOPPS #1 PLAYER A"


def row(lib, cid, *, blank=False, **extra):
    fields = {k: "" if blank else v for k, v in FIELDS.items()}
    return _make_card_row(lib, cid, **fields, **extra, card_code="" if blank else CODE,
                          card_size=scans.STANDARD, sides=capture.SIDES_CHECKED,
                          load_id="load-" + cid, position=cid[-1])


def staged(lib, route):
    original = row(lib, OWNER, blank=route == "confirm", front_clip="bottom",
                   note=capture.NOTE_CUT_OFF, read_by="hand")
    original.update(corners_seen="4", back_corners_seen="4", scan_grade="9", condition_grade="9",
                    centering_worst="52", centering_left_right="52/48", centering_top_bottom="51/49")
    app.write_catalogue(lib, [], [original])
    with closing(_open_app(lib)) as api:
        assert _wait_preview(api, scope="card", card_id=OWNER)["protected"] == 1
    columns, rows = app.read_catalogue(lib)
    assert measurement_review.independent_review(lib, rows[0])
    peer = row(lib, PEER, shade=10, same_as=OWNER, duplicate=duplicates.RESCAN, blank=route == "device",
               upside_down=route == "reader", read_by="reader" if route in ("device", "reader") else "hand")
    if route == "reader":
        peer.update(centering_worst="55", corners_seen="4")
    app.write_catalogue(lib, columns, [*rows, peer])


def read_peer(record, library, *args, decoded, **kwargs):
    assert record["card_id"] == PEER
    for col in ("front_file", "back_file"):
        decoded.digests[col] = hashlib.sha256((library / record[col]).read_bytes()).hexdigest()
    fields = FIELDS | dict(card_code=CODE, read_by="test reader", read_source="reader",
                           read_front="PLAYER A", read_back="PLAYER A", read_number="1",
                           identify_note="", read_warning="")
    return fields, {"front_file": (180, decoded.digests["front_file"])}, ""


@pytest.mark.parametrize("route", ["separate", "delete", "rotate", "swap", "device", "reader", "confirm", "protect"])
def test_unused_peer_change_does_not_replace_held_reading(tmp_path, monkeypatch, route):
    staged(tmp_path, route)
    before = _by_id(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        if route == "separate":
            api.decide_duplicates({"card_ids": [PEER], "duplicate": duplicates.COPY})
        elif route == "delete":
            api.delete_card(PEER)
        elif route == "rotate":
            api.rotate_card(PEER, "front", 90)
        elif route == "swap":
            api.swap_card(PEER)
        elif route == "device":
            api.device_read_card(PEER, dict(
                year="1989", brand="TOPPS", card_number="99", player="OTHER PLAYER", read_by="iPhone",
                evidence=dict(front="OTHER PLAYER", back="OTHER PLAYER", number="99", warning="", sure=True,
                              twin=False)))
        elif route == "reader":
            monkeypatch.setattr(identify, "_identify_row", read_peer)
            identify.identify_library(tmp_path, redo=True, workers=1, turn_images=True)
        elif route == "confirm":
            detail = identity_review.detail(api, OWNER)
            identity_review.decide(api, dict(card_id=OWNER, action="confirm", version=detail["version"], fields=FIELDS))
        else:
            api.update_card(PEER, {"protection": protection.MANUAL})
    after = _by_id(tmp_path)
    assert PEER not in after or after[PEER] != before[PEER]
    assert all(after[OWNER].get(k, "") == before[OWNER].get(k, "") for k in app_cards.MEASURE_COLUMNS)
    assert measurement_review.independent_review(tmp_path, after[OWNER])
    with closing(_open_app(tmp_path)) as api:
        card = next(c for c in api.state()["cards"] if c["card_id"] == OWNER)
        assert not card["scan_grade"] and card["measurement_hold"]


def test_separating_a_protected_extra_pass_does_not_repeat_an_undone_measurement(tmp_path):
    original = row(tmp_path, OWNER)
    peer = row(tmp_path, PEER, shade=10, duplicate=duplicates.RESCAN, same_as=OWNER, protection=protection.MANUAL)
    app.write_catalogue(tmp_path, [], [original, peer])
    with closing(_open_app(tmp_path)) as api:
        run = api.measure_card(OWNER)["measurement_run"]
        measurement_review.decide(api, dict(run_id=run["id"], action="undo", card_ids=[OWNER]))
        assert OWNER in measurement_review.pending_checks(tmp_path, app.read_catalogue(tmp_path)[1], {OWNER})
        api.update_card(PEER, {"duplicate": duplicates.COPY})
    after = _by_id(tmp_path)
    assert not after[OWNER]["centering_worst"] and not after[OWNER]["scan_grade"]
    assert OWNER in measurement_review.pending_checks(tmp_path, list(after.values()), {OWNER})
