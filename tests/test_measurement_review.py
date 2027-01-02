"""Measurement reviews operate on physical copies and only touch measurement fields."""

import json
import threading

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, catalogue, condition, grader, rgb, scan_backing
from card_grading import measurement_review as review
from independent_faces import linked_reading

TWO_SITES = "front top-left corner|back top-left corner"
ALL_SITES = "|".join(f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS)


@pytest.fixture()
def collection(tmp_path, monkeypatch):
    # Do not let a background reader or scanner participate in a review.
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    rows = []
    for i in range(4):
        path = f"{i}.png"
        Image.new("RGB", (130, 180), (40, i, 180)).save(tmp_path / path)
        rows.append(dict(card_id=str(i), front_file=path, batch="a" if i < 3 else "b",
                         centering_worst="54", condition_grade="6", scan_grade="6", corners_seen="2",
                         back_corners_seen="2", feed_edge_ceilings="" if i < 2 else "[]", own_grade="7",
                         player="SAMPLE", price_ungraded="12.00", scanned_at="2026-02-01", card_code=f"code-{i}"))
    app.write_catalogue(tmp_path, [], rows)
    monkeypatch.setattr(app, "measured_row", lambda *a: linked_reading(measured(), *a))
    return app.CardApp(tmp_path)


def measured(**kw):
    return dict(centering_worst="53", condition_grade="8", corners_seen="4", back_corners_seen="4",
                feed_edge_ceilings="[]", measured_sites=ALL_SITES,
                condition_note="front top-left corner worn back 0.14 mm") | kw


def run_review(api, **kwargs):
    review.preview(api, kwargs)
    job = api.jobs["work"]
    for _ in range(400):
        if job.state != "running":
            break
        threading.Event().wait(0.01)
    assert job.state == "done", job.log
    return review.history(api.library, job.run_id)


def act(api, run, ids, action="apply"):
    return review.decide(api, {"run_id": run["id"], "action": action, "card_ids": ids})


@pytest.mark.usefixtures("csv_mirror")
def test_stale_preview_apply_partial_undo_and_restart(collection):
    api = collection
    csv = api.library / "cards.csv"
    original = csv.read_bytes()
    data = run_review(api, scope="stale")
    assert data["total"] == data["pending"] == 2
    assert csv.read_bytes() == original
    assert all(c["old"] == 6 and c["new"] == 8 and "wear" in c["reason"] for c in data["changes"])
    assert all("before" not in c and "signature" not in c for c in data["changes"])
    api.update_card("0", {"own_grade": "5", "triage": "evaluate"})
    api = app.CardApp(api.library)
    assert review.history(api.library)["runs"][0]["id"] == data["id"]
    assert act(api, data, ["0", "1"])["saved"] == 2
    assert [r["scan_grade"] for r in app.read_catalogue(api.library)[1]] == ["8", "8", "6", "6"]
    assert act(api, data, ["0"], "undo")["undone"] == 1
    _, rows = app.read_catalogue(api.library)
    assert [r["scan_grade"] for r in rows] == ["6", "8", "6", "6"]
    assert rows[0]["own_grade"] == "5" and rows[0]["triage"] == "evaluate"
    assert all(r["price_ungraded"] == "12.00" for r in rows)
    assert act(api, data, ["1"], "undo")["saved"] == 0
    assert catalogue._read_csv_raw(csv) == app.read_catalogue(api.library)


def test_measurement_history_keeps_confidence_for_both_results_across_undo(collection, monkeypatch):
    api = collection
    columns, rows = app.read_catalogue(api.library)
    (api.library / "images").mkdir()
    for face, color in (("front", "blue"), ("back", "red")):
        rows[0][face + "_file"] = f"images/{face}.png"
        Image.new("RGB", (130, 180), color).save(api.library / rows[0][face + "_file"])
    sites = "|".join(f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS)
    monkeypatch.setattr(app, "measured_row", lambda *a: linked_reading(measured(measured_sites=sites), *a))
    rows[0].update(dpi="600", ai_grade="9", condition_grade="8", scan_grade="8")
    app.write_catalogue(api.library, columns, rows)
    run = run_review(api, scope="card", card_id="0")
    change, = run["changes"]
    assert change["old"] == change["new"] == 8
    assert change["previous_level"] == "low" and change["level"] == "high"
    act(api, run, ["0"])
    act(api, run, ["0"], "undo")
    restored, = review.history(api.library, run["id"])["changes"]
    assert restored == change | {"state": "undone"}


def duplex_link(library, rows):
    (library / "images").mkdir()
    for i, row in enumerate(rows[:2]):
        for side, red in (("front", 40), ("back", 90)):
            path = f"images/{i}-{side}.png"
            Image.new("RGB", (130, 180), (red, i, 180)).save(library / path)
            row[f"{side}_file"] = path


