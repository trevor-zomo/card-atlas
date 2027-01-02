"""Only the scans selected in a verified preview are exchanged, even across clients."""

import base64
import json
import threading

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from card_grading import (
    acquisition_positions,
    activity,
    app,
    capture,
    catalogue,
    duplicates,
    identify,
    identity_drafts,
    identity_review,
    offline,
    prices,
    repairs,
    sets,
)
from card_grading import capture_quality as quality

A, B, C, D = (f"box-{i:04d}" for i in range(1, 5))
ROSE = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
AARON = ROSE | dict(card_number="1", player="HANK AARON")


def card(seed):
    picture = Image.new("RGB", (400, 560), (245, 242, 229))
    data = np.random.default_rng(seed).integers(15, 215, size=(18, 14, 3), dtype=np.uint8)
    picture.paste(Image.fromarray(data).resize((320, 480), Image.Resampling.NEAREST), (40, 40))
    return picture


def encoded(image):
    return base64.b64encode(quality.jpeg(image)).decode()


@pytest.fixture
def library(tmp_path, monkeypatch):
    def refuse(*a, **kw):
        pytest.fail("scanner called")

    monkeypatch.setattr(capture, "scan_pages", refuse)
    monkeypatch.setattr(capture, "list_scanners", refuse)
    monkeypatch.setattr(capture, "find_scanner", refuse)
    root = tmp_path / "library"
    (root / "images/box").mkdir(parents=True)
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    rows = []
    for n, cid in enumerate((A, B, C, D), 1):
        row = dict(card_id=cid, status="ok", own_grade="8", value="8.50", batch="box", position=n,
                   scanned_at="today" if cid != D else "yesterday", ai_grade="9.0",
                   price_ungraded="1.99", price_product="old guide", note="front: signed")
        for i, s in enumerate(quality.SIDES):
            path = f"images/box/{cid}_{s}.jpg"
            card(n + 10 * i).save(root / path, quality=95)
            row[s + "_file"] = path
        rows.append(row)
    duplicates.mark_look_alikes(root, rows)
    rows[2].update(ROSE, read_by="hand", price_product=prices.BY_HAND, card_code="1975-TOPPS-320-ROSE")
    app.write_catalogue(root, [], rows)
    app.save_settings(root, {"auto": False, "notify": False})
    api = app.CardApp(root)
    api._go_on = lambda: None
    api.reader_state = lambda **kw: {"reachable": False}
    api.grader_state = lambda **kw: {"reachable": False}
    monkeypatch.setattr(app, "measured_row", lambda *a: dict(centering_worst="52", condition_grade="7",
                                                            corners_seen="4", back_corners_seen="4"))
    for cid, front, back in ((A, ROSE, AARON), (B, AARON, ROSE)):
        reading = front | {"evidence": dict(front=front["player"], back=back["player"], number=back["card_number"])}
        identity_review.decide(api, dict(action="stage", card_id=cid, reading=reading,
                                          version=identity_review.detail(api, cid)["version"]))
    return api


def rows(api):
    return {r["card_id"]: activity._sparse(r) for r in app.read_catalogue(api.library)[1]}


def pics(api):
    return {p.name: p.read_bytes() for p in (api.library / "images").rglob("*.jpg")}


def options(api, cid=A, other=B, side="back"):
    detail = repairs.detail(api, cid)
    request = dict(card_id=cid, version=detail["card"]["version"], side=side)
    if other:
        request.update(other_id=other, other_version=repairs.detail(api, other)["card"]["version"])
    else:
        request.update(photo=encoded(card(128)))
    return request


def checked(api, data):
    result = repairs.preview(api, data)
    assert result["checks"]
    return data | {"preview": result["preview"], "verified": True}


@pytest.mark.usefixtures("csv_mirror")
def test_load_neighbors_and_read_only_preview(library):
    api = library
    before = api.library / "cards.csv"
    content = before.read_bytes()
    detail = repairs.detail(api, B)
    assert detail["card"]["place"] == 2 and detail["card"]["total"] == 3
    assert detail["card"]["front_name"] == "HANK AARON" and detail["card"]["back_name"] == "PETE ROSE"
    assert [r["card_id"] for r in detail["neighbors"]] == [A, C]
    repairs_list = api.state()["scan_repairs"]
    assert [item["card_id"] for item in repairs_list[:2] if item["kind"] == "pair"] == [A, B]
    assert "Front name matches #1" in repairs_list[1]["reason"]
    assert "Back name and number match #320" in detail["issues"][0]["advice"]
    for data in (options(api, B, B), options(api, A, D), options(api) | {"side": "top"},
                 options(api) | {"other_id": "../oops"}, options(api) | {"photo": encoded(card(6))}):
        with pytest.raises(app.ApiError):
            repairs.preview(api, data)
    assert content == before.read_bytes()


