"""A professional result stays in history when the displayed card no longer supports it."""

import csv
import hashlib
import io
import json
from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    backup,
    catalogue,
    dashboard,
    grading_center,
    prices,
    repairs,
    scanner_reference,
    specimens,
)
from test_repairs import AARON, ROSE, A, B, card, checked, options
from test_specimens import pilot_folder, returned, submit
from test_submission_evidence import exported, sample
from test_submission_evidence import saved as saved_queue


@pytest.fixture
def api(tmp_path, monkeypatch):
    library = tmp_path / "collection"
    for folder in ("images", "originals"):
        (library / folder / "box").mkdir(parents=True)
    items = []
    for n, cid in enumerate((A, B), 1):
        item = dict(card_id=cid, batch="box", position=n, scanned_at="2026-01-01", status="ok",
                    dpi="", load_id="same-upload", folder_originals="yes", scan_pairing="named")
        for i, side in enumerate(("front", "back"), 1):
            # Nearly identical copies of one printing with different corner wear.
            image = card(10 * i)
            image.paste((30, 50, 60), (10, 10, 12 + n * 4, 24))
            working = f"images/box/{cid}_{side}.jpg"
            source = f"originals/box/{cid}_source_{i}.jpg"
            image.save(library / working, quality=95)
            image.save(library / source, quality=97)
            item[side + "_file"] = working
            item[side + "_original"] = source
            item[side + "_crop_sha256"] = digest(library / working)
            item[side + "_input_sha256"] = digest(library / source)
        items.append(item)
    app.write_catalogue(library, [], items)
    with closing(app.CardApp(library, "", "")) as api:
        monkeypatch.setattr(api, "reader_state", lambda **kw: {"reachable": False})
        api.update_card(A, ROSE)
        yield api


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def row(api, cid=A):
    return next(r for r in app.read_catalogue(api.library)[1] if r["card_id"] == cid)


def view(api, cid=A):
    return next(r for r in api.state()["cards"] if r["card_id"] == cid)


def ledger(api):
    return catalogue.review_data(api.library, "SELECT * FROM grading_submissions ORDER BY rowid")


def result(api, cid=A):
    return specimens.record(api, returned(submit(api, cid), certificate="01234567" if cid == A else "02345678",
                                          grade="8" if cid == A else "6.5"))


def held(api, original, *, response=None):
    cid = original["card_id"]
    info = specimens.detail(api, cid)
    assert info["records"] == original["records"] and info["specimen_id"] == original["specimen_id"]
    assert info["capture_id"] == original["capture_id"]
    assert "PSA" in info["blocked"] and "history" in info["blocked"].lower()
    for item in (view(api, cid), response or api._card_result(row(api, cid), app.read_catalogue(api.library)[1])):
        assert item["grading_status"] == "conflict"
        assert item["grading_conflict"] == info["blocked"]
        assert item["review_summary"]["reason"] == info["blocked"]
        assert not item["location"]["title"].startswith(("PSA ", "At PSA"))
        assert original["records"][0]["certificate"] not in json.dumps(item)
        assert not item["submission_eligible"] and not item["worth_grading"]
    return info


@pytest.mark.parametrize("same_title", [False, True])
def test_verified_exchanges_keep_both_returns_with_their_own_copies(api, tmp_path, same_title):
    api.update_card(B, ROSE if same_title else AARON)
    if same_title:
        api.update_card(B, {"duplicate": "copy"})
    first, second = result(api), result(api, B)
    history, comparisons = ledger(api), grading_center.outcomes(api.library)
    assert first["specimen_id"] != second["specimen_id"]
    assert view(api)["location"]["title"].startswith("PSA 8 ·")
    assert view(api, B)["location"]["title"].startswith("PSA 6.5 ·")
    saved = row(api), row(api, B)
    changes = []
    for side in ("back", "front"):
        changes.append(repairs.apply(api, checked(api, options(api, side=side))))
        held(api, first)
        held(api, second)
    for before, after in zip(saved, (row(api, B), row(api)), strict=True):
        assert all(before[s + k] == after[s + k] for s in ("front", "back") for k in ("_crop_sha256", "_input_sha256"))
    if not same_title:
        changes.extend((api.update_card(A, AARON), api.update_card(B, ROSE)))
    with closing(app.CardApp(api.library, "", "")) as reopened:
        held(reopened, first)
        held(reopened, second)
        assert ledger(reopened) == history
    folder = tmp_path / "backup"
    folder.mkdir()
    backup.back_up(api.library, folder)
    with closing(app.CardApp(folder / api.library.name, "", "")) as restored:
        held(restored, first)
        held(restored, second)
        rows = app.read_catalogue(restored.library)[1]
        assert specimens.sent_in(restored.library, rows) == {A, B}
        assert not specimens.at_psa(restored.library, rows)
        assert grading_center.outcomes(restored.library) == comparisons
        for change in reversed(changes):
            activity.undo(restored, {"id": change["activity_id"]})
        assert ledger(restored) == history
        for record, title in ((first, "PSA 8 ·"), (second, "PSA 6.5 ·")):
            cid = record["card_id"]
            assert view(restored, cid)["location"]["title"].startswith(title)
            assert specimens.detail(restored, cid)["records"] == record["records"]


