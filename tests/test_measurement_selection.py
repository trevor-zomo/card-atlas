"""Manual rechecks stay separate from background measurement and grading."""

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, catalogue, evidence_checks, scan_backing
from card_grading import measurement_review as review
from independent_faces import linked_reading
from test_folder_integrity import local as local
from test_measurement_provenance import _archive
from test_measurement_review import act, measured, run_review


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "grader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "guide_version", lambda self: "")
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    return app.CardApp(tmp_path, "", "")


def assert_counts(api, batches):
    state = api.state()
    assert state["stale_by_batch"] == batches
    assert state["stale_measurements"] == sum(batches.values())


def test_unbound_complete_measurement_needs_review_not_background_work(api):
    row = _archive(api.library)
    app_cards.measure_centering(api.library, [row])
    receipt = row.pop(scan_backing.MEASURE_MEDIA)
    assert receipt and row["corners_seen"] == "4" and not app_cards.is_stale(row)
    cid = row["card_id"]
    app.write_catalogue(api.library, list(row), [row])
    _, before = app.read_catalogue(api.library)
    assert evidence_checks.holds(api.library, before, grading=True) == {cid: scan_backing.RECHECK}
    assert_counts(api, {"A": 1})
    for scope in ("waiting", "stale"):
        run = run_review(api, scope=scope)
        assert run["pending"] == run["total"] == 1
        assert app.read_catalogue(api.library)[1] == before
        assert_counts(api, {"A": 1})
    assert act(api, run, [cid])["saved"] == 1
    assert_counts(api, {})
    assert not evidence_checks.holds(api.library, app.read_catalogue(api.library)[1], grading=True)
    assert act(api, run, [cid], "undo")["undone"] == 1
    again = app.CardApp(api.library, "", "")
    assert_counts(again, {})
    for scope in ("waiting", "stale"):
        assert run_review(again, scope=scope)["total"] == 0
    assert run_review(again, scope="card", card_id=cid)["pending"] == 1
    for rows in (before, app.read_catalogue(api.library)[1]):
        assert evidence_checks.holds(api.library, rows, grading=True) == {cid: scan_backing.RECHECK}
        waiting = again.waiting(rows)
        assert not waiting[app.STEP_MEASURE] and not waiting[app.STEP_GRADE]


def cards(api, monkeypatch, *fields):
    monkeypatch.setattr(app, "measured_row", lambda *a: linked_reading(measured(), *a))
    folder = api.library / "images"
    folder.mkdir()
    rows = []
    for i, settings in enumerate(fields):
        row = dict(card_id=str(i), batch="A", scanned_at="2026-01-01", status="ok",
                   corners_seen="4", back_corners_seen="4", scan_grade="6", condition_grade="6",
                   feed_edge_ceilings="[]", measurement_media_sha256="0" * 64)
        for face, color in (("front", 140), ("back", 80)):
            row[face + "_file"] = f"images/{i}-{face}.png"
            Image.new("RGB", (130, 180), (i, color, 35)).save(api.library / row[face + "_file"])
        rows.append(row | settings)
    app.write_catalogue(api.library, [], rows)


def test_keep_current_is_specific_to_scan_and_measurement_not_owner_fields(api, monkeypatch):
    cards(api, monkeypatch, {}, {}, {"batch": "B"}, {"batch": "C", "feed_edge_ceilings": ""})
    assert_counts(api, {"A": 2, "B": 1, "C": 1})
    run = run_review(api, scope="waiting", batch="A")
    assert run["pending"] == run["total"] == 2
    assert act(api, run, ["0"], "dismiss")["pending"] == 1
    api = app.CardApp(api.library, "", "")
    assert_counts(api, {"A": 1, "B": 1, "C": 1})
    for scope in ("stale", "waiting"):
        assert [c["card_id"] for c in run_review(api, scope=scope, batch="A")["changes"]] == ["1"]
    assert run_review(api, scope="all", batch="A")["pending"] == 2
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(own_grade="5", price_ungraded="9.99")
    app.write_catalogue(api.library, columns, rows)
    assert_counts(api, {"A": 1, "B": 1, "C": 1})
    path = api.library / rows[0]["back_file"]
    data = path.read_bytes()
    Image.new("RGB", (130, 180), "teal").save(path)
    assert_counts(api, {"A": 2, "B": 1, "C": 1})
    path.write_bytes(data)
    assert_counts(api, {"A": 1, "B": 1, "C": 1})
    rows[0]["measurement_revision"] = "new-reading"
    app.write_catalogue(api.library, columns, rows)
    assert run_review(api, scope="stale", batch="A")["pending"] == 2