def test_two_exact_checklist_entries_come_before_unreliable_text_without_hiding_it(library):
    api = library
    raw = ROSE | {"evidence": {"front": "PETE ROSE", "back": "TEAM RECORDS", "number": "320"}}
    identity_review.decide(api, dict(action="stage", card_id=A, reading=raw,
                                    version=identity_review.detail(api, A)["version"]))
    before = rows(api), pics(api)
    state = api.state()
    pairs = [i for i in state["scan_repairs"] if i["kind"] == "pair"]
    assert [item["card_id"] for item in pairs] == [B, A]
    assert pairs[1]["reason"] == "Check both sides"
    assert next(i for i in state["home"]["tasks"] if i["kind"] == "pairs") == dict(kind="pairs", count=2, card_id=B)
    assert identity_review.detail(api, B)["warning"] == pairs[0]["reason"]
    assert identity_review.detail(api, A)["check_pair"]
    evidence = ROSE | dict(read_front="PETE ROSE", read_back="HANK AARON", read_number="1")
    assert "1975 Topps" in identity_review.checklist_conflict(api.guide, evidence)
    for replacement in [dict(year="1976"), dict(read_number="320"), dict(read_front="PETE"),
                        dict(read_front="HANK AARON"), dict(brand="")]:
        assert not identity_review.checklist_conflict(api.guide, evidence | replacement)
    assert (rows(api), pics(api)) == before


def test_exchanging_backs_reads_both_and_restores_drafts_and_original_bytes(library, monkeypatch):
    api = library
    original, images, drafts = rows(api), pics(api), identity_drafts.records(api.library)
    measured, read = [], []

    def measure(root, row):
        measured.append(row["card_id"])
        return dict(centering_worst="52", corners_seen="4", back_corners_seen="4", condition_grade="7")

    def reader(row, root, url, model, back_rotation, turn_images, found):
        cid = row["card_id"]
        assert (root / row["back_file"]).read_bytes() == images[(B if cid == A else A) + "_back.jpg"]
        assert (root / row["front_file"]).read_bytes() == images[cid + "_front.jpg"]
        assert not turn_images
        read.append(cid)
        name = ROSE if cid == A else AARON
        return name | dict(read_front=name["player"], read_back=name["player"], read_number=name["card_number"]), 0, ""

    monkeypatch.setattr(app, "measured_row", measure)
    monkeypatch.setattr(identify, "_identify_row", reader)
    api.reader_state = lambda **kw: {"reachable": True}
    data = checked(api, options(api))
    assert pics(api) == images
    result = repairs.apply(api, data)
    assert measured == read == result["card_ids"] == [A, B]
    assert result["image_revisions"] == {cid: rows(api)[cid]["image_revision"] for cid in (A, B)}
    assert all(result["image_revisions"].values()) and len(set(result["image_revisions"].values())) == 2
    assert not result["needs_read"]
    assert all(identity_review.detail(api, k)["status"] == "suggested" for k in (A, B))
    assert pics(api)[A + "_back.jpg"] == images[B + "_back.jpg"]
    for cid in (A, B):
        current = rows(api)[cid]
        assert current["own_grade"] == "8" and current["note"] == "front: signed"
        assert "ai_grade" not in current and "price_ungraded" not in current and "card_code" not in current
        assert current["centering_worst"] == "52" and current["corners_seen"] == "4"
    assert (api.library / f"originals/box/{A}_back.jpg").read_bytes() == images[A + "_back.jpg"]
    activity.undo(app.CardApp(api.library), {"id": result["activity_id"]})
    assert pics(api) == images and rows(api) == original and identity_drafts.records(api.library) == drafts


@pytest.mark.parametrize("change", ["photo", "unverified", "other", "side", "version", "review", "during_read"])
def test_save_must_match_the_verified_display(library, change, monkeypatch):
    api = library
    before = pics(api)
    data = checked(api, options(api, other=None if change == "photo" else B))
    if change == "photo":
        data["photo"] = encoded(card(109))
    elif change == "unverified":
        data["verified"] = "true"
    elif change == "side":
        data["side"] = "front"
    elif change == "other":
        api.update_card(B, {"note": "from Mac"})
    elif change == "review":
        identity_review.decide(api, dict(action="later", version=identity_review.detail(api, A)["version"], card_id=A))
    elif change == "version":
        data["version"] = ""
    else:
        api.reader_state = lambda **kw: {"reachable": True}

        def during_read(*a, **kw):
            api.update_card(A, {"price_ungraded": "41.00"})
            return ROSE, 0, ""

        monkeypatch.setattr(identify, "_identify_row", during_read)
    with pytest.raises(app.ApiError):
        repairs.apply(api, data)
    assert pics(api) == before
    if change == "during_read":
        assert rows(api)[A]["price_ungraded"] == "41.00"