def seal_duplex(library, rows):
    # The intended positive controls start with two authenticated, separate readings.
    for row in rows[:2]:
        row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(library, row)
        assert row[scan_backing.MEASURE_MEDIA]


@pytest.mark.parametrize("lost", [0, 1])
def test_missing_individual_evidence_cannot_lift_a_lower_prior_limit(collection, lost):
    api = collection
    columns, rows = app.read_catalogue(api.library)
    duplex_link(api.library, rows)
    rows[1].update(same_as="0", duplicate="rescan", card_code="code-0")
    seal_duplex(api.library, rows)
    rows[lost][scan_backing.MEASURE_MEDIA] = ""
    app.write_catalogue(api.library, columns, rows)
    data = run_review(api, scope="card", card_id="0")
    change, = data["changes"]
    assert change["keep_only"] and change["remeasure"] and change["new"] is None
    assert change["level"] == "unrated"
    with pytest.raises(app.ApiError, match="earlier limit"):
        act(api, data, ["0"])
    assert all(r["scan_grade"] == "6" for r in app.read_catalogue(api.library)[1])


def test_mixed_photos_cannot_claim_measured_distances_or_high_confidence_in_history(collection):
    api = collection
    columns, rows = app.read_catalogue(api.library)
    duplex_link(api.library, rows)
    rows[0].update(dpi="600", condition_note="front top-left corner worn back 0.14 mm")
    rows[1].update(same_as="0", duplicate="rescan", card_code="code-0", capture_source="photo")
    seal_duplex(api.library, rows)
    app.write_catalogue(api.library, columns, rows)
    run = run_review(api, scope="card", card_id="0")
    change, = run["changes"]
    assert change["level"] == "moderate" and change["previous_level"] == "low"
    assert "apparent wear" in change["reason"] and "apparent wear" in change["previous_reason"]
    assert "mm" not in change["reason"] + change["previous_reason"]


def test_batch_undo_stale_image_and_other_copy_link(collection):
    api = collection
    data = run_review(api, scope="all", batch="a")
    assert data["total"] == 3
    original = (api.library / "2.png").read_bytes()
    (api.library / "2.png").write_bytes(original[::-1])
    with pytest.raises(app.ApiError, match="changed"):
        act(api, data, ["0", "1", "2"])
    assert all(r["scan_grade"] == "6" for r in app.read_catalogue(api.library)[1])
    (api.library / "2.png").write_bytes(original)
    act(api, data, ["0", "1", "2"])
    assert act(api, data, ["0", "1", "2"], "undo")["undone"] == 3
    assert all(r["scan_grade"] == "6" for r in app.read_catalogue(api.library)[1])
    cols, rows = app.read_catalogue(api.library)
    duplex_link(api.library, rows)
    rows[1].update(same_as="0", duplicate="rescan", card_code="code-0")
    seal_duplex(api.library, rows)
    app.write_catalogue(api.library, cols, rows)
    linked = run_review(api, scope="card", card_id="1")
    assert linked["total"] == 1 and linked["changes"][0]["card_id"] == "0"
    act(api, linked, ["0"])
    assert [r["scan_grade"] for r in app.read_catalogue(api.library)[1]] == ["8", "8", "6", "6"]
    cols, rows = app.read_catalogue(api.library)
    rows[1]["duplicate"] = "copy"
    app.write_catalogue(api.library, cols, rows)
    with pytest.raises(app.ApiError, match="changed"):
        act(api, linked, ["0"], "undo")


def test_weaker_evidence_is_never_saved(collection, monkeypatch):
    api = collection
    cols, rows = app.read_catalogue(api.library)
    rows[0].update(condition_note="back bottom-left corner worn back 2.07 mm", corner_wear="2.07")
    app.write_catalogue(api.library, cols, rows)

    def scan(lib, r):
        if r["card_id"] == "0":
            return measured(measured_sites=TWO_SITES)
        if r["card_id"] == "1":
            return measured(corners_seen="0", condition_grade="", measured_sites=TWO_SITES)
        if r["card_id"] == "2":
            return measured(corners_seen="1", back_corners_seen="0", measured_sites=TWO_SITES)
        return measured()

    monkeypatch.setattr(app, "measured_row", scan)
    run = run_review(api, scope="all")
    assert run["protected"] == 3 and run["pending"] == 1
    assert "back bottom-left corner" in run["changes"][0]["reason"]
    assert "back bottom-left corner" in review.queue_records(api.library)["0"]["locations"]
    with pytest.raises(app.ApiError):
        act(api, run, ["0", "3"])
    assert act(api, run, ["3"], "dismiss")["dismissed"] == 1
    assert all(r["scan_grade"] == "6" for r in app.read_catalogue(api.library)[1])