def test_stale_notice_and_preview_skip_legacy_unmarked_reuse(local, monkeypatch):
    from test_folder_integrity import photo
    from test_paper_pair_identity import comment
    from test_saved_partner_evidence import add

    a, b = photo(1, "JPEG"), photo(2, "JPEG")
    add(local, (a, b), kind="photo")
    cid = add(local, (comment(a), comment(b)))["card_id"]
    columns, rows = app.read_catalogue(local.library)
    rows[0].update(protection="manual")
    rows[1].update(corners_seen="4", back_corners_seen="4", feed_edge_ceilings="")
    app.write_catalogue(local.library, columns, rows)
    reopened = app.CardApp(local.library, "", "")
    monkeypatch.setattr(reopened, "reader_state", lambda *a, **kw: {"reachable": False})
    monkeypatch.setattr(reopened, "grader_state", lambda *a, **kw: {"reachable": False})
    monkeypatch.setattr(reopened, "guide_version", lambda: "")
    try:
        saved = app.read_catalogue(reopened.library)[1]
        assert evidence_checks.holds(local.library, saved, grading=True)[cid] == "protected"
        assert review.is_stale(saved[1])
        assert_counts(reopened, {})
        for scope in ("stale", "waiting"):
            assert run_review(reopened, scope=scope)["total"] == 0
        assert app.read_catalogue(reopened.library)[1] == saved
    finally:
        reopened.close()


@pytest.mark.parametrize("summary, changes", [
    ("bad", "[]"), ("null", "[]"), ('{"dismissed":1}', "bad"),
    ('{"id":"broken","dismissed":1}', "bad"), ('{"id":"broken","dismissed":1}', "null"),
    ('{"id":"broken","dismissed":1}', "[null]"),
    ('{"id":"broken","dismissed":1}', '[{"card_id":"0","state":"dismissed","signature":"x","before":{"0":true}}]'),
])
def test_malformed_history_cannot_hide_a_needed_recheck(api, monkeypatch, summary, changes):
    cards(api, monkeypatch, {})
    catalogue.commit_review(api.library, lambda db: db.execute(
        "INSERT INTO measurement_runs VALUES (?,?,?)", ("broken", summary, changes)))
    assert_counts(api, {"A": 1})
    assert run_review(api, scope="waiting")["pending"] == 1
    assert catalogue.review_data(api.library, "SELECT summary, changes FROM measurement_runs WHERE id='broken'") == [
        (summary, changes)]


def test_skip_protected_disputed_and_active_rescans(api, monkeypatch):
    cards(api, monkeypatch, {"batch": "D", "feed_edge_ceilings": "", "capture_checks": '[{"code":"pair"}]'},
          {"protection": "manual"}, {"second_look": "review"}, {"feed_edge_ceilings": ""}, {},
          {"batch": "E", "feed_edge_ceilings": "", "read_front": "Tom Smith", "read_back": "Ryan Lee"})
    record = dict(manual=True, priority=1, reason="Check back", stamp="2026-01-01")
    catalogue.commit_review(api.library, lambda db: review.save_record(db, "3", record))
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(condition_grade="", corners_seen=""))
    assert_counts(api, {"A": 1})
    run = run_review(api, scope="stale")
    assert run["protected"] == run["total"] == 1 and run["changes"][0]["card_id"] == "4"
    with pytest.raises(app.ApiError) as refusal:
        act(api, run, ["4"])
    assert refusal.value.status == 409
    assert_counts(api, {})
    for scope in ("waiting", "stale"):
        assert run_review(api, scope=scope)["total"] == 0
    assert review.queue_records(api.library)["4"]["grading_hold"]


