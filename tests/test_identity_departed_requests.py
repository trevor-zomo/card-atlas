"""A protected repeat must not strand the owner's independent rescan request."""

from contextlib import closing

import pytest

from card_grading import activity, app, app_cards, catalogue, duplicates, identity_review, measurement_review
from test_identity_archive_commit import FIELDS, OWNER, PEER, _decision, _prepare
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id


@pytest.mark.parametrize("route", ["device", "confirm", "quick", "identify"])
@pytest.mark.parametrize("request_type", ["manual", "automatic", "independent", "clean undo"])
def test_separating_protected_repeat_keeps_only_collector_request(tmp_path, route, request_type, monkeypatch):
    _prepare(tmp_path, route, monkeypatch, clipped=True)
    if request_type == "clean undo":
        columns, rows = app.read_catalogue(tmp_path)
        rows[0].update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
        app.write_catalogue(tmp_path, columns, rows)
    original = _by_id(tmp_path)[OWNER]
    personal = dict(stamp=original["scanned_at"], manual=True, pulled=True, personal=True,
                    reason="Check this crease in person", locations=["front top-left corner"])
    record = personal.copy()
    if request_type != "independent":
        record.update(grading_hold=True, hold_run="old-run", group=[OWNER, PEER])
        if request_type == "automatic":
            record.update(manual=False, reason="Review previous linked assessment")
    catalogue.commit_review(tmp_path, lambda db: measurement_review.save_record(db, OWNER, record))
    with closing(_open_app(tmp_path)) as api:
        if route == "confirm":
            version = identity_review.detail(api, OWNER)["version"]
            receipt = identity_review.decide(api, dict(action="confirm", card_id=OWNER, fields=FIELDS, version=version))
        elif route == "device":
            proof = dict(front="PLAYER A", back="PLAYER A", number="1", warning="", sure=True, twin=False)
            receipt = api.device_read_card(OWNER, FIELDS | dict(read_by="Mac", identify_note="", evidence=proof))
        else:
            receipt = _decision(api, route)()
        current = _by_id(tmp_path)
        assert duplicates.pending(current[PEER])
        queue = measurement_review.queue_records(tmp_path)
        kept = queue.get(OWNER, {})
        if request_type == "automatic":
            assert not kept.get("reason") and not kept.get("grading_hold")
            assert kept.get("pulled") and kept.get("personal")
        else:
            assert kept == personal
            assert measurement_review.active(current[OWNER], kept, library=tmp_path)
        if route in ("confirm", "quick"):
            if request_type == "clean undo":
                activity.undo(api, dict(id=receipt["activity_id"]))
                assert _by_id(tmp_path)[PEER]["same_as"] == OWNER
                assert measurement_review.queue_records(tmp_path)[OWNER] == record
            else:
                # Undo cannot put a grade derived from protected images back in service.
                with pytest.raises(app.ApiError, match="derived from protected"):
                    activity.undo(api, dict(id=receipt["activity_id"]))
                assert measurement_review.queue_records(tmp_path)[OWNER] == kept
                assert _by_id(tmp_path) == current
        else:
            assert app.read_catalogue(tmp_path)[1] == list(current.values())