def test_retake_preserves_manual_work_and_can_add_a_missing_face(library):
    api = library
    api.reader_state = lambda **kw: pytest.fail("A hand-entered identity needs no remote reading")
    columns, records = app.read_catalogue(api.library)
    path = api.library / records[2]["back_file"]
    path.unlink()
    records[2].update(back_file="", status="needs_review", note="no back image")
    app.write_catalogue(api.library, columns, records)
    original = rows(api)
    data = checked(api, options(api, cid=C, other=None))
    result = repairs.apply(api, data)
    saved = rows(api)[C]
    assert saved["read_by"] == "hand" and saved["player"] == "PETE ROSE" and saved["price_ungraded"] == "1.99"
    assert result["manual"] == [C] and saved["capture_source"] == "photo" and path.exists()
    assert saved["status"] == "ok" and "note" not in saved
    activity.undo(api, {"id": result["activity_id"]})
    assert not path.exists() and rows(api) == original


def test_capture_reminders_follow_only_the_moved_face_and_are_reversible(library):
    api = library
    columns, records = app.read_catalogue(api.library)
    records[0]["capture_checks"] = '[{"code":"edge","side":"back"},{"code":"glare","side":"front"}]'
    app.write_catalogue(api.library, columns, records)
    before = rows(api)
    detail = repairs.detail(api, A)
    assert detail["can_dismiss"]
    assert {"edge", "glare", "pair"}.issubset(i["code"] for i in detail["issues"])
    result = repairs.apply(api, checked(api, options(api)))
    saved = rows(api)
    for cid, expected in [(A, {"glare"}), (B, {"edge"})]:
        assert {i["code"] for i in quality.recorded(saved[cid]) if i["code"] in quality.PHOTO_CHECKS} == expected
    with pytest.raises(app.ApiError, match="changed"):
        repairs.dismiss_quality(api, detail["card"])
    activity.undo(api, {"id": result["activity_id"]})
    assert rows(api) == before


def test_checked_photos_do_not_silence_pair_warnings_or_change_scans_or_measurements(library):
    api = library
    columns, records = app.read_catalogue(api.library)
    records[2]["capture_checks"] = '[{"code":"edge","side":"front"},{"code":"pair","side":""}]'
    records[2]["note"] = capture.NOTE_CUT_OFF
    app.write_catalogue(api.library, columns, records)
    before, images = rows(api), pics(api)
    detail = repairs.detail(api, C)
    assert detail["can_dismiss"]
    result = repairs.dismiss_quality(api, detail["card"])
    after = rows(api)
    assert result["reviewed"] and not repairs.detail(api, C)["can_dismiss"]
    assert [i["code"] for i in quality.recorded(after[C])] == ["pair"]
    assert after[C] == before[C] | {"capture_checks": after[C]["capture_checks"]}
    assert pics(api) == images and capture.is_cut_off(after[C])
    event = activity.detail(api.library, result["activity_id"])
    assert event["cards"][0]["changes"] == [{"field": "scan_reminders", "label": "Scan reminders",
        "before": "Front · Check the edges, Check both sides", "after": "Check both sides"}]
    with pytest.raises(app.ApiError, match="no photo reminders"):
        repairs.dismiss_quality(api, repairs.detail(api, C)["card"])
    activity.undo(api, {"id": result["activity_id"]})
    assert rows(api) == before and repairs.detail(api, C)["can_dismiss"]


def test_retake_and_exchange_offline_never_carry_over_the_wrong_face(library):
    api = library
    result = repairs.apply(api, checked(api, options(api)))
    assert result["needs_read"] == [A, B]
    assert not identity_review.detail(api, A)["check_pair"]
    assert identity_drafts.records(api.library)[A]["reading"]["read_back"] == ROSE["player"]
    data = checked(api, options(api, other=None, side="front"))
    saved = repairs.apply(api, data)
    assert saved["needs_read"] == [A]
    new = identity_drafts.records(api.library)[A]["reading"]
    assert not new["read_front"] and new["read_number"] == ROSE["card_number"]
    assert new["read_back"] == ROSE["player"]


def test_apple_vision_retake_is_a_draft_and_one_undo(library):
    api = library
    before, originals = pics(api), identity_drafts.records(api.library)
    data = checked(api, options(api, other=None))
    data["readings"] = {A: dict(reading=ROSE | {"evidence": dict(front="PETE ROSE", back="PETE ROSE", number="320")},
                                suggestions=[ROSE], back_rotation=90)}
    result = repairs.apply(api, data)
    draft = identity_review.detail(api, A)
    assert draft["status"] == "suggested" and draft["source"] == "Apple Vision" and draft["back_rotation"] == 90
    assert not result["needs_read"] and "card_code" not in rows(api)[A]
    activity.undo(api, {"id": result["activity_id"]})
    assert pics(api) == before and identity_drafts.records(api.library) == originals


def test_a_new_photo_never_replaces_the_scan_of_another_card(library):
    api = library
    columns, saved = app.read_catalogue(api.library)
    by_id = {r["card_id"]: r for r in saved}
    left = api.library / by_id[C]["back_file"]
    by_id[C]["back_file"] = ""                                                  # a file that is of no card
    by_id[B]["back_file"] = by_id[A]["back_file"]                               # one file for two cards
    app.write_catalogue(api.library, columns, saved)
    before = pics(api)
    for cid, reason in ((C, "already occupies"), (A, "share a file")):
        with pytest.raises(app.ApiError, match=reason):
            repairs.apply(api, checked(api, options(api, cid, other=None)))
    assert pics(api) == before and left.is_file()


