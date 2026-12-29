"""One specimen cannot occupy different card positions of one feeder pass."""

from contextlib import closing
from itertools import permutations

import pytest

from card_grading import acquisition_positions, activity, app, copy_positions, duplicates, rescan_center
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
    positions(monkeypatch, A=position(1, "one"), B=position(2, "one"))
    with closing(app.CardApp(tmp_path, "", "")) as service:
        result = service.update_card("B", {"duplicate": "copy"})
        before = app.read_catalogue(tmp_path)[1]
        with pytest.raises(ApiError, match="same feeder pass"):
            activity.undo(service, {"id": result["activity_id"]})
        assert app.read_catalogue(tmp_path)[1] == before
