"""Review membership and protected inputs must survive unrelated edits."""

import hashlib
from contextlib import closing
from unittest.mock import patch

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    duplicates,
    grader,
    measurement_review,
    protection,
    scan_backing,
)
from test_independent_decisions import OWNER, PEER, row
from test_review_queue_freshness import _make_card_row
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id, _open_app, _wait_preview

OTHER = "Box1-0003"


def _peer(lib, cid=PEER, **fields):
    return row(lib, cid, shade=10 if cid == PEER else 20, same_as=OWNER, duplicate=duplicates.RESCAN,
               read_by="hand", **fields)


@pytest.mark.parametrize("receipt", ["old", "repeat", "missing", "backing", "split", "trailing"])
def test_two_stamps_of_one_scan_cannot_prove_an_independent_grade(tmp_path, receipt):
    app.write_catalogue(tmp_path, [], [row(tmp_path, OWNER, read_by="hand"), _peer(tmp_path)])
    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card(OWNER)["measurement_run"]["saved"] == 1
    columns, (owner, peer) = app.read_catalogue(tmp_path)
    for scan in (owner, peer):
        scan.update(measurement_revision="")
        scan[scan_backing.MEASURE_MEDIA] = ""
    owner[scan_backing.MERGED_TIPS] = "front top-left"
    owner["scan_grade"] = "10"
    tokens = grader._measurement_tokens(grader.measurement_source(tmp_path, owner), owner, owner, linked=True)
    current = tokens[0]
    assert current and tokens[2] != current
    if receipt == "backing":
        stamp = scan_backing.assessment_key(owner, owner)
        owner[scan_backing.ASSESSMENT] = f"{stamp}|{stamp}"
    else:
        owner[scan_backing.MEASURE_MEDIA] = {
            "old": "|".join(sorted((current, tokens[2]))),
            "repeat": f"{current}|{current}",
            "missing": current,
            "split": f"|{current}",
            "trailing": f"{current}|",
        }[receipt]
    app.write_catalogue(tmp_path, columns, [owner, peer])
    unchanged = app.read_catalogue(tmp_path)
    assert protection.derived_peers(tmp_path, unchanged[1], {PEER}) == {OWNER}
    with closing(_open_app(tmp_path)) as api, patch.object(app, "measured_row", wraps=app.measured_row) as measure:
        api.update_card(PEER, {"protection": protection.MANUAL})
        measure.assert_called_once()
        assert measure.call_args.args[1]["card_id"] == OWNER and not measure.call_args.args[2:]
    with closing(_open_app(tmp_path)):
        saved = _by_id(tmp_path)
        assert protection.held(saved[PEER])
        # The independent pass can be remeasured, but its earlier joint
        # findings cannot survive or be used to attest to the missing pass.
        result = saved[OWNER]
        assert result["scan_grade"] == "7" and not result[scan_backing.MERGED_TIPS]
        assert grader.measurement_binding(tmp_path, result) == (result[scan_backing.MEASURE_MEDIA], False)
        assert "|" not in result[scan_backing.MEASURE_MEDIA]
        assert not any(result.get(key) for key in grader.AI_GRADE_COLUMNS)


def _manual_note(lib, owner):
    reason = dict(stamp=owner["scanned_at"], manual=True, priority=0, pulled=True, personal=True,
                  reason="Check this corner.", locations=["front top-left corner"],
                  revision=owner.get("measurement_revision") or "")
    catalogue.commit_review(lib, lambda db: measurement_review.save_record(db, OWNER, reason))


@pytest.mark.parametrize("prior_grade", [True, False])
def test_separating_an_extra_peer_preserves_a_real_hold_on_a_collector_note(tmp_path, prior_grade):
    owner = row(tmp_path, OWNER, front_clip="bottom", note=capture.NOTE_CUT_OFF, read_by="hand")
    if prior_grade:
        owner.update(corners_seen="4", back_corners_seen="4", scan_grade="9", condition_grade="9",
                     centering_worst="52", centering_left_right="52/48", centering_top_bottom="51/49")
    app.write_catalogue(tmp_path, [], [owner])
    _manual_note(tmp_path, owner)
    with closing(_open_app(tmp_path)) as api:
        with patch.object(app, "measured_row", return_value={scan_backing.COLUMN: "alignment"}):
            run = _wait_preview(api, scope="card", card_id=OWNER)
        assert run["protected"] == 1
        columns, rows = app.read_catalogue(tmp_path)
        assert measurement_review.independent_review(tmp_path, rows[0])
        prior = dict(measurement_review.queue_records(tmp_path)[OWNER])
        assert prior["manual"] and prior["hold_run"] == run["id"] and prior["grading_hold"] == prior_grade
        app.write_catalogue(tmp_path, columns, [*rows, _peer(tmp_path)])
        api.decide_duplicates({"card_ids": [PEER], "duplicate": duplicates.COPY})
    with closing(_open_app(tmp_path)) as api:
        saved = _by_id(tmp_path)[OWNER]
        record = measurement_review.queue_records(tmp_path)[OWNER]
        assert measurement_review.row_binding(saved) == measurement_review.row_binding(rows[0])
        assert record == prior and measurement_review.active(saved, record, library=tmp_path)
        card = next(c for c in api.state()["cards"] if c["card_id"] == OWNER)
        assert not card["scan_grade"]
        if prior_grade:
            assert card["measurement_hold"] == "yes"


