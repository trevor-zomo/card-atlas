"""Stale results are history, never a reason to grade a missing or disputed image."""

import csv
import io
import shutil

import numpy as np
import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    dashboard,
    evidence_checks,
    grader,
    grading_center,
    grading_plan,
    identity_drafts,
    identity_review,
    measurement_review,
    prices,
    scan_backing,
    scanner_evidence,
    specimens,
)
from independent_faces import linked_key


def forbidden(*args, **kwargs):
    pytest.fail("A device or model must never be contacted in a withheld grading path")


@pytest.fixture
def saved(tmp_path, monkeypatch, request):
    for name in ("find_scanner", "inspect_scanner", "list_scanners", "scan_pages"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    source = tmp_path / "source"
    source.mkdir()
    for i, color in enumerate(((162, 42, 25), (36, 55, 160)), 1):
        card = Image.new("RGB", (750, 1050), (245, 244, 242))
        card.paste(color, (45, 40, 710, 990))
        for y in range(60, 851, 18 + i):
            card.paste((242, 221, 81), (75, y, 500 + i * 50, y + 7))
        # Keep the positive example measurable after folder import.
        # The original, edge-to-edge frame is the negative control below.
        if getattr(request, "param", "visible") == "visible":
            noise = np.random.default_rng(i).integers(36, 59, (1082, 782), dtype="uint8")
            page = Image.fromarray(noise).convert("RGB")
            page.paste(card, (16, 16))
        else:
            page = card
        page.save(source / f"page_{i:04d}.tif", dpi=(300, 300))
    files = {p.name: {"sha256": scanner_evidence.digest(p)} for p in source.glob("*.tif")}
    scanner_evidence.atomic_json(source / "transfer.json", {"files": files})
    lib = tmp_path / "library"
    capture.import_folder(source, lib, "Box")
    columns, (row,) = app.read_catalogue(lib)
    assert app_cards.intact_sources(lib, row) and not grader.batch_eligible(row)
    # Simulate a completed assessment and a concentrated model result from a previous session.
    row.update(card_code="1976-TOPPS-303-HIMES", player="DICK HIMES", year="1976", brand="TOPPS",
               card_number="303", price_product="price guide: DICK HIMES #303",
               price_ungraded="4.00", price_psa9="200.00", triage="submit",
               corners_seen="4", back_corners_seen="4", condition_grade="9", centering_worst="54",
               scan_grade="9", feed_edge_ceilings="[]", ai_grade="9", ai_probs=grader.format_probs({9: 1.0}))
    assert grader.batch_eligible(row)
    app.write_catalogue(lib, columns, [row])
    api = app.CardApp(lib, "", "")
    api.start = lambda name, work, **kw: work(app.Job(name, False))
    api.grader_state = lambda *a, **k: dict(reachable=True, model="stub", url=api.settings()["grader_url"])
    api.reader_state = lambda *a, **k: dict(reachable=False, model="", url="")
    try:
        if getattr(request, "param", "visible") == "visible":
            assert api.state()["submission"]["net"] == "171.00"
        yield api
    finally:
        api.close()


@pytest.mark.parametrize("saved", ["cropped"], indirect=True)
def test_old_archived_grade_cannot_survive_loss_of_both_outlines(saved):
    _, (row,) = app.read_catalogue(saved.library)
    assert row["condition_grade"] == "9" and row["corners_seen"] == row["back_corners_seen"] == "4"
    assert evidence_checks.problem(saved.library, [row], row["card_id"], grading=True) == scan_backing.RECHECK
    state = saved.state()
    assert state["submission"]["net"] == "-25.00"
    assert not state["cards"][0]["scan_grade"] and not state["cards"][0]["ai_grade"]
    assert app.read_catalogue(saved.library)[1] == [row]


def check_hold(api, *, disputed_prices=False, disputed_pair=False):
    _, rows = app.read_catalogue(api.library)
    row, cid = rows[0], rows[0]["card_id"]
    state = api.state()
    assert any(i["card_id"] == cid and i["kind"] in ("pair", "quality") for i in state["scan_repairs"])
    assert any(i["card_id"] == cid and i["kind"] in ("pair", "quality") for i in state["home"]["inbox"]["items"])
    for result in (api._card_result(row, rows), state["cards"][0]):
        assert not any(result.get(k) for k in ("condition_grade", "scan_grade", "ai_grade", "ai_ev",
                                               "grading_gain", "long_gain", "judged_grade", "corners_seen"))
        assert not result["grade_review"]["prediction"] and not result["grade_review"]["ceiling"]
        assert row["price_ungraded"] == "4.00" and row["price_psa9"] == "200.00"
        if disputed_pair:
            assert not row.get("price_binding")
            assert result["price_unconfirmed"] and result["price_note"] == prices.PAIR_QUOTE
            assert not result["price_ungraded"] and not result["price_psa9"] and not result["worth"]
        elif disputed_prices:
            assert row["price_binding"] == "review" and result["price_unconfirmed"]
            assert not result["price_ungraded"] and not result["price_psa9"]
        else:
            assert result["price_ungraded"] == "4.00" and result["price_psa9"] == "200.00"
        assert result["edit_version"] == activity.version(row)
    assert state["submission"]["net"] == "-25.00"
    line, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
    assert not any(line[k] for k in ("scan_grade", "est_net_gain", "judged_grade"))
    assert not api.waiting(rows)["grade"]
    with pytest.raises(app.ApiError):
        api.ai_grade_card(cid)
    api.ai_grade_batch({"card_ids": [cid]})
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == "9"


@pytest.mark.parametrize("fault", ["front_original", "back_file", "substitution", "receipt"])
def test_lost_or_substituted_media_retracts_current_claims_and_restores_history(saved, fault):
    api = saved
    row, = app.read_catalogue(api.library)[1]
    revision = api.library_revision()
    path = api.library / row.get(fault, row["back_file"])
    if fault == "receipt":
        path = (api.library / row["front_original"]).parent / "manifest.json"
    original = path.read_bytes()
    if fault == "substitution":
        shutil.copyfile(api.library / row["front_file"], path)
    else:
        path.unlink()
    assert revision != api.library_revision()
    check_hold(api)
    assert not app_cards.measured_row(api.library, row).get("condition_grade")
    assert specimens.detail(api, row["card_id"])["blocked"]
    path.write_bytes(original)
    assert api.state()["submission"]["net"] == "171.00"
    assert app.read_catalogue(api.library)[1][0] == row


def test_restoring_manifest_without_a_catalogue_edit_resumes_tracking_companion_files(saved):
    api = saved
    row, = app.read_catalogue(api.library)[1]
    folder = (api.library / row["front_original"]).parent
    manifest = folder / "manifest.json"
    data = manifest.read_bytes()
    manifest.unlink()
    evidence_checks._media_paths.cache_clear()
    missing = api.jobs_view()["revision"]
    manifest.write_bytes(data)
    restored = api.jobs_view()["revision"]
    assert missing != restored and api.state()["submission"]["net"] == "171.00"
    (folder / "transfer.json").unlink()
    assert restored != api.jobs_view()["revision"]
    check_hold(api)


@pytest.mark.parametrize("owner", [False, True])
def test_old_indirect_links_cannot_hide_a_missing_page_from_the_original(saved, owner):
    api = saved
    cols, (row,) = app.read_catalogue(api.library)
    if owner:
        row["price_product"] = prices.BY_HAND
    mid = row | dict(card_id="Box-0002", duplicate="rescan", same_as=row["card_id"], triage="")
    stale = mid | dict(card_id="Box-0003", same_as=mid["card_id"], front_file="images/absent.jpg")
    app.write_catalogue(api.library, cols, [row, mid, stale])
    check_hold(api, disputed_pair=not owner)
    line, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
    assert line["price_ungraded"] == ("4.00" if owner else "")
    assert api.state()["totals"]["value"] == ("4.00" if owner else "0.00")


@pytest.mark.parametrize("hand", [False, True])
def test_identification_conflict_is_a_real_hold_before_any_model_or_export(saved, hand):
    api = saved
    columns, (row,) = app.read_catalogue(api.library)
    row.update(dict.fromkeys((*app_cards.CODE_FIELDS, "card_code"), ""))
    # The automatic case represents an older, unattributed ladder whose amounts must survive review.
    row.update(price_product=prices.BY_HAND if hand else "")
    assert prices.unconfirmed_price(row) == (not hand)
    app.write_catalogue(api.library, columns, [row])
    row, = app.read_catalogue(api.library)[1]
    cid = row["card_id"]
    item = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == cid)
    change = dict(action="stage", card_id=cid,
                  reading={"evidence": {"front": "ALPHA AARON", "back": "BRAVO BROWN"}})
    with pytest.raises(app.ApiError) as err:
        identity_review.decide(api, change | {"version": identity_drafts.version(api.library, row, {})})
    assert err.value.status == 409
    identity_review.decide(api, change | {"version": item["version"]})
    assert identity_review.needs_pair_check(api.library, row)
    check_hold(api, disputed_prices=not hand)
    with pytest.raises(app.ApiError):
        api.measure_card(cid)
    api.assess({"redo": True})
    check_hold(api, disputed_prices=not hand)
    for redo in (False, True):
        retained, = app.read_catalogue(api.library)[1]
        assert not prices.price_row(retained, api.library, redo=redo)
        assert retained["price_ungraded"] == "4.00" and retained["price_psa9"] == "200.00"
        assert prices.unconfirmed_price(retained) == (not hand)