def test_review_transaction_rolls_back_and_rejects_bad_requests(collection, monkeypatch):
    api = collection
    data = run_review(api, scope="card", card_id="0")
    original = app.read_catalogue(api.library)
    for ids in ([], ["0", "0"], ["4"], ["1"]):
        with pytest.raises(app.ApiError):
            act(api, data, ids)
    with pytest.raises(app.ApiError):
        review.preview(api, {})
    with pytest.raises(app.ApiError):
        review.history(api.library, "no-such-review")
    with monkeypatch.context() as patch:
        def fail(run, db):
            db.execute("DELETE FROM measurement_runs")
            raise RuntimeError("simulated failure")

        patch.setattr(review, "_store", fail)
        with pytest.raises(RuntimeError):
            act(api, data, ["0"])
    assert app.read_catalogue(api.library) == original
    assert review.history(api.library, data["id"])["pending"] == 1
    assert json.dumps(data)


def test_cancel_publishes_only_the_first_assessment_when_the_second_finishes_early(collection, monkeypatch):
    _, rows = app.read_catalogue(collection.library)
    before = [row.copy() for row in rows]
    stop, second = threading.Event(), threading.Event()
    completed = []

    def read(library, row):
        assert row["card_id"] in ("0", "1") and not row["centering_worst"]
        if row["card_id"] == "1":
            second.set()
        else:
            assert second.wait(5)
        return measured()

    def progress(index, total):
        completed.append((index, total))
        stop.set()

    monkeypatch.setattr(capture, "CROP_WORKERS", 2)
    monkeypatch.setattr(app, "measured_row", read)
    assert app_cards.measure_centering(collection.library, rows, stop=stop.is_set, on_progress=progress) == 1
    assert completed == [(1, 4)]
    assert rows[0]["centering_worst"] == "53" and rows[1:] == before[1:]
    monkeypatch.setattr(rgb, "MAX_PARALLEL_PIXELS", 1)
    assert app_cards.measurement_workers(collection.library, rows) == 1


def test_background_measure_does_not_overwrite_a_newer_decision_or_rescan(collection, monkeypatch):
    api = collection
    columns, rows = app.read_catalogue(api.library)
    for row in rows:
        row.update(dict.fromkeys(app.MEASURE_COLUMNS, ""))
    app.write_catalogue(api.library, columns, rows)

    def edit_while_measuring(library, source):
        if source["card_id"] == "0":
            cols, current = app.read_catalogue(library)
            current[0].update(scan_grade="5", corners_seen="3", condition_grade="5", measurement_revision="new")
            current[2].update(same_as="1", duplicate="rescan", card_code=current[1]["card_code"])
            current[3]["own_grade"] = "9"
            app.write_catalogue(library, cols, current)
        return measured()

    monkeypatch.setattr(app, "measured_row", edit_while_measuring)
    assert api._measure_waiting(app.Job("Measure", False)) == 1
    _, after = app.read_catalogue(api.library)
    assert [row["scan_grade"] for row in after] == ["5", "", "", "8"]
    assert after[3]["own_grade"] == "9"
    assert [row["card_id"] for row in api.waiting(after)[app.STEP_MEASURE]] == ["1"]


def test_a_more_severe_reading_still_cannot_erase_known_wear(collection, monkeypatch):
    api = collection
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(condition_note="back bottom-left corner worn back 0.44 mm", corner_wear="0.44",
                   back_corners_seen="unavailable")
    app.write_catalogue(api.library, columns, rows)
    monkeypatch.setattr(app, "measured_row", lambda *args: measured(condition_grade="4", measured_sites=TWO_SITES))
    report = run_review(api, scope="card", card_id="0")
    assert report["protected"] == 1 and report["changes"][0]["new"] == 4
    assert "back bottom-left corner" in report["changes"][0]["reason"]


def test_complete_counts_with_only_two_named_corners_do_not_replace_an_earlier_result(collection, monkeypatch):
    monkeypatch.setattr(app, "measured_row", lambda *args: measured(measured_sites=TWO_SITES))
    run = run_review(collection, scope="stale")
    assert run["protected"] == run["total"] == 2
    assert all("measured locations disagree" in change["reason"] for change in run["changes"])
    with pytest.raises(app.ApiError):
        act(collection, run, ["0"])
    assert all(row["scan_grade"] == "6" for row in app.read_catalogue(collection.library)[1])


UNBACKED = {"back bottom-left", "back bottom-right"}
SIX_BACKED = dict(backing_sites="|".join(sorted(scan_backing.SITES - UNBACKED)),
                  backing_review="|".join(sorted(UNBACKED)))


