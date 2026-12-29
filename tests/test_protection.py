"""A sleeve or holder can aid cataloguing, but its rim and reflections are not card evidence."""

import base64
import io
import time
import urllib.error
import urllib.request

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import (  # noqa: E402
    activity,
    app,
    app_cards,
    backup,
    calibration,
    capture,
    capture_quality,
    grader,
    grading_plan,
    measurement_review,
    prices,
    protection,
    repairs,
    rescan_center,
)
from card_grading.app_settings import ApiError  # noqa: E402

BACKING = (198, 207, 215)
HOLDER = (127, 139, 161)
SLEEVE = (218, 224, 232)


def paper(color=(210, 106, 45), size=(750, 1050)):
    card = Image.new("RGB", size, (7, 9, 14))
    card.paste(color, (56, 56, card.width - 56, card.height - 56))
    return card


def page(rim=HOLDER, *, inset=35, size=(750, 1050), angle=0):
    outside = (820, 1120) if rim == SLEEVE else (894, 1176)
    plastic = Image.new("RGB", outside, rim)
    if rim == SLEEVE:
        plastic.paste((245, 248, 252), (0, 0, 820, 30))
    card = paper(size=size)
    if angle:
        card = card.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=rim, expand=True)
    plastic.paste(card, ((outside[0] - card.width) // 2, inset))
    scan = Image.new("RGB", (1250, 1230), BACKING)
    scan.paste(plastic, ((scan.width - outside[0]) // 2, 20))
    scan.info["dpi"] = (300, 300)
    return scan


def wait(service):
    deadline = time.monotonic() + 10
    while any(service.running(lane) for lane in app.LANES):
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert service.job.state == "done", service.job.message


@pytest.mark.parametrize("rim,angle,dpi", [(HOLDER, 2, 600), (HOLDER, 0, 300), (SLEEVE, 0, 300)])
def test_distinct_outer_contour_and_inner_crop(rim, angle, dpi):
    raw = page(rim, angle=angle, inset=45)
    if dpi == 600:
        raw = raw.resize((raw.width * 2, raw.height * 2))
    else:
        raw = raw.transpose(Image.Transpose.ROTATE_90)
    raw.info["dpi"] = (dpi, dpi)
    analysis = capture.PageAnalysis(raw)
    crop, note = analysis.isolate()
    assert analysis.protected and not note
    assert abs(crop.width / dpi - 2.5) < .07 and abs(crop.height / dpi - 3.5) < .07
    assert capture.size_of(crop, dpi) == "standard"


@pytest.mark.parametrize("dpi", [None, 300])
def test_sideways_holder_covers_the_normal_background_strips(dpi):
    # Very little space at either short end. The left/right strips after a
    # quarter turn contain mostly holder, while top and bottom show backing.
    scan = page().crop((0, 17, 1250, 1199)).transpose(Image.Transpose.ROTATE_90)
    out = io.BytesIO()
    scan.save(out, "JPEG", quality=93, **({"dpi": (dpi, dpi)} if dpi else {}))
    with Image.open(out) as image:
        analysis = capture.PageAnalysis(image, declared=dpi is None)
        card, note, scale = analysis.photo()
        assert analysis.protected and not note and scale == dpi
        assert abs(card.height - 750) < 20 and abs(card.width - 1050) < 20


def test_detection_rejects_print_missing_tips_wrong_sizes_multiple_objects_and_unknown_scale():
    loose = Image.new("RGB", (1250, 1230), BACKING)
    loose.paste(paper(size=(670, 950)), (290, 145))
    outside = page(inset=0)
    multiple = Image.new("RGB", (2500, 1230), BACKING)
    multiple.paste(page(), (0, 0))
    multiple.paste(page(), (1250, 0))
    for image in (loose, page((243, 243, 239)), page(size=(675, 938)), outside, multiple):
        image.info["dpi"] = (300, 300)
        assert not capture.PageAnalysis(image).protected
    image = page()
    image.info.clear()
    assert not capture.PageAnalysis(image).protected
    declared = capture.PageAnalysis(image, declared=True)
    crop, note, dpi = declared.photo()
    assert not note and not dpi and crop.width < 800


def loose_scan(color=(210, 106, 45)):
    image = Image.new("RGB", (778, 1078), BACKING)
    image.paste((245, 245, 238), (14, 14, 764, 1064))
    image.paste(color, (54, 54, 724, 1024))
    return image


def test_mixed_pairs_keep_exact_pages_and_exclude_both_faces_from_grading(tmp_path, monkeypatch):
    scan, plain = tmp_path / "page.tif", tmp_path / "other.png"
    page().save(scan, dpi=(300, 300))
    loose_scan().save(plain, dpi=(300, 300))
    monkeypatch.setattr(capture, "backs_first", lambda margins: [True, False])
    back = tmp_path / "back.png"
    loose_scan((64, 57, 81)).save(back, dpi=(300, 300))
    held, loose = capture.import_cards([capture.CardScan(plain, scan), capture.CardScan(plain, back)],
                                       tmp_path, "Box")
    assert held["protection"] == "detected" and held["status"] == "ok"
    assert not protection.held(loose) and not loose.get("front_original")
    assert (tmp_path / held["front_original"]).read_bytes() == scan.read_bytes()
    assert (tmp_path / held["back_original"]).read_bytes() == plain.read_bytes()
    with Image.open(tmp_path / held["front_file"]) as crop:
        assert crop.width < 800
    assert len(list((tmp_path / "originals" / "Box").iterdir())) == 2
    capture.swap_sides(tmp_path, held)
    assert (tmp_path / held["back_original"]).read_bytes() == scan.read_bytes()
    capture.swap_sides(tmp_path, held)
    assert (tmp_path / held["front_original"]).read_bytes() == scan.read_bytes()
    assert not grader.batch_eligible(held) and not grader.batch_eligible(loose)
    app_cards.measure_centering(tmp_path, [held, loose])
    assert not grader.batch_eligible(held) and grader.batch_eligible(loose)
    assert not app_cards.measured_row(tmp_path, held)
    rows = [loose, held | {"duplicate": "rescan", "same_as": loose["card_id"], "dpi": "600",
                           "capture_source": "photo"}]
    assert app_cards.same_card(rows) and not app_cards.measurement_groups(rows)
    assert app_cards.finest_scans(rows)[loose["card_id"]] == 300
    assert loose["card_id"] not in app_cards.photo_groups(rows)
    assert list(measurement_review.initial_sources(tmp_path, rows, {r["card_id"] for r in rows})) == [loose["card_id"]]


def test_protected_folder_cli_never_starts_scanner(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_into_library", lambda *a, **k: pytest.fail("unexpected scanner request"))
    args = ["--library", str(tmp_path / "library"), "--batch", "Box", "--protected"]
    with pytest.raises(SystemExit, match="2"):
        capture.main(args)
    paper().save(tmp_path / "page.png")
    capture.main([*args, "--from_folder", str(tmp_path), "--single_sided"])
    row, = app.read_catalogue(tmp_path / "library")[1]
    assert row["protection"] == "manual" and row["front_original"] and not row.get("back_original")


def test_protected_is_never_a_calibration_success(tmp_path):
    for n in (1, 2):
        page().save(tmp_path / f"page_{n:04d}.tif", dpi=(300, 300))
    pages = calibration.analyse_pair(tmp_path, 300)
    assert all(p["status"] == "unknown" and p["protection"] == "detected" for p in pages)
    assert all("corners" not in p and "tight_mm" not in p for p in pages)
    assert (tmp_path / "crop_2.jpg").is_file()


def test_old_catalogue_has_explicit_empty_protection_fields():
    view = app_cards.card_view({"card_id": "Loose-0001"})
    assert view["protection"] == view["front_original"] == view["back_original"] == ""
    assert len(view["grade_review"]["explanation"]["factors"]) == 2


def test_photo_checks_import_and_retake_use_the_same_inner_crop_without_dpi(tmp_path, serve_library, monkeypatch):
    raw = capture_quality.jpeg(page())
    encoded = base64.b64encode(raw).decode()
    options = dict(batch="Box", protected=True, preserve_sides=True, cards=[{"front": encoded}],
                   upload_id="protected-photos")
    previews = []
    check = capture_quality.inspect_pair

    def inspect(library, images, *args, **kwargs):
        previews.append(images["front"].size)
        return check(library, images, *args, **kwargs)

    monkeypatch.setattr(capture_quality, "inspect_pair", inspect)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    with serve_library(tmp_path, url="", grader_url="") as (service, _):
        for invalid in ({"protected": "false"}, {"second_look": True}):
            with pytest.raises(ApiError):
                capture_quality.check(service, options | invalid)
        capture_quality.check(service, options)
        service.upload_cards(options)
        wait(service)
        row, = app.read_catalogue(tmp_path)[1]
        cid = row["card_id"]
        detail = repairs.detail(service, cid)
        repairs.preview(service, dict(card_id=cid, version=detail["card"]["version"], side="front", photo=encoded))
        with Image.open(tmp_path / row["front_file"]) as saved:
            assert 740 <= saved.width <= 760 and 1040 <= saved.height <= 1060
            assert previews == [saved.size] * 3
        assert (tmp_path / row["front_original"]).read_bytes() == raw


def test_manual_flag_excludes_stale_evidence_and_keeps_identification_and_guide_prices(tmp_path, serve_library):
    original = tmp_path / "scan.png"
    loose_scan().save(original, dpi=(300, 300))
    back = tmp_path / "back.png"
    loose_scan((64, 57, 81)).save(back, dpi=(300, 300))
    row, = capture.import_cards([capture.CardScan(original, back)], tmp_path, "Box")
    cid = row["card_id"]
    row.update(centering_worst="52", corners_seen="4", back_corners_seen="4", scan_grade="9",
               condition_grade="9", ai_grade="8", ai_model="stale", ai_probs="1 2 3", own_grade="7", value="11.00")
    capture.write_catalogue(tmp_path / "cards.csv", list(row), [row])
    (tmp_path / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa8,source,as_of\n"
        "1990,Topps,431,RANDY JOHNSON,1,23,fixture,2026-01-01\n")
    with serve_library(tmp_path, url="", grader_url="") as (service, _):
        with pytest.raises(ApiError, match="sleeve"):
            service.update_card(cid, {"protection": "detected"})
        stale = activity.version(app.read_catalogue(tmp_path)[1][0])
        view = service.update_card(cid, {"protection": "manual", "_version": stale})
        assert view["grade_review"]["level"] == "unrated"
        assert view["grade_review"]["explanation"]["factors"] == []
        assert view["grade_review"]["front_corners"] is view["grade_review"]["back_corners"] is None
        assert view["review_summary"]["source"] == "owner" and view["own_grade"] == "7"
        with pytest.raises(ApiError, match="changed"):
            service.update_card(cid, {"protection": "", "_version": stale})
        held, = app.read_catalogue(tmp_path)[1]
        assert not any(held.get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS))
        assert service.waiting([held]) == {"measure": [], "read": [held], "grade": []}
        for operation in (service.measure_card, service.ai_grade_card):
            with pytest.raises(ApiError, match="paused"):
                operation(cid)
        with pytest.raises(ApiError, match="paused"):
            service.card_evidence(cid, "front")
        assert not service.inspect_card(cid)["measured"]
        for job in (service.assess, service.ai_grade_batch):
            job({"batch": "Box", "redo": True})
            wait(service)
            assert "paused" in service.job.message
        view = service.update_card(cid, dict(year="1990", player="Randy Johnson", brand="Topps", card_number="431"))
        assert view["price_ungraded"] == "1.00" and view["price_psa8"] == "23.00" and view["value"] == "11.00"
        assert not view["judged_grade"] and not view["worth_grading"] and not view["review_summary"]["comparison"]
        decision = grading_plan.decision(view, None, {}, None, 100, 0, True)
        assert decision["group"] == "hold" and decision["gain"] is None and decision["raw"] == 100
        with pytest.raises(ApiError, match="protected"):
            rescan_center.prepare(tmp_path, dict(batch="Box", second_look=True, rescan_target=cid))
        old = app_cards.card_view(row | {"protection": "manual", "own_grade": "", "price_psa8": "99"})
        assert not any(old.get(k) for k in ("ai_ev", "ai_grade", "condition_grade", "scan_grade", "corners_seen"))
        assert not old["review_summary"]["grade"] and not old["judged_grade"] and not old["long_grade"]
        view = service.update_card(cid, {"protection": "", "_version": view["edit_version"]})
        assert view["own_grade"] == "7" and view["price_psa8"] == "23.00" and not view.get("ai_grade")
        # Removing the flag takes fresh measurements, without reviving the old estimate.
        assert not view["grade_review"]["ai_paused"]
        refreshed, = app.read_catalogue(tmp_path)[1]
        assert grader.batch_eligible(refreshed) and not refreshed["ai_grade"]


def test_upload_originals_preview_rotation_swap_backup_and_access_control(tmp_path, serve_library):
    library = tmp_path / "library"
    library.mkdir()
    app.save_settings(library, {"auto": False, "notify": False})
    front, back = io.BytesIO(), io.BytesIO()
    paper().save(front, "PNG")
    paper((12, 110, 214)).save(back, "JPEG")
    encoded = {"front": base64.b64encode(front.getvalue()).decode(), "back": base64.b64encode(back.getvalue()).decode()}
    options = dict(batch="Box", protected=True, preserve_sides=True, cards=[encoded], upload_id="test-upload")
    with serve_library(library, url="", grader_url="") as (service, url):
        with pytest.raises(ApiError, match="Folder|folder"):
            service.scan({"batch": "Box", "protected": True})
        service.upload_cards(options)
        wait(service)
        assert service.upload_cards(options)["already_added"]
        row, = app.read_catalogue(library)[1]
        cid = row["card_id"]
        assert row["protection"] == "manual"
        assert (library / row["front_original"]).read_bytes() == front.getvalue()
        assert (library / row["back_original"]).read_bytes() == back.getvalue()
        service.rotate_card(cid, "front", 180)
        swapped = service.swap_card(cid)
        assert swapped["back_original"] == row["front_original"]
        assert (library / swapped["back_original"]).read_bytes() == front.getvalue()
        with urllib.request.urlopen(url + "/image/original/" + cid + "/back") as response:
            assert response.headers["Content-Type"] == "image/jpeg" and "no-store" in response.headers["Cache-Control"]
            with Image.open(io.BytesIO(response.read())) as preview:
                assert preview.width == 750 and not preview.getexif()
        with pytest.raises(ApiError, match="original"):
            service.original_image(cid, "../front")
        with pytest.raises(urllib.error.HTTPError) as refusal:
            urllib.request.urlopen(url + "/image/" + row["front_original"])
        assert refusal.value.code == 404
        columns, rows = app.read_catalogue(library)
        rows[0]["front_original"] = row["front_file"]
        capture.write_catalogue(library / "cards.csv", columns, rows)
        with pytest.raises(ApiError, match="original"):
            service.original_image(cid, "front")
    saved = tmp_path / "backup"
    saved.mkdir()
    backup.back_up(library, saved)
    assert (saved / library.name / row["front_original"]).read_bytes() == front.getvalue()


def test_originals_are_frozen_before_review_and_restored_with_deleted_card(tmp_path, serve_library):
    source = tmp_path / "front.png"
    paper().save(source)
    before = source.read_bytes()

    def change_during_review(*args):
        paper((33, 12, 170)).save(source)
        return {}

    library = tmp_path / "library"
    row, = capture.import_cards([capture.CardScan(source, None)], library, "Box",
                                protected=True, on_check=change_during_review)
    archived = library / row["front_original"]
    assert source.read_bytes() != before and archived.read_bytes() == before
    with serve_library(library, url="", grader_url="") as (service, _):
        old, = app.read_catalogue(library)[1]
        event = service.delete_card(row["card_id"], version=activity.version(old))
        assert not archived.exists()
        activity.undo(service, {"id": event["activity_id"]})
        assert archived.read_bytes() == before
        assert protection.held(app.read_catalogue(library)[1][0])


def test_import_refuses_redirected_originals_directory(tmp_path):
    source = tmp_path / "front.png"
    paper().save(source)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    (library / "originals").symlink_to(outside, target_is_directory=True)
    with pytest.raises(capture.CaptureError, match="outside"):
        capture.import_cards([capture.CardScan(source, None)], library, "Box", protected=True)
    assert not list(outside.iterdir()) and not app.read_catalogue(library)[1]


@pytest.mark.parametrize("held_index", [0, 1])
def test_a_second_look_never_automatically_combines_plastic_with_loose_paper(tmp_path, serve_library, held_index):
    source = tmp_path / "front.png"
    paper().save(source, dpi=(300, 300))
    pair = capture.CardScan(source, source)
    rows = capture.import_cards([pair, pair], tmp_path, "Box")
    for row in rows:
        row.update(card_code="one", player="PLAYER", same_as="", duplicate="")
    rows[1]["second_look"] = "yes"
    rows[held_index]["protection"] = "detected"
    capture.write_catalogue(tmp_path / "cards.csv", [], rows)
    with serve_library(tmp_path, url="", grader_url="") as (service, _):
        rescan_center.join(service, app.Job("Review", False))
        _, waiting = app.read_catalogue(tmp_path)[1]
        assert waiting["second_look"] == "review" and waiting["rescan_reason"] == protection.PAIR_REVIEW
        assert not waiting.get("same_as") and not waiting.get("scan_grade")


def partial_wrap(*, left=20, right=20, height=390, colour=(145, 156, 169),
                 gap=0, printed=False, shadow=False, angle=0):
    """A standard cream card with a partial, cool outside layer on both long sides."""
    backing = (195, 204, 212)
    image = Image.new("RGB", (1250, 1230), backing)
    start, stop = (250 + left, 1000 - right) if printed else (250, 1000)
    image.paste(colour, (start - left, 260, stop + right, 260 + height))
    if gap:
        image.paste(backing, (start - gap, 260, stop + gap, 260 + height))
    if shadow:
        for i in range(left):
            grey = tuple(v - round(52 * i / left) for v in backing)
            image.paste(grey, (start - left + i, 260, stop + right - i, 260 + height))
    image.paste((240, 230, 221), (start, 90, stop, 1140))
    image.paste((106, 29, 26), (start + 40, 180, stop - 40, 1030))
    if angle:
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=backing)
    image.info["dpi"] = (300, 300)
    return image


@pytest.mark.parametrize("angle", [0, 2, -3])
def test_partial_layer_is_a_hold_even_without_complete_outer_contour(angle):
    image = partial_wrap(angle=angle)
    for rotation in (None, Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_270):
        page = image if rotation is None else image.transpose(rotation)
        assert capture.PageAnalysis(page).protected


@pytest.mark.parametrize("changes", [
    {"left": 0, "right": 0}, {"left": 0}, {"right": 0}, {"height": 60},
    {"colour": (149, 129, 110)}, {"printed": True}, {"shadow": True}, {"gap": 10},
])
def test_partial_layer_requires_two_sustained_separate_borders(changes):
    assert not capture.PageAnalysis(partial_wrap(**changes)).protected


def test_partial_layer_missing_scale_requires_explicit_declaration():
    image = partial_wrap()
    image.info.clear()
    assert not capture.PageAnalysis(image).protected
    assert capture.PageAnalysis(image, declared=True).protected
