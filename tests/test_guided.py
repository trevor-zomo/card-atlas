"""A scan, a match and a saved measurement are three different events in a guided session."""

import hashlib

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    catalogue,
    evidence_checks,
    grader,
    guided,
    measurement_review,
    rescan_center,
    scan_backing,
)
from independent_faces import independent_faces, linked_reading

SITE = "front top-left corner"


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    rows = []
    (tmp_path / "images").mkdir()
    for n in "123":
        img = f"images/{n}.png"
        back = f"images/{n}_back.png"
        for name, color in ((img, (40, int(n), 10)), (back, (20, 50, int(n)))):
            Image.new("RGB", (1500, 2100), color).save(tmp_path / name, dpi=(600, 600))
        # Guided passes keep separate image files and require an explicit copy decision.
        row = dict(card_id=n, batch="a", front_file=img, back_file=back, scanned_at=n, status="ok",
                   front_input_sha256=hashlib.sha256((tmp_path / img).read_bytes()).hexdigest(),
                   back_input_sha256=hashlib.sha256((tmp_path / back).read_bytes()).hexdigest(),
                   player="SAMPLE", card_code="code-" + n, corners_seen="2", back_corners_seen="2",
                   feed_edge_ceilings="[]", centering_worst="53", condition_grade="6", scan_grade="6",
                   own_grade="7", dpi="600")
        row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, row)
        rows.append(row)
    app.write_catalogue(tmp_path, [], rows)

    def seed(db):
        for n in "123":
            measurement_review.save_record(db, n, dict(stamp=n, locations=[SITE], reason="Check the corner.",
                                                       priority=0, manual=True))

    catalogue.commit_review(tmp_path, seed)
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a))
    return app.CardApp(tmp_path)


def measured(*inputs, **kw):
    readings = dict(centering_worst="53", condition_grade="8", corners_seen="4", back_corners_seen="4",
                    feed_edge_ceilings="[]", condition_note=SITE + " worn back 0.14 mm",
                    measured_sites="|".join(site + " corner" for site in sorted(scan_backing.SITES))) | kw
    return linked_reading(readings, *inputs)


def start(api, ids=("2", "1", "3")):
    return guided.update(api, dict(action="start", card_ids=list(ids)))["session"]


def act(api, state, action):
    return guided.update(api, dict(action=action, version=state["version"]))["session"]


def current(api):
    return guided.view(api.library, app.read_catalogue(api.library)[1])


def add(api, state, code=True):
    cid = state["current"]["card_id"]
    metadata = rescan_center.prepare(api.library, dict(second_look=True, rescan_target=cid, batch="a",
                                                       rescan_step=state["step"]))
    columns, rows = app.read_catalogue(api.library)
    row = next(r for r in rows if r["card_id"] == cid)
    scan = independent_faces(
        api.library,
        row | dict.fromkeys(app_cards.MEASURE_COLUMNS, "") | metadata | {
            "card_id": str(len(rows) + 1), "scanned_at": "new",
            "card_code": row["card_code"] if code else "",
        },
    )
    app.write_catalogue(api.library, columns, rows + [scan])
    return scan


def join(api, *, confirm=True):
    rescan_center.join(api, app.Job("Combine", False))
    shown = current(api)
    if confirm:
        assert shown["current"]["phase"] == "compare"
        cid = shown["current"]["card_id"]
        scan_id = shown["current"]["scan_id"]
        rows = {row["card_id"]: row for row in app.read_catalogue(api.library)[1]}
        rescan_center.resolve(api, dict(card_id=scan_id, stamp=rows[scan_id]["scanned_at"], decision="link",
                                        target_id=cid, target_stamp=rows[cid]["scanned_at"],
                                        code=rows[scan_id]["card_code"]))
        return current(api)
    return shown


