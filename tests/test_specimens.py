import csv
import datetime as dt
import hashlib
import json
import sqlite3

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    backup,
    catalogue,
    grader,
    guided,
    measurement_review,
    prices,
    scan_backing,
    scanner_reference,
    specimens,
)
from card_grading.app_settings import ApiError
from independent_faces import linked_key


@pytest.fixture
def api(tmp_path):
    library = tmp_path / "library"
    (library / "images").mkdir(parents=True)
    rows = []
    for i in range(3):
        row = dict(card_id=f"c{i}", batch="box", position=str(i), scanned_at="2026-01-01", status="ok",
                   year="1975", brand="TOPPS MINI", card_number="228", player="TEST NAME", dpi="300",
                   own_grade="9", ai_grade="7", ai_model="frozen-1", triage="submit",
                   ai_probs=grader.format_probs({7: 1}),
                   condition_grade="8", centering_worst="52", corners_seen="4", back_corners_seen="4",
                   feed_edge_ceilings="[]")
        for side in ("front", "back"):
            name = f"images/c{i}_{side}.jpg"
            # Valid, distinct images are required even when legacy rows lack capture receipts.
            color = (40 + 50 * i, 60 if side == "front" else 180, 85)
            Image.new("RGB", (75, 105), color).save(library / name)
            row[side + "_file"] = name
        row[grader.AI_MEDIA] = grader.pair_digest(library, row)
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
        rows.append(row)
    rows[1].update(same_as="c0", duplicate="rescan", dpi="600")
    rows[2].update(same_as="c0", duplicate="copy")
    joint = "|".join(sorted(linked_key(library, r) for r in rows[:2]))
    for row in rows[:2]:
        row[scan_backing.MEASURE_MEDIA] = joint
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    app.write_catalogue(library, list(rows[0]), rows)
    return app.CardApp(library, url="http://127.0.0.1:9")


def submit(api, cid="c0"):
    v = specimens.detail(api, cid)
    return specimens.record(api, dict(action="submit", submitted=v["today"], reference="Order 1",
                                      card_id=cid, version=v["version"]))


def returned(info, **values):
    return dict(action="return", grade="8", certificate="01234567", evidence="PSA holder", confirmed=True,
                verified_date=info["today"], card_id=info["card_id"], version=info["version"],
                submission_id=info["records"][0]["id"]) | values


def test_copy_rescan_reversibility_and_backup(api, tmp_path):
    rows = app.read_catalogue(api.library)[1]
    initial = specimens.registry(api.library, rows)
    assert initial["c1"]["specimen_id"] == initial["c0"]["specimen_id"] != initial["c2"]["specimen_id"]
    assert len({r["capture_id"] for r in initial.values()}) == 3
    rows[1]["duplicate"] = "copy"
    split = specimens.registry(api.library, rows)
    assert split["c1"]["specimen_id"] == initial["c1"]["own_specimen_id"] != initial["c0"]["specimen_id"]
    rows[1]["duplicate"] = "rescan"
    assert specimens.registry(api.library, rows) == initial
    with pytest.raises(ApiError):
        submit(api, "c1")
    value = submit(api)
    assert specimens.detail(api, "c1")["records"] == value["records"]
    assert specimens.detail(api, "c2")["records"] == []
    assert not app.read_catalogue(api.library)[1][0]["triage"]
    destination = tmp_path / "backup"
    destination.mkdir()
    backup.back_up(api.library, destination)
    restored = app.CardApp(destination / "library")
    assert specimens.detail(restored, "c0") == value


def test_unreadable_legacy_face_cannot_supply_a_prediction(api):
    (api.library / "images/c0_front.jpg").write_bytes(b"c0_front.jpg")
    view = next(card for card in api.state()["cards"] if card["card_id"] == "c0")
    assert not view["ai_grade"] and not view["worth_grading"]
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == "7"


