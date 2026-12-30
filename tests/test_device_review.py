"""The Apple review-only request holds disputed scans without publishing a candidate."""

import io
import json

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_card_ops,
    capture,
    card_driver,
    dashboard,
    duplicates,
    grader,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    prices,
    rescan_center,
    sets,
)

ROSE = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
WARNING = "Different names appear on the two faces. Check the scan pair."
PROOF = dict(front="PETE ROSE", back="BILL BUTLER", number="320", sure=False, twin=False, warning=WARNING)
READING = dict(year="", brand="", card_number="320", player="", team="", player_position="", read_by="Mac",
               identify_note=WARNING, evidence=PROOF)


@pytest.fixture
def api(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected hardware, model, image edit, measurement or copy link")

    for method in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner", "rotate_saved", "keep_original"):
        monkeypatch.setattr(capture, method, unexpected)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(card_driver, "pilot_available", lambda: False)
    monkeypatch.setattr(app.CardApp, "_feed_revision", lambda self: "")
    for method in ("reader_state", "grader_state"):
        monkeypatch.setattr(app.CardApp, method, lambda *a, **kw: dict(reachable=False))
    monkeypatch.setattr(grader, "grade_for_model", unexpected)
    monkeypatch.setattr(identify, "read_card", unexpected)
    monkeypatch.setattr(identify, "_ask", unexpected)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", unexpected)
    monkeypatch.setattr(rescan_center, "join", unexpected)
    sets.add_set(tmp_path, "1975", "Topps", ["Pete Rose #320|2.50|4|5", "Bill Butler #321|1"], "fixture")
    (tmp_path / "images").mkdir()
    rows = []
    for cid in ("A", "B", "C"):
        row = dict(card_id=cid, batch=cid, scanned_at=cid, status="ok")
        for side, color in (("front", "purple"), ("back", "olive")):
            rel = f"images/{cid}-{side}.jpg"
            Image.new("RGB", (180, 280), color).save(tmp_path / rel)
            row[side + "_file"] = rel
        rows.append(row)
    rows[1].update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by=identify.BY_HAND)
    prices.price_row(rows[1], tmp_path)
    rows[2].update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target="B", rescan_stamp="B",
                   rescan_code=rows[1]["card_code"])
    app.write_catalogue(tmp_path, [], rows)
    service = app.CardApp(tmp_path)
    yield service
    service.close()


def request(api, path, body=None, *, key=None):
    """Exercise the actual dispatcher and JSON serialization with no network or scanner."""
    handler = object.__new__(app.make_handler(api))
    raw = json.dumps(body).encode()
    handler.rfile = io.BytesIO(raw)
    handler.path = path
    handler.headers = {"Host": "localhost", "Content-Length": str(len(raw))}
    if key is not None:
        handler.headers["X-Card-Library"] = key
    answers = []
    handler._send = lambda data, mime, status=200: answers.append((int(status), json.loads(data)))
    (handler.do_GET if body is None else handler.do_POST)()
    answer, = answers
    return answer


def rows(api):
    return app.read_catalogue(api.library)[1]


def snapshot(api):
    return (rows(api), identity_drafts.records(api.library), activity.recent(api.library),
            {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (api.library / "images").iterdir()})


def payload(api, cid="A"):
    row = next(r for r in rows(api) if r["card_id"] == cid)
    view = api._card_result(row, rows(api))
    body = dict(review_only=True, _version=view["edit_version"], reading=READING,
                front_rotation=90, back_rotation=270, suggestions=[ROSE])
    if duplicates.pending(row):
        body["device_review_version"] = view.get("device_review_version")
    else:
        record = identity_drafts.current(api.library, row, identity_drafts.records(api.library))
        body["version"] = identity_drafts.version(api.library, row, record)
    return body


def post(api, body, cid="A"):
    return request(api, f"/api/card/{cid}/device_read", body, key=dashboard.source(api.library)["key"])