@pytest.mark.parametrize("fault", ["shared", "same_target", "other_owner", "unrelated_conflict"])
def test_disputed_replay_cannot_stop_unrelated_rescans(library, fault):
    api = library
    columns, rows = app.read_catalogue(api.library)
    first, second, third = rows
    saved = [independent_faces(api.library, row | dict(card_id=str(i), scanned_at="again", second_look="yes"))
             for i, row in enumerate(rows, 4)]
    bad, replay, directed = saved
    directed["rescan_target"] = third["card_id"]
    rows.extend(saved)
    if fault == "same_target":
        bad.update(rescan_target="1", front_file=first["front_file"], back_file=first["back_file"])
    elif fault == "shared":
        bad["back_file"] = "./" + first["back_file"]
    else:
        # A shared file elsewhere in the catalogue can invalidate a participant
        # even though the two rows being considered have disjoint paths.
        peer = first if fault == "other_owner" else bad
        rows.append(dict(peer, card_id="7", card_code="other", second_look="", player="ANOTHER"))
    app.write_catalogue(api.library, columns, rows)
    assert evidence_checks.problem(api.library, rows, "1" if fault == "other_owner" else "4") == "pair"
    assert rescan_center._exact_replay(api.library, second, replay)
    assert not rescan_center._exact_replay(api.library, third, directed)
    messages = rescan_center.join(api, app.Job("Combine", False))
    assert messages and "1 of 3" in messages[0]
    result = {r["card_id"]: r for r in app.read_catalogue(api.library)[1]}
    assert result["4"]["second_look"] == "review" and not result["4"]["duplicate"]
    assert "original files" in result["4"]["rescan_reason"].lower()
    assert result["1"]["scan_grade"] == "6"
    assert result["5"]["duplicate"] == "rescan" and result["5"]["same_as"] == "2"
    assert result["6"]["second_look"] == "review" and not result["6"]["duplicate"]
    assert result["6"]["rescan_suggestion"] == "3"
    assert not rescan_center.join(api, app.Job("Reopen saved queue", False))
    if fault in ("shared", "same_target"):
        assert not rescan_center._exact_replay(api.library, first, bad)


def test_guided_capture_requires_both_faces_before_starting_a_job(library):
    session = start(library)
    options = dict(batch="a", second_look=True, rescan_target="2", rescan_step=session["step"])
    with pytest.raises(app.ApiError, match="both sides"):
        library.scan(options | {"single_sided": True})
    with pytest.raises(app.ApiError, match="both sides"):
        library.upload_cards(options | {"cards": [{"front": "image"}]})
    assert current(library) == session
    next_card = act(library, session, "skip")
    with pytest.raises(app.ApiError, match="moved on") as stale:
        library.upload_cards(options | {"cards": [{"front": "old", "back": "pair"}]})
    assert stale.value.status == 412
    assert current(library) == next_card


def test_guided_resume_review_and_undo(library):
    api = library
    first = start(api)
    assert first["current"]["card_id"] == "2" and first["current"]["old"] == 6
    assert current(app.CardApp(api.library)) == first
    with pytest.raises(app.ApiError, match="already in progress"):
        start(api)
    add(api, first)
    assert current(api)["current"]["phase"] == "compare"
    with pytest.raises(app.ApiError, match="moved on"):
        add(api, first)
    with pytest.raises(app.ApiError, match="session changed"):
        act(api, first, "skip")
    shown = join(api)
    result = shown["current"]
    assert result["phase"] == "result" and result["new"] == 8 and result["ok"]
    assert result["state"] == "pending"
    assert app.read_catalogue(api.library)[1][1]["scan_grade"] == "6"
    second = act(api, shown, "accept")
    assert second["accepted"] == 1 and second["current"]["card_id"] == "1"
    assert current(api) == second
    assert app.read_catalogue(api.library)[1][1]["scan_grade"] == "8"
    with pytest.raises(app.ApiError, match="session changed"):
        act(api, shown, "accept")
    third = act(api, second, "skip")
    summary = act(api, third, "aside")
    assert not summary["step"] and summary["done"] == 3 and summary["skipped"] == summary["aside"] == 1
    assert current(app.CardApp(api.library)) == summary
    assert act(api, summary, "close") is None and current(api) is None
    queue = measurement_review.queue_records(api.library)
    assert not queue["1"].get("pulled") and queue["3"]["pulled"]
    assert queue["3"]["locations"] == [SITE]
    measurement_review.decide(api, dict(run_id=result["run_id"], card_ids=["2"], action="undo"))
    row = app.read_catalogue(api.library)[1][1]
    assert row["scan_grade"] == "6" and row["own_grade"] == "7"


