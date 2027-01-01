"""A storage change must never relabel scans, lose an outstanding pull or move a different copy."""

import pytest
from PIL import Image

from card_grading import activity, app, capture, grader, rescan_center, scan_backing, storage


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    base = dict(batch="Box 2", scanned_at="old", status="ok", front_file="a.jpg", back_file="b.jpg",
                centering_worst="52", condition_grade="8", corners_seen="4", back_corners_seen="4")
    rows = [
        dict(card_id="a", card_code="code", position="1", triage="submit", value="15"),
        dict(card_id="b", card_code="code", position="2", duplicate="copy", same_as="a", condition_grade="9"),
        dict(card_id="second", card_code="code", position="3", duplicate="rescan", same_as="a"),
        dict(card_id="unknown", batch="Box 10", position="1", identify_note="Look", value="20", triage="submit"),
        dict(card_id="pending", second_look="review", position="4"),
        dict(card_id="c", card_code="other", position="10"),
    ]
    (tmp_path / "images").mkdir()
    for i, row in enumerate(rows):
        row.update(dpi="600", feed_edge_ceilings="[]")
        for side, shade in (("front", 15), ("back", 150)):
            row[side + "_file"] = f"images/{i}-{side}.png"
            Image.new("RGB", (40, 50), (20, shade, 15 * i)).save(tmp_path / row[side + "_file"])
        source = grader.measurement_source(tmp_path, base | row)
        row[scan_backing.MEASURE_MEDIA] = grader.measurement_seal(source, base | row, base | row, linked=i in (0, 2))
    combined = "|".join(sorted(rows[i][scan_backing.MEASURE_MEDIA] for i in (0, 2)))
    rows[0][scan_backing.MEASURE_MEDIA] = rows[2][scan_backing.MEASURE_MEDIA] = combined
    app.write_catalogue(tmp_path, [], [base | row for row in rows])
    return app.CardApp(tmp_path)


def selected(state, *ids):
    versions = {c["card_id"]: c["edit_version"] for c in state["cards"] if c["card_id"] in ids}
    return dict(library_key=state["home"]["source"]["key"], card_ids=list(ids), _versions=versions)


def mark(state, cid, action):
    record = next((p for p in state["home"]["storage"]["pulls"] if p["card_id"] == cid), {})
    return selected(state, cid) | dict(card_id=cid, action=action, kinds=record.get("kinds", []),
                                       version=record.get("version", ""))


def test_physical_order_movement_and_undo_preserve_scan_history(api):
    before = api.state()
    boxes = before["home"]["storage"]["containers"]
    assert [b["name"] for b in boxes] == ["Box 2", "Box 10"]
    assert boxes[0]["card_ids"] == ["a", "b", "c"]
    assert before["cards"][1]["location"]["title"] == "Box 2 · Position 2"
    move = selected(before, "b", "a") | dict(location={"binder": "Rookies", "page": "2", "slot": "09"})
    result = storage.move(api, move)
    after = app.CardApp(api.library).state()
    assert result["changed"] == 2
    assert after["home"]["storage"]["containers"][0]["card_ids"] == ["b", "a"]
    assert after["cards"][0]["location"]["title"] == "Binder Rookies · Page 2 · Slot 10"
    assert after["cards"][1]["location"]["slot"] == "9"
    assert after["home"]["loads"] == before["home"]["loads"]
    for old, new in zip(before["cards"], after["cards"], strict=True):
        for name in ("batch", "scanned_at", "position", "specimen_id", "front_file", "load_place", "image_revision"):
            assert old[name] == new[name]
    assert activity.detail(api.library, result["activity_id"])["count"] == 2
    activity.undo(api, {"id": result["activity_id"]})
    assert api.state()["home"]["storage"] == before["home"]["storage"]


def test_natural_row_and_divider_order_and_reset(api):
    state = api.state()
    for cid, row, divider in (("c", "2", "Set 9"), ("a", "10", "Set 1"), ("b", "2", "Set 10")):
        storage.move(api, selected(state, cid) | dict(location=dict(box="New", row=row, divider=divider)))
    moved = api.state()
    assert moved["home"]["storage"]["containers"][-1]["card_ids"] == ["c", "b", "a"]
    storage.move(api, selected(moved, "a", "b", "c") | dict(reset=True))
    assert api.state()["home"]["storage"]["containers"] == state["home"]["storage"]["containers"]


