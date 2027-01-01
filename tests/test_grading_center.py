"""Across devices and reopens, inspectors and the planner must agree on the physical copy."""

import pytest
from PIL import Image, ImageOps

from card_grading import (
    activity,
    app,
    capture,
    catalogue,
    dashboard,
    grader,
    grading_center,
    grading_plan,
    prices,
    scan_backing,
    specimens,
    storage,
)
from independent_faces import linked_key

CLEAR = dict.fromkeys(grading_plan.CHECKS, "ok")


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    (tmp_path / "images").mkdir()
    rows = []
    for n, cid in enumerate(("a", "b", "c", "d")):
        row = dict(card_id=cid, card_code="card-" + cid, year="1971", brand="TOPPS", player="BOB MOOSE",
                   card_number=str(n + 1), batch="box", position=str(n + 1), scanned_at="2025-10-11",
                   status="ok", dpi="600", centering_worst="56", condition_grade="8", feed_edge_ceilings="[]",
                   corners_seen="4", back_corners_seen="4", own_grade="8", ai_grade="8", ai_model="frozen-model",
                   ai_probs=grader.format_probs({8: 1}),
                   price_product=prices.BY_HAND, price_ungraded="10.00", price_psa6="28.00", price_psa7="35.00",
                   price_psa8=str(150 - 25 * n), price_psa10="499.00")
        for side in ("front", "back"):
            rel = f"images/{cid}_{side}.jpg"
            # The planner's archived positive controls must have observable
            # corners on both faces when read back without a modern receipt.
            face = Image.new("RGB", (150, 210), (245, 242, 227))
            face.paste((40 + n, 100 if side == "front" else 35, 50), (10, 10, 140, 200))
            ImageOps.expand(face, 2, (198, 207, 215)).save(tmp_path / rel, quality=95)
            row[side + "_file"] = rel
        row[grader.AI_MEDIA] = grader.pair_digest(tmp_path, row)
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
        rows.append(row)
    rows[3].update(triage="submit")
    app.write_catalogue(tmp_path, [], rows)
    return app.CardApp(tmp_path)


def act(api, state=None, action="open", **data):
    info = dict(action=action, library_key=dashboard.source(api.library)["key"],
                version=(state or {}).get("version"))
    return grading_center.update(api, info | data)


def item(response, cid="a"):
    return next(e for e in response["items"] if e["card_id"] == cid)


def inspect(api, state, cid="a", checks=CLEAR):
    return act(api, state, "inspect", card_id=cid, checks=checks, note="Checked in daylight")


def change(api, cid, **fields):
    columns, rows = app.read_catalogue(api.library)
    row = next(r for r in rows if r["card_id"] == cid)
    row.update(fields)
    if "ai_grade" in fields and "ai_probs" not in fields:
        row["ai_probs"] = grader.format_probs({int(row["ai_grade"]): 1}) if row["ai_grade"] else ""
    if "ai_grade" in fields or "ai_probs" in fields:
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    app.write_catalogue(api.library, columns, rows)


@pytest.mark.parametrize("tail", [.0005, .0001, .00001])
def test_fully_inspected_proposal_cannot_spend_an_unpriced_outcome(api, tail):
    change(api, "a", own_grade="", ai_probs=grader.format_probs({8: 1 - tail, 10: tail}),
           price_product=prices.BY_HAND, price_psa8="84.50", price_psa9="200000", price_psa10="",
           condition_grade="10", scan_grade="10", centering_worst="55")
    view = inspect(api, act(api))
    costs = act(api, view, "costs", budget=3000, shipping=0, insurance=0)
    assert item(costs)["gain"] is None and item(costs)["group"] == "price"
    assert "a" not in costs["plan"]["proposed"]
    with pytest.raises(app.ApiError):
        act(api, costs, "propose", card_ids=["a"])
    assert not app.read_catalogue(api.library)[1][0].get("triage")
    assert item(act(api))["gain"] is None
    change(api, "a", price_psa10="200000")
    complete = inspect(api, act(api))
    assert item(complete)["gain"] >= 5000 and item(complete)["group"] == "ready"