@pytest.mark.parametrize("cap", ["8", "6", "5"])
def test_matching_one_requested_site_does_not_establish_all_eight(library, monkeypatch, cap):
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a, measured_sites=SITE, condition_grade=cap))
    add(library, start(library, ["1"]))
    shown = join(library)
    result = shown["current"]
    assert result["state"] == "protected" and not result["ok"]
    assert "measured locations disagree" in result["message"]
    with pytest.raises(app.ApiError, match="missing evidence"):
        act(library, shown, "accept")
    row = app.read_catalogue(library.library)[1][0]
    assert (row["corners_seen"], row["back_corners_seen"], row["condition_grade"]) == ("2", "2", "6")


@pytest.mark.parametrize("front,back", [("4", "4"), ("4", "3"), ("3", "4"), ("2", "2")])
def test_old_pending_result_with_conflicting_locations_can_only_be_dismissed(library, front, back):
    add(library, start(library, ["1"]))
    shown = join(library)
    run_id = shown["current"]["run_id"]
    run = measurement_review._load(library.library, run_id)
    run["changes"][0]["after"].update(corners_seen=front, back_corners_seen=back, measured_sites=SITE)
    catalogue.commit_review(library.library, lambda db: measurement_review._store(run, db))
    api = app.CardApp(library.library)
    try:
        resumed = current(api)
        assert not resumed["current"].get("ok")
        with pytest.raises(app.ApiError, match="missing evidence"):
            act(api, resumed, "accept")
        with pytest.raises(app.ApiError, match="measured locations disagree"):
            measurement_review.decide(api, dict(action="apply", run_id=run_id, card_ids=["1"]))
        assert app.read_catalogue(api.library)[1][0]["condition_grade"] == "6"
        assert act(api, resumed, "skip")["skipped"] == 1
        assert measurement_review.decide(api, dict(action="dismiss", run_id=run_id, card_ids=["1"]))["dismissed"] == 1
    finally:
        api.close()


@pytest.mark.parametrize("change", [
    # The requested front tip is present, but a different corner lacks scanner backing.
    dict(backing_sites="|".join(sorted(scan_backing.SITES - {"back bottom-right"})),
         backing_review="back bottom-right"),
    dict(backing_sites="|".join(sorted(s for s in scan_backing.SITES if "top" in s))),
    dict(backing_sites="missing"),
    dict(measured_sites=""),
    # All seven named tips agree with their counts. The requested one is still missing.
    dict(corners_seen="3", measured_sites=measured()["measured_sites"].replace(SITE + "|", "")),
])
def test_direct_apply_still_checks_the_guided_request_after_close(library, change):
    add(library, start(library, ["1"]))
    run = measurement_review._load(library.library, join(library)["current"]["run_id"])
    run["changes"][0]["after"].update(change, condition_grade="6", scan_grade="6")
    catalogue.commit_review(library.library, lambda db: measurement_review._store(run, db))
    api = app.CardApp(library.library)
    try:
        before = app.read_catalogue(api.library)
        shown = current(api)
        assert not shown["current"]["ok"] and shown["current"]["missing"]
        assert shown["current"]["phase"] == "changed" and "new" not in shown["current"]
        with pytest.raises(app.ApiError, match="missing evidence"):
            act(api, shown, "accept")
        assert act(api, act(api, shown, "skip"), "close") is None
        options = dict(run_id=run["id"], card_ids=["1"])
        with pytest.raises(app.ApiError, match="requested area") as exc:
            measurement_review.decide(api, options | {"action": "apply"})
        assert exc.value.status == 409
        assert app.read_catalogue(api.library) == before
        assert measurement_review.decide(api, options | {"action": "dismiss"})["dismissed"] == 1
    finally:
        api.close()