@pytest.mark.parametrize("cid", ["A", "C"])
def test_http_review_only_persists_evidence_with_no_adoption_rotation_link_price_or_grade(api, cid):
    status, ping = request(api, "/api/ping")
    assert status == 200 and ping["ok"] is True and ping["device_review_v1"] is True
    original, records, history, images = snapshot(api)
    body = payload(api, cid)
    if cid == "C":
        assert body["device_review_version"] == api.state()["cards"][2]["device_review_version"]
    status, receipt = request(api, f"/api/card/{cid}/device_read", body, key=ping["library_key"])
    assert status == 200 and receipt["card_id"] == cid
    assert receipt["review_only"] is True and receipt["confirmed"] is False and receipt["check_pair"] is True
    assert receipt["activity_id"] and receipt["activity_id"] == activity.recent(api.library)["items"][0]["id"]
    assert post(api, body, cid)[0] == 409
    api._check_sets()
    prices.price_library(api.library, redo=True)
    api.close()
    reopened = app.CardApp(api.library)
    try:
        saved, drafts, changes, photos = snapshot(reopened)
        assert photos == images and not (api.library / "originals").exists()
        assert not records and changes["edits"] == history["edits"] + 1
        # First use of the evidence columns adds empty strings to unrelated catalogue rows.
        assert activity.version(saved[1]) == activity.version(original[1]) and saved[1]["price_ungraded"] == "2.50"
        held = next(r for r in saved if r["card_id"] == cid)
        assert not any(held.get(k) for k in (*prices.PRICE_FIELDS, "card_code", "player", "same_as", "duplicate"))
        assert all(held not in group for group in reopened.waiting(saved).values())
        assert not reopened._grade_waiting(app.Job("test", False), batch=cid)
        for attempt in (reopened.measure_card, reopened.ai_grade_card):
            with pytest.raises(app.ApiError):
                attempt(cid)
        assert drafts[cid]["suggestions"] == [ROSE]
        if cid == "C":
            assert held["second_look"] == duplicates.SECOND_LOOK_REVIEW and held["read_source"] == "device"
            state = reopened.state()
            assert cid not in [r["card_id"] for r in state["identity_queue"]["items"]]
            match = next(r for r in state["rescan_center"] if r["card_id"] == cid)
            assert match["reason"] == WARNING and match["target_id"] == "B" and not match["candidates"]
            assert (match["front_rotation"], match["back_rotation"]) == (90, 270)
            assert match["facts"] == ["Front name · Pete Rose", "Back name · Bill Butler", "Back number · #320"]
            with pytest.raises(app.ApiError):
                rescan_center.resolve(reopened, dict(card_id=cid, decision="link", target_id="B", stamp="C"))
            rescan_center.resolve(reopened, dict(card_id=cid, decision="separate", stamp="C"))
        else:
            assert saved == original
        info = identity_review.detail(reopened, cid)
        assert info["status"] == "review" and info["check_pair"] and info["quick"] is None
        assert info["warning"] == WARNING and info["source"] == "Apple Vision"
        assert info["facts"] == ["Front name · Pete Rose", "Back name · Bill Butler", "Back number · #320"]
        assert (info["front_rotation"], info["back_rotation"]) == (90, 270)
        decision = dict(action="confirm", card_id=cid, fields=ROSE, version=info["version"])
        with pytest.raises(app.ApiError, match="physical card"):
            identity_review.decide(reopened, decision)
        assert identity_review.decide(reopened, decision | {"checked_pair": True})["price"] == "2.50"
        confirmed = next(row for row in app.read_catalogue(api.library)[1] if row["card_id"] == cid)
        assert confirmed["price_ungraded"] == "2.50" and confirmed["read_by"] == identify.BY_HAND
        assert not confirmed.get("read_warning") and not confirmed.get("ai_grade")
    finally:
        reopened.close()


@pytest.mark.parametrize("proof, override", [
    (dict(warning=""), {}),
    (dict(front="", warning=match_evidence.FRONT_UNCONFIRMED), {}),
    (dict(front="", number="", warning=match_evidence.FRONT_UNCONFIRMED), {"card_number": ""}),
    (dict(front="", back="", warning=match_evidence.FRONT_UNCONFIRMED), {}),
    (dict(front="", back="", warning="Check the club on both faces and the number beside Team Records."),
     {"player": "TEAM RECORDS"}),
    (dict(back=PROOF["front"], warning=""), {"player": "BILL BUTLER"}),
    (dict(back=PROOF["front"], warning="", number="321"), ROSE),
])
def test_pair_disagreements_include_missing_front_and_withheld_player(api, proof, override):
    reading = READING | override | dict(identify_note=proof["warning"], evidence=PROOF | proof)
    assert post(api, payload(api) | {"reading": reading})[0] == 200
    assert identity_review.detail(api, "A")["check_pair"]