@pytest.mark.parametrize("fields", [
    {"centering_cropped": "top"}, {"centering_inferred": "bottom"},
    {"corners_seen": "2"}, {"back_corners_seen": "3"}, {"condition_grade": "6"},
])
def test_owner_grade_cannot_restore_a_blocked_draft_gain(api, fields):
    change(api, "a", **fields)
    saved = inspect(api, act(api))
    saved = act(api, saved, "costs", budget=3000, shipping=0, insurance=0)
    entry = item(saved)
    assert entry["group"] in {"rescan", "inspect"} and entry["reason"]
    assert entry["gain"] is None and "a" not in saved["plan"]["proposed"]
    draft = act(api, saved, "add", card_id="a")
    assert draft["plan"]["gain"] is None and not draft["plan"]["can_queue"]
    with pytest.raises(app.ApiError):
        act(api, draft, "queue", confirmed=True, card_ids=["a"])
    reopened = act(app.CardApp(api.library))
    assert reopened["plan"] == draft["plan"]
    view = next(c for c in api.state()["cards"] if c["card_id"] == "a")
    assert view["own_grade"] == "8"
    assert not view["grading_gain"] and not view["worth_grading"]
    assert view["review_summary"]["comparison"]["gain"] is None
    assert view["review_summary"]["recommendation"] != "Consider grading"


@pytest.mark.parametrize("basis", ["owner", "model"])
def test_submission_never_labels_a_lower_quote_as_the_actual_grade(api, basis):
    import csv
    import io

    change(api, "a", own_grade="8" if basis == "owner" else "", triage="submit", price_psa8="",
           price_psa7="125", ai_grade="8", ai_probs=grader.format_probs({8: 1}))
    state = api.state()
    card = next(c for c in state["cards"] if c["card_id"] == "a")
    assert card["review_summary"]["grade"] == 8 and card["review_summary"]["comparison"]["price"] is None
    assert card["price_psa7"] == "125" and not card["judged_grade"] and not card["grading_gain"]
    assert item(act(api))["gain"] is None
    line = next(r for r in csv.DictReader(io.StringIO(api.submission_csv().decode())) if r["card_id"] == "a")
    assert not any(line[k] for k in ("judged_grade", "judged_price", "est_net_gain", "judged_basis"))
    # A retains the recorded $10 raw value, while D still has its genuine $75 quote.
    assert state["submission"]["graded_value"] == "85.00"


def test_review_limit_is_labelled_only_for_both_visible_faces(api):
    change(api, "a", corners_seen="2", back_corners_seen="2", condition_grade="6", own_grade="",
           ai_grade="", ai_probs="")
    def review():
        return next(c for c in api.state()["cards"] if c["card_id"] == "a")["grade_review"]
    result = review()
    assert result["ai_paused"] and result["prediction"] is None
    assert result["ceiling"] == result["evidence_limit"] == 6
    for updates in ({"back_corners_seen": ""}, {"protection": "manual", "back_corners_seen": "2"}):
        change(api, "a", **updates)
        assert not review().get("evidence_limit")