def test_failure_mid_exchange_has_no_partial_changes(library, monkeypatch):
    api = library
    data = checked(api, options(api))
    original, images = rows(api), pics(api)
    monkeypatch.setattr(app, "measured_row", lambda *a: (_ for _ in ()).throw(OSError("full disk")))
    with pytest.raises(OSError):
        repairs.apply(api, data)
    assert pics(api) == images and rows(api) == original
    assert not catalogue.review_data(api.library, "SELECT * FROM image_recovery")


def test_preview_checks_photos_without_saving_and_distinguishes_art_from_glare(library):
    api = library
    before = rows(api), pics(api)
    front, back = card(1), card(11)
    clean = quality.check(api, {"cards": [dict(front=encoded(front), back=encoded(back))]})
    assert {f["code"] for f in clean["items"][0]["issues"]} == {"duplicate"}
    assert clean["items"][0]["issues"][0]["card_id"] == A
    assert not quality.check(api, {"cards": [dict(front=encoded(front))], "second_look": True})["items"][0]["issues"]
    poorly_lit = card(5)
    ImageDraw.Draw(poorly_lit).ellipse((110, 160, 234, 280), fill="white")
    corner = card(19)
    ImageDraw.Draw(corner).polygon([(0, 0), (36, 0), (0, 36)], fill="black")
    reports = quality.check(api, {"cards": [
        dict(front=encoded(card(3)), back=encoded(card(20))),
        dict(front=encoded(front), back=encoded(front)),
        dict(front=encoded(poorly_lit)),
        dict(front=encoded(corner)),
        dict(front=encoded(front.filter(ImageFilter.GaussianBlur(10)))),
        dict(front=encoded(front.crop((0, 0, 400, 420)))),
    ]})
    for item, expected in zip(reports["items"], ["pair", "pair", "glare", "corner", "blur", "edge"], strict=True):
        assert expected in [f["code"] for f in item["issues"]]
    assert (rows(api), pics(api)) == before
    for bad in ([], "string", [None], [{"front": "!!"}]):
        with pytest.raises(app.ApiError):
            quality.check(api, {"cards": bad})


def test_glare_check_ignores_tapered_uniform_but_catches_diagonal_reflection(library):
    def codes(outline):
        image = card(9)
        ImageDraw.Draw(image).polygon(outline, fill="white")
        result = quality.check(library, {"cards": [dict(front=encoded(image))]})
        return {i["code"] for i in result["items"][0]["issues"]}

    # Both are solid white regions on dark print. A sleeve tapers toward the elbow.
    assert "glare" not in codes([(86, 250), (220, 160), (304, 219), (106, 281)])
    assert "glare" in codes([(110, 110), (270, 270), (285, 255), (125, 95)])


def test_disputed_pair_is_a_duplicate_but_never_a_reference_for_another_back(library):
    api = library
    actual = rows(api)
    known = quality.index(api.library, list(actual.values()))
    # A and B have existing drafts with contradictory names, even without persisted photo flags.
    assert {row["card_id"] for _, row in known if row.get("_suspect")} == {A, B}
    front, back = card(3), card(13)
    # An exact front on an earlier bad upload must not outrank a slightly recompressed, clean pair.
    fp = int(duplicates.fingerprint(front), 16)
    disputed = actual[A] | {"fingerprint": f"{fp:064x}", "capture_checks": '[{"code":"pair","side":""}]'}
    good = actual[C] | {"fingerprint": f"{fp ^ 7:064x}"}
    known = quality.index(api.library, [disputed, good], drafts={})
    assert quality.nearest(duplicates.fingerprint(front), known)[1]["card_id"] == A
    assert quality.nearest(duplicates.fingerprint(front), known, for_pair=True)[1]["card_id"] == C
    for picture, warning in [(back, False), (card(11), True)]:
        issues = quality.inspect_pair(api.library, dict(front=front, back=picture), {}, known)
        assert any(i["code"] == "duplicate" and i["card_id"] == A for i in issues)
        assert any(i["code"] == "pair" and i["card_id"] == C for i in issues) == warning
    assert "_suspect" not in disputed


def wait_until(condition):
    for _ in range(500):
        if condition():
            return
        threading.Event().wait(0.01)
    pytest.fail("Timed out waiting for the test job")