@pytest.mark.parametrize("cid", ["A", "C"])
def test_bad_requests_do_not_mutate_either_queue(api, cid):
    draft = payload(api, cid)
    token = "version" if cid == "A" else "device_review_version"
    other = "device_review_version" if cid == "A" else "version"
    before = snapshot(api)
    for name in ("_version", token):
        for bad in (None, False, "", [], "stale"):
            assert post(api, draft | {name: bad}, cid)[0] == 409
        assert post(api, {k: v for k, v in draft.items() if k != name}, cid)[0] == 409
    for replacement in ({other: ""}, {"review_only": 1}, {"review_only": False}, {"confirmed": True},
                        {"reading": None}, {"front_rotation": True}, {"back_rotation": 90.0}, {"suggestions": {}},
                        {"suggestions": [ROSE] * 6}, {"suggestions": [ROSE | {"price_ungraded": "5"}]}):
        assert post(api, draft | replacement, cid)[0] in (400, 409)
    for invalid in (dict(read_by="hand"), dict(read_by=False), dict(player="x" * 201), dict(protection="manual"),
                    dict(evidence={}), dict(evidence=PROOF | {"twin": 0}), dict(evidence=PROOF | {"front": []}),
                    dict(evidence=PROOF | {"sure": "true"}), dict(evidence=PROOF | {"back": PROOF["front"]}),
                    dict(evidence=PROOF | {"front": "", "back": "", "number": ""}),
                    dict(evidence=PROOF | {"front": "N/A", "back": "UNKNOWN", "number": "NONE"}),
                    dict(evidence=PROOF | {"back": "", "warning": ""}, identify_note="Only part was read.")):
        assert post(api, draft | {"reading": READING | invalid}, cid)[0] == 400
    assert snapshot(api) == before


@pytest.mark.parametrize("cid", ["A", "C"])
def test_old_images_active_writer_and_changed_library_cannot_receive_a_device_review(api, monkeypatch, cid):
    draft = payload(api, cid)
    path = f"/api/card/{cid}/device_read"
    before = snapshot(api)
    for key in (None, "", "another"):
        assert request(api, path, draft, key=key)[0] == 409
    key = dashboard.source(api.library)["key"]
    with monkeypatch.context() as patch:
        keys = iter((key, "replacement"))
        patch.setattr(dashboard, "source", lambda library: {"key": next(keys)})
        assert request(api, path, draft, key=key)[0] == 409
    api.jobs[app.WORK_LANE] = app.Job("Writing", True)
    assert post(api, draft, cid)[0] == 409
    api.jobs[app.WORK_LANE] = None
    assert snapshot(api) == before
    path = api.library / f"images/{cid}-back.jpg"
    Image.new("RGB", (180, 280), "green").save(path)
    assert post(api, draft, cid)[0] == 409
    path.unlink()
    assert post(api, payload(api, cid), cid)[0] == 409
    assert snapshot(api)[:3] == before[:3]


@pytest.mark.parametrize("change", [
    {"read_by": "hand", "player": "OWNER"}, ROSE | {"card_code": "1975-TOPPS-320-ROSE"},
    {"same_as": "B", "duplicate": "rescan"}, {"capture_checks": '[{"code":"pair","side":"back"}]'},
    {"folder_originals": "yes"}, {"read_warning": WARNING}, {"back_file": "images/A-front.jpg"},
])
def test_existing_decisions_survive_stale_and_fresh_versions(api, change):
    old = payload(api)
    columns, cards = app.read_catalogue(api.library)
    cards[0].update(change)
    app.write_catalogue(api.library, columns, cards)
    before = snapshot(api)
    assert post(api, old)[0] == post(api, payload(api))[0] == 409
    assert snapshot(api) == before