def test_ladder_distinguishes_unknowns_limits_and_partial_checks(api):
    before = act(api)
    first = item(before)
    assert first["group"] == "inspect" and not first["inspection"]["checks"]
    assert first["raw"] == 1000 and first["cost"] == 2500
    assert first["break_even"] == 7 and first["target_grade"] == 8
    six, seven, eight, nine, ten = first["ladder"]
    assert six["net"] == 300 and six["gain"] == -700 and seven["gain"] == 0
    assert eight["gain"] == first["gain"] == 11500
    assert nine["price"] is nine["net"] is nine["gain"] is None and ten["above_limit"]
    assert ten["price"] == 49900 and ten["net"] is None and ten["gain"] is None
    partial = inspect(api, before, checks={"edges": "ok", "gloss": "issue"})
    assert "gloss" in item(partial)["reason"] and item(partial)["group"] == "inspect"
    assert item(act(app.CardApp(api.library))) == item(partial)
    with pytest.raises(app.ApiError, match="changed"):
        inspect(api, before)
    checked = inspect(api, partial)
    assert item(checked)["group"] == "ready"
    assert item(checked, "b")["inspection"]["checks"] == {}
    activity.undo(api, {"id": checked["activity_id"]})
    assert item(act(api)) == item(partial)
    change(api, "a", player="OTHER PLAYER")
    stale = item(act(api))["inspection"]
    assert stale["stale"] and not stale["checks"]
    assert "gloss" in stale["handling"]
    with pytest.raises(app.ApiError, match="Recheck gloss"):
        inspect(api, act(api), checks={"edges": "ok"})
    checked = inspect(api, act(api), checks={"gloss": "ok"})
    assert "handling" not in item(checked)["inspection"]
    activity.undo(api, {"id": checked["activity_id"]})
    assert item(act(api))["inspection"] == stale


@pytest.mark.parametrize("area", grading_plan.CHECKS)
def test_in_hand_warnings_follow_only_the_inspected_copy(api, area):
    change(api, "b", card_code="card-a")
    change(api, "c", card_code="card-a")
    inspect(api, act(api), cid="b", checks={area: "issue"})
    _, rows = app.read_catalogue(api.library)
    holds = specimens.handling_holds(api.library, rows)
    assert list(holds) == ["b"] and area in holds["b"]
    rows[1].update(duplicate="rescan", same_as="a")
    rows[2].update(same_as="a")
    assert specimens.handling_holds(api.library, rows) == {"a": holds["b"], "b": holds["b"]}
    rows[1].update(duplicate="", same_as="")
    assert specimens.handling_holds(api.library, rows) == holds
    rows[1].update(scanned_at="replacement")
    assert not specimens.handling_holds(api.library, rows)


@pytest.mark.parametrize("record", ["{", "null", "[]", "{}", '{"checks":{"creases":"ok"}}'])
def test_unreadable_inspection_is_held_until_operator_rechecks(api, record):
    catalogue.commit_review(api.library, lambda db: db.execute("INSERT INTO grading_checks VALUES ('a',?)", (record,)))
    opened = act(api)
    assert item(opened)["inspection"]["stale"] and "unreadable" in item(opened)["inspection"]["handling"]
    assert "handling" not in item(opened, "b")["inspection"]
    for partial in ({}, {"edges": "ok"}):
        with pytest.raises(app.ApiError, match="all six"):
            inspect(api, opened, checks=partial)
    clear = inspect(api, opened)
    assert "handling" not in item(clear)["inspection"]
    detail = activity.detail(api.library, clear["activity_id"])
    assert any(c["before"] == "Unreadable in-hand inspection" for c in detail["cards"][0]["changes"])
    activity.undo(api, {"id": clear["activity_id"]})
    assert item(act(api))["inspection"] == item(opened)["inspection"]


@pytest.mark.parametrize("data", [dict(checks={"shape": "issue"}), dict(checks={"corners": True}),
                                  dict(checks={}, note="x" * 501), dict(card_id="z"), dict(library_key="other")])
def test_checked_fields_and_library_are_validated(api, data):
    state = act(api)
    with pytest.raises(app.ApiError):
        act(api, state, "inspect", **(dict(card_id="a", checks=CLEAR) | data))
    assert state == act(api)


def test_model_bound_to_featureless_thumbnails_cannot_propose_a_submission(api):
    # An old model signature authenticates these bytes. It cannot prove
    # a physical perimeter or eight intact corners in a uniform thumbnail.
    columns, rows = app.read_catalogue(api.library)
    row = next(r for r in rows if r["card_id"] == "a")
    for side in ("front", "back"):
        Image.new("RGB", (40, 50), (40, 100 if side == "front" else 35, 50)).save(api.library / row[side + "_file"])
    row[grader.AI_MEDIA] = grader.pair_digest(api.library, row)
    row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    assert row[grader.AI_MEDIA] and row["ai_grade"] == "8"
    app.write_catalogue(api.library, columns, rows)
    view = inspect(api, act(api))
    offered = act(api, view, "costs", budget=6001, shipping=800, insurance=201)
    assert not offered["plan"]["can_queue"] and "a" not in offered["plan"]["proposed"]
    assert item(offered)["gain"] is None and item(offered)["group"] != "ready"
    assert app.read_catalogue(api.library)[1] == rows