@pytest.mark.parametrize("keep", [True, False])
def test_folder_check_holds_no_lock_and_requires_the_current_load(library, tmp_path, keep):
    api = library
    folder = tmp_path / "folder"
    folder.mkdir()
    card(1).save(folder / "1.jpg")
    card(11).save(folder / "1_b.jpg")
    api.import_folder(dict(folder=str(folder), batch="new", check_before_add=True))
    job = api.jobs["scan"]
    wait_until(lambda: job.quality_review is not None or job.state != "running")
    try:
        assert job.state == "running" and job.quality_review["items"][0]["index"] == 1
        assert len(rows(api)) == 4
        api.update_card(A, {"note": "concurrent"})
        with pytest.raises(app.ApiError):
            quality.decide(api, {"token": "stale", "action": "keep"})
        data = dict(token=job.quality_review["token"], action="keep" if keep else "stop")
        quality.decide(api, data)
        with pytest.raises(app.ApiError):
            quality.decide(api, data)
        wait_until(lambda: job.state != "running")
        assert len(rows(api)) == 4 + int(keep) and rows(api)[A]["note"] == "concurrent"
        if keep:
            assert json.loads(rows(api)["new-0001"]["capture_checks"])[0]["code"] == "duplicate"
        else:
            assert job.state == "done" and job.step == "stopped" and "Original files kept" in job.message
            assert sorted(p.name for p in folder.iterdir()) == ["1.jpg", "1_b.jpg"]
    finally:
        job.stop.set()


def test_back_better_matches_neighbor_even_on_similar_set_layout(monkeypatch):
    # Different names can be a small fraction of a card back with a shared printed design.
    reference = "f" * 16 + "0" * 48
    incoming = "f" * 32 + "0" * 32
    matched = {"batch": "box", "scanned_at": "now", "_back": reference}
    other = matched | {"_back": incoming}
    known = [(0, matched), (1, other)]
    assert duplicates.distance(incoming, reference) == 64
    assert quality._back_conflict(None, known, matched, incoming)
    assert not quality._back_conflict(None, known, matched, reference)
    other["scanned_at"] = "other"
    assert not quality._back_conflict(None, known, matched, incoming)


def test_staging_does_not_remove_a_capture_pair_warning(library):
    api = library
    columns, records = app.read_catalogue(api.library)
    records[0]["capture_checks"] = '[{"code":"pair","side":""}]'
    app.write_catalogue(api.library, columns, records)
    detail = identity_review.detail(api, A)
    identity_review.decide(api, dict(action="stage", card_id=A, version=detail["version"], reading=ROSE,
                                      suggestions=[ROSE]))
    detail = identity_review.detail(api, A)
    assert detail["check_pair"] and detail["status"] == "review"
    assert [i["code"] for i in repairs.detail(api, A)["issues"]].count("pair") == 1
    before = rows(api)[A]
    for draft in (ROSE, {"player": "PETE ROSE"}, {"team": "REDS"}):
        with pytest.raises(app.ApiError, match="Check both scans"):
            api.update_card(A, draft)
        assert rows(api)[A] == before
    confirm = dict(action="confirm", card_id=A, version=detail["version"], fields=ROSE)
    with pytest.raises(app.ApiError, match="Check that"):
        identity_review.decide(api, confirm)
    res = identity_review.decide(api, confirm | {"checked_pair": True})
    assert not rows(api)[A].get("capture_checks")
    activity.undo(api, {"id": res["activity_id"]})
    assert identity_review.detail(api, A)["check_pair"]


def test_older_pair_warnings_survive_note_edits_and_remain_reviewable(library):
    api = library
    columns, records = app.read_catalogue(api.library)
    records[2]["note"] = capture.MISSING_PAGE + ": verify both scans"
    app.write_catalogue(api.library, columns, records)
    api.update_card(C, {"note": "Top shelf"})
    assert quality.pair_flagged(rows(api)[C])
    assert any(i["card_id"] == C and i["check_pair"] for i in api.state()["identity_queue"]["items"])
    before = rows(api)[C]
    prices.price_library(api.library, redo=True)
    assert rows(api)[C] == before
    with pytest.raises(app.ApiError, match="Check both scans"):
        api.update_card(C, {"year": "1976"})
    identity_review.decide(api, dict(action="confirm", card_id=C, checked_pair=True, fields=ROSE,
                                     version=identity_review.detail(api, C)["version"]))
    updated = rows(api)[C]
    assert updated["note"] == "Top shelf" and not quality.pair_flagged(updated)
    assert updated["price_ungraded"] == "1.99" and updated["price_product"] == prices.BY_HAND
    assert all(i["card_id"] != C for i in api.state()["identity_queue"]["items"])


def test_repair_paths_and_revision_are_frozen_with_the_preview_version(library):
    api = library
    columns, records = app.read_catalogue(api.library)
    path = records[0].pop("back_file")
    app.write_catalogue(api.library, columns, records)
    old = repairs.detail(api, A)["card"]
    assert not old["back_file"]
    records[0].update(back_file=path, image_revision="replacement")
    app.write_catalogue(api.library, columns, records)
    fresh = repairs.detail(api, A)
    assert fresh["card"]["back_file"] == path
    assert fresh["card"]["image_revision"] == "replacement"
    assert fresh["card"]["version"] != old["version"]
    assert next(c for c in fresh["neighbors"] if c["card_id"] == B)["front_file"] == records[1]["front_file"]
    with pytest.raises(app.ApiError):
        repairs.preview(api, options(api, other=None) | {"version": old["version"]})