@pytest.mark.parametrize("evidence", [
    SIX_BACKED, dict(backing_sites="missing"),
    dict(backing_sites="|".join(sorted(scan_backing.SITES)), backing_conflicts="front top-right"),
    # A duplicate does not replace a missing name. Per-face counts must agree even when the total does.
    dict(measured_sites=ALL_SITES.replace("back bottom-left corner", "front top-left corner")),
    dict(corners_seen="3", measured_sites=ALL_SITES.replace("|back bottom-left corner", "")),
])
def test_stale_raise_rejects_the_batch_but_keeps_selective_dismiss_and_undo(collection, evidence):
    run = review._load(collection.library, run_review(collection, scope="stale")["id"])
    run["changes"][1]["after"].update(evidence)
    catalogue.commit_review(collection.library, lambda db: review._store(run, db))
    before = app.read_catalogue(collection.library)
    with pytest.raises(app.ApiError) as exc:
        act(collection, run, ["0", "1"])
    assert exc.value.status == 409
    assert app.read_catalogue(collection.library) == before
    assert review.history(collection.library, run["id"])["pending"] == 2
    assert act(collection, run, ["1"], "dismiss")["dismissed"] == 1
    assert act(collection, run, ["0"])["saved"] == 1
    assert act(collection, run, ["0"], "undo")["undone"] == 1


@pytest.mark.parametrize("prior,grade", [("", "8"), ("6", "6"), ("6", "5")])
def test_ordinary_review_keeps_partial_scanner_evidence_and_explicit_holds(collection, prior, grade, monkeypatch):
    columns, rows = app.read_catalogue(collection.library)
    # A six-corner observation needs both images. Generate the proposed
    # findings with the measurement instead of changing a finished review.
    folder = collection.library / "images"
    folder.mkdir(exist_ok=True)
    for side, color in (("front", "blue"), ("back", "green")):
        Image.new("RGB", (130, 180), color).save(folder / f"{side}.png")
        rows[0][side + "_file"] = f"images/{side}.png"
    rows[0].update(condition_grade=prior, scan_grade=prior)
    reading = measured(**SIX_BACKED, scan_grade=grade, condition_grade=grade)
    monkeypatch.setattr(app, "measured_row", lambda *args: linked_reading(reading, *args))
    app.write_catalogue(collection.library, columns, rows)
    run = review._load(collection.library, run_review(collection, scope="card", card_id="0")["id"])
    assert run["changes"][0]["after"][scan_backing.MEASURE_MEDIA]
    assert act(collection, run, ["0"])["saved"] == 1
    saved = app.read_catalogue(collection.library)[1][0]
    assert saved["scan_grade"] == grade and saved["own_grade"] == "7"
    assert saved["backing_review"] == SIX_BACKED["backing_review"]
    assert review.missing_sites(saved) == [s + " corner" for s in sorted(UNBACKED)]


def test_old_proposal_cannot_drop_existing_scanner_evidence(collection, monkeypatch):
    columns, rows = app.read_catalogue(collection.library)
    rows[0].update(SIX_BACKED, corners_seen="4", back_corners_seen="4", measured_sites=ALL_SITES)
    app.write_catalogue(collection.library, columns, rows)
    monkeypatch.setattr(app, "measured_row", lambda *args: measured(**SIX_BACKED, condition_grade="6"))
    run = review._load(collection.library, run_review(collection, scope="card", card_id="0")["id"])
    assert run["pending"] == 1
    run["changes"][0]["after"].update(backing_sites="", backing_review="")
    catalogue.commit_review(collection.library, lambda db: review._store(run, db))
    with pytest.raises(app.ApiError, match="Scanner evidence"):
        act(collection, run, ["0"])
    assert app.read_catalogue(collection.library)[1][0]["backing_review"] == SIX_BACKED["backing_review"]


def test_old_result_with_inconsistent_names_is_still_undoable(collection):
    run = review._load(collection.library, run_review(collection, scope="card", card_id="0")["id"])
    change = run["changes"][0]
    change["after"].update(back_corners_seen="3", measured_sites=TWO_SITES)
    columns, rows = app.read_catalogue(collection.library)
    review._assign(change, [rows[0]], run["id"])
    app.write_catalogue(collection.library, columns, rows)
    catalogue.commit_review(collection.library, lambda db: review._store(run, db))
    assert act(collection, run, ["0"], "undo")["undone"] == 1
    assert review._snapshot(app.read_catalogue(collection.library)[1][0]) == change["before"]["0"]


def test_a_protection_change_invalidates_a_pending_measurement(collection):
    api = collection
    data = run_review(api, scope="stale")
    api.update_card("0", {"protection": "manual"})
    with pytest.raises(app.ApiError, match="changed"):
        act(api, data, ["0"])
    held, *_ = app.read_catalogue(api.library)[1]
    assert held["protection"] == "manual" and not held["scan_grade"] and not held["corners_seen"]
