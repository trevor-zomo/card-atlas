"""One specimen cannot occupy different card positions of one feeder pass."""

import csv
import json
from contextlib import closing
from itertools import permutations

import pytest

from card_grading import (
    acquisition_positions,
    activity,
    app,
    catalogue,
    copy_positions,
    dashboard,
    duplicates,
    evidence_checks,
    rescan_center,
    scan_backing,
    specimens,
)
from card_grading.app_settings import ApiError
from test_rescan_identity import _card, _resolve, _save


def position(slot, *feeds):
    return acquisition_positions.Position(frozenset(feeds), slot)


def positions(monkeypatch, **slots):
    def lookup(library, rows):
        return {row["card_id"]: slots.get(row["card_id"], acquisition_positions.Position()) for row in rows}

    monkeypatch.setattr(acquisition_positions, "resolve", lookup)


def pair(tmp_path, **fields):
    return _save(tmp_path, [_card(tmp_path, "A"), _card(tmp_path, "B", same_as="A", **fields)])


@pytest.mark.parametrize("route", ["legacy", "bulk", "comparison", "edit", "pending", "match"])
def test_decisions_leave_different_slots_separate_even_before_identification(tmp_path, monkeypatch, route):
    positions(monkeypatch, A=position(1, "historical"), B=position(2, "historical"))
    before = pair(tmp_path, second_look="review" if route == "match" else "")
    first, later = before
    if route == "pending":
        for row in before:
            row.update(card_code="", player="")
        before = _save(tmp_path, [first, later, _card(tmp_path, "C", card_code="", same_as="A")])
    with closing(app.CardApp(tmp_path, "", "")) as service:
        assert service.ping()["rescan_positions_v1"] is True
        state = service.state()
        target = state["cards"][1]
        assert "same feeder pass" in target["rescan_blocked"]
        if route == "match":
            match, = [r for r in state["rescan_center"] if r["kind"] == "match"]
            assert not match["candidates"] and not match["target_id"]
        selection = dict(card_ids=["B"], duplicate="rescan")
        if route in {"bulk", "comparison"}:
            selection["library_key"] = state["home"]["source"]["key"]
            selection["_versions"] = {"B": activity.version(later)}
        if route == "comparison":
            selection["comparison"] = {"A": activity.version(first)}
        with pytest.raises(ApiError, match="position 1.*position 2") as failure:
            if route == "edit":
                service.update_card("B", {"duplicate": "rescan", "_version": activity.version(later)})
            elif route == "match":
                _resolve(service, first, later)
            elif route in {"bulk", "comparison"}:
                service.confirm_duplicates(selection)
            else:
                service.decide_duplicates(selection)
        assert failure.value.status == 409
        assert app.read_catalogue(tmp_path)[1] == before
        assert not activity.history(tmp_path)["items"]


def test_rescan_can_never_skip_the_existing_donors(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "earlier"), B=position(2, "receipt", "readback"),
              C=position(3, "readback"))
    rows = [_card(tmp_path, "A"), _card(tmp_path, "B", duplicate="rescan", same_as="A",
                                        protection="holder"), _card(tmp_path, "C", same_as="A")]
    for order in permutations(rows):
        checks = copy_positions.Positions(tmp_path, order, {"A", "C"})
        assert not checks.blocked
        assert "position 2" in checks.pairing("A", "C")
        with pytest.raises(ApiError, match="same feeder pass"):
            rescan_center.request_links(tmp_path, list(order), [rows[2]])
    assert not rows[2].get("duplicate") and not duplicates.pending(rows[2])
    # Include even a previous chain from a legacy import.
    rows[2].update(duplicate="rescan", same_as="B")
    assert set(copy_positions.Positions(tmp_path, rows, ["A"]).blocked) == {"A", "B", "C"}


def test_one_request_cannot_reserve_two_different_positions_for_an_earlier_scan(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "earlier"), B=position(2, "later"), C=position(3, "later"))
    rows = [_card(tmp_path, "A"), _card(tmp_path, "B", same_as="A"), _card(tmp_path, "C", same_as="A")]
    with pytest.raises(ApiError, match="same feeder pass"):
        rescan_center.request_links(tmp_path, rows, rows[1:])
    assert all(duplicates.original(row) and not row.get("duplicate") for row in rows)