def test_evidence_stale_writes_frozen_prediction_and_corrections(api):
    v = submit(api)
    with pytest.raises(ApiError):
        submit(api)
    future = str(dt.date.today() + dt.timedelta(days=1))
    for override in (dict(confirmed=False), dict(grade="9.5"), dict(certificate="0"), dict(verified_date=future),
                     dict(verified_date="1990-01-01"), dict(evidence="AI"), dict(submission_id="other")):
        with pytest.raises(ApiError):
            specimens.record(api, returned(v, **override))
    catalogue.upsert_card(api.library, {"card_id": "c0", "ai_grade": "4", "ai_model": "changed"})
    with pytest.raises(ApiError, match="changed"):
        specimens.record(api, returned(v))
    v = specimens.detail(api, "c0")
    result = specimens.record(api, returned(v))
    entry = result["records"][0]
    assert (entry["ai_grade"], entry["ai_model"], entry["difference"]) == ("7", "frozen-1", "+1")
    assert app.read_catalogue(api.library)[1][0]["own_grade"] == "9"
    event = activity.history(api.library, card_id="c0")["items"][0]
    assert event["kind"] == "grading" and not event["can_undo"]
    with pytest.raises(ApiError):
        activity.undo(api, {"id": event["id"]})
    second = submit(api, "c2")
    with pytest.raises(ApiError, match="already recorded"):
        specimens.record(api, returned(second, certificate="1234567"))
    assert specimens.detail(api, "c2")["records"][0]["status"] == "submitted"
    voided = specimens.record(api, returned(result, action="void"))
    assert voided["records"][0]["status"] == "voided"
    assert specimens.record(api, returned(second))["records"][0]["status"] == "returned"
    snapshot = json.loads(catalogue.review_data(api.library, "SELECT snapshot FROM grading_submissions")[0][0])
    assert "grade" not in snapshot and snapshot["ai_grade"] == "7"
    assert len(snapshot["hashes"]) == 2


def test_a_scan_that_may_be_of_another_copy_is_not_sent_in(api):
    def edit(cid, **fields):
        columns, rows = app.read_catalogue(api.library)
        row = next(r for r in rows if r["card_id"] == cid)
        old = {key: row.get(key, "") for key in fields}
        row.update(fields)
        app.write_catalogue(api.library, columns, rows)
        return old

    for fields, reason in (({"duplicate": ""}, "resolve the copy decision"), ({"player": ""}, "Confirm the year"),
                           ({"back_file": ""}, "Both scans")):
        old = edit("c2", **fields)
        assert reason in specimens.detail(api, "c2")["blocked"]
        with pytest.raises(ApiError, match=reason):
            submit(api, "c2")
        edit("c2", **old)
    # a scan whose match is still to be confirmed is not yet one of that copy
    edit("c1", second_look="review")
    links = specimens.registry(api.library, app.read_catalogue(api.library)[1])
    assert links["c1"]["specimen_id"] != links["c0"]["specimen_id"]


def test_a_grade_is_recorded_once_and_on_the_scan_that_was_sent(api):
    first = submit(api)
    with pytest.raises(ApiError, match="original submitted scan"):
        specimens.record(api, returned(specimens.detail(api, "c1")))
    with pytest.raises(ApiError, match="should be voided"):
        specimens.record(api, returned(first, action="void", confirmed=False))
    back = specimens.record(api, returned(first))
    yesterday = str(dt.date.today() - dt.timedelta(days=1))
    with pytest.raises(ApiError, match="must follow the previous return"):
        specimens.record(api, dict(action="submit", submitted=yesterday, card_id="c0", version=back["version"]))