def test_source_only_replacement_cannot_reuse_an_exact_working_pair_or_reference(api, tmp_path):
    saved = result(api)
    frozen = ledger(api)
    pilot = pilot_folder(api, tmp_path, row(api))

    def reference(name):
        dest = tmp_path / name
        scanner_reference.export(api.library, pilot, dest)
        with (dest / "reference_grades.csv").open() as stream:
            return next(csv.DictReader(stream))

    assert reference("before")["certificate"] == "01234567"
    original = api.library / row(api)["front_original"]
    data = original.read_bytes()
    original.unlink()
    held(api, saved)
    original.write_bytes(data)
    assert view(api)["grading_status"] == "returned"
    # Replacing even the receipt along with the source must not bless an unchanged crop.
    original.write_bytes((api.library / row(api, B)["front_original"]).read_bytes() + b"new source")
    catalogue.upsert_card(api.library, {"card_id": A, "front_input_sha256": digest(original)})
    held(api, saved)
    # A new, unrelated original need not trigger the separate page reuse warning.
    card(93).save(original, quality=97)
    catalogue.upsert_card(api.library, {"card_id": A, "front_input_sha256": digest(original)})
    current = held(api, saved)
    with pytest.raises(app.ApiError, match="PSA"):
        submit(api, A)
    exported_row = reference("after")
    assert exported_row["evaluation_status"] == "check_evidence"
    assert not any(exported_row[k] for k in ("certificate", "independent_grade", "verified_date", "grade_source"))
    assert ledger(api) == frozen
    voided = specimens.record(api, returned(current, action="void"))
    assert voided["records"][0]["status"] == "voided" and voided["records"][0]["certificate"] == "01234567"
    assert not view(api)["grading_status"]


def test_legacy_return_and_same_surname_edit_do_not_supply_a_new_grade(api):
    saved = result(api)
    # Existing libraries have working hashes but no source field in the immutable snapshot.
    snapshot = json.loads(ledger(api)[0][4])
    snapshot.pop("sources", None)
    catalogue.commit_review(api.library, lambda db: db.execute(
        "UPDATE grading_submissions SET snapshot=?", (json.dumps(snapshot),)))
    assert view(api)["grading_status"] == "returned"
    changed = api.update_card(A, {"player": "OTHER ROSE", "triage": "submit"})
    assert row(api)["card_code"] == snapshot["card_code"]
    held(api, saved, response=changed)
    center = grading_center.update(api, dict(action="open", library_key=dashboard.source(api.library)["key"]))
    entry = next(x for x in center["items"] if x["card_id"] == A)
    assert entry["group"] == "hold" and "PSA" in entry["reason"]
    assert center["outcomes"]["comparisons"][0]["player"] == "PETE ROSE"
    queued, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
    assert "PSA" in queued["submission_note"]
    assert not any(queued[k] for k in ("scan_grade", "judged_grade", "judged_price", "est_net_gain"))
    activity.undo(api, {"id": changed["activity_id"]})
    assert view(api)["grading_status"] == "returned"