def test_turning_a_third_scan_preserves_two_pass_hold_with_a_manual_reason(tmp_path):
    common = dict(year="1981", brand="FLEER", card_number="200", player="TOM SEAVER",
                  card_code="1981-FLEER-200-SEAVER")
    a = _make_card_row(tmp_path, OWNER, **common)
    b = _make_card_row(tmp_path, PEER, shade=0, same_as=OWNER, duplicate=duplicates.RESCAN, **common)
    app.write_catalogue(tmp_path, [], [a, b])
    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card(OWNER)["measurement_run"]["saved"] == 1
        _manual_note(tmp_path, _by_id(tmp_path)[OWNER])
        proposal = dict(corners_seen="2", back_corners_seen="4", scan_grade="6", condition_grade="6")
        with patch.object(app, "measured_row", return_value=proposal):
            run = _wait_preview(api, scope="card", card_id=OWNER)
        assert run["protected"] == 1
        columns, rows = app.read_catalogue(tmp_path)
        extra = _make_card_row(tmp_path, OTHER, shade=16, same_as=OWNER, duplicate=duplicates.RESCAN, **common)
        app.write_catalogue(tmp_path, columns, [*rows, extra])
        api.rotate_card(OTHER, "front", 90)
    with closing(_open_app(tmp_path)):
        after = app.read_catalogue(tmp_path)[1]
        record = measurement_review.queue_records(tmp_path)[OWNER]
        assert record["manual"] and record["hold_run"] == run["id"]
        assert measurement_review.grading_hold(after[0], record, library=tmp_path, group=after[:2])
        assert [measurement_review.row_binding(r) for r in after[:2]] == [
            measurement_review.row_binding(r) for r in rows]


@pytest.mark.parametrize("remove_extra", [False, True])
def test_delete_keeps_protected_reuse_out_until_the_activity_takes_ownership(tmp_path, monkeypatch, remove_extra):
    owner = row(tmp_path, OWNER, read_by="hand")
    protected = _peer(tmp_path, protection=protection.MANUAL)
    reuse = _peer(tmp_path, OTHER)
    image = (tmp_path / protected["front_file"]).read_bytes()
    (tmp_path / reuse["front_file"]).write_bytes(image)
    for member in (protected, reuse):
        for key in ("source_digest", "folder_originals", "front_original", "back_original",
                    "front_backing", "back_backing", "front_backing_sha256", "back_backing_sha256",
                    "front_crop_sha256", "back_crop_sha256"):
            member[key] = ""
        member["front_input_sha256"] = hashlib.sha256(image).hexdigest()
    rows = [owner, protected, reuse]
    if remove_extra:
        rows.append(row(tmp_path, "Box1-0004", shade=34, same_as=OWNER, duplicate=duplicates.RESCAN))
    app.write_catalogue(tmp_path, [], rows)
    assert protection.shared(tmp_path, app.read_catalogue(tmp_path)[1]) == {OTHER: PEER}
    seen = []
    measure = app.measured_row

    def observe(lib, target, *args, **kwargs):
        seen.extend([target["card_id"], *(scan["card_id"] for scan in (args[0] if args else ()))])
        return measure(lib, target, *args, **kwargs)

    monkeypatch.setattr(app, "measured_row", observe)
    with closing(_open_app(tmp_path)) as api:
        if remove_extra:
            state = api.state()
            ids = [PEER, "Box1-0004"]
            versions = {c["card_id"]: c["edit_version"] for c in state["cards"] if c["card_id"] in ids}
            api.delete_cards({"card_ids": ids, "_versions": versions, "library_key": state["home"]["source"]["key"]})
        else:
            api.delete_card(PEER)
    with closing(_open_app(tmp_path)) as api:
        saved = _by_id(tmp_path)
        assert set(saved) == {OWNER, OTHER}
        assert protection.shared(tmp_path, list(saved.values())) == {OTHER: PEER}
        assert not any(saved[OTHER].get(key) for key in app_cards.MEASURE_COLUMNS)
        assert seen == ([OWNER] if remove_extra else [])
        assert bool(saved[OWNER].get("corners_seen")) == remove_extra
        assert (tmp_path / saved[OTHER]["front_file"]).read_bytes() == image
        assert activity.history(tmp_path)


@pytest.mark.parametrize("form", ["{own}", "{own}|{own}", "|{own}", "{own}|"])
@pytest.mark.parametrize("side", ["front", "back"])
def test_a_damaged_source_list_cannot_recertify_an_altered_pass(tmp_path, form, side):
    from test_changed_measurement_sources import _alter

    app.write_catalogue(tmp_path, [], [row(tmp_path, OWNER, read_by="hand"), _peer(tmp_path)])
    with closing(_open_app(tmp_path)) as api:
        assert api.measure_card(OWNER)["measurement_run"]["saved"] == 1
    columns, (owner, peer) = app.read_catalogue(tmp_path)
    for scan in (owner, peer):
        scan.update(measurement_revision="")
        scan[scan_backing.MEASURE_MEDIA] = ""
    owner[scan_backing.MERGED_TIPS] = "front top-left"
    owner["scan_grade"] = "10"
    own = grader.measurement_seal(grader.measurement_source(tmp_path, owner), owner, owner, linked=True)
    owner[scan_backing.MEASURE_MEDIA] = form.format(own=own)
    app.write_catalogue(tmp_path, columns, [owner, peer])
    _alter(tmp_path / owner[side + "_file"])
    with closing(_open_app(tmp_path)) as api, patch.object(app, "measured_row", wraps=app.measured_row) as measure:
        api.update_card(PEER, {"protection": protection.MANUAL})
        measure.assert_not_called()
    with closing(_open_app(tmp_path)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        shown = api._card_result(rows[0], rows)
        assert not shown["corners_seen"] and not shown["back_corners_seen"]
        assert not shown["scan_grade"] and not shown["ai_grade"]
        assert shown["grade_review"]["ai_paused"] and not shown.get("submission_eligible")
        assert rows[0][scan_backing.MEASURE_MEDIA] == form.format(own=own)