def test_a_copy_at_psa_is_not_treated_as_a_raw_card_in_its_box(api):
    def card(cid="c0"):
        return next(c for c in api.state()["cards"] if c["card_id"] == cid)

    def pulled():
        return [p["card_id"] for p in api.state()["home"]["storage"]["pulls"]]

    def to_rescan():
        return [i["card_id"] for i in api.state()["rescan_center"] if i["kind"] == "capture"]

    def asked_for():   # by the lists for what is urgent
        home = api.state()["home"]
        step = home["cleanup"]["current"] or {}
        return ([i["card_id"] for i in home["inbox"]["items"] if i["kind"] == "rescan"],
                [step["card_id"]] if step.get("kind") == "rescan" else [])

    def feed(*ids):
        guided.update(api, {"action": "start", "card_ids": list(ids)})

    for cid in ("c0", "c2"):
        api.update_card(cid, {"price_ungraded": "20", "price_psa9": "150"})
    for cid in ("c0", "c1", "c2"):
        catalogue.upsert_card(api.library, {   # three corners of its front do not show
            "card_id": cid, "condition_grade": "9", "centering_worst": "52", "corners_seen": "1",
            "back_corners_seen": "4", "feed_edge_ceilings": "[]", "card_code": "1975-TOPPS-228-NAME"})
    # Model the partial inspection of these two copies, including the jointly measured pair.
    columns, rows = app.read_catalogue(api.library)
    joint = "|".join(sorted(linked_key(api.library, r) for r in rows[:2]))
    rows[0][scan_backing.MEASURE_MEDIA] = rows[1][scan_backing.MEASURE_MEDIA] = joint
    rows[2][scan_backing.MEASURE_MEDIA] = grader.measurement_key(api.library, rows[2])
    app.write_catalogue(api.library, columns, rows)
    assert not card()["worth_grading"] and "worth grading" not in card()["set_aside"]
    assert "hypothetical" in card()["set_aside"] and "c0" in pulled()
    assert not card()["grading_gain"] and not card()["submission_eligible"]
    assert to_rescan() == ["c0", "c2"]
    asked = {"stamp": "2026-01-01", "reason": "A corner is hidden.", "priority": 0}
    catalogue.commit_review(api.library, lambda db: measurement_review.save_record(db, "c0", asked))
    assert [i["requested"] for i in api.state()["rescan_center"] if i["card_id"] == "c0"] == [True]
    assert asked_for() == (["c0"], ["c0"])
    submit(api)
    assert to_rescan() == ["c2"] and asked_for() == ([], [])
    with pytest.raises(ApiError, match="pull list changed"):   # on a page that was open before
        feed("c0", "c2")
    away = card()
    assert not (away["worth_grading"] or away["long_shot"] or away["closer_look"] or away["set_aside"])
    assert away["location"]["title"] == "At PSA · box · Position 0"
    assert away["review_summary"]["recommendation"] == "At PSA"
    assert "c0" not in pulled() and "c2" in pulled()

    # it cannot be queued a second time, alone or with others
    api.set_triage({"card_ids": ["c2"], "triage": ""})
    with pytest.raises(ApiError, match="already at PSA") as refused:
        api.set_triage({"card_ids": ["c0"], "triage": "submit"})
    assert refused.value.status == 409
    with pytest.raises(ApiError, match="already at PSA"):
        api.update_card("c0", {"triage": "submit"})
    assert api.set_triage({"card_ids": ["c0", "c2"], "triage": "submit"}) == {"changed": 1, "at_psa": 1}
    # ... and one that was queued again before is not in the list to send
    catalogue.upsert_card(api.library, {"card_id": "c0", "triage": "submit"})
    assert card()["triage"] == "" and api.state()["submission"]["cards"] == 1
    assert b"c2," in api.submission_csv() and b"c0," not in api.submission_csv()

    specimens.record(api, returned(specimens.detail(api, "c0")))
    back = card()
    assert back["grading_status"] == "returned" and not back["worth_grading"]
    assert back["location"]["title"] == "PSA 8 · box · Position 0"
    assert back["review_summary"]["recommendation"] == "PSA 8" and "01234567" in back["review_summary"]["reason"]
    # nothing asks to grade it again, or to feed its holder to the scanner
    assert back["set_aside"] == "sells for about $20 as it is" and to_rescan() == ["c2"] and asked_for() == ([], [])
    catalogue.upsert_card(api.library, {"card_id": "c0", "own_grade": "", "ai_grade": "", "condition_grade": "",
                                        "centering_worst": "", "price_psa8": "120"})
    row = app.read_catalogue(api.library)[1][0]
    assert not any("worth grading" in reason for reason in prices.set_aside_reasons(row))
    assert card()["set_aside"] == back["set_aside"]
    assert api.set_triage({"card_ids": ["c0"], "triage": "evaluate"})["changed"] == 1


def test_a_scan_that_was_sent_in_before_it_was_linked_is_the_same_copy(api):
    submit(api, "c2")   # taken for a second copy of c0
    link = api.update_card("c2", {"duplicate": "rescan"})
    card = next(c for c in api.state()["cards"] if c["card_id"] == "c0")
    assert card["grading_status"] == "submitted" and card["location"]["title"].startswith("At PSA")
    rows = app.read_catalogue(api.library)[1]
    assert specimens.at_psa(api.library, rows) == specimens.sent_in(api.library, rows) == {"c0", "c1", "c2"}
    with pytest.raises(ApiError, match="already at PSA"):
        api.set_triage({"card_ids": ["c0"], "triage": "submit"})
    with pytest.raises(ApiError, match="own PSA record"):
        submit(api)
    assert "separate grading history" in specimens.detail(api, "c2")["blocked"]
    activity.undo(api, {"id": link["activity_id"]})
    rows = app.read_catalogue(api.library)[1]
    assert specimens.at_psa(api.library, rows) == {"c2"}
    specimens.record(api, returned(specimens.detail(api, "c2")))
    api.update_card("c2", {"duplicate": "rescan"})
    rows = app.read_catalogue(api.library)[1]
    assert not specimens.at_psa(api.library, rows) and "c0" in specimens.sent_in(api.library, rows)
    card = next(c for c in api.state()["cards"] if c["card_id"] == "c0")
    assert card["grading_status"] == "returned" and card["location"]["title"].startswith("PSA 8")


