"""Older local Mac checks are observational unless the operator requests a reversible dispute hold."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    audit_review,
    catalogue,
    identity_review,
    match_evidence,
    page_identity,
    pricedb,
    prices,
    reader_audit,
)
from card_grading.app_settings import ApiError
from test_reader_audit import NUMBER, jpeg, reply
from test_reader_audit import card as card


@pytest.fixture
def saved(card):
    root, row, helper, log, responses = card
    row.update(scan_grade="8", corners_seen="3", condition_note="Wear on the lower left corner.",
               triage="submit", price_product="1981 Topps #320 Pete Rose")
    (root / pricedb.CHECKLIST_FILE).write_text("year,brand,card_number,player\n1981,Topps,320,Pete Rose\n")
    assert pricedb.ensure_synced(root)
    app.write_catalogue(root, [], [row])
    return root, app.read_catalogue(root)[1][0], helper, log, responses


def history(root):
    return catalogue.review_data(root, "SELECT id, title FROM activity ORDER BY seq")


def test_preview_hold_reopen_repeat_and_undo(saved, monkeypatch):
    root, original, helper, log, responses = saved
    before = history(root)
    stamps = {p: p.read_bytes() for p in root.rglob("*.jpg")}
    revision = catalogue.revision(root)
    responses.extend([reply(verified_number="321")] * 2)
    preview = audit_review.run(root, helper, batch="box")
    assert preview["counts"] == {"disputed": 1} and not preview["activity_id"]
    assert not preview["results"][0]["flagged"]
    assert catalogue.revision(root) == revision and history(root) == before
    result = audit_review.run(root, helper, card_ids=["test"], flag_disputes=True)
    assert result["results"] == [dict(card_id="test", status="disputed", reason="number_conflict", flagged=True)]
    event = result["activity_id"]
    assert history(root) == [*before, (event, "Flagged conflicting Mac readings")]
    service = app.CardApp(root)
    monkeypatch.setattr(service, "reader_state", lambda **kw: dict(reachable=False))
    monkeypatch.setattr(service, "grader_state", lambda **kw: dict(reachable=False))
    _, rows = app.read_catalogue(root)
    row, = rows
    assert row == original | {"read_warning": NUMBER, "price_binding": "review"}
    assert match_evidence.pair_hold(row) == NUMBER and prices.unconfirmed_price(row)
    assert identity_review.needs_pair_check(root, row)
    shown = service._card_result(row, rows)
    assert not shown["price_ungraded"] and not shown["scan_grade"] and shown["grade_review"]["ai_paused"]
    assert audit_review.run(root, helper, flag_disputes=True)["counts"] == {"excluded": 1}
    assert history(root) == [*before, (event, "Flagged conflicting Mac readings")] and len(log) == 4
    activity.undo(service, {"id": event})
    restored, = app.read_catalogue(root)[1]
    # Adding the first warning creates an optional CSV column. Undo leaves its cell blank.
    assert "read_warning" not in original and restored == original | {"read_warning": ""}
    assert activity.version(restored) == activity.version(original)
    assert {p: p.read_bytes() for p in root.rglob("*.jpg")} == stamps


@pytest.mark.parametrize("answer,status", [
    (reply(), "supported"), (reply(sure=False), "unresolved"), (("unreadable", None), "unresolved"),
])
def test_support_or_uncertainty_changes_nothing(saved, answer, status):
    root, row, helper, _, responses = saved
    responses.append(answer)
    result = audit_review.run(root, helper, flag_disputes=True)
    assert result["counts"] == {status: 1} and not result["activity_id"]
    assert app.read_catalogue(root)[1] == [row] and not history(root)


@pytest.mark.parametrize("change", [
    dict(price_product=prices.BY_HAND), dict(read_by="hand"), dict(read_by="iPhone"), dict(protection="manual"),
    dict(read_media_sha256="earlier"), dict(read_warning=match_evidence.PAIR_DISPUTED),
    dict(read_warning="Check against the set."), dict(duplicate="rescan"), dict(second_look="review"),
    dict(capture_checks='[{"code":"pair"}]'),
])
def test_existing_holds_and_owner_decisions_never_reach_vision(saved, change):
    root, row, helper, log, _ = saved
    app.write_catalogue(root, [], [row | change])
    result = audit_review.run(root, helper, flag_disputes=True)
    assert result["counts"] == {"excluded": 1} and not result["activity_id"]
    assert not log and not history(root)


def test_cli_rejects_unknown_selections_without_work(saved, capsys):
    root, _, helper, log, _ = saved
    args = ["--library", str(root), "--mac-reader", str(helper)]
    for extra in (["--card-id", "absent"], ["--batch", "wrong"], ["--card-id", "test", "--card-id", "test"],
                  ["--batch", "box", "--card-id", "test"], ["--flag"], ["--batch", ""]):
        with pytest.raises(SystemExit) as stopped:
            audit_review.main([*args, *extra])
        assert stopped.value.code == 2
    assert not log
    audit_review.main(args)
    report = json.loads(capsys.readouterr().out)
    assert report["counts"] == {"supported": 1} and not report["activity_id"]


def test_selection_with_existing_draft_or_target_is_untouched(saved):
    root, row, helper, log, _ = saved
    pending = row | dict(card_id="new", second_look="review", rescan_target="test", rescan_stamp=row["scanned_at"])
    linked = row | dict(card_id="another")
    other = row | dict(card_id="joined", duplicate="rescan", same_as="another")
    draft = row | dict(card_id="draft")
    sent = row | dict(card_id="sent")
    app.write_catalogue(root, [], [row, pending, linked, other, draft, sent])
    with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db, db:
        db.execute("INSERT INTO identity_reviews VALUES ('draft','{}')")
        db.execute("INSERT INTO capture_identities VALUES ('sent','yesterday','cap','specimen')")
        db.execute("INSERT INTO grading_submissions VALUES ('submission','specimen','cap','today','{}',NULL,NULL,NULL)")
    assert audit_review.run(root, helper, flag_disputes=True)["counts"] == {"excluded": 6}
    assert not log and not history(root)


@pytest.mark.parametrize("conflict", ["media", "guide", "identity", "executable", "mirror"])
@pytest.mark.usefixtures("csv_mirror")
def test_inflight_changes_cannot_apply_an_obsolete_flag(saved, conflict):
    root, row, helper, _, responses = saved

    def change():
        if conflict == "media":
            (root / row["back_file"]).write_bytes(jpeg("green"))
        elif conflict == "guide":
            (root / pricedb.CHECKLIST_FILE).write_text("edited")
        elif conflict == "identity":
            app.write_catalogue(root, [], [row | {"player": "CHANGED"}])
        elif conflict == "mirror":
            (root / catalogue.CATALOGUE_FILE).write_text("edited")
        else:
            helper.write_bytes(b"replacement")
        return reply(verified_number="321")

    responses.append(change)
    if conflict == "media":
        assert audit_review.run(root, helper, flag_disputes=True)["counts"] == {"unresolved": 1}
    else:
        with pytest.raises(ApiError):
            audit_review.run(root, helper, flag_disputes=True)
    assert not history(root)


@pytest.mark.parametrize("damage", ["images", "guide", "mirror", "helper"])
@pytest.mark.usefixtures("csv_mirror")
def test_transaction_time_evidence_changes_rollback_the_whole_event(saved, monkeypatch, damage):
    root, row, helper, _, responses = saved
    responses.append(reply(verified_number="321"))
    before = catalogue.revision(root)
    store = activity._event

    def event(*args, **kwargs):
        store(*args, **kwargs)
        path = {"images": root / row["back_file"], "guide": root / pricedb.CHECKLIST_FILE,
                "mirror": root / catalogue.CATALOGUE_FILE, "helper": helper}[damage]
        path.write_bytes(b"edited")

    monkeypatch.setattr(activity, "_event", event)
    with pytest.raises(ApiError):
        audit_review.run(root, helper, flag_disputes=True)
    assert not history(root) and catalogue.revision(root) == before
    with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db:
        assert json.loads(db.execute("SELECT data_json FROM cards").fetchone()[0]) == row


def test_no_warning_from_an_unbound_unsupported_or_unknown_result():
    for status, why, key in (("disputed", "number_conflict", ""), ("supported", "number_conflict", "a"),
                             ("disputed", "unknown", "a")):
        assert not reader_audit.warning(reader_audit.Finding("s", status, why, key))


def _selection(root, row, *, shared=False):
    cards = [row]
    for cid, color, reverse in [("two", "orange", "black"), ("three", "purple", "white"), ("four", "lime", "pink")]:
        image = "images/box/" + cid + ".jpg"
        (root / image).write_bytes(jpeg(color))
        # The mixed audit needs four independent pairs. Also exercise the original
        # shared-back fixture below, where none of the four is eligible for Vision.
        back = row["back_file"]
        if not shared:
            back = "images/box/" + cid + "-back.jpg"
            (root / back).write_bytes(jpeg(reverse))
        cards.append(row | dict(card_id=cid, front_file=image, back_file=back, price_product="", price_ungraded=""))
    app.write_catalogue(root, [], cards)
    return cards


@pytest.mark.parametrize("only", [(), ("test",)])
def test_shared_back_excludes_all_owners_even_outside_the_selection(saved, only):
    root, row, helper, log, responses = saved
    prior = _selection(root, row, shared=True)
    responses.extend([reply(verified_number="321"), reply(), reply(sure=False), reply(position="Kicker")])
    before = catalogue.revision(root)
    result = audit_review.run(root, helper, card_ids=only, flag_disputes=True)
    assert result["counts"] == {"excluded": len(only) or 4}
    assert not result["activity_id"] and not log and not history(root)
    assert app.read_catalogue(root)[1] == prior and catalogue.revision(root) == before
    assert prices.price_issues(root, prior) == {"test": prices.PAIR_QUOTE}


@pytest.mark.parametrize("when", ["before", "during", "commit"])
def test_shared_alias_on_another_row_cannot_justify_a_warning(saved, monkeypatch, when):
    root, row, helper, log, responses = saved
    prior = _selection(root, row)
    before = catalogue.revision(root)

    def collide():
        other = root / prior[-1]["front_file"]
        other.unlink()
        other.hardlink_to(root / row["back_file"])
        return reply(verified_number="321")

    if when == "before":
        collide()
    if when == "commit":
        store = activity._event

        def event(*args, **kwargs):
            store(*args, **kwargs)
            collide()

        monkeypatch.setattr(activity, "_event", event)
    responses.append(collide if when == "during" else reply(verified_number="321"))

    def check():
        return audit_review.run(root, helper, card_ids=("test",), flag_disputes=True)

    if when == "before":
        assert check()["counts"] == {"excluded": 1} and not log
    else:
        with pytest.raises(ApiError, match="changed"):
            check()
    assert app.read_catalogue(root)[1] == prior
    assert not history(root) and catalogue.revision(root) == before


def test_mixed_batch_changes_only_the_two_conflicting_records_and_undoes_as_one(saved):
    root, row, helper, _, responses = saved
    prior = _selection(root, row)
    responses.extend([reply(verified_number="321"), reply(), reply(sure=False), reply(position="Kicker")])
    result = audit_review.run(root, helper, batch="box", flag_disputes=True)
    assert result["counts"] == {"disputed": 2, "supported": 1, "unresolved": 1}
    assert [item["card_id"] for item in result["results"] if item["flagged"]] == ["test", "four"]
    assert len(history(root)) == 1
    rows = app.read_catalogue(root)[1]
    assert rows[0] == prior[0] | {"read_warning": NUMBER, "price_binding": "review"}
    assert rows[3] == prior[3] | {"read_warning": match_evidence.SPORT_CONFLICT}
    assert rows[1:3] == [r | {"read_warning": ""} for r in prior[1:3]]
    activity.undo(app.CardApp(root), {"id": result["activity_id"]})
    assert app.read_catalogue(root)[1] == [r | {"read_warning": ""} for r in prior]


@pytest.mark.parametrize("failure", ["helper", "stale"])
def test_later_failure_never_partially_flags_an_earlier_row(saved, failure):
    root, row, helper, _, responses = saved
    prior = _selection(root, row)

    def fail_late():
        if failure == "helper":
            raise ApiError("local reader stopped")
        (root / row["front_file"]).write_bytes(jpeg("grey"))
        return reply()

    responses.extend([reply(verified_number="321"), reply(), reply(), fail_late])
    with pytest.raises(ApiError):
        audit_review.run(root, helper, flag_disputes=True)
    assert app.read_catalogue(root)[1] == prior and not history(root)


@pytest.mark.parametrize("which", ["catalogue", "guide", "missing", "import", "images"])
@pytest.mark.usefixtures("csv_mirror")
def test_unreconciled_library_is_never_automatically_imported_or_recovered(saved, which):
    root, _, helper, log, _ = saved
    if which == "catalogue":
        (root / catalogue.CATALOGUE_FILE).write_text("pending manual edits")
    elif which == "guide":
        (root / pricedb.CHECKLIST_FILE).write_text("another guide")
    elif which == "missing":
        (root / pricedb.DB_FILE).unlink()
    else:
        with closing(sqlite3.connect(root / catalogue.CATALOGUE_DB_FILE)) as db, db:
            if which == "import":
                db.execute("INSERT INTO import_publications VALUES ('pending','{}')")
            else:
                db.execute("INSERT INTO image_recovery VALUES (1,'{}')")
    before = {p: p.read_bytes() for p in root.glob("*.csv")}
    revision = catalogue.revision(root)
    with pytest.raises(ApiError):
        audit_review.run(root, helper, flag_disputes=True)
    assert not log and not history(root) and catalogue.revision(root) == revision
    assert {p: p.read_bytes() for p in root.glob("*.csv")} == before
    if which == "missing":
        assert not (root / pricedb.DB_FILE).exists()


def _source_pair(root, row, *, same_path=False, pending=False):
    rows = []
    originals = root / "originals/box"
    originals.mkdir(parents=True, exist_ok=True)
    for index, back in enumerate(("blue", "green"), 1):
        cid = f"box-{index:04d}"
        item = row | dict(card_id=cid, folder_originals="yes", scan_pairing="named", capture_source="photo")
        for number, (side, color) in enumerate((("front", "red"), ("back", back)), 1):
            working = root / f"images/box/{cid}_{side}.jpg"
            owner = "box-0001" if same_path and side == "front" else cid
            source = originals / f"{owner}_source_{number}.jpg"
            raw = jpeg(color)
            # The second front is an independent path with the same raster.
            if pending and side == "front" and index == 2:
                raw += b"second wrapper"
            crop = jpeg("orange") if pending and side == "front" and index == 2 else raw
            working.write_bytes(crop)
            source.write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            item.update({side + "_file": str(working.relative_to(root)),
                         side + "_original": str(source.relative_to(root)),
                         side + "_crop_sha256": hashlib.sha256(crop).hexdigest(), side + "_input_sha256": digest})
        rows.append(item)
    app.write_catalogue(root, [], rows)
    return app.read_catalogue(root)[1]


@pytest.mark.parametrize("same_path", [True, False])
@pytest.mark.parametrize("flag", [True, False])
def test_archived_face_with_different_partners_never_reaches_reader(saved, same_path, flag):
    root, row, helper, log, responses = saved
    prior = _source_pair(root, row, same_path=same_path)
    assert page_identity.disputed(root, prior) == {"box-0001", "box-0002"}
    before = catalogue.revision(root)
    responses.append(reply(verified_number="321"))
    result = audit_review.run(root, helper, card_ids=("box-0001",), flag_disputes=flag)
    assert result["counts"] == {"excluded": 1}
    assert not log and not result["activity_id"] and not history(root)
    assert app.read_catalogue(root)[1] == prior and catalogue.revision(root) == before


@pytest.mark.parametrize("when", ["during", "commit"])
def test_archived_face_recognized_mid_audit_prevents_flag(saved, monkeypatch, when):
    root, row, helper, log, responses = saved
    prior = _source_pair(root, row, pending=True)
    second = root / prior[1]["front_original"]
    raw = second.read_bytes()
    second.unlink()
    assert "box-0001" not in page_identity.disputed(root, prior)
    before = catalogue.revision(root)

    def restore():
        second.write_bytes(raw)
        return reply(verified_number="321")

    if when == "commit":
        add = activity._event

        def event(*args, **kwargs):
            add(*args, **kwargs)
            restore()

        monkeypatch.setattr(activity, "_event", event)
    responses.append(restore if when == "during" else reply(verified_number="321"))
    with pytest.raises(ApiError, match="changed"):
        audit_review.run(root, helper, card_ids=("box-0001",), flag_disputes=True)
    assert log == ["open", (prior[0]["front_crop_sha256"], prior[0]["back_crop_sha256"])]
    assert page_identity.disputed(root, prior) == {"box-0001", "box-0002"}
    assert not history(root) and app.read_catalogue(root)[1] == prior and catalogue.revision(root) == before


def test_inherited_set_preview_never_opens_live_checklist_for_writing(saved, monkeypatch):
    root, row, helper, log, responses = saved
    app.write_catalogue(root, [], [row | {"inherited_set": "1981|TOPPS"}])
    prior = app.read_catalogue(root)
    connect = pricedb._connect

    def disposable_only(library, *args, **kwargs):
        assert library.resolve() != root.resolve()
        return connect(library, *args, **kwargs)

    responses.append(reply())
    with monkeypatch.context() as readonly:
        readonly.setattr(pricedb, "_connect", disposable_only)
        result = audit_review.run(root, helper)
    assert result["counts"] == {"supported": 1}
    assert not history(root) and app.read_catalogue(root) == prior


def test_restored_retired_photo_at_commit_rolls_back_mac_flag(saved, monkeypatch):
    root, row, helper, log, responses = saved
    rows = _source_pair(root, row, pending=True)
    other = rows[1]
    old = other["front_original"]
    retired = root / old
    raw = retired.read_bytes()
    retired.unlink()
    new = "originals/box/box-0002_source_3.jpg"
    replaced = (root / other["front_file"]).read_bytes()
    (root / new).write_bytes(replaced)
    changed = hashlib.sha256(replaced).hexdigest()
    payload = {
        "cards": {"box-0002": {"values": {
            "front_original": [old, new], "front_input_sha256": [other["front_input_sha256"], changed],
        }}},
        "originals": {other["front_file"]: ""}, "images": {other["front_file"]: changed},
    }
    other.update(front_original=new, front_input_sha256=changed)
    app.write_catalogue(root, [], rows)
    catalogue.commit_review(root, lambda db: activity._event(
        db, "old-repair", "repair", "Replaced front scan", ["box-0002"], "box-0002", "Pete Rose", payload))
    prior, before = app.read_catalogue(root), history(root)
    assert not page_identity.disputed(root, prior[1])
    version = catalogue.revision(root)
    add = activity._event

    def restore_after_record(*args, **kwargs):
        add(*args, **kwargs)
        retired.write_bytes(raw)

    monkeypatch.setattr(activity, "_event", restore_after_record)
    responses.append(reply(verified_number="321"))
    with pytest.raises(ApiError, match="changed"):
        audit_review.run(root, helper, card_ids=("box-0001",), flag_disputes=True)
    assert page_identity.disputed(root, prior[1]) == {"box-0001"}
    assert app.read_catalogue(root) == prior and history(root) == before and catalogue.revision(root) == version
    retired.unlink()
    assert not page_identity.disputed(root, prior[1])
    retired.write_bytes(raw)
    assert page_identity.disputed(root, prior[1]) == {"box-0001"}


def test_ownership_snapshot_does_not_open_a_writable_catalogue(saved, monkeypatch):
    root, row, helper, log, responses = saved
    prior = _source_pair(root, row)

    def no_writer(*args, **kwargs):
        pytest.fail("An audit must not migrate or repair history to inspect original pages")

    with monkeypatch.context() as readonly:
        readonly.setattr(catalogue, "_connect", no_writer)
        result = audit_review.run(root, helper)
    assert result["counts"] == {"excluded": 2} and not log
    assert app.read_catalogue(root)[1] == prior and not history(root)