def test_waiting_still_includes_fresh_inputs_and_respects_undo(api, monkeypatch):
    cards(api, monkeypatch, dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
    assert_counts(api, {})
    assert run_review(api, scope="stale")["total"] == 0
    fresh = run_review(api, scope="waiting")
    assert fresh["pending"] == fresh["total"] == 1
    act(api, fresh, ["0"])
    act(api, fresh, ["0"], "undo")
    assert not api.waiting(app.read_catalogue(api.library)[1])[app.STEP_MEASURE]
    assert run_review(api, scope="waiting")["total"] == 0
    assert run_review(api, scope="all")["pending"] == 1


def test_linked_recheck_counts_the_original_and_tracks_the_group(api, monkeypatch):
    cards(api, monkeypatch, {}, {"batch": "B", "duplicate": "rescan", "same_as": "0"})
    assert_counts(api, {"A": 1})
    assert run_review(api, scope="waiting", batch="B")["total"] == 0
    run = run_review(api, scope="stale", batch="A")
    assert run["pending"] == run["total"] == 1
    act(api, run, ["0"], "dismiss")
    assert_counts(api, {})
    columns, rows = app.read_catalogue(api.library)
    rows[1]["condition_grade"] = "5"
    app.write_catalogue(api.library, columns, rows)
    assert_counts(api, {"A": 1})
    assert run_review(api, scope="waiting", batch="A")["pending"] == 1


def test_historical_decision_without_current_optional_fields(api, monkeypatch):
    cards(api, monkeypatch, {"measurement_media_sha256": "", "feed_edge_ceilings": ""})
    run = run_review(api, scope="stale")
    act(api, run, ["0"], "dismiss")
    older = review._load(api.library, run["id"])
    for key in scan_backing.OPTIONAL_READINGS:
        older["changes"][0]["before"]["0"].pop(key)
    catalogue.commit_review(api.library, lambda db: review._store(older, db))
    assert_counts(api, {})
    columns, rows = app.read_catalogue(api.library)
    rows[0][scan_backing.MEASURE_MEDIA] = "0" * 64
    app.write_catalogue(api.library, columns, rows)
    assert_counts(api, {"A": 1})


def test_complete_higher_recheck_can_be_kept_but_never_applied_to_a_disputed_scan(api, monkeypatch):
    cards(api, monkeypatch, {}, {"measurement_media_sha256": "", "condition_grade": "8", "scan_grade": "8"})
    initial = app.read_catalogue(api.library)
    run = run_review(api, scope="all")
    held, normal = sorted(run["changes"], key=lambda c: c["card_id"])
    assert held["state"] == "pending" and held["keep_only"] and held["remeasure"]
    assert held["new"] is None and not held["front"] and not held["back"]
    assert normal["state"] == "pending" and not normal.get("keep_only")
    for selection in (["0"], ["1", "0"]):
        with pytest.raises(app.ApiError, match="earlier limit"):
            act(api, run, selection)
        assert app.read_catalogue(api.library) == initial
    # A saved proposal can predate the new display flags. Derive the guard from the files too.
    old = review._load(api.library, run["id"])
    for change in old["changes"]:
        for field in ("keep_only", "unverified_prior"):
            change.pop(field, None)
    catalogue.commit_review(api.library, lambda db: review._store(old, db))
    with pytest.raises(app.ApiError, match="earlier limit"):
        act(api, run, ["0"])
    held = next(c for c in review.history(api.library, run["id"])["changes"] if c["card_id"] == "0")
    assert held["keep_only"] and held["new"] is None
    assert act(api, run, ["0"], "dismiss")["dismissed"] == 1
    assert app.read_catalogue(api.library) == initial
    assert evidence_checks.problem(api.library, initial[1], "0", grading=True) == scan_backing.RECHECK
    assert act(api, run, ["1"])["saved"] == 1
    # Applying the unrelated measurement can add empty columns to all rows.
    first = app.read_catalogue(api.library)[1][0]
    assert first == dict.fromkeys(first, "") | initial[1][0]