def test_seven_named_tips_include_the_request_and_can_improve_a_partial_measurement(library, monkeypatch):
    names = measured()["measured_sites"].replace("back bottom-right corner|", "")
    names += "|front top border|front top-right corner (coarse)"
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a, back_corners_seen="3", measured_sites=names))
    add(library, start(library, ["1"]))
    shown = join(library)
    assert shown["current"]["ok"] and act(library, shown, "accept")["accepted"] == 1
    row = app.read_catalogue(library.library)[1][0]
    assert (row["scan_grade"], row["corners_seen"], row["back_corners_seen"]) == ("8", "4", "3")


def test_guided_protect_missing_target_retry_and_same_limit(library, monkeypatch):
    api = library
    first = start(api, ["1"])
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a, measured_sites="back top-right corner"))
    add(api, first)
    shown = join(api)
    result = shown["current"]
    assert result["state"] == "protected" and result["missing"] == [SITE]
    with pytest.raises(app.ApiError, match="missing evidence"):
        act(api, shown, "accept")
    retry = act(api, shown, "retry")
    assert retry["step"] != shown["step"] and retry["done"] == 0 and retry["retries"] == 1
    with pytest.raises(app.ApiError, match="moved on"):
        add(api, first)
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a, condition_grade="6"))
    add(api, retry)
    same = join(api)
    assert same["current"]["state"] == "pending" and same["current"]["new"] == 6
    assert act(api, same, "accept")["accepted"] == 1
    row = app.read_catalogue(api.library)[1][0]
    assert row["corners_seen"] == "4"
    records = measurement_review.queue_records(api.library)
    assert set(records) == {"2", "3"}
    assert not measurement_review.active(row, records.get("1", {}))


def test_guided_read_keep_separate_and_replaced_original(library):
    api = library
    for bad in [[], ["1", "1"], ["unknown"]]:
        with pytest.raises(app.ApiError):
            start(api, bad)
    first = start(api)
    scan = add(api, first, False)
    assert current(api)["current"]["phase"] == "identify"
    rescan_center.resolve(api, dict(card_id=scan["card_id"], stamp="new", decision="separate"))
    assert current(api)["current"]["phase"] == "separate"
    second = act(api, current(api), "aside")
    assert second["aside"] == 1
    columns, rows = app.read_catalogue(api.library)
    rows[0]["scanned_at"] = "replacement"
    app.write_catalogue(api.library, columns, rows)
    assert current(api)["current"]["phase"] == "changed"
    with pytest.raises(app.ApiError, match="moved on"):
        add(api, second)
    last = act(api, current(api), "aside")
    assert not measurement_review.queue_records(api.library)["1"].get("pulled")
    assert not act(api, last, "end")["step"]


def test_guided_pending_update_is_atomic(library, monkeypatch):
    api = library
    add(api, start(api))
    shown = join(api)
    before = (api.library / "cards.csv").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(guided, "_store", lambda *a: (_ for _ in ()).throw(OSError("disk issue")))
        with pytest.raises(OSError, match="disk issue"):
            act(api, shown, "accept")
    assert current(api) == shown
    assert (api.library / "cards.csv").read_bytes() == before
    front = api.library / "images/2.png"
    original = front.read_bytes()
    with front.open("ab") as file:
        file.write(b"changed")
    for decision in ("accept", "retry"):
        with pytest.raises(app.ApiError, match="session changed") as conflict:
            act(api, shown, decision)
        assert conflict.value.status == 409
    changed = current(api)
    assert changed["version"] != shown["version"]
    assert changed["current"]["phase"] == "changed" and not changed["current"].get("ok")
    assert measurement_review.history(api.library, shown["current"]["run_id"])["pending"] == 1
    assert (api.library / "cards.csv").read_bytes() == before
    # A changed source is never a retry authorization. Restore the exact fixture
    # before testing the original retry and dismissal path.
    front.write_bytes(original)
    assert current(api) == shown
    assert act(api, shown, "retry")["retries"] == 1
    assert measurement_review.history(api.library, shown["current"]["run_id"])["dismissed"] == 1