def test_only_verified_turns_preserve_a_return_even_through_a_holder(api):
    saved = result(api)
    frozen = ledger(api)
    api.update_card(A, {"price_ungraded": "19.50", "note": "Rechecked", "protection": "manual"})
    for side, degrees in (("front", 90), ("front", 180), ("back", 270)):
        change = api.rotate_card(A, side, degrees)
        assert change["location"]["title"].startswith("PSA 8 ·")
        assert "01234567" in view(api)["review_summary"]["reason"]
    # An unchanged source, a kept pre-turn file and even an updated crop receipt are insufficient.
    path = api.library / row(api)["front_file"]
    path.write_bytes((api.library / row(api, B)["front_file"]).read_bytes())
    catalogue.upsert_card(api.library, {"card_id": A, "front_crop_sha256": digest(path)})
    held(api, saved)
    assert ledger(api) == frozen


def test_pending_return_still_requires_the_exact_submitted_pair(api):
    submitted = submit(api, A)
    frozen = ledger(api)
    assert not view(api)["grading_conflict"]
    change = api.rotate_card(A, "back", 90)
    present = view(api)
    assert present["grading_status"] == "submitted"
    assert present["grading_conflict"] == specimens.PENDING_CONFLICT
    assert present["location"]["title"].startswith("At PSA · Check PSA history")
    assert present["grade_review"]["ai_paused"] and not present["grading_gain"]
    assert not present["submission_eligible"] and present["triage"] != "submit"
    assert A in specimens.at_psa(api.library, app.read_catalogue(api.library)[1])
    assert ledger(api) == frozen
    with pytest.raises(app.ApiError, match="changed"):
        specimens.record(api, returned(submitted))
    with pytest.raises(app.ApiError, match="original submission"):
        specimens.record(api, returned(specimens.detail(api, A)))
    activity.undo(api, {"id": change["activity_id"]})
    original = api.library / row(api)["back_original"]
    data = original.read_bytes()
    original.write_bytes(data + b"changed source")
    catalogue.upsert_card(api.library, {"card_id": A, "back_input_sha256": digest(original)})
    with pytest.raises(app.ApiError, match="original submission"):
        specimens.record(api, returned(specimens.detail(api, A)))
    assert view(api)["grading_status"] == "submitted"
    assert view(api)["grading_conflict"] == specimens.PENDING_CONFLICT
    assert ledger(api) == frozen
    original.write_bytes(data)
    catalogue.upsert_card(api.library, {"card_id": A, "back_input_sha256": digest(original)})
    assert not view(api)["grading_conflict"] and ledger(api) == frozen
    assert specimens.record(api, returned(specimens.detail(api, A)))["records"][0]["status"] == "returned"


def test_conflicting_returns_on_later_linked_scans_do_not_select_one_certificate(api):
    api.update_card(B, ROSE)
    api.update_card(B, {"duplicate": "copy"})
    first, second = result(api), result(api, B)
    frozen = ledger(api)
    # Opening a catalogue with a later confirmed link must not prefer either copy's certificate.
    catalogue.upsert_card(api.library, {"card_id": B, "same_as": A, "duplicate": "rescan"})
    for record in (first, second):
        cid = record["card_id"]
        assert view(api, cid)["grading_status"] == "conflict"
        assert "Linked" in specimens.detail(api, cid)["blocked"]
        assert specimens.detail(api, cid)["records"] == record["records"]
    catalogue.upsert_card(api.library, {"card_id": B, "duplicate": "copy"})
    assert "01234567" in view(api)["review_summary"]["reason"]
    assert "02345678" in view(api, B)["review_summary"]["reason"]
    assert ledger(api) == frozen


def test_confirmed_rescan_is_checked_against_the_submitted_capture(api):
    api.update_card(B, ROSE)
    api.update_card(B, {"duplicate": "copy"})
    before = result(api, B)
    catalogue.upsert_card(api.library, {"card_id": B, "same_as": A, "duplicate": "rescan"})
    assert "02345678" in view(api)["review_summary"]["reason"]
    path = api.library / row(api, B)["back_file"]
    image = path.read_bytes()
    path.write_bytes((api.library / row(api)["back_file"]).read_bytes())
    catalogue.upsert_card(api.library, {"card_id": B, "back_crop_sha256": digest(path)})
    assert view(api)["grading_status"] == view(api, B)["grading_status"] == "conflict"
    assert specimens.detail(api, B)["records"] == before["records"]
    path.write_bytes(image)
    catalogue.upsert_card(api.library, {"card_id": B, "back_crop_sha256": digest(path)})
    assert view(api)["grading_status"] == view(api, B)["grading_status"] == "returned"
    # A qualification on a linked printing must not be lost by a surname-only match.
    catalogue.upsert_card(api.library, {"card_id": A, "player": "PETE ROSE [GOLD]"})
    assert view(api)["grading_status"] == "conflict"