def test_stopping_physical_load_keeps_mocked_scans_for_retry(library, monkeypatch):
    api = library
    monkeypatch.setattr(capture, "list_scanners", lambda: [dict(device="stub", preferred=True)])

    def feed(folder, *args, **kwargs):
        pages = [folder / "page_0001.tif", folder / "page_0002.tif"]
        for path in pages:
            Image.new("RGB", (750, 1050), (80, 50, 40)).save(path, dpi=(300, 300))
        return pages

    monkeypatch.setattr(capture, "scan_pages", feed)
    api.scan({"device": "stub", "batch": "mock", "resolution": 300, "check_before_add": True,
              "request_id": "stub-approval-1", "loose_confirmed": True})
    job = api.jobs["scan"]
    try:
        wait_until(lambda: job.quality_review is not None or job.state != "running")
        check = job.as_dict()["quality_review"]
        assert check["items"][0]["issues"][0]["code"] == "blur"
        quality.decide(api, {"token": check["token"], "action": "stop"})
        wait_until(lambda: job.state != "running")
        assert job.state == "done" and job.step == "stopped" and "saved for retry" in job.message
        assert len(rows(api)) == 4
        kept = api.state()["failed_scans"]
        assert len(kept) == 1 and kept[0]["pages"] == 2
        item, = kept
        meta = capture._load_failed_meta(api.library, api.library / capture.FAILED_SCANS_DIR / item["name"])
        api.retry_failed_scan({"name": item["name"], "revision": item["revision"], "check_before_add": True})
        job = api.jobs["scan"]
        wait_until(lambda: job.quality_review is not None or job.state != "running")
        retry = job.as_dict()
        assert retry["kind"] == "import" and "request_id" not in retry and retry["load_id"] == meta["load_id"]
        assert retry["quality_review"]["items"] == check["items"]
        quality.decide(api, {"token": retry["quality_review"]["token"], "action": "stop"})
        wait_until(lambda: job.state != "running")
        assert job.step == "stopped" and "Saved scans" in job.message and "Do not reload" in job.message
        assert api.state()["failed_scans"] == kept and len(rows(api)) == 4
        api.retry_failed_scan({"name": kept[0]["name"]})
        wait_until(lambda: api.jobs["scan"].state != "running")
        assert len(rows(api)) == 5 and not api.state()["failed_scans"]
    finally:
        job.stop.set()


def suggested(api, cid=A):
    detail = repairs.detail(api, cid)
    plan = detail["suggestion"]
    assert plan and plan["moves"]
    request = dict(card_id=cid, version=detail["card"]["version"], side="back", plan=plan["key"],
                   library_key=api.state()["home"]["source"]["key"])
    return plan, request


@pytest.mark.parametrize("path", ["photo", "exchange", "suggestion"])
def test_face_repair_cannot_dissolve_a_conflicting_copy_group(library, monkeypatch, path):
    api = library
    columns, original = app.read_catalogue(api.library)
    original[-1].update(same_as=B, duplicate=duplicates.RESCAN)
    app.write_catalogue(api.library, columns, original)
    if path == "photo":
        request = options(api, B, other=None)
    elif path == "exchange":
        request = options(api)
    else:
        _, request = suggested(api)
    proposal = checked(api, request)
    before, images, drafts = rows(api), pics(api), identity_drafts.records(api.library)

    def resolve(library, members):
        return {r["card_id"]: (acquisition_positions.Position(frozenset({"same"}), 1 if r["card_id"] == B else 2)
                               if r["card_id"] in {B, D} else acquisition_positions.Position()) for r in members}

    monkeypatch.setattr(acquisition_positions, "resolve", resolve)
    for op in (repairs.preview, repairs.apply):
        with pytest.raises(app.ApiError, match="feeder positions") as error:
            op(api, proposal)
        assert error.value.status == 409
        assert rows(api) == before and pics(api) == images and identity_drafts.records(api.library) == drafts


def test_suggested_exchange_checks_every_copy_and_prices_new_drafts(library):
    api = library
    before, images, originals = rows(api), pics(api), identity_drafts.records(api.library)
    plan, request = suggested(api)
    assert [(m["target_id"], m["source_id"]) for m in plan["moves"]] == [(A, B), (B, A)]
    assert plan["moves"][0]["target"]["back_name"] == AARON["player"]
    assert plan["moves"][0]["player"] == ROSE["player"]
    for change in ({"plan": "changed"}, {"side": "front"}, {"other_id": C}, {"library_key": "elsewhere"},
                   {"photo": encoded(card(7))}):
        with pytest.raises(app.ApiError):
            repairs.preview(api, request | change)
    data = checked(api, request)
    for wrong_ids in (None, [], [A], [B, A], [A, B, C]):
        with pytest.raises(app.ApiError, match="each proposed"):
            repairs.apply(api, data | {"checked_ids": wrong_ids})
    assert before == rows(api) and images == pics(api)
    result = repairs.apply(api, data | {"checked_ids": [A, B]})
    assert result["card_ids"] == [A, B] and not result["needs_read"]
    assert result["quotes"] == {A: "2.50", B: "5.00"}
    for cid, donor, entry in ((A, B, ROSE), (B, A, AARON)):
        assert pics(api)[cid + "_back.jpg"] == images[donor + "_back.jpg"]
        item = identity_review.detail(api, cid)
        assert item["source"] == "Matched scan text" and item["quick"] == entry
        assert "price_ungraded" not in rows(api)[cid]
        assert rows(api)[cid]["condition_grade"] == "7"
    activity.undo(app.CardApp(api.library), {"id": result["activity_id"]})
    assert rows(api) == before and images == pics(api) and originals == identity_drafts.records(api.library)


