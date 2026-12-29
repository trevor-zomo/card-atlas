"""Intake is scoped to immutable loads even when a box is reused."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from card_grading import activity, app, capture, finding_reviews, grader, load_history, repairs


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
    # These two rows have no measurements. Both still belong in the load.
    assert first["waiting"] == {"measure": 2, "read": 1, "grade": 0}
    assert all(c["grade_review"]["ai_paused"] for c in state["cards"] if c["load_id"] == "first")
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


def mark(library, card, side, decision):
    digest = hashlib.sha256((library / card[side + "_file"]).read_bytes()).hexdigest()
    finding = "a" * 24
    report = dict(side=side, image_sha256=digest, findings=[{"id": finding}])
    body = dict(side=side, image_sha256=digest, revision="", finding_id=finding, decision=decision)
    finding_reviews.save(library, card["card_id"], digest, report, body)


def test_only_current_reviewed_images_can_report_artifacts(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    card = dict(card_id="box-a-0001", front_file="images/f.jpg", back_file="images/b.jpg")
    front, back = images / "f.jpg", images / "b.jpg"
    front.write_bytes(b"front")
    back.write_bytes(b"back")

    def reviews():
        return load_history._artifact_reviews(tmp_path, [card])

    assert reviews() == {}
    mark(tmp_path, card, "front", "scan")
    mark(tmp_path, card, "back", "clear")
    assert reviews() == {"box-a-0001": {"front": True, "back": False}}
    front.write_bytes(b"other")
    assert reviews() == {"box-a-0001": {"back": False}}
    card["protection"] = "manual"
    assert reviews() == {}
    card["protection"] = ""
    review, = (tmp_path / "finding-reviews").glob("*-back-*.json")
    review.write_text("damaged")
    assert reviews() == {}
    front.unlink()
    original = tmp_path / "original.jpg"
    original.write_bytes(b"front")
    front.symlink_to(original)
    assert reviews() == {}


def test_twenty_cards_in_the_browser_with_repeated_passes_and_a_saved_load(tmp_path, monkeypatch, js_runtime):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    images = tmp_path / "images"
    images.mkdir()
    (images / "f.jpg").write_bytes(b"front")
    (images / "b.jpg").write_bytes(b"back")
    rows = [dict(card_id=f"card-{i}", batch="Box", load_id="twenty", scanned_at="2026-11-01T12:00:00",
                 status="ok", front_file="images/f.jpg", back_file="images/b.jpg", position=i, card_code=f"A{i}",
                 corners_seen="4", back_corners_seen="4", condition_grade="8", feed_edge_ceilings="[]", dpi="600")
            for i in range(1, 23)]
    rows[0].update(corners_seen="0", back_corners_seen="1", value="7")
    rows[1].update(corners_seen="", back_corners_seen="0")
    rows[2].update(corners_seen="invalid", back_corners_seen="", back_file="")
    rows[3].update(corners_seen="0", back_corners_seen="0", protection="manual")
    rows[4].update(card_code="", identify_note="Check the name", status="needs_review")
    rows[20].update(duplicate="rescan", same_as="card-1", card_code="A1", value="400", corners_seen="0",
                    back_corners_seen="1")
    joint = "|".join(sorted(grader.measurement_key(tmp_path, row) for row in (rows[0], rows[20])))
    rows[0]["measurement_media_sha256"] = rows[20]["measurement_media_sha256"] = joint
    rows[21].update(second_look="review", value="800", corners_seen="0")
    # Model fifteen eligible pairs separately from the five with review flags.
    for row in rows[5:20]:
        row.update(centering_worst="52", scan_grade="8", measurement_media_sha256=grader.measurement_key(tmp_path, row))
    other = rows[0] | dict(card_id="other", load_id="separate")
    app.write_catalogue(tmp_path, [], [other, *reversed(rows)])
    activity.added(tmp_path, rows)
    for side in ("front", "back"):
        mark(tmp_path, rows[0], side, "scan")
    mark(tmp_path, other, "front", "scan")
    saved = tmp_path / "failed_scans" / "Box-20261101-120000"
    saved.mkdir(parents=True)
    for page in range(3):
        (saved / f"page_{page}.jpg").write_bytes(b"saved")
    api = app.CardApp(tmp_path)
    try:
        state = api.state()
    finally:
        api.close()
    load = next(item for item in state["home"]["loads"] if item["id"] == "twenty")
    assert (load["captured"], load["added"], load["identified"], load["value"]) == (22, 20, 19, "7.00")
    assert load["artifact_reviews"] == {"card-1": {"front": True, "back": True}}
    snapshot = tmp_path / "state.json"
    snapshot.write_text(json.dumps(state))
    result = subprocess.run([js_runtime, Path(__file__).with_name("page_harness.js"), app.STATIC_DIR, snapshot,
                             "--loads"], capture_output=True, text=True, timeout=30, check=True)
    report = json.loads(result.stdout)
    assert report["errors"] == []
    loads = report["loads"]
    assert loads["counts"] == {
        "captured": "22", "added": "20", "identified": "19", "priced": "1", "held": "4",
        "rescan": "1", "protected": "1", "artifacts": "1",
        "front-all": "16", "front-missing": "1", "front-unknown": "2",
        "back-all": "16", "back-missing": "2", "back-unknown": "1",
    }
    assert loads["back"] == ["card-1", "card-2"]
    assert "Back 0/4" in loads["coverage"] and "Front unknown" in loads["coverage"]
    assert loads["inspection"] == ["card-2", ["card-1", "card-2"], "back", "boundary"]
    assert loads["returnTo"] == ["evidence", "twenty", "back-missing"]
    assert loads["repair"] == "card-3" and loads["artifacts"] == ["card-1"]
    assert loads["finding"] == ["card-1", ["card-1"], "front", "findings"]
    assert "out of the feeder" in loads["protected"] and "Inspect defects" not in loads["protected"]
    assert loads["protectedPhoto"] == ["card-4", ["card-4"], "front"]
    assert loads["unknown"] == "—" and loads["clear"] == "0"
    assert "1 saved load · 3 pages" in loads["history"] and loads["recovery"] == ["scan"]
    assert "Review stopped" in loads["stopped"] and "Open saved scans" not in loads["stopped"]
    assert "Failed or interrupted imports" not in loads["calibration"]