def test_manually_requeued_return_cannot_supply_a_projected_gain_after_an_identity_change(tmp_path):
    with saved_queue(tmp_path, [sample("1", price_product=prices.BY_HAND)]) as api:
        result(api, "1")
        api.update_card("1", {"triage": "submit"})
        assert exported(api)[0]["est_net_gain"] == "115.00"
        changed = api.update_card("1", {"player": "OTHER PLAYER"})
        assert changed["grading_status"] == "conflict" and not changed["grading_gain"]
        assert changed["ladder"] and all(not rung["mark"] and not rung["net"] for rung in changed["ladder"])
        assert changed["ai_ev"] is None and changed["price_psa8"] == "150.00"
        assert api.state()["submission"]["net"] == "-25.00"
        entry, = exported(api)
        assert not entry["est_net_gain"] and not entry["judged_grade"] and "PSA" in entry["submission_note"]
        assert row(api, "1")["own_grade"] == "8"
        activity.undo(api, {"id": changed["activity_id"]})
        assert exported(api)[0]["est_net_gain"] == "115.00"


def test_photo_file_loss_invalidates_the_revision_used_by_polling_clients(tmp_path):
    with saved_queue(tmp_path, [sample("1", capture_source="photo", protection="manual", dpi="")]) as api:
        result(api, "1")
        assert view(api, "1")["grading_status"] == "returned"
        before = api.library_revision()
        (api.library / row(api, "1")["back_file"]).unlink()
        assert api.library_revision() != before
        assert view(api, "1")["grading_status"] == "conflict"


@pytest.mark.parametrize("undo_earlier_exchange", [False, True])
def test_legacy_identical_crops_are_no_substitute_for_exchanged_source_pages(api, undo_earlier_exchange):
    api.update_card(B, AARON)
    # Distinct untrimmed originals can produce byte-identical working crops.
    first = row(api)
    other = api.library / row(api, B)["back_file"]
    other.write_bytes((api.library / first["back_file"]).read_bytes())
    catalogue.upsert_card(api.library, {"card_id": B, "back_crop_sha256": digest(other)})
    if undo_earlier_exchange:
        exchange = repairs.apply(api, checked(api, options(api)))
        first = row(api)
    before = result(api)
    snapshot = json.loads(ledger(api)[0][4])
    snapshot.pop("sources", None)
    catalogue.commit_review(api.library, lambda db: db.execute(
        "UPDATE grading_submissions SET snapshot=?", (json.dumps(snapshot),)))
    assert view(api)["grading_status"] == "returned"
    if undo_earlier_exchange:
        activity.undo(api, {"id": exchange["activity_id"]})
    else:
        exchange = repairs.apply(api, checked(api, options(api)))
    assert row(api)["back_input_sha256"] != first["back_input_sha256"]
    assert specimens.face_hashes(api.library, row(api)) == snapshot["hashes"]
    held(api, before)
    if undo_earlier_exchange:
        repairs.apply(api, checked(api, options(api)))
    else:
        activity.undo(api, {"id": exchange["activity_id"]})
    assert view(api)["grading_status"] == "returned"


@pytest.mark.parametrize("replacement", [False, True])
def test_turn_exception_does_not_include_swaps_or_verified_retakes(api, replacement):
    before = result(api)
    if replacement:
        change = repairs.apply(api, checked(api, options(api, other=None, side="front")))
    else:
        change = api.swap_card(A)
    held(api, before)
    activity.undo(api, {"id": change["activity_id"]})
    assert "01234567" in view(api)["review_summary"]["reason"]


@pytest.mark.parametrize("field", ["front_file", "back_original"])
def test_changing_a_face_during_return_rolls_back_both_record_and_activity(api, monkeypatch, field):
    pending = submit(api, A)
    path = api.library / row(api)[field]
    history = ledger(api), activity.history(api.library)
    record_event = activity.grading_event

    def interrupt(*args):
        record_event(*args)
        path.write_bytes(b"changed while recording the return")

    monkeypatch.setattr(activity, "grading_event", interrupt)
    with pytest.raises(app.ApiError, match="changed"):
        specimens.record(api, returned(pending))
    assert (ledger(api), activity.history(api.library)) == history
    assert view(api)["grading_status"] == "submitted"