def test_rejected_selection_never_defaults_to_a_different_original(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"), C=position(1, "two"))
    rows = [_card(tmp_path, "A"), _card(tmp_path, "B", second_look="review", rescan_suggestion="A"),
            _card(tmp_path, "C")]
    _save(tmp_path, rows)
    with closing(app.CardApp(tmp_path, "", "")) as service:
        match, = [r for r in service.state()["rescan_center"] if r["kind"] == "match"]
        assert match["candidates"] == ["C"] and not match["target_id"]
        assert "same feeder pass" in match["reason"]
        with pytest.raises(ApiError, match="same feeder pass"):
            _resolve(service, rows[0], rows[1])
        assert _resolve(service, rows[2], rows[1])["linked"]


def test_unknown_position_cannot_license_a_match_or_remove_an_original(tmp_path, monkeypatch):
    positions(monkeypatch, B=acquisition_positions.Position(uncertain=True))
    before = pair(tmp_path)
    with closing(app.CardApp(tmp_path, "", "")) as service:
        with pytest.raises(ApiError, match="cannot be verified"):
            service.update_card("B", {"duplicate": "rescan"})
        assert app.read_catalogue(tmp_path)[1] == before
        service.update_card("B", {"duplicate": "copy"})
        assert service.state()["totals"]["cards"] == 2


def test_suggestions_and_exact_replay_cannot_link_within_one_feed(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    pair(tmp_path, second_look="yes", rescan_target="A")
    monkeypatch.setattr(rescan_center, "_exact_replay", lambda *a: pytest.fail("Compared after veto"))
    with closing(app.CardApp(tmp_path, "", "")) as service:
        rescan_center.join(service, app.Job("Review", False))
        first, later = app.read_catalogue(tmp_path)[1]
        assert duplicates.original(first) and later["second_look"] == "review"
        assert not later["duplicate"] and not later["rescan_suggestion"]
        assert "same feeder pass" in later["rescan_reason"]
        assert not _resolve_separate(service, later)["linked"]
        assert service.state()["totals"]["cards"] == 2


def _resolve_separate(service, row):
    return rescan_center.resolve(service, dict(card_id=row["card_id"], decision="separate",
                                               stamp=row["scanned_at"]))


def test_activity_undo_cannot_reinstate_a_contradictory_link(tmp_path, monkeypatch):
    pair(tmp_path, duplicate="rescan")
    with closing(app.CardApp(tmp_path, "", "")) as service:
        result = service.update_card("B", {"duplicate": "copy"})
        before = app.read_catalogue(tmp_path)[1]
        # This decision predates the discovery of their shared feed.
        positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
        with pytest.raises(ApiError, match="same feeder pass"):
            activity.undo(service, {"id": result["activity_id"]})
        assert app.read_catalogue(tmp_path)[1] == before


def selection(service, *ids):
    cards = {v["card_id"]: v for v in service.state()["cards"]}
    return dict(card_ids=list(ids), position_review=cards[ids[0]]["position_review"],
                library_key=dashboard.source(service.library)["key"],
                _versions={cid: cards[cid]["edit_version"] for cid in ids})


@pytest.mark.usefixtures("csv_mirror")
def test_position_hold_survives_missing_receipt_between_display_and_save(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    first, donor = _card(tmp_path, "A", triage=""), _card(tmp_path, "B", storage_box="West")
    rescan_center._link(donor, first)
    before = _save(tmp_path, [first, donor])
    with closing(app.CardApp(tmp_path, "", "")) as service:
        shown = selection(service, "A", "B")
        stamps = {p.name: p.read_bytes() for p in (tmp_path / "images").iterdir()}
        csv_data = (tmp_path / "cards.csv").read_bytes()
        positions(monkeypatch, A=acquisition_positions.Position(uncertain=True), B=position(2, "one"))
        for op in (lambda: service.delete_card("B", shown["_versions"]["B"]),
                   lambda: service.update_card("A", {"value": "11"}),
                   lambda: service.decide_duplicates({"card_ids": ["B"], "duplicate": "copy"}),
                   lambda: service.set_triage({"card_ids": ["B"], "triage": "pass"}),
                   lambda: rescan_center.reopen(service, shown)):
            with pytest.raises(ApiError) as failure:
                op()
            assert failure.value.status == 409
            assert app.read_catalogue(tmp_path)[1] == before
            assert csv_data == (tmp_path / "cards.csv").read_bytes()
        assert stamps == {p.name: p.read_bytes() for p in (tmp_path / "images").iterdir()}
        for row in service.state()["cards"]:
            assert row["position_conflict"] is True and "position_review" not in row
            assert row["rescan_blocked"] == copy_positions.UNKNOWN
        positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
        assert selection(service, "A", "B") == shown
        rescan_center.reopen(service, shown)
        assert [r["storage_box"] for r in app.read_catalogue(tmp_path)[1]] == ["", "West"]


def save_sheet(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("edit", ["drop", "unlink", "owner", "transfer", "new_link", "new_target", "remove_source",
                                  "hidden", "old_load", "dupe", "omit_loose"])
@pytest.mark.usefixtures("csv_mirror")
def test_external_sheet_cannot_lose_feeder_cards_or_change_the_review_group(tmp_path, monkeypatch, edit):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    a, b = _card(tmp_path, "A", triage=""), _card(tmp_path, "B", storage_box="West")
    rescan_center._link(b, a)
    c = _card(tmp_path, "C", load_id="b" * 32, source_digest="a" * 64, manifest_sha256="c" * 64)
    before = _save(tmp_path, [a, b, c])
    path = tmp_path / "cards.csv"
    original = path.read_bytes()
    changed = [dict(row) for row in before]
    if edit == "drop":
        changed.pop(1)
    elif edit == "unlink":
        changed[1].update(duplicate="", same_as="")
    elif edit == "owner":
        changed[0]["value"] = "9"
    elif edit == "transfer":
        changed[1][duplicates.MOVED_COLUMN] = ""
    elif edit == "new_link":
        changed[2].update(duplicate="rescan", same_as="A")
    elif edit == "new_target":
        changed[1]["same_as"] = "C"
    elif edit == "remove_source":
        changed[2]["source_digest"] = changed[2]["manifest_sha256"] = ""
    elif edit == "hidden":
        changed[2]["second_look"] = "review"
    elif edit == "old_load":
        changed[2]["load_id"] = "d" * 32
    elif edit == "dupe":
        changed.append(dict(changed[2], value="5"))
    else:
        changed.pop()
    save_sheet(path, changed)
    incoming = path.read_bytes()
    for _ in range(2):
        with pytest.raises(catalogue.CatalogueChanged, match="cards.csv"):
            app.read_catalogue(tmp_path)
        assert path.read_bytes() == incoming
    path.write_bytes(original)
    assert app.read_catalogue(tmp_path)[1] == before
    assert not activity.history(tmp_path)["items"]


@pytest.mark.usefixtures("csv_mirror")
def test_an_unrelated_spreadsheet_edit_is_imported_during_a_position_review(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    a, b = _card(tmp_path, "A", triage=""), _card(tmp_path, "B", storage_box="West")
    rescan_center._link(b, a)
    before = _save(tmp_path, [a, b, _card(tmp_path, "C")])
    save_sheet(tmp_path / "cards.csv", [dict(before[2], value="2.75"), before[1], before[0]])
    after = app.read_catalogue(tmp_path)[1]
    assert after[:2] == before[:2] and after[2]["value"] == "2.75"
    with closing(app.CardApp(tmp_path, "", "")) as service:
        activity.undo(service, {"id": activity.history(tmp_path)["items"][0]["id"]})
    assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("field", ["protection", "protected_input_sha256", "back_crop_sha256",
                                   "front_backing_sha256", "dpi", "capture_checks", "rescan_target"])
@pytest.mark.usefixtures("csv_mirror")
def test_external_sheet_cannot_strip_protection_or_replace_a_scan_receipt(tmp_path, field):
    before = _save(tmp_path, [_card(tmp_path, "A"), _card(
        tmp_path, "B", second_look="review", rescan_target="A", protection="manual",
        protected_input_sha256="a" * 64, load_id="b" * 32, source_digest="c" * 64,
        back_crop_sha256="d" * 64, front_backing_sha256="e" * 64, capture_checks="[]")])
    path = tmp_path / "cards.csv"
    original = path.read_bytes()
    save_sheet(path, [before[0], dict(before[1], **{field: ""})])
    with pytest.raises(catalogue.CatalogueChanged, match="cards.csv"):
        app.read_catalogue(tmp_path)
    path.write_bytes(original)
    assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.usefixtures("csv_mirror")
def test_external_sheet_can_correct_owner_value_on_a_verified_pair(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(1, "two"))
    a, b = pair(tmp_path, duplicate="rescan")
    save_sheet(tmp_path / "cards.csv", [dict(a, value="3.75"), b])
    assert app.read_catalogue(tmp_path)[1] == [dict(a, value="3.75"), b]


@pytest.mark.usefixtures("csv_mirror")
def test_historical_group_restores_owners_and_withholds_measurements_before_one_explicit_repair(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    first, donor = _card(tmp_path, "A", triage=""), _card(tmp_path, "B", value="4", storage_box="West")
    rescan_center._link(donor, first)
    first.update(value="12")  # later independent owner decision
    before = _save(tmp_path, [first, donor])
    csv = (tmp_path / "cards.csv").read_bytes()
    assert before[0]["storage_box"] == "West" and not before[1]["storage_box"]
    with closing(app.CardApp(tmp_path, "", "")) as service:
        state = service.state()
        assert service.ping()["cards"] == state["totals"]["cards"] == 2
        a, b = state["cards"]
        assert a["specimen_id"] != b["specimen_id"]
        assert [v["value"] for v in (a, b)] == ["12", "4"]
        assert not a["location"]["custom"] and b["location"]["box"] == "West"
        assert not a["triage"] and b["triage"] == "submit"
        assert a["position_review"] == b["position_review"] == {
            "members": ["A", "B"], "counted": ["A", "B"], "unassigned": []}
        for v, saved in zip((a, b), before, strict=True):
            assert v["edit_version"] == activity.version(saved)
            assert v["position_conflict"] is True
            assert v[scan_backing.COLUMN] == scan_backing.POSITIONS
            assert v["grade_review"]["action"] == "verify" and v["feeder_hold"]
            assert not any(v.get(k) for k in ("corners_seen", "back_corners_seen", "scan_grade", "condition_grade"))
            assert specimens.detail(service, v["card_id"])["blocked"]
        for change in (lambda: service.update_card("A", {"value": "13"}),
                       lambda: service.update_card("B", {"duplicate": "copy"}),
                       lambda: service.delete_card("A"), lambda: service.measure_card("A"),
                       lambda: service.rotate_card("A", "front", 180), lambda: service.swap_card("B"),
                       lambda: service.set_triage(dict(card_ids=["A"], triage="pass")),
                       lambda: service.set_kept_apart(dict(card_ids=["B"], kept_apart="yes")),
                       lambda: service.decide_duplicates(dict(card_ids=["B"], duplicate="copy"))):
            with pytest.raises(ApiError, match="feeder positions|same feeder pass"):
                change()
        exported = service.submission_csv().decode()
        assert "A,A," not in exported and "B,A," in exported and "same feeder pass" in exported
        assert (tmp_path / "cards.csv").read_bytes() == csv and app.read_catalogue(tmp_path)[1] == before
        body = selection(service, "A", "B")
        result = rescan_center.reopen(service, body)
        assert result["counted"] == ["A", "B"] and result["unassigned"] == []
        assert activity.recent(tmp_path)["items"][0]["can_undo"] is False
        with pytest.raises(ApiError):
            activity.undo(service, {"id": result["activity_id"]})
        with pytest.raises(ApiError):
            rescan_center.reopen(service, body)
    with closing(app.CardApp(tmp_path, "", "")) as service:
        aa, bb = service.state()["cards"]
        assert [v["specimen_id"] for v in (aa, bb)] == [v["specimen_id"] for v in (a, b)]
        assert all("position_review" not in v and "position_conflict" not in v for v in (aa, bb))
        after = app.read_catalogue(tmp_path)[1]
        assert [v["storage_box"] for v in after] == ["", "West"]
        assert [v["value"] for v in after] == ["12", "4"]
        assert not any(v["rescan_moved"] for v in after)
        assert not evidence_checks.holds(tmp_path, after)


def test_protection_can_be_added_but_not_silently_removed_during_copy_review(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    pair(tmp_path, duplicate="rescan")
    with closing(app.CardApp(tmp_path, "", "")) as service:
        assert service.update_card("B", {"protection": "manual"})["protection"] == "manual"
        with pytest.raises(ApiError, match="feeder positions"):
            service.update_card("B", {"protection": ""})
        rescan_center.reopen(service, selection(service, "A", "B"))
        second = service.state()["cards"][1]
        assert second["protection"] == "manual"
        assert not any(second.get(k) for k in ("corners_seen", "back_corners_seen", "scan_grade", "condition_grade"))


def test_later_pass_with_two_copies_does_not_identify_the_earlier_scan(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "earlier"), B=position(3, "later"), C=position(2, "later"))
    original = _card(tmp_path, "A")
    later = [_card(tmp_path, cid, same_as="A", duplicate="rescan") for cid in "BC"]
    stored = _save(tmp_path, [original, *later])
    plan = {"members": ["A", "B", "C"], "counted": ["C", "B"], "unassigned": ["A"]}
    for order in permutations(stored):
        projected = copy_positions.Inventory(tmp_path, list(order))
        assert projected.plans == dict.fromkeys("ABC", plan)
        assert {r["card_id"] for r in projected.rows if duplicates.original(r)} == {"B", "C"}
    with closing(app.CardApp(tmp_path, "", "")) as service:
        body = selection(service, "C", "A", "B")
        assert body["position_review"] == plan
        for altered in (selection(service, "A", "B"), body | {"position_review": plan | {"counted": ["A"]}},
                        body | {"library_key": "another"}, body | {"_versions": body["_versions"] | {"B": "old"}}):
            with pytest.raises(ApiError) as err:
                rescan_center.reopen(service, altered)
            assert err.value.status == 409
        assert app.read_catalogue(tmp_path)[1] == stored
        assert rescan_center.reopen(service, body)["unassigned"] == ["A"]
        saved = app.read_catalogue(tmp_path)[1]
        assert duplicates.pending(saved[0]) and not saved[0].get("same_as")
        assert all(duplicates.original(r) for r in saved[1:])
        assert service.state()["totals"]["cards"] == 2


@pytest.mark.parametrize("transfer", ["null", '["A",null]', '["A",[{"front_file":"gone"}]]',
                                       '["C",[{"value":"100"}]]', '["A",[{"value":4}]]'])
def test_inconsistent_owner_data_is_never_applied(tmp_path, monkeypatch, transfer):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    rows = pair(tmp_path, duplicate="rescan", rescan_moved=transfer)
    with closing(app.CardApp(tmp_path, "", "")) as service:
        for v in service.state()["cards"]:
            assert v["position_conflict"] is True
            assert "position_review" not in v and copy_positions.OWNER_REVIEW in v["rescan_blocked"]
        plan = copy_positions.Inventory(tmp_path, rows).plans["A"]
        body = dict(card_ids=["A", "B"], position_review=plan, library_key=dashboard.source(tmp_path)["key"],
                    _versions={v["card_id"]: activity.version(v) for v in rows})
        with pytest.raises(ApiError, match="copy details"):
            rescan_center.reopen(service, body)
    assert rows == app.read_catalogue(tmp_path)[1]


@pytest.mark.usefixtures("csv_mirror")
def test_position_recheck_rolls_back_catalogue_and_history_if_files_change(tmp_path, monkeypatch):
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    rows = pair(tmp_path, duplicate="rescan", rescan_moved=json.dumps(["A", [{"value": "4"}]]))
    with closing(app.CardApp(tmp_path, "", "")) as service:
        body = selection(service, "A", "B")
        before = (tmp_path / "cards.csv").read_bytes()
        history = activity.recent(tmp_path)
        def changed(*_):
            path = tmp_path / rows[-1]["back_file"]
            path.write_bytes(path.read_bytes() + b"changed")
        monkeypatch.setattr(rescan_center, "remeasure_groups", changed)
        with pytest.raises(ApiError, match="copy review changed"):
            rescan_center.reopen(service, body)
        assert activity.recent(tmp_path) == history
        assert before == (tmp_path / "cards.csv").read_bytes() and app.read_catalogue(tmp_path)[1] == rows