@pytest.mark.parametrize("action", ["stage", "later", "resume"])
def test_review_only_never_replaces_an_active_or_deferred_draft(api, action):
    old = payload(api)
    identity_review.decide(api, dict(card_id="A", action=action, version=old["version"], reading=ROSE))
    before = snapshot(api)
    assert post(api, old)[0] == post(api, payload(api))[0] == 409
    assert snapshot(api) == before


@pytest.mark.parametrize("cid", ["A", "C"])
def test_protected_images_stay_protected_and_undo_restores_both_queues(api, cid):
    columns, cards = app.read_catalogue(api.library)
    next(r for r in cards if r["card_id"] == cid)["protection"] = "manual"
    app.write_catalogue(api.library, columns, cards)
    before = snapshot(api)
    status, receipt = post(api, payload(api, cid), cid)
    assert status == 200
    assert next(r for r in rows(api) if r["card_id"] == cid)["protection"] == "manual"
    activity.undo(api, {"id": receipt["activity_id"]})
    after = snapshot(api)
    assert [activity.version(r) for r in before[0]] == [activity.version(r) for r in after[0]]
    assert (before[1], before[3]) == (after[1], after[3])


def test_ordinary_reads_keep_their_original_api(api):
    reading = ROSE | {"evidence": PROOF | dict(back="Pete Rose", warning="", sure=True)}
    status, result = request(api, "/api/card/A/device_read", reading)
    assert status == 200 and result["card_code"] == "1975-TOPPS-320-ROSE" and result["price_ungraded"] == "2.50"


def test_pending_pair_cannot_be_replaced_by_another_targeted_reader(api, monkeypatch):
    assert post(api, payload(api, "C"), "C")[0] == 200
    before = snapshot(api)
    monkeypatch.setattr(api, "start", lambda name, work, **kw: work(app.Job(name, False)))
    monkeypatch.setattr(api, "reader_state", lambda **kw: pytest.fail("Disputed match reached the reader"))
    assert "No missing" in identity_review.read_missing(api, {"card_id": "C"})
    with pytest.raises(app.ApiError):
        api.device_read_card("C", ROSE)
    assert snapshot(api) == before


@pytest.mark.parametrize("cid", ["A", "C"])
def test_card_changes_alone_invalidate_an_earlier_read_and_preserve_a_hand_price(api, cid):
    old = payload(api, cid)
    api.update_card(cid, {"price_ungraded": "6.25"})
    current = payload(api, cid)
    assert current["_version"] != old["_version"]
    assert post(api, old, cid)[0] == 409
    assert post(api, current, cid)[0] == 200
    prices.price_library(api.library, redo=True)
    row = next(r for r in rows(api) if r["card_id"] == cid)
    assert row["price_product"] == prices.BY_HAND and row["price_ungraded"] == "6.25"


@pytest.mark.parametrize("player,warning,sure,accept", [
    ("", "Only part of the card was read.", False, True),
    ("BRAVES TEAM", match_evidence.TEAM_HEADING, True, False),
    ("BRAVES TEAM", match_evidence.TEAM_HEADING, False, True),
    ("", WARNING, False, False),
])
def test_back_number_needs_a_missing_front_or_actual_disagreement(api, player, warning, sure, accept):
    proof = PROOF | dict(front="", back="PETE ROSE" if accept and not player else "", warning=warning, sure=sure)
    reading = READING | dict(player=player, team="Braves", evidence=proof, identify_note=warning)
    assert post(api, payload(api) | {"reading": reading})[0] == (200 if accept else 400)


@pytest.mark.parametrize("proposed,printed", [("N/A", "320"), ("?", "320"), ("320", "?"), ("320", "UNKNOWN")])
def test_missing_numbers_neither_create_a_dispute_nor_survive_as_printed_evidence(api, proposed, printed):
    proof = PROOF | {"number": printed}
    reading = READING | {"card_number": proposed}
    body = payload(api)
    agreeing = reading | {"evidence": proof | {"back": proof["front"]}}
    assert post(api, body | {"reading": agreeing})[0] == 400
    assert post(api, body | {"reading": reading | {"evidence": proof}})[0] == 200
    draft = identity_drafts.records(api.library)["A"]["reading"]
    assert draft["card_number"] == ("320" if proposed == "320" else "")
    assert draft["read_number"] == ("320" if printed == "320" else "")