@pytest.mark.parametrize("protect_original", [False, True])
def test_guided_protected_capture_can_be_reviewed_after_restart(library, protect_original):
    api = library
    shown = start(api, ["1"])
    scan = add(api, shown)
    api.update_card("1" if protect_original else scan["card_id"], {"protection": "manual"})
    assert join(api, confirm=False)["current"]["phase"] in ("compare", "changed")
    with pytest.raises(app.ApiError, match="protected") as exc:
        rescan_center.resolve(api, dict(card_id=scan["card_id"], stamp="new", decision="link", target_id="1",
                                        target_stamp="1", code=scan["card_code"]))
    assert exc.value.status == 409
    api = app.CardApp(api.library)
    resumed = current(api)
    assert resumed["current"]["phase"] != "ready"
    assert not resumed["current"].get("ok")
    assert act(api, resumed, "skip")["skipped"] == 1


def test_guided_ready_rechecks_pull_after_an_independent_link(library, monkeypatch):
    api = library
    columns, rows = app.read_catalogue(api.library)
    extra = rows[0] | dict(card_id="4", scanned_at="again", same_as="1")
    assert evidence_checks.problem(api.library, rows + [extra], "1") == "pair"
    extra = independent_faces(api.library, extra)
    extra[scan_backing.MEASURE_MEDIA] = grader.measurement_key(api.library, extra)
    app.write_catalogue(api.library, columns, rows + [extra])
    shown = start(api, ["1"])
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a, condition_grade="6"))
    assert api.update_card("4", {"duplicate": "rescan"})["measurement_run"]["saved"] == 1
    original = app.read_catalogue(api.library)[1][0]
    assert original["corners_seen"] == original["back_corners_seen"] == "4"
    records = measurement_review.queue_records(api.library)
    assert set(records) == {"2", "3"}
    assert not measurement_review.active(original, records.get("1", {}))
    with pytest.raises(app.ApiError):
        rescan_center.prepare(api.library, dict(batch="a", second_look=True, rescan_target="1",
                                                rescan_step=shown["step"]), feeder_settings=api.settings())
    assert current(api)["current"]["phase"] == "changed"


@pytest.mark.parametrize("same_input", [False, True])
def test_guided_saved_result_cannot_accept_after_losing_a_capture(library, monkeypatch, same_input):
    api = library
    scan = add(api, start(api, ["1"]))
    if not same_input:
        # Make separate source files for the independent rescan control.
        columns, rows = app.read_catalogue(api.library)
        for side in ("front", "back"):
            path = api.library / f"images/new_{side}.png"
            with Image.open(api.library / scan[side + "_file"]) as img:
                img.putpixel((0, 0), (0, 0, 0))
                img.save(path, dpi=(600, 600))
            rows[-1][side + "_file"] = str(path.relative_to(api.library))
            rows[-1][side + "_input_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        app.write_catalogue(api.library, columns, rows)
    shown = join(api, confirm=False)
    assert shown["current"]["phase"] == "compare"
    rescan_center.resolve(api, dict(card_id=scan["card_id"], stamp="new", decision="link", target_id="1",
                                    target_stamp="1", code=scan["card_code"]))
    shown = current(api)
    measurement_review.decide(api, dict(action="apply", run_id=shown["current"]["run_id"], card_ids=["1"]))
    saved = current(api)
    assert saved["current"]["state"] == "saved" and saved["current"]["ok"]
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(*a,
        corners_seen="2", back_corners_seen="2", measured_sites="back bottom-right corner", condition_grade="6"))
    api.update_card(scan["card_id"], {"protection": "manual"})
    original = app.read_catalogue(api.library)[1][0]
    if same_input:
        assert original["protection"] == "reused" and not original["corners_seen"]
    else:
        assert not original.get("protection") and original["corners_seen"] == "2"
    with pytest.raises(app.ApiError):
        act(api, saved, "accept")
    assert not current(api)["current"].get("ok")