@pytest.mark.parametrize("invalid", [
    {}, {"box": "  "}, {"binder": "X", "row": "5"}, {"box": "x", "binder": "x"},
    {"box": "a", "page": "1"}, {"box": "a", "slot": "0"}, {"box": "x\ny"}, {"box": "x" * 61},
    {"box": "a", "batch": "One"}, {"box": "a", "slot": False},
])
def test_invalid_move_is_rejected_before_any_write(api, invalid):
    with pytest.raises(app.ApiError):
        storage.move(api, selected(api.state(), "a") | dict(location=invalid))
    assert not api.state()["cards"][0]["location"]["custom"]


def test_moving_requires_the_current_originals_in_the_right_library(api):
    before = api.state()
    location = {"box": "destination"}
    api.update_card("b", {"value": "17"})
    for selection in (selected(before, "a", "b"), selected(before, "a") | {"library_key": "different"},
                      selected(before, "second"), selected(before, "pending")):
        with pytest.raises(app.ApiError) as caught:
            storage.move(api, selection | dict(location=location))
        assert caught.value.status == 409
    assert not any(c["location"]["custom"] for c in api.state()["cards"])


def test_one_pull_per_copy_walk_resume_and_undo(api):
    state = api.state()
    pulls = state["home"]["storage"]["pulls"]
    ids = [p["card_id"] for p in pulls]
    assert len(ids) == len(set(ids)) and set(ids) <= {"a", "b", "unknown", "c"}
    assert {"review", "aside", "submit"} <= set(pulls[ids.index("unknown")]["kinds"])
    assert {"aside", "submit"} <= set(pulls[ids.index("a")]["kinds"])
    req = mark(state, "a", "pull")
    storage.mark(api, req)
    other = app.CardApp(api.library)
    assert other.state()["home"]["storage"]["pulls"][0]["state"] == "pulled"
    with pytest.raises(app.ApiError, match="pull status"):
        storage.mark(other, req)
    returned = storage.mark(other, mark(other.state(), "a", "return"))
    assert api.state()["home"]["storage"]["pulls"][0]["state"] == "returned"
    activity.undo(api, {"id": returned["activity_id"]})
    assert api.state()["home"]["storage"]["pulls"][0]["state"] == "pulled"
    # A pull made in the separate rescan tool also appears here.
    rescan_center.pull(api, dict(card_id="unknown", stamp="old", pulled=True))
    assert api.state()["home"]["storage"]["pulls"][-1]["state"] == "pulled"


def test_a_card_that_goes_on_the_queue_again_is_to_be_pulled_again(api):
    def state(cid="c"):
        return next((p["state"] for p in api.state()["home"]["storage"]["pulls"] if p["card_id"] == cid), None)

    def queue(cid, triage):
        api.set_triage({"card_ids": [cid], "triage": triage})

    def one_by_one(cid, triage):
        api.update_card(cid, {"triage": triage})

    for change in (queue, one_by_one):
        for _ in range(2):   # weeks later it is queued once more
            change("c", "submit")
            assert state() == "waiting"
            storage.mark(api, mark(api.state(), "c", "pull"))
            storage.mark(api, mark(api.state(), "c", "return"))
            assert state() == "returned"
            change("c", "submit")   # (that is where it is already)
            assert state() == "returned"
            change("c", "")
            assert state() is None
    # taking it off the queue by mistake asks for no second walk
    queue("c", "submit")
    storage.mark(api, mark(api.state(), "c", "pull"))
    storage.mark(api, mark(api.state(), "c", "return"))
    queue("c", "")
    activity.undo(api, {"id": activity.history(api.library)["items"][0]["id"]})
    assert state() == "returned"


def test_two_independent_receipts_cannot_certify_a_combined_copy_limit(api):
    columns, rows = app.read_catalogue(api.library)
    passes = [row for row in rows if row["card_id"] in {"a", "second"}]
    independent = "|".join(sorted(
        grader.measurement_seal(grader.measurement_source(api.library, row), row,
                                row | {scan_backing.MEASURE_MEDIA: ""}) for row in passes))
    for row in passes:
        row[scan_backing.MEASURE_MEDIA] = independent
    app.write_catalogue(api.library, columns, rows)
    assert api.state()["home"]["storage"]["copies"] == [
        {"card_ids": ["a", "b"], "measured": 1, "leaders": [], "limit": None}]


def test_personal_pull_and_best_measured_copy_ignore_linked_scans(api):
    state = api.state()
    assert state["home"]["storage"]["copies"] == [
        {"card_ids": ["a", "b"], "measured": 2, "leaders": ["b"], "limit": 9}]
    storage.mark(api, mark(state, "c", "add"))
    after = api.state()
    item = next(p for p in after["home"]["storage"]["pulls"] if p["card_id"] == "c")
    assert "personal" in item["kinds"]
    storage.mark(api, mark(after, "c", "remove"))
    assert not any("personal" in p["kinds"] for p in api.state()["home"]["storage"]["pulls"])