def test_budget_proposal_queue_and_undo_include_exact_postage_and_preserve_previous_queue(api):
    view = act(api)
    for cid in "abc":
        view = inspect(api, view, cid)
    assert view["plan"]["proposed"] == []
    priced = act(api, view, "costs", budget=6001, shipping=800, insurance=201)
    assert priced["plan"]["proposed"] == ["a", "b"]
    draft = act(api, priced, "propose", card_ids=["a", "b"])
    assert api.state()["home"]["grading_center"]["count"] == 2
    assert draft["plan"]["total"] == 6001 and draft["plan"]["remaining"] == 0 and draft["plan"]["can_queue"]
    assert item(draft)["cost"] == 3001 and item(draft, "b")["cost"] == 3000
    assert item(draft)["break_even"] == 8 and draft["plan"]["gain"] == 19499
    assert act(app.CardApp(api.library)) == draft
    too_much = act(api, draft, "costs", budget=6000, shipping=800, insurance=201)
    assert too_much["plan"]["remaining"] == -1 and not too_much["plan"]["can_queue"]
    with pytest.raises(app.ApiError):
        act(api, too_much, "queue", confirmed=True, card_ids=["a", "b"])
    exact = act(api, too_much, "costs", budget=6001, shipping=800, insurance=201)
    for ids, ok in ((["a"], True), (["b", "a"], True), (["a", "b"], False)):
        with pytest.raises(app.ApiError):
            act(api, exact, "queue", confirmed=ok, card_ids=ids)
    final = act(api, exact, "queue", card_ids=["a", "b"], confirmed=True)
    assert not final["plan"]["ids"] and final["activity_id"]
    assert sorted(e["card_id"] for e in final["items"] if e["queued"]) == ["a", "b", "d"]
    assert not catalogue.review_data(api.library, "SELECT * FROM grading_submissions")
    activity.undo(api, {"id": final["activity_id"]})
    restored = act(api)
    assert restored["plan"] == draft["plan"]
    assert [e["card_id"] for e in restored["items"] if e["queued"]] == ["d"]


def test_a_drafted_card_that_was_pulled_and_put_back_before_is_to_be_pulled_again(api):
    def pull():
        return next(p for p in api.state()["home"]["storage"]["pulls"] if p["card_id"] == "a")

    api.set_triage({"card_ids": ["a"], "triage": "submit"})
    for action in ("pull", "return"):
        version = next(card["edit_version"] for card in api.state()["cards"] if card["card_id"] == "a")
        storage.mark(api, dict(card_id="a", card_ids=["a"], _versions={"a": version}, action=action,
                               kinds=pull()["kinds"], version=pull()["version"],
                               library_key=dashboard.source(api.library)["key"]))
    assert pull()["state"] == "returned"
    api.set_triage({"card_ids": ["a"], "triage": ""})
    view = act(api, inspect(api, act(api)), "costs", budget=100000, shipping=0, insurance=0)
    act(api, act(api, view, "propose", card_ids=["a"]), "queue", confirmed=True, card_ids=["a"])
    assert pull()["state"] == "waiting"