@pytest.mark.parametrize("history", ["missing", "empty", "unrelated"])
def test_reopen_and_skip_an_old_guided_session_with_no_usable_change(library, history):
    add(library, start(library, ["1"]))
    shown = join(library)
    key = shown["current"]["run_id"]
    if history == "missing":
        catalogue.commit_review(library.library, lambda db: db.execute(
            "DELETE FROM measurement_runs WHERE id=?", (key,)))
    else:
        run = measurement_review._load(library.library, key)
        if history == "empty":
            run["changes"].clear()
        else:
            run["changes"][0]["before"].pop("4")
        catalogue.commit_review(library.library, lambda db: measurement_review._store(run, db))
    api = app.CardApp(library.library)
    try:
        resumed = current(api)
        assert resumed["current"]["phase"] == "changed"
        assert not resumed["current"].get("ok")
        with pytest.raises(app.ApiError, match="missing evidence"):
            act(api, resumed, "accept")
        assert act(api, resumed, "skip")["skipped"] == 1
    finally:
        api.close()


def test_guided_never_counts_an_unsupported_tip_as_a_resolved_request(library, monkeypatch):
    target = SITE.removesuffix(" corner")
    partial = measured(measured_sites="|".join(site + " corner" for site in sorted(scan_backing.SITES)),
                       backing_sites="|".join(sorted(scan_backing.SITES - {target})), backing_review=target)
    assert measurement_review.missing_sites(partial) == [SITE]
    monkeypatch.setattr(app, "measured_row", lambda *a: linked_reading(partial, *a))
    add(library, start(library, ["1"]))
    shown = join(library)
    result = shown["current"]
    assert result["state"] == "protected" and result["missing"] == [SITE] and not result["ok"]
    assert "original Epson JPEG" in result["message"]
    assert result["backed"] == 7 and result["jpeg_review"] == [target]
    with pytest.raises(app.ApiError, match="missing evidence"):
        act(library, shown, "accept")


def test_next_card_changed_during_another_step_is_not_requested_again(library):
    first = start(library, ["1", "2"])
    columns, rows = app.read_catalogue(library.library)
    rows[1].update(measurement_revision="other-session")
    app.write_catalogue(library.library, columns, rows)
    shown = act(library, first, "skip")
    assert shown["current"]["phase"] == "changed"
    with pytest.raises(app.ApiError, match="moved on"):
        add(library, shown)


@pytest.mark.parametrize("value", ["", "0.25"])
def test_guided_price_guard_remains_active_when_sorting_is_off(library, value):
    columns, rows = app.read_catalogue(library.library)
    rows[0].update(price_ungraded="199.00", value=value)
    app.write_catalogue(library.library, columns, rows)
    shown = start(library, ["1"])
    assert not shown["current"]["feeder_allowed"] and "Photos" in shown["current"]["message"]
    options = dict(batch="a", second_look=True, rescan_target="1", rescan_step=shown["step"])
    with pytest.raises(app.ApiError, match="rollers"):
        rescan_center.prepare(library.library, options, feeder_settings=library.settings() | {"keep_value": 0})
    assert rescan_center.prepare(library.library, options)["rescan_target"] == "1"