def test_no_return_after_scan_replacement_even_on_refreshed_form(api):
    v = submit(api)
    view = api.update_card("c0", {"note": "Mailed"})
    assert view["specimen_id"] == v["specimen_id"] and view["grading_status"] == "submitted"
    photo = api.library / "images/c0_front.jpg"
    photo.write_bytes(b"a different card")
    current = specimens.detail(api, "c0")
    assert current["blocked"]
    with pytest.raises(ApiError, match="original submission"):
        specimens.record(api, returned(current))
    assert specimens.record(api, returned(current, action="void"))["records"][0]["status"] == "voided"


def pilot_folder(api, tmp_path, *cards):
    folder = tmp_path / "pilot"
    folder.mkdir()
    cases = []
    for card in cards:
        pilot = {k: card[k] for k in (*specimens.IDENTITY, "dpi", "card_id")}
        pilot.update(physical_card_id="scanner-" + card["card_id"], missing_dpi=600,
                     files={k: {"sha256": v} for k, v in specimens.face_hashes(api.library, card).items()})
        pilot["files"]["front"]["original_sha256"] = hashlib.sha256(b"old photograph").hexdigest()
        cases.append(json.dumps(pilot))
    data = "\n".join(cases).encode()
    (folder / "pending.jsonl").write_bytes(data)
    (folder / "SHA256SUMS").write_text(hashlib.sha256(data).hexdigest() + "  pending.jsonl\n")
    return folder


@pytest.mark.usefixtures("csv_mirror")
def test_pull_list_blind_sorted_and_read_only_on_legacy_library(api, tmp_path):
    columns, rows = app.read_catalogue(api.library)
    rows[0]["position"], rows[2]["position"] = "10", "2"
    app.write_catalogue(api.library, columns, rows)
    pilot = pilot_folder(api, tmp_path, rows[0], rows[2])
    db_path = api.library / "cards.db"
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TABLE capture_identities")
        db.execute("DROP TABLE grading_submissions")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    before = {f: f.read_bytes() for f in [db_path, api.library / "cards.csv"]}
    out = tmp_path / "pull"
    report = scanner_reference.export(api.library, pilot, out, pull_list_only=True)
    assert report["ready"] == 2 and report["review"] == 0 and report["missing_dpi"] == {"600": 1}
    with (out / "pull_list.csv").open() as f:
        pulled = list(csv.DictReader(f))
    assert [r["card_id"] for r in pulled] == ["c2", "c0"]
    assert pulled[1]["second_scan_reference"] == "c1"
    assert not {"grade", "ai_grade", "own_grade", "certificate", "value", "specimen_id"} & pulled[0].keys()
    assert before == {f: f.read_bytes() for f in before}
    (api.library / "images/c2_front.jpg").write_bytes(b"old photograph")
    changed = tmp_path / "changed"
    assert scanner_reference.export(api.library, pilot, changed, pull_list_only=True)["review"] == 1
    with (changed / "review.csv").open() as f:
        problem, = csv.DictReader(f)
    assert problem["card_id"] == "c2" and problem["check_fields"] == "front"
    assert problem["front_match"] == "archived_original" and problem["back_match"] == "pilot"
    assert problem["library_player"] == problem["player"]
    assert "c2" not in (changed / "pull_list.csv").read_text()
    (api.library / "cards.csv").write_text("newer external csv")
    with pytest.raises(ValueError, match="CSV has changed"):
        scanner_reference.export(api.library, pilot, tmp_path / "stale", pull_list_only=True)
    assert not (tmp_path / "stale").exists()


def test_scanner_reference_matches_only_confirmed_frozen_copy(api, tmp_path):
    card = app.read_catalogue(api.library)[1][0]
    folder = pilot_folder(api, tmp_path, card)
    data = (folder / "pending.jsonl").read_bytes()

    def working(name):
        out = tmp_path / name
        scanner_reference.export(api.library, folder, out)
        with (out / "reference_grades.csv").open() as f:
            return next(csv.DictReader(f))

    initial = working("first")
    assert initial["second_scan_reference"] == "c1" and not initial["independent_grade"]
    assert (tmp_path / "first/excluded_captures.csv").read_text().splitlines() == ["card_id", "c0", "c1"]
    (api.library / "images/c1_front.jpg").write_bytes((api.library / "images/c0_front.jpg").read_bytes())
    assert not working("reused-face")["second_scan_reference"]
    result = specimens.record(api, returned(submit(api)))
    answer = working("verified")
    assert answer["independent_grade"] == "8" and answer["evaluation_status"] == "eligible"
    assert answer["specimen_id"] == result["specimen_id"]
    assert "ai_grade" not in answer
    (api.library / card["front_file"]).write_bytes(b"changed")
    changed = working("changed")
    assert changed["match_status"] == "check_scans" and not changed["independent_grade"]
    assert changed["check_fields"] == "front"
    assert data == (folder / "pending.jsonl").read_bytes()
    with pytest.raises(ValueError):
        working("pilot/output")