def test_a_queued_draft_comes_back_whatever_was_changed_on_the_desk_since(api):
    view = act(api)
    for cid in "abc":
        view = inspect(api, view, cid)
    view = act(api, view, "costs", budget=60000, shipping=800, insurance=201)
    receipts = []
    for ids in (["a", "b"], ["c"]):
        for cid in ids:
            view = act(api, view, "add", card_id=cid)
        view = act(api, view, "queue", card_ids=ids, confirmed=True)
        assert view["version"] == act(api)["version"] and not view["plan"]["ids"]
        receipts.append(view["activity_id"])
        view = act(api, view, "costs", budget=60000, shipping=900 + len(receipts), insurance=201)
    activity.undo(api, {"id": receipts[0]})
    view = act(api)
    assert view["plan"]["ids"] == ["a", "b"] and view["plan"]["shipping"] == 902
    assert sorted(e["card_id"] for e in view["items"] if e["queued"]) == ["c", "d"]
    view = act(api, view, "remove", card_id="b")
    assert view["version"] == act(api)["version"]
    activity.undo(api, {"id": receipts[1]})
    view = act(api)
    assert view["plan"]["ids"] == ["c", "a"] and [e["card_id"] for e in view["items"] if e["queued"]] == ["d"]
    view = act(api, view, "clear", card_ids=["c", "a"])
    assert not act(api)["plan"]["ids"] and view["version"] == act(api)["version"]


@pytest.mark.parametrize("fields, group", [
    ({"triage": "pass"}, "raw"),                                                # marked to keep raw
    ({"own_grade": "9", "price_psa9": "900.00"}, "inspect"),                    # above the measured limit of 8
    ({"ai_grade": "10"}, "inspect"),                                            # the AI is above that limit
    ({"price_note": prices.NOTE_BY_NUMBER}, "price"),                           # the price of another card, maybe
    ({"back_file": ""}, "rescan"), ({"card_code": ""}, "hold")])
def test_a_card_that_is_not_to_be_paid_for_leaves_the_draft_unready(api, fields, group):
    view = act(api, inspect(api, act(api)), "costs", budget=10000, shipping=0, insurance=0)
    assert item(view)["group"] == "ready" and view["plan"]["proposed"] == ["a"]
    assert act(api, view, "add", card_id="a")["plan"]["can_queue"]
    change(api, "a", **fields)
    after = act(api)
    assert item(after)["group"] == group and not after["plan"]["can_queue"]
    if group != "hold":   # looking at the changed card again does not make it one to pay for
        assert not act(api, after, "recheck", card_id="a")["plan"]["can_queue"]


def test_a_card_at_psa_or_in_the_queue_is_not_drafted_again(api):
    change(api, "d", price_psa8="400.00")
    view = act(api)
    for cid in "abd":
        view = inspect(api, view, cid)
    view = act(api, view, "costs", budget=5500, shipping=1000, insurance=0)
    assert view["plan"]["proposed"] == ["a"]                                    # d is queued; two are over budget
    with pytest.raises(app.ApiError):
        act(api, view, "add", card_id="d")
    draft = act(api, view, "add", card_id="a")
    for action in ({"action": "add", "card_id": "a"}, {"action": "clear", "card_ids": ["b"]}):
        with pytest.raises(app.ApiError, match="changed"):
            act(api, draft, **action)
    draft = act(api, act(api, draft, "clear", card_ids=["a"]), "add", card_id="a")
    act(api, draft, "queue", card_ids=["a"], confirmed=True)
    assert act(api)["plan"]["ids"] == [] and grading_center.summary(api.library)["count"] == 0

    info = specimens.detail(api, "a")
    specimens.record(api, dict(action="submit", submitted=info["today"], card_id="a", version=info["version"]))
    view = act(api)
    assert item(view)["group"] == "recorded" and "a" not in view["plan"]["proposed"]
    for action in ({"action": "add"}, {"action": "inspect", "checks": CLEAR}):
        with pytest.raises(app.ApiError):
            act(api, view, card_id="a", **action)