def test_an_unresolved_print_cannot_override_the_feed_edge(saved, monkeypatch):
    api = saved
    row, = app.read_catalogue(api.library)[1]
    peer = row | dict(card_id="Box-0002", duplicate="rescan", same_as=row["card_id"])
    for field in ("file", "original", "input_sha256", "crop_sha256"):
        peer["front_" + field], peer["back_" + field] = row["back_" + field], row["front_" + field]
    monkeypatch.setattr(app_cards, "artwork_turns", lambda *args: None)
    result = app_cards.measured_row(api.library, row, (peer,))
    assert result == {"backing_sites": "alignment"}
    view = app_cards.card_view(row | result)
    assert not view["scan_grade"] and not view["ai_grade"]
    assert "align" in view["grade_review"]["advice"]
    assert not grader.batch_eligible(row | result)
    assert app_cards.borders_apart(api.library, row, peer) is None


def test_losing_a_page_after_inspection_disables_a_previously_approved_draft(saved):
    api = saved
    row, = app.read_catalogue(api.library)[1]
    cid = row["card_id"]
    api.update_card(cid, {"triage": ""})
    data = dict(library_key=dashboard.source(api.library)["key"])

    def change(action, **kw):
        result = grading_center.update(api, data | dict(action=action, **kw))
        data["version"] = result["version"]
        return result

    change("open")
    change("costs", budget=5000, shipping=0, insurance=0)
    change("inspect", card_id=cid, checks=dict.fromkeys(grading_plan.CHECKS, "ok"))
    before = change("add", card_id=cid)
    assert before["plan"]["can_queue"]
    (api.library / row["back_original"]).unlink()
    after = change("open")
    assert before["version"] != after["version"] and not after["plan"]["can_queue"]
    with pytest.raises(app.ApiError):
        change("queue", card_ids=[cid], confirmed=True)
    assert not app.read_catalogue(api.library)[1][0]["triage"]


