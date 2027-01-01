"""Intake is scoped to immutable loads even when a box is reused."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    finding_reviews,
    grader,
    inbox,
    load_history,
    prices,
    repairs,
    scan_backing,
)
from independent_faces import independent_faces, linked_key


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    common = dict(batch="Box", scanned_at="2026-11-01T12:00:00", status="ok")
    rows = [
        dict(card_id="early", position=1, card_code="old", price_product=prices.BY_HAND, price_ungraded="20"),
        dict(card_id="other", position=2, card_code="other"),
        dict(card_id="one", position=3, load_id="first", card_code="A", value="10"),
        dict(card_id="two", position=4, load_id="first"),
        dict(card_id="three", position=5, load_id="second", card_code="B", price_product=prices.BY_HAND,
             price_ungraded="4.20"),
        dict(card_id="four", position=6, load_id="second", card_code="A", same_as="one", duplicate="rescan",
             value="200"),
        dict(card_id="five", position=7, load_id="second", second_look="review"),
    ]
    # Keep unavailable scans independent. Reusing the same missing names would
    # require the collector to resolve ownership before either job could run.
    for row in rows:
        for side in ("front", "back"):
            row[side + "_file"] = f"images/{row['card_id']}-{side}.jpg"
    assert not activity.shared_images(tmp_path, rows)
    app.write_catalogue(tmp_path, [], [common | row for row in rows])
    _, stored = app.read_catalogue(tmp_path)
    activity.added(tmp_path, stored[2:4])
    activity.added(tmp_path, stored[4:])
    return app.CardApp(tmp_path)


@pytest.mark.parametrize("available", [True, False])
def test_same_second_receipts_exclude_linked_scans_and_pending_matches(library, available):
    if available:
        (library.library / "images").mkdir(exist_ok=True)
        for row in app.read_catalogue(library.library)[1]:
            _write_pair(library.library / row["front_file"], library.library / row["back_file"])
    state = library.state()
    second, first, legacy = state["home"]["loads"]
    assert legacy["id"].startswith("legacy-") and legacy["card_ids"] == ["early", "other"]
    assert first["id"] == "first" and first["card_ids"] == ["one", "two"]
    assert (first["added"], first["identified"], first["aside"], first["value"]) == (2, 1, 1, "10.00")
    # These two rows have no measurements. Both still belong in the load.
    if available:
        assert first["waiting"] == {"measure": 2, "read": 1, "grade": 0}
    else:
        assert first["waiting"] == {"measure": 0, "read": 0, "grade": 0}
        assert first["coverage"]["inspect"] == first["coverage"]["unverified"] == ["one", "two"]
        assert not first["coverage"]["backing"]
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
    surviving = next(c for c in library.state()["cards"] if c["card_id"] == "two")
    assert (surviving["load_place"], surviving["load_size"], first()["first_card_id"]) == (2, 2, "one")
    assert repairs.detail(library, "two")["card"]["place"] == 2
    library.delete_card("two")
    assert first()["card_ids"] == [] and first()["removed"] == 2 and first()["batch"] == "Box"
    for _ in range(2):
        latest = next(a for a in activity.recent(library.library)["items"] if a["can_undo"])
        activity.undo(library, {"id": latest["id"]})
    assert first() == before


def test_edit_returns_original_position_after_removal(library):
    library.delete_card("one")
    edited = library.update_card("two", {"note": "Check"})
    assert (edited["load_place"], edited["load_size"]) == (2, 2)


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


PAGE = json.dumps({"dpi": 600, "paired": True})


@pytest.fixture
def recorded_pages(monkeypatch):
    # The following UI examples start after source validation. Only their
    # synthetic receipt stands in for a full FF-680W transfer on disk.
    original = app_cards.intact_originals

    def intact(library, row):
        if row.get("front_backing") == row.get("back_backing") == PAGE:
            return all((library / row[side + "_file"]).is_file() for side in ("front", "back"))
        return original(library, row)

    monkeypatch.setattr(app_cards, "intact_originals", intact)


def _write_pair(front, back):
    Image.new("RGB", (75, 105), (180, 38, 27)).save(front)
    Image.new("RGB", (75, 105), (40, 65, 110)).save(back)


def _fixture_pages(root, *, readable=True):
    images = root / "images"
    images.mkdir()
    if readable:
        _write_pair(images / "a.jpg", images / "b.jpg")
    else:
        (images / "a.jpg").write_bytes(b"front")
        (images / "b.jpg").write_bytes(b"back")


@pytest.mark.usefixtures("recorded_pages")
def test_twenty_cards_in_the_browser_with_repeated_passes_and_a_saved_load(tmp_path, monkeypatch, js_runtime):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (75, 105), (180, 38, 27)).save(images / "f.jpg")
    Image.new("RGB", (75, 105), (40, 65, 110)).save(images / "b.jpg")
    rows = [dict(card_id=f"card-{i}", batch="Box", load_id="twenty", scanned_at="2026-11-01T12:00:00",
                 status="ok", front_file="images/f.jpg", back_file="images/b.jpg", position=i, card_code=f"A{i}",
                 corners_seen="4", back_corners_seen="4", condition_grade="8", feed_edge_ceilings="[]", dpi="600")
            for i in range(1, 23)]
    rows = [independent_faces(tmp_path, row) for row in rows]
    rows[0].update(corners_seen="0", back_corners_seen="1", value="7")
    rows[1].update(corners_seen="", back_corners_seen="0")
    rows[2].update(corners_seen="invalid", back_corners_seen="", back_file="")
    rows[3].update(corners_seen="0", back_corners_seen="0", protection="manual")
    rows[4].update(card_code="", identify_note="Check the name", status="needs_review")
    rows[20].update(duplicate="rescan", same_as="card-1", card_code="A1", value="400", corners_seen="0",
                    back_corners_seen="1")
    joint = "|".join(sorted(linked_key(tmp_path, row) for row in (rows[0], rows[20])))
    rows[0]["measurement_media_sha256"] = rows[20]["measurement_media_sha256"] = joint
    rows[21].update(second_look="review", value="800", corners_seen="0")
    # Of these fifteen measured pairs, two still need a backing check.
    for row in rows[5:20]:
        row.update(centering_worst="52", scan_grade="8")
    rows[5].update(card_code="A1", same_as="card-1", backing_sites="front top-left")
    for card in rows[5:7]:
        card.update(front_backing=PAGE, back_backing=PAGE)
    extra = "back bottom-left"
    rows[6].update(backing_sites="|".join(sorted(scan_backing.SITES - {extra})), backing_review=extra)
    for row in rows[5:20]:
        row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, row)
    other = independent_faces(tmp_path, rows[0] | dict(card_id="other", load_id="separate"))
    app.write_catalogue(tmp_path, [], [other, *reversed(rows)])
    activity.added(tmp_path, rows)
    for side in ("front", "back"):
        mark(tmp_path, rows[0], side, "scan")
    mark(tmp_path, other, "front", "scan")
    saved = tmp_path / "failed_scans" / "Box-20261101-120000"
    saved.mkdir(parents=True)
    for page in range(1, 4):
        Image.new("RGB", (30, 42), (page, 20, 40)).save(saved / f"page_{page}.tif")
    api = app.CardApp(tmp_path)
    try:
        state = api.state()
    finally:
        api.close()
    load = next(item for item in state["home"]["loads"] if item["id"] == "twenty")
    assert (load["captured"], load["added"], load["identified"], load["value"]) == (22, 20, 19, "7.00")
    assert load["artifact_reviews"] == {"card-1": {"front": True, "back": True}}
    assert load["coverage"] == {
        "incomplete": ["card-1", "card-2"], "unknown": ["card-2", "card-3"], "unverified": [],
        "backing": {"card-6": 1, "card-7": 7}, "inspect": ["card-7"], "copies": ["card-6"],
        "rescan": ["card-1", "card-6"], "protected": ["card-4"], "artifacts": ["card-1"], "reviewed": 1,
    }
    snapshot = tmp_path / "state.json"
    snapshot.write_text(json.dumps(state))
    result = subprocess.run([js_runtime, Path(__file__).with_name("page_harness.js"), app.STATIC_DIR, snapshot,
                             "--loads"], capture_output=True, text=True, timeout=30, check=True)
    report = json.loads(result.stdout)
    assert report["errors"] == []
    loads = report["loads"]
    assert loads["counts"] == {
        "captured": "22", "added": "20", "identified": "19", "priced": "1", "held": "6",
        "incomplete": "2", "unknown": "2", "copies": "1", "backing": "2", "inspect": "1",
        "rescan": "2", "protected": "1", "artifacts": "1",
        "front-all": "16", "front-missing": "1", "front-unknown": "2",
        "back-all": "16", "back-missing": "2", "back-unknown": "1",
    }
    assert loads["back"] == loads["incomplete"] == ["card-1", "card-2"]
    assert loads["backing"] == ["card-6", "card-7"] and loads["inspect"] == ["card-7"]
    assert loads["copies"] == ["card-6"] and "7/8 supported" in loads["backingText"]
    assert loads["partialInspection"] == ["card-2", ["card-1", "card-2"], "back", "boundary"]
    assert loads["backingReturn"] == ["evidence", "twenty", "incomplete"]
    assert "card-1" in loads["history"] and "other" in loads["history"]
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


@pytest.mark.parametrize("readable", [True, False])
def test_review_resolution_does_not_clear_the_evidence_or_change_the_other_load(
        tmp_path, monkeypatch, recorded_pages, readable):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    _fixture_pages(tmp_path, readable=readable)
    extra = "back bottom-left"
    common = dict(batch="Box", scanned_at="2026-11-01T12:00:00", status="ok",
                  front_file="images/a.jpg", back_file="images/b.jpg",
                  card_code="A", corners_seen="4", back_corners_seen="4", condition_grade="8", dpi="600", value="3")
    rows = [dict(common, card_id="first", load_id="one", position=1),
            dict(common, card_id="second", load_id="two", position=2, same_as="first",
                 front_backing=PAGE, back_backing=PAGE,
                 backing_sites="|".join(sorted(scan_backing.SITES - {extra})), backing_review=extra),
            dict(common, card_id="pass", load_id="two", position=3, same_as="first", duplicate="rescan"),
            dict(common, card_id="pending", load_id="two", position=4, second_look="review")]
    rows = [independent_faces(tmp_path, row) for row in rows]
    app.write_catalogue(tmp_path, [], rows)
    activity.added(tmp_path, rows[:1])
    activity.added(tmp_path, rows[1:])
    api = app.CardApp(tmp_path)
    state = api.state()
    two, one = state["home"]["loads"]
    assert (two["captured"], two["added"], two["linked"], two["matches"], two["value"]) == (3, 1, 1, 1, "3.00")
    before = two["coverage"]
    assert before["copies"] == before["inspect"] == ["second"]
    assert not before["incomplete"] and not before["rescan"]
    if readable:
        assert before["backing"] == {"second": 7}
    else:
        assert not before["backing"] and before["unverified"] == before["unknown"] == ["second"]
    assert state["totals"] == {"cards": 2, "value": "6.00"}
    home = state["home"]
    item = next(i for i in home["inbox"]["items"] if i["card_id"] == "second")
    pause = dict(action="pause", library_key=home["source"]["key"], group=item["kind"], card_id="second",
                 load_id="two", version=home["inbox"]["resume_version"])
    with pytest.raises(app.ApiError, match="review changed"):
        inbox.update(api, pause | {"load_id": "one"})
    inbox.update(api, pause)
    assert app.CardApp(tmp_path).state()["home"]["inbox"]["resume_card"] == "second"
    cards = {c["card_id"]: c for c in state["cards"]}
    request = dict(library_key=home["source"]["key"], card_ids=["second"], duplicate="copy",
                   _versions={"second": cards["second"]["edit_version"]},
                   comparison={"first": cards["first"]["edit_version"]})
    event = api.confirm_duplicates(request)
    reopened = app.CardApp(tmp_path).state()
    remaining = [i["kind"] for i in reopened["home"]["inbox"]["items"] if i["card_id"] == "second"]
    # Corrupt bytes still require a pair check even after the copy decision.
    assert remaining == ([] if readable else ["pair"])
    after, earlier = reopened["home"]["loads"]
    assert earlier == one
    if readable:
        assert after["coverage"] == before | {"copies": []}
    else:
        assert after["coverage"] == before | {
            "copies": [], "backing": {}, "inspect": [], "unknown": ["second"], "unverified": ["second"],
        }
        _, saved = app.read_catalogue(tmp_path)
        copy = next(r for r in saved if r["card_id"] == "second")
        assert capture.pair_flagged(copy) and copy["backing_review"] == extra
    assert reopened["totals"] == state["totals"]
    activity.undo(api, {"id": event["activity_id"]})
    assert app.CardApp(tmp_path).state()["home"]["loads"] == [two, one]


def test_unknown_support_and_protected_cards_never_turn_into_missing_corners():
    grade = dict(front_corners=4, back_corners=4, action="inspect")
    unsupported = {"card_id": "zero", "grade_review": grade, "backing_sites": "none"}
    bad = [dict(unsupported, card_id="missing", backing_sites="missing"),
           dict(unsupported, card_id="no-page", backing_sites="front top-left"),
           dict(unsupported, card_id="overlap", backing_sites="front top-left", backing_review="front top-left"),
           dict(unsupported, card_id="pair", grade_review=grade | {"action": "verify"}),
           dict(unsupported, card_id="invalid", front_backing="bad")]
    protected = dict(unsupported, card_id="sleeve", protection="manual")
    groups = load_history._coverage([unsupported, *bad, protected], {})
    assert groups["backing"] == {"zero": 0} and groups["unverified"] == [c["card_id"] for c in bad]
    assert not groups["incomplete"] and groups["protected"] == ["sleeve"]


def test_receipt_query_is_shared_across_500_positions(tmp_path, monkeypatch, recorded_pages):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    _fixture_pages(tmp_path)
    common = dict(batch="Box", scanned_at="2026-11-01T12:00:00", status="ok",
                  front_file="images/a.jpg", back_file="images/b.jpg", front_backing=PAGE, back_backing=PAGE,
                  corners_seen="4", back_corners_seen="2", backing_sites="front top-left", dpi="600")
    rows = [dict(common, card_id=f"card-{i}", load_id=f"load-{i // 10}", position=i, card_code=f"X{i}")
            for i in range(500)]
    rows = [independent_faces(tmp_path, row) for row in rows]
    app.write_catalogue(tmp_path, [], list(reversed(rows)))
    catalogue.commit_review(tmp_path, lambda db: [activity.record_added(db, rows[i:i + 10]) for i in range(0, 500, 10)])
    api = app.CardApp(tmp_path)
    calls = []
    execute = catalogue.review_data

    def counted(library, query, args=()):
        if "FROM activity WHERE kind='add'" in query:
            calls.append(query)
        return execute(library, query, args)

    monkeypatch.setattr(catalogue, "review_data", counted)
    loads = api.state()["home"]["loads"]
    assert len(calls) == 1 and len(loads) == 50
    for i, load in enumerate(reversed(loads)):
        ids = [r["card_id"] for r in rows[i * 10:i * 10 + 10]]
        assert load["card_ids"] == load["coverage"]["incomplete"] == ids
        assert load["coverage"]["backing"] == dict.fromkeys(ids, 1)