def test_stale_price_missing_card_and_conflicting_draft_cannot_move_cards(api):
    draft = inspect(api, act(api))
    draft = act(api, draft, "costs", budget=5000, shipping=200, insurance=0)
    selected = act(api, draft, "add", card_id="a")
    with pytest.raises(app.ApiError, match="changed"):
        act(api, draft, "add", card_id="b")
    change(api, "a", price_psa8="90.00")
    with pytest.raises(app.ApiError, match="changed"):
        act(api, selected, "queue", confirmed=True, card_ids=["a"])
    reloaded = act(api)
    assert reloaded["plan"]["changed"] == ["a"] and not reloaded["plan"]["can_queue"]
    checked = act(api, reloaded, "recheck", card_id="a")
    assert checked["plan"]["can_queue"]
    too_costly = act(api, checked, "costs", budget=6000, shipping=600, insurance=0)
    assert not too_costly["plan"]["can_queue"] and not too_costly["plan"]["proposed"]
    deletion = api.delete_card("a", version=item(too_costly)["edit_version"])
    missing = act(api)
    assert missing["plan"]["changed"] == ["a"] and not missing["plan"]["can_queue"]
    assert not catalogue.review_data(api.library, "SELECT record FROM grading_checks WHERE card_id='a'")
    activity.undo(api, {"id": deletion["activity_id"]})
    assert item(act(api)) == item(too_costly)
    assert not act(api, act(api), "remove", card_id="a")["plan"]["ids"]


@pytest.mark.parametrize("money", [-1, 200000000, 25.5, "400", None, True])
def test_cent_inputs_only(api, money):
    with pytest.raises(app.ApiError):
        act(api, act(api), "costs", budget=money, shipping=0, insurance=0)


def test_ties_limit_suggestions_and_rescans_are_never_independent_copies(api):
    change(api, "b", card_code="card-a", card_number="1", duplicate="copy", same_as="a")
    change(api, "c", card_code="card-a", card_number="1", duplicate="rescan", same_as="a")
    # Until a combined measurement is approved, these independent scans
    # cannot establish a tie or support a submission for the linked copy.
    assert not item(act(api))["copies"]["leaders"]
    columns, rows = app.read_catalogue(api.library)
    group = [r for r in rows if r["card_id"] in ("a", "c")]
    joint = "|".join(sorted(linked_key(api.library, r) for r in group))
    for row in group:
        row[scan_backing.MEASURE_MEDIA] = joint
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    app.write_catalogue(api.library, columns, rows)
    view = inspect(api, inspect(api, act(api)), "b")
    assert {i["card_id"] for i in view["items"]} == {"a", "b", "d"}
    draft = act(api, view, "costs", budget=5000, shipping=0, insurance=0)
    assert item(draft)["copies"]["leaders"] == ["a", "b"]
    assert not draft["plan"]["proposed"]
    change(api, "b", condition_grade="7", own_grade="7", ai_grade="7", price_psa7="150")
    view = act(api)
    assert item(view)["copies"]["leaders"] == ["a"] and view["plan"]["proposed"] == ["a"]
    assert "higher measured limit" in item(view, "b")["reason"]


@pytest.mark.parametrize("hold", ["unreadable", "absent", "protection", "missing_tip", "pair", "no_grade", "sent"])
def test_removing_grade_support_cannot_make_a_price_above_the_limit_look_profitable(api, hold):
    before = item(act(api))
    assert before["gain"] == 11500 and before["break_even"] == 7 and before["target_grade"] == 8
    path = api.library / "images/a_back.jpg"
    original = path.read_bytes()
    if hold == "absent":
        path.unlink()
    elif hold == "unreadable":
        path.write_bytes(b"broken")
    elif hold == "sent":
        info = specimens.detail(api, "a")
        specimens.record(api, dict(action="submit", card_id="a", version=info["version"], submitted=info["today"]))
    else:
        change(api, "a", **{"protection": {"protection": "manual"}, "missing_tip": {"corners_seen": "3"},
                            "pair": {"capture_checks": '[{"code":"pair"}]'},
                            "no_grade": {"own_grade": "", "ai_grade": ""}}[hold])
    state = act(api)
    held = item(state)
    assert not state["plan"]["can_queue"] and held["gain"] is None and held["group"] != "ready"
    assert held["break_even"] is None and held["target_grade"] is None
    assert {rung["grade"]: rung["price"] for rung in held["ladder"]} == {
        rung["grade"]: rung["price"] for rung in before["ladder"]}
    assert all(rung["net"] is None and rung["gain"] is None for rung in held["ladder"])
    assert item(state, "b")["target_grade"] == 8
    if hold in ("absent", "unreadable"):
        path.write_bytes(original)
        restored = item(act(api))
        assert restored["ladder"] == before["ladder"] and restored["gain"] == before["gain"]