@pytest.mark.parametrize("batch", [False, True])
def test_losing_another_linked_original_during_prediction_blocks_publication(saved, monkeypatch, batch):
    api = saved
    columns, (row,) = app.read_catalogue(api.library)
    peer = row | dict(card_id="Box-0002", duplicate="rescan", same_as=row["card_id"], triage="")
    # Keep the queued card's own files unchanged throughout the model call.
    peer["front_file"] = "images/peer-front.jpg"
    shutil.copyfile(api.library / row["front_file"], api.library / peer["front_file"])
    source = api.library / "images" / "peer.jpg"
    shutil.copyfile(api.library / row["back_file"], source)
    peer["back_file"] = "images/peer.jpg"
    # A combined assessment is current at dispatch. Only the loss of a
    # participating image during the prediction should block publication.
    keys = sorted(linked_key(api.library, r) for r in (row, peer))
    row[scan_backing.MEASURE_MEDIA] = peer[scan_backing.MEASURE_MEDIA] = "|".join(keys)
    assert not evidence_checks.holds(api.library, [row, peer], grading=True)
    app.write_catalogue(api.library, columns, [row, peer])

    def predict(*args):
        source.unlink()
        return dict(grade=10, probs={10: 1.0}, expected_grade=10.0, model="stub")

    monkeypatch.setattr(grader, "grade_for_model", predict)
    if batch:
        api.ai_grade_batch({"card_ids": [row["card_id"]]})
    else:
        with pytest.raises(app.ApiError):
            api.ai_grade_card(row["card_id"])
    assert not source.exists()
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    check_hold(api)


def test_two_archived_paths_for_one_face_block_saved_grade(saved):
    api = saved
    columns, (row,) = app.read_catalogue(api.library)
    shutil.copyfile(api.library / row["front_file"], api.library / row["back_file"])
    row["back_crop_sha256"] = scanner_evidence.digest(api.library / row["back_file"])
    app.write_catalogue(api.library, columns, [row])
    assert app_cards.intact_sources(api.library, row)
    assert row["front_file"] != row["back_file"] and not grader.pair_digest(api.library, row)
    with pytest.raises(app.ApiError):
        api.ai_grade_card(row["card_id"])
    view = api.state()["cards"][0]
    assert not view["ai_grade"] and not view["grading_gain"], (view["ai_grade"], view["grading_gain"])


def test_changed_archived_measurement_cannot_adopt_a_legacy_grade(saved, monkeypatch):
    api = saved
    row, = app.read_catalogue(api.library)[1]
    cid = row["card_id"]
    assert not row.get(grader.AI_EVIDENCE) and grader.current_estimate(row)
    def change_reading(root, rows, whole):
        changed = rows[0]
        changed["centering_worst"] = "59"
        source = grader.measurement_source(root, changed)
        assert source
        changed[scan_backing.MEASURE_MEDIA] = grader.measurement_seal(source, changed, changed)
        scan_backing.bind_assessment(whole, changed)

    monkeypatch.setattr(measurement_review, "measure_centering", change_reading)
    view = api.measure_card(cid)
    assert view["measurement_run"]["saved"] == 1
    current, = app.read_catalogue(api.library)[1]
    assert current["ai_grade"] == "9" and current["centering_worst"] == "59"
    assert not evidence_checks.problem(api.library, [current], cid, grading=True)
    assert not view["ai_grade"] and not view["grading_gain"], (view["ai_grade"], view["grading_gain"])