@pytest.mark.parametrize("signal", [
    {"protection": "manual"}, {"value": "100"}, {"price_ungraded": "100", "value": ".25"},
    {"triage": "submit"}, {"kept_apart": "yes"}, {"price_dearest": "80"},
    {"scan_grade": "10", "price_ungraded": "4", "price_psa10": "200", "backing_sites": "scale"},
    {"ai_grade": "10", "price_ungraded": "4", "price_psa10": "200", "backing_sites": "alignment"},
])
def test_warnings_on_a_confirmed_rescan_protect_only_its_copy(library, signal):
    columns, rows = app.read_catalogue(library.library)
    rows[1].update(card_code="code-1", same_as="1", duplicate="rescan", **signal)
    rows[1][scan_backing.MEASURE_MEDIA] = grader.measurement_key(library.library, rows[1])
    rows[2].update(card_code="code-1", same_as="1", duplicate="copy")
    app.write_catalogue(library.library, columns, rows)
    settings = library.settings()
    views = library.review_cards(rows, settings, {})[0]
    assert {v["card_id"] for v in views if v.get("feeder_hold")} == {"1", "2"}
    target = dict(batch="a", second_look=True, rescan_target="1")
    if signal.get("backing_sites") == "scale":
        with pytest.raises(app.ApiError, match="original files"):
            start(library, ["1"])
        with pytest.raises(app.ApiError, match="original files"):
            rescan_center.prepare(library.library, target)
    else:
        shown = start(library, ["1"])
        assert not shown["current"]["feeder_allowed"] and "Photos" in shown["current"]["message"]
        target["rescan_step"] = shown["step"]
        assert rescan_center.prepare(library.library, target)["rescan_target"] == "1"
    with pytest.raises(app.ApiError, match="rollers"):
        rescan_center.prepare(library.library, target, feeder_settings=settings)
    with pytest.raises(app.ApiError, match="Closer look"):
        rescan_center.check_closer(library.library, dict(second_look=True, closer_ids=["1"]), settings)
    rescan_center.check_closer(library.library, dict(second_look=True, closer_ids=["3"]), settings)
    rows[1]["duplicate"] = "copy"
    app.write_catalogue(library.library, columns, rows)
    rescan_center.check_closer(library.library, dict(second_look=True, closer_ids=["1"]), settings)


@pytest.mark.parametrize("known", [False, True])
def test_wait_for_comparison_before_allowing_another_pass(library, known):
    shown = start(library, ["1"])
    scan = add(library, shown, known)
    with pytest.raises(app.ApiError, match="waiting scans"):
        act(library, current(library), "retry")
    rescan_center.resolve(library, dict(card_id=scan["card_id"], stamp="new", decision="separate"))
    assert act(library, current(library), "retry")["current"]["phase"] == "ready"


@pytest.mark.parametrize("stamp,target,holds", [("1", "1", True), ("old", "1", False), ("1", "", False)])
def test_defer_only_the_original_with_a_pending_targeted_capture(library, stamp, target, holds):
    columns, rows = app.read_catalogue(library.library)
    scan = independent_faces(
        library.library,
        rows[0] | dict(card_id="4", scanned_at="another", second_look="review", rescan_target=target,
                       rescan_stamp=stamp, rescan_suggestion="1"),
    )
    app.write_catalogue(library.library, columns, rows + [scan])
    items = library.review_cards(rows + [scan], library.settings(), {})[3]
    assert any(i["kind"] == "match" and i["card_id"] == "4" for i in items)
    assert any(i["kind"] == "capture" and i["card_id"] == "1" for i in items) != holds
    assert ("1" in measurement_review.requests(library.library, rows + [scan])) != holds
    if holds:
        with pytest.raises(app.ApiError, match="pull list changed"):
            start(library, ["1"])
        with pytest.raises(app.ApiError, match="Matches"):
            rescan_center.prepare(library.library, dict(batch="a", second_look=True, rescan_target="1"),
                                  feeder_settings=library.settings())
    else:
        assert start(library, ["1"])["current"]["phase"] == "ready"