@pytest.mark.parametrize("step", ["open", "preview", "save", "read"])
def test_a_repair_that_waits_for_the_lists_does_not_hold_up_a_decision_on_another_card(library, monkeypatch, step):
    """They are made again after every new price, which takes many seconds with complete lists."""
    api = library
    _, request = suggested(api)
    exchange = checked(api, options(api))
    if step == "read":
        api.reader_state = lambda **_: {"reachable": True}
        monkeypatch.setattr(identify, "_identify_row", lambda *_, **__: (
            ROSE | dict(read_front=ROSE["player"], read_back=ROSE["player"], read_number="320"), {}, ""))
    steps = {"open": lambda: repairs.detail(api, A)["suggestion"], "preview": lambda: repairs.preview(api, request),
             "save": lambda: repairs.apply(api, exchange),
             "read": lambda: identity_review.read_missing(api, {"card_id": A})}
    asked, go_on, done, export = threading.Event(), threading.Event(), [], offline.guide_export

    def wait(*args, **how):
        asked.set()
        assert go_on.wait(30)
        return export(*args, **how)

    monkeypatch.setattr(offline, "guide_export", wait)
    sets.add_set(api.library, "1976", "Topps", ["Johnny Bench #300|1.00|2|3"], "test")
    ask = threading.Thread(target=lambda: done.append(steps[step]()), daemon=True)
    decide = threading.Thread(target=api.update_card, args=(C, {"triage": "pass"}), daemon=True)
    ask.start()
    assert asked.wait(20)
    decide.start()
    decide.join(5)
    waited = decide.is_alive()
    go_on.set()
    ask.join(20)
    assert not waited and done[0]
    if step == "read":
        wait_until(lambda: api.jobs["work"].state != "running")
        assert identity_review.detail(api, A)["source"] == "Card reader"


def three_card_load(api, gap=False, ambiguous=False, extra=False):
    sets.add_set(api.library, "1975", "Topps",
                 ["Pete Rose #320|2.50", "Hank Aaron #1|5.00", "George Brett #228|8.00"], "test")
    brett = ROSE | dict(player="GEORGE BRETT", card_number="228")
    fields, cards = app.read_catalogue(api.library)
    cards[2].update({key: "" for key in (*ROSE, "read_by", "price_product", "card_code")})
    if gap:
        cards[0]["note"] = capture.MISSING_PAGE
        if not extra:
            (api.library / cards[0]["back_file"]).unlink()
            cards[0]["back_file"] = ""
    app.write_catalogue(api.library, fields, cards)
    for cid, front, back in ((A, ROSE, {} if gap else brett), (B, AARON, ROSE),
                             (C, ROSE if ambiguous else brett, AARON)):
        reading = front | {"evidence": dict(front=front["player"], back=back.get("player", ""),
                                            number=back.get("card_number", ""))}
        identity_review.decide(api, dict(action="stage", card_id=cid, reading=reading,
                                          version=identity_review.detail(api, cid)["version"]))


@pytest.mark.parametrize("gap,extra", [(False, False), (True, False), (True, True)])
def test_shifted_load_from_middle_and_missing_page_retake(library, gap, extra):
    api = library
    three_card_load(api, gap=gap, extra=extra)
    before, images = rows(api), pics(api)
    plan, request = suggested(api, B)
    moves = {m["target_id"]: m["source_id"] for m in plan["moves"]}
    assert moves == {A: B, B: C, C: "" if gap else A}
    assert plan["displaced_id"] == (A if extra else "")
    assert plan["missing_id"] == (C if gap else "")
    if gap:
        with pytest.raises(app.ApiError, match="missing back"):
            repairs.preview(api, request)
        request["photo"] = encoded(card(83))
    check = repairs.preview(api, request)
    assert [r["card_id"] for r in check["checks"]] == list(moves) and bool(check.get("thumbnail")) == gap
    data = request | dict(preview=check["preview"], checked_ids=list(moves), verified=True)
    if gap:
        with pytest.raises(app.ApiError, match="Preview"):
            repairs.apply(api, data | {"photo": encoded(card(84))})
    result = repairs.apply(api, data)
    assert set(result["card_ids"]) == {A, B, C} and result["needs_read"] == ([C] if gap else [])
    for target, source in moves.items():
        if source:
            assert pics(api)[target + "_back.jpg"] == images[source + "_back.jpg"]
        else:
            assert rows(api)[target]["capture_source"] == "photo"
    activity.undo(api, {"id": result["activity_id"]})
    assert before == rows(api) and images == pics(api)