def test_no_estimate_is_inferred_from_scan_and_no_missing_price_is_invented(api):
    change(api, "a", own_grade="", ai_grade="")
    change(api, "b", own_grade="", ai_grade="8", ai_probs=grader.format_probs({8: .8, 9: .2}))
    change(api, "c", price_psa8="11")
    change(api, "d", back_file="")
    view = act(api)
    assert item(view)["gain"] is None and item(view)["group"] == "inspect"
    assert item(view, "b")["group"] == "price" and item(view, "b")["gain"] is None
    assert item(view, "c")["group"] == "raw" and item(view, "d")["group"] == "rescan"
    change(api, "b", ai_probs=grader.format_probs({7: .2, 8: .8}))
    assert item(inspect(api, act(api), "b"), "b")["group"] == "ready"
    change(api, "b", price_ungraded="")
    assert all(r["gain"] is None for r in item(act(api), "b")["ladder"])


def test_recurring_errors_use_frozen_predictions_and_ignore_voided_or_unscored_returns(api):
    for number, cid in enumerate("abcd"):
        if cid == "d":
            change(api, cid, ai_grade="")
        info = specimens.detail(api, cid)
        specimens.record(api, dict(action="submit", card_id=cid, submitted=info["today"], version=info["version"]))
        change(api, cid, ai_grade="1", ai_model="current-model")
        new = specimens.detail(api, cid)
        result = specimens.record(api, dict(action="return", card_id=cid, version=new["version"], confirmed=True,
                                             verified_date=info["today"], certificate=str(1234567 + number),
                                             evidence="PSA holder", grade="7.5", submission_id=new["records"][0]["id"]))
        if cid == "c":
            specimens.record(api, dict(action="void", card_id=cid, version=result["version"], confirmed=True,
                                       submission_id=result["records"][0]["id"]))
    summary = act(api)["outcomes"]
    assert summary["high"] == 2 and summary["low"] == summary["exact"] == 0
    assert summary["recurring"] == [dict(model="frozen-model", direction="over", count=2)]
    assert sorted(e["difference"] for e in summary["comparisons"] if e["difference"] is not None) == [-.5, -.5]
    assert len(summary["comparisons"]) == 3

@pytest.mark.parametrize("missing", [True, False])
def test_scan_loss_and_unreadable_media_cannot_make_an_inspection_ready(api, missing):
    opened = act(api)
    path = api.library / "images/a_back.jpg"
    original = path.read_bytes()
    if missing:
        path.unlink()
    else:
        path.write_bytes(b"not an image")
    with pytest.raises(app.ApiError, match="changed"):
        inspect(api, opened)
    saved = inspect(api, act(api))
    assert item(saved)["group"] == "rescan"
    assert "original files" in item(saved)["reason"]
    # In-hand notes are useful even if the image is lost. New evidence needs a fresh check.
    assert item(saved)["inspection"]["note"] == "Checked in daylight"
    path.write_bytes(original)
    fresh = act(api)
    assert item(fresh)["inspection"]["stale"]
    checked = inspect(api, fresh)
    costs = act(api, checked, "costs", budget=3000, shipping=0, insurance=0)
    ready = act(api, costs, "add", card_id="a")
    assert ready["plan"]["can_queue"]
    Image.new("RGB", (40, 50), "red").save(path)
    with pytest.raises(app.ApiError, match="changed"):
        act(api, ready, "queue", confirmed=True, card_ids=["a"])
    assert not act(api)["plan"]["can_queue"]
