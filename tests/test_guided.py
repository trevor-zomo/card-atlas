"""A scan, a match and a saved measurement are three different events in a guided session."""

import hashlib

import pytest
from PIL import Image

from card_grading import app, capture, catalogue, guided, measurement_review, rescan_center

SITE = "front top-left corner"


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    rows = []
    for n in "123":
        img = f"{n}.png"
        Image.new("RGB", (160, 225), (40, int(n), 10)).save(tmp_path / img)
        back = f"{n}_back.png"
        Image.new("RGB", (160, 225), (20, 50, int(n))).save(tmp_path / back)
        # These guided-session controls replay the original files. New acquisitions require a copy decision.
        rows.append(dict(card_id=n, batch="a", front_file=img, back_file=back, scanned_at=n, status="ok",
                         front_input_sha256=hashlib.sha256((tmp_path / img).read_bytes()).hexdigest(),
                         back_input_sha256=hashlib.sha256((tmp_path / back).read_bytes()).hexdigest(),
                         player="SAMPLE", card_code="code-" + n, corners_seen="2", back_corners_seen="2",
                         feed_edge_ceilings="[]", centering_worst="53", condition_grade="6", scan_grade="6",
                         own_grade="7", dpi="600"))
    app.write_catalogue(tmp_path, [], rows)

    def seed(db):
        for n in "123":
            measurement_review.save_record(db, n, dict(stamp=n, locations=[SITE], reason="Check the corner.",
                                                       priority=0, manual=True))

    catalogue.commit_review(tmp_path, seed)
    monkeypatch.setattr(app, "measured_row", lambda *a: measured())
    return app.CardApp(tmp_path)


def measured(**kw):
    return dict(centering_worst="53", condition_grade="8", corners_seen="4", back_corners_seen="4",
                feed_edge_ceilings="[]", measured_sites=SITE, condition_note=SITE + " worn back 0.14 mm") | kw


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
    scan = row | metadata | {"card_id": str(len(rows) + 1), "scanned_at": "new",
                             "card_code": row["card_code"] if code else ""}
    app.write_catalogue(api.library, columns, rows + [scan])
    return scan


def join(api):
    rescan_center.join(api, app.Job("Combine", False))
    return current(api)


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


def test_guided_protect_missing_target_retry_and_same_limit(library, monkeypatch):
    api = library
    first = start(api, ["1"])
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(measured_sites="back top-right corner"))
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
    monkeypatch.setattr(app, "measured_row", lambda *a: measured(condition_grade="6"))
    add(api, retry)
    same = join(api)
    assert same["current"]["state"] == "pending" and same["current"]["new"] == 6
    assert act(api, same, "accept")["accepted"] == 1
    row = app.read_catalogue(api.library)[1][0]
    assert row["corners_seen"] == "4"
    assert not measurement_review.active(row, measurement_review.queue_records(api.library)["1"])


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
    with (api.library / "2.png").open("ab") as file:
        file.write(b"changed")
    with pytest.raises(app.ApiError, match="changed since"):
        act(api, shown, "accept")
    assert current(api) == shown
    assert act(api, shown, "retry")["retries"] == 1
    assert measurement_review.history(api.library, shown["current"]["run_id"])["dismissed"] == 1