def test_suggested_shift_rechecks_every_version_and_rejects_ambiguous_donors(library):
    api = library
    three_card_load(api)
    plan, request = suggested(api, B)
    data = checked(api, request) | {"checked_ids": [m["target_id"] for m in plan["moves"]]}
    fields, cards = app.read_catalogue(api.library)
    cards[2]["note"] = "Updated elsewhere"
    app.write_catalogue(api.library, fields, cards)
    before = pics(api)
    with pytest.raises(app.ApiError, match="changed"):
        repairs.apply(api, data)
    assert before == pics(api)
    three_card_load(api, ambiguous=True)
    assert not repairs.detail(api, B)["suggestion"]["moves"]


def test_retake_preserves_hand_price_without_hand_identity(library):
    api = library
    fields, cards = app.read_catalogue(api.library)
    cards[0].update(price_product=prices.BY_HAND, price_ungraded="39.95")
    app.write_catalogue(api.library, fields, cards)
    repairs.apply(api, checked(api, options(api, other=None)))
    assert rows(api)[A]["price_ungraded"] == "39.95"

def test_missing_back_name_with_correct_number_is_not_a_donor(library):
    api = library
    three_card_load(api, gap=True, extra=True)
    # A partially read back already agrees with its own front. Never displace that back.
    reading = ROSE | {"evidence": dict(front=ROSE["player"], back="", number=ROSE["card_number"])}
    identity_review.decide(api, dict(action="stage", card_id=A, reading=reading,
                                     version=identity_review.detail(api, A)["version"]))
    assert not repairs.detail(api, A)["suggestion"]["moves"]
    assert not repairs.detail(api, B)["suggestion"]["moves"]


@pytest.mark.parametrize("stale_grade", [False, True])
def test_exchanging_a_protected_face_transfers_its_source_and_holds_grading_until_review(library, stale_grade):
    api = library
    columns, current = app.read_catalogue(api.library)
    original = f"originals/box/{A}_source_2.jpg"
    path = api.library / original
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(quality.jpeg(card(79)))
    current[0].update(protection="detected", back_original=original)
    if not stale_grade:
        current[0]["ai_grade"] = ""
    capture.write_catalogue(api.library / "cards.csv", columns, current)
    before = rows(api)
    result = repairs.apply(api, checked(api, options(api)))
    after = rows(api)
    assert not after[A].get("back_original") and after[B]["back_original"] == original
    assert api.original_image(B, "back") and path.exists()
    for key in (A, B):
        assert after[key]["protection"] == "detected"
        assert not after[key].get("ai_grade") and not after[key].get("corners_seen")
    if stale_grade:
        # The old fixture restored a 9.0 onto a protected face. Unsafe
        # histories must refuse the whole undo, including the file exchange.
        assert before[A]["ai_grade"] == "9.0"
        files = pics(api)
        with pytest.raises(app.ApiError, match="marked protected") as error:
            activity.undo(api, {"id": result["activity_id"]})
        assert error.value.status == 409
        assert rows(api) == after and pics(api) == files and api.original_image(B, "back")
        return
    activity.undo(api, {"id": result["activity_id"]})
    assert rows(api) == before and api.original_image(A, "back")


def test_protected_replacement_keeps_the_original_photo_and_undo_removes_it(library):
    api = library
    api.update_card(A, {"protection": "manual"})
    data = checked(api, options(api, other=None))
    result = repairs.apply(api, data)
    current = rows(api)[A]
    path = api.library / current["back_original"]
    assert current["protection"] == "manual" and not current.get("centering_worst")
    assert path.read_bytes() == base64.b64decode(data["photo"]) and api.original_image(A, "back")
    activity.undo(api, {"id": result["activity_id"]})
    assert not path.exists() and not rows(api)[A].get("back_original")


@pytest.mark.parametrize("shifted", [False, True])
def test_protection_is_bound_to_the_destination_before_preview_and_save(library, shifted):
    api = library
    target = C if shifted else A
    if shifted:
        three_card_load(api, gap=True)
    api.update_card(target, {"protection": "manual"})
    data = repairs.detail(api, B)
    assert data["card"]["protected"] is False
    assert {item["card_id"] for item in data["neighbors"] if item["protected"]} == {target}
    assert repairs.detail(api, target)["card"]["protected"] is True
    if shifted:
        plan, request = suggested(api, B)
        assert plan["missing_id"] == target
        assert {m["target_id"] for m in plan["moves"] if m["target"]["protected"]} == {target}
        request["photo"] = encoded(card(83))
        receipt = checked(api, request) | {"checked_ids": [m["target_id"] for m in plan["moves"]]}
    else:
        request = options(api, other=None)
        receipt = checked(api, request)
    api.update_card(target, {"protection": ""})
    before, media = rows(api), pics(api)
    with pytest.raises(app.ApiError, match="changed"):
        repairs.preview(api, request)
    with pytest.raises(app.ApiError, match="changed"):
        repairs.apply(api, receipt)
    assert rows(api) == before and pics(api) == media
    assert repairs.detail(api, target)["card"]["protected"] is False