@pytest.mark.parametrize("prefix", ["", "./"])
def test_guided_blocks_scans_that_share_a_file_path(library, prefix):
    api = library
    columns, rows = app.read_catalogue(api.library)
    extra = independent_faces(api.library, rows[0] | dict(card_id="4", scanned_at="again", same_as="1"))
    extra["front_file"] = prefix + rows[0]["front_file"]
    app.write_catalogue(api.library, columns, rows + [extra])
    assert evidence_checks.holds(api.library, rows + [extra], {"1", "4"}) == {"1": "pair", "4": "pair"}
    with pytest.raises(app.ApiError, match="original files") as exc:
        start(api, ["1"])
    assert exc.value.status == 409
    with pytest.raises(app.ApiError, match="original files") as exc:
        rescan_center.prepare(api.library, dict(batch="a", second_look=True, rescan_target="1"))
    assert exc.value.status == 412
    with pytest.raises(app.ApiError, match="Closer look") as exc:
        rescan_center.check_closer(api.library, dict(second_look=True, closer_ids=["1"]), api.settings())
    assert exc.value.status == 412
    with pytest.raises(app.ApiError, match="original files and paired faces") as exc:
        api.update_card("4", {"duplicate": "rescan"})
    assert exc.value.status == 409
    session = start(api, ["2"])
    metadata = rescan_center.prepare(api.library, dict(second_look=True, rescan_target="2", batch="a",
                                                       rescan_step=session["step"]))
    columns, rows = app.read_catalogue(api.library)
    original = next(r for r in rows if r["card_id"] == "2")
    shared_scan = independent_faces(api.library, original | metadata | dict(card_id="5", scanned_at="new",
                                                                            second_look="review"))
    shared_scan["front_file"] = prefix + original["front_file"]
    app.write_catalogue(api.library, columns, rows + [shared_scan])
    resumed = current(api)
    assert resumed["current"]["phase"] == "changed" and not resumed["current"].get("ok")
    with pytest.raises(app.ApiError, match="missing evidence") as exc:
        act(api, resumed, "accept")
    assert exc.value.status == 409
    with pytest.raises(app.ApiError, match="original files and paired faces") as exc:
        rescan_center.resolve(api, dict(card_id="5", stamp="new", decision="link", target_id="2",
                                        target_stamp="2", code=original["card_code"]))
    assert exc.value.status == 409
    assert act(api, resumed, "skip")["skipped"] == 1


@pytest.mark.parametrize("prefix", ["", "./"])
def test_guided_blocks_linked_scans_that_share_a_file_path(library, prefix):
    api = library
    scan = add(api, start(api, ["1"]))
    shown = join(api)
    assert shown["current"]["phase"] == "result" and shown["current"]["ok"]
    columns, rows = app.read_catalogue(api.library)
    linked = next(r for r in rows if r["card_id"] == scan["card_id"])
    assert linked["duplicate"] == "rescan" and linked["same_as"] == "1"
    linked["front_file"] = prefix + rows[0]["front_file"]
    app.write_catalogue(api.library, columns, rows)
    assert evidence_checks.holds(api.library, rows, {"1", scan["card_id"]}) == {"1": "pair", scan["card_id"]: "pair"}
    held = current(api)
    assert held["current"]["phase"] == "changed" and not held["current"].get("ok")
    with pytest.raises(app.ApiError, match="missing evidence") as exc:
        act(api, held, "accept")
    assert exc.value.status == 409
    with pytest.raises(app.ApiError, match="original files") as exc:
        measurement_review.decide(api, dict(action="apply", run_id=shown["current"]["run_id"], card_ids=["1"]))
    assert exc.value.status == 409
    assert app.read_catalogue(api.library)[1][0]["scan_grade"] == "6"
