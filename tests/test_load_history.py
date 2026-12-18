"""Intake is scoped to immutable loads even when a box is reused."""

import pytest

from card_grading import activity, app, capture, repairs


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    common = dict(batch="Box", scanned_at="2026-11-01T12:00:00", status="ok", front_file="a.jpg", back_file="b.jpg")
    rows = [
        dict(card_id="early", position=1, card_code="old", price_ungraded="20"),
        dict(card_id="other", position=2, card_code="other"),
        dict(card_id="one", position=3, load_id="first", card_code="A", value="10"),
        dict(card_id="two", position=4, load_id="first"),
        dict(card_id="three", position=5, load_id="second", card_code="B", price_ungraded="4.20"),
        dict(card_id="four", position=6, load_id="second", card_code="A", same_as="one", duplicate="rescan",
             value="200"),
        dict(card_id="five", position=7, load_id="second", second_look="review"),
    ]
    app.write_catalogue(tmp_path, [], [common | row for row in rows])
    _, stored = app.read_catalogue(tmp_path)
    activity.added(tmp_path, stored[2:4])
    activity.added(tmp_path, stored[4:])
    return app.CardApp(tmp_path)


def test_same_second_receipts_exclude_linked_scans_and_pending_matches(library):
    state = library.state()
    second, first, legacy = state["home"]["loads"]
    assert legacy["id"].startswith("legacy-") and legacy["card_ids"] == ["early", "other"]
    assert first["id"] == "first" and first["card_ids"] == ["one", "two"]
    assert (first["added"], first["identified"], first["aside"], first["value"]) == (2, 1, 1, "10.00")
    assert first["waiting"] == {"measure": 2, "read": 1, "grade": 2}
    assert second["id"] == "second" and second["card_ids"] == ["three", "four", "five"]
    assert (second["captured"], second["added"], second["identified"], second["linked"], second["matches"]) == (
        3, 1, 1, 1, 1)
    assert second["value"] == "4.20" and second["priced"] == 1 and second["aside"] == 0
    assert [c["load_place"] for c in state["cards"]] == [1, 2, 1, 2, 1, 2, 3]
    with pytest.raises(app.ApiError, match="in this feeder load"):
        repairs.detail(library, "one", around="early")


def test_deletion_undo_and_relaunch_recompute_without_losing_receipt(library):
    def first():
        return next(r for r in app.CardApp(library.library).state()["home"]["loads"] if r["id"] == "first")

    before = first()
    library.delete_card("one")
    assert first()["value"] == "0.00" and first()["removed"] == 1
    library.delete_card("two")
    assert first()["card_ids"] == [] and first()["removed"] == 2 and first()["batch"] == "Box"
    for _ in range(2):
        latest = next(a for a in activity.recent(library.library)["items"] if a["can_undo"])
        activity.undo(library, {"id": latest["id"]})
    assert first() == before
