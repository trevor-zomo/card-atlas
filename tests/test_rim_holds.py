"""An edge warning belongs to the face that supplied it, independently of grading trials."""

import json

import pytest
from PIL import Image, ImageDraw

from card_grading import (
    app_cards,
    card_evidence,
    condition,
    confidence,
    defects,
    edge_review,
    grade_explanation,
    grader,
    prices,
    scan_backing,
    scans,
)

MAT = (188, 196, 205)
PAPER = (246, 238, 222)


def scan(dpi=300, *patterns, marker="top"):
    s = dpi // 300
    image = Image.new("RGB", (770*s, 1070*s), MAT)
    image.paste(PAPER, (10*s, 10*s, 760*s, 1060*s))
    image.paste((100, 155, 143), (60*s, 60*s, 710*s, 1010*s))
    scans.mark_edge(image, marker)
    if "middle" in patterns:
        image.paste(MAT, (0, 370*s, 25*s, 411*s))
    if "tip" in patterns:
        ImageDraw.Draw(image).polygon(((0, 0), (36*s, 0), (0, 36*s)), fill=(0, 0, 0))
    if "near" in patterns:
        ImageDraw.Draw(image).ellipse((4*s, 24*s, 16*s - 1, 36*s - 1), fill=MAT)
    return image


def source(dpi=300, **changes):
    data = dict(dpi=dpi, cut=False, paired=True, raw=dict.fromkeys(scan_backing.EDGES, dpi // 50),
                saved=dict.fromkeys(scan_backing.EDGES, 10), overhang={"leading": 0, "trailing": 0}) | changes
    row = dict(capture_source="scanner", card_size="standard", dpi=str(dpi), source_digest="1"*64,
               load_id="a"*32, card_id="A-0001", front_file="front.jpg", back_file="back.jpg")
    for i, side in enumerate(("front", "back"), 2):
        row[side + "_input_sha256"] = str(i)*64
        row[side + "_crop_sha256"] = str(i + 2)*64
        row[side + "_backing"] = json.dumps(data)
        row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
    return row


@pytest.mark.parametrize("dpi", [300, 600])
def test_warning_holds_grade_but_keeps_raw_wear_marks_and_counts(dpi):
    front, back = scan(dpi, "middle", "near"), scan(dpi, "tip")
    inputs = [(front, back, False, dpi)]
    raw = app_cards.measure_images(inputs, dpi)
    receipt = source(dpi)
    result = app_cards.measure_images(inputs, dpi, sources=[receipt])
    assert result["edge_review"] == "front left edge at 36% from top|front left edge near top-left corner"
    assert result["corner_tip_review"] == "back top-left corner"
    assert result.items() >= raw.items()
    assert result["condition_grade"] and prices.scan_grade(raw)
    scan_backing.bind_assessment([receipt], result)
    row = receipt | result
    assert not scan_backing.issue(row)
    assert scan_backing.issue(row | {"corner_tip_review": ""}) == "record"
    assert prices.scan_grade(row) is None and not grader.batch_eligible(row)
    assert confidence.ai_issue(row).action == "inspect"
    assert app_cards.card_view(row)["corner_wear"] == raw["corner_wear"]
    assessment = app_cards.card_view(row)["grade_review"]
    assert assessment["ai_paused"] and assessment["prediction"] is None
    detail = assessment["explanation"]["factors"][1]["detail"]
    assert "front left edge at 36% from top" in detail and "back top-left corner" in detail
    assert "Locations follow this scan" in detail
    group = row | {scan_backing.ASSESSMENT: row[scan_backing.ASSESSMENT] + "|" + "f"*64}
    _, factors = grade_explanation.limits(group, 4, 4, None, dpi)
    assert "Locations follow the first scan" in factors[1]["detail"]
    for side, first, second in (("front", front, back), ("back", back, front)):
        view = defects.inspect(first, dpi, side, other=second, review_source=receipt)
        report = view["defects"]
        compact = card_evidence.project(view | {"image_sha256": "a"*64})
        assert compact["edge_review"] == result["edge_review"]
        assert compact["corner_tip_review"] == result["corner_tip_review"]
        assert report["edge_review"] == result["edge_review"]
        assert report["corner_tip_review"] == result["corner_tip_review"]
        assert report["ceiling"] is report["without_shadows"] is None and report["limiters"] == []
        assert view["corners_seen"] == 4


def test_warning_from_one_pass_survives_all_passes_and_every_trial():
    good, gap, tip = scan(), scan(300, "middle"), scan(300, "tip")
    passes = [(good, good, False, 300), (good, tip, False, 300), (gap, good, False, 300)]
    for inputs in (passes, passes[::-1], passes + [passes[1]]):
        result = app_cards.measure_images(inputs, 300, sources=[source()] * len(inputs))
        assert result["edge_review"] == "front left edge at 36% from top"
        assert result["corner_tip_review"] == "back top-left corner"
        assert prices.scan_grade(result) is None
    # A quieter pair, a rescan or a projection at another scale cannot cancel a group hold.
    prior = defects.inspect(good, 300, "front", other=good)["defects"]
    assert prior["ceiling"] is not None
    view = defects.inspect(good, 300, "front", other=good, rescans=[(good, 300, False)],
                           review_source=source() | result, with_severity=True, with_recovery=True, limits_of=prior)
    report = view["defects"]
    assert report["edge_review"] == result["edge_review"]
    assert report["corner_tip_review"] == result["corner_tip_review"]
    assert report["ceiling"] is report["severity"]["baseline"] is report["precision"]["baseline"] is None
    assert report["severity"]["scores"] == [None] and not report["limiters"]
    for region in (*report["edges"].values(), *report["corners"].values()):
        assert all(v is None for k, v in region.items() if k.startswith("without_"))


def test_mid_edge_does_not_need_a_successful_corner_look(monkeypatch):
    image = scan(300, "middle")
    monkeypatch.setattr(condition, "_outline", lambda *args: None)
    row = app_cards.measure_images([(image, None, False, 300)], 300, sources=[source()])
    assert row["edge_review"] == "front left edge at 36% from top"
    assert row["corners_seen"] == "0" and not row["condition_grade"] and not row["measured_sites"]
    assert "corner_tip_review" not in row
    view = defects.inspect(image, 300, "front", review_source=source())
    assert view["defects"]["edge_review"] == row["edge_review"]


def test_tied_feed_edges_are_all_excluded_and_trials_never_count(monkeypatch):
    image = scan(300, "middle", "tip")
    calls = []
    original = edge_review.Review.observe

    def record(self, image, side, dpi, face, excluded):
        calls.append((side, excluded))
        original(self, image, side, dpi, face, excluded)

    monkeypatch.setattr(condition, "scan_start_candidates", lambda _: ("bottom", "left"))
    monkeypatch.setattr(edge_review.Review, "observe", record)
    inputs = [(image, None, True, None, 300)]
    result = condition.assess_scans(inputs, 300, review_sources=[source()])
    assert not result.reviews
    trial = condition.assess_scans(inputs, 300, feed_edges=[("bottom", "")], review_sources=[source()])
    assert not trial.reviews
    assert calls == [("front", ("bottom", "left"))]


def test_unsupported_locations_never_borrow_clearance_from_a_different_pass():
    bad = (scan(300, "middle", "tip"), scan(300, "near"), False, 300)
    quiet = (scan(), scan(), False, 300)
    receipts = [source(shadows=["left"]), source()]
    result = app_cards.measure_images([bad, quiet], 300, sources=receipts)
    assert set(result["backing_sites"].split("|")) == scan_backing.SITES
    assert not result.keys() & {"edge_review", "corner_tip_review"}
    unsupported = source(cut=True)
    assert not edge_review._sites(unsupported, bad[0], 300, "front") & {"left", "top-left"}
    # The opposite corner still has its own support even if the whole side does not.
    local = scans.rotated_card(scan(300, "near"), 270)
    scans.mark_edge(local, "top")
    got = app_cards.measure_images([(local, None, True, 300)], 300, sources=[unsupported])
    assert got["edge_review"] == "front bottom edge near bottom-left corner"


def test_source_and_calibration_are_checked_before_sampling():
    image = scan(300, "middle", "tip")
    valid = source()
    assert edge_review._sites(valid, image, 300, "front")
    for bad in ({"dpi": "600"}, {"capture_source": "photo"}, {"card_size": "mini"}, {"source_digest": ""},
                {"folder_originals": "yes"}, {"front_crop_sha256": ""}, {"front_backing_sha256": ""},
                {"backing_sites": "missing"}, {"capture_checks": '[{"code":"pair"}]'},
                {"front_backing": "{}"}, {"front_input_sha256": ""}):
        assert not edge_review._sites(valid | bad, image, 300, "front")
    assert not edge_review._sites(source(paired=False), image, 300, "front")
    assert not edge_review._sites(valid, image, 304, "front")
    assert not edge_review._sites(valid, image.convert("L"), 300, "front")
    assert not edge_review._sites(valid, image.convert("RGBA"), 300, "front")
    image.info["dpi"] = (300, 600)
    assert not edge_review._sites(valid, image, 300, "front")
    image.info.clear()
    assert not edge_review._sites(valid, image, 300, "front")


def test_restricted_site_list_and_unapplied_tilt_cannot_supply_a_location():
    image = scan(300, "middle", "tip")
    clear = source()
    evidence = condition.assess_scans([(image, None, False, None, 300)], 300, review_sources=[clear],
                                      support=[{"front": {"bottom-left"}, "back": set()}])
    assert not evidence.reviews
    face = condition._measure_face(image, 300, "front", None, "")
    check = edge_review.Review(clear)
    face.tilt, face.plan = 2.5, None
    check.observe(image, "front", 300, face, ())
    assert not edge_review.columns([check])


def test_unverified_captures_and_sensitivity_trials_do_not_emit_warnings():
    images = [(scan(300, "middle"), scan(300, "tip"), False, 300)]
    for source_list in (None, [{}], [source() | {"capture_source": "photo"}], [source(paired=False)]):
        row = app_cards.measure_images(images, 300, sources=source_list)
        assert "edge_review" not in row and "corner_tip_review" not in row
    view = defects.inspect(images[0][0], 300, "front", other=images[0][1])["defects"]
    assert "edge_review" not in view and "corner_tip_review" not in view


def test_orientation_of_the_hold_follows_the_actual_aligned_grid():
    image = scan(300, "middle", "tip")
    for turn, expected in enumerate([
        ("left edge at 36% from top", "top-left"),
        ("top edge at 64% from left", "top-right"),
        ("right edge at 64% from top", "bottom-right"),
        ("bottom edge at 36% from left", "bottom-left"),
    ]):
        pair = (scans.rotated_card(image, 90 * turn), None, False, 300)
        row = app_cards.measure_images([pair], 300, sources=[source()])
        assert row["edge_review"] == "front " + expected[0]
        assert row["corner_tip_review"] == f"front {expected[1]} corner"


def test_realignment_of_a_linked_jpeg_preserves_the_group_hold_and_its_location(tmp_path):
    first, again = _archived_group(tmp_path, "middle", "front", False, turn_second=True)
    assert not app_cards.measured_row(tmp_path, first).get("edge_review")
    rows = [again, first]
    for _ in range(2):
        assert app_cards.measure_centering(tmp_path, rows, rows) == 2
        for row in rows:
            assert row["edge_review"] == "front left edge at 36% from top"
            assert row["condition_grade"] and not row["scan_grade"] and not scan_backing.issue(row)
            assert not grader.batch_eligible(row)
            with Image.open(tmp_path / row["front_file"]) as image:
                report = defects.inspect(image, 300, "front", review_source=row)["defects"]
            assert report["edge_review"] == row["edge_review"] and report["ceiling"] is None


def test_a_hold_at_the_saved_scale_cannot_project_trial_ceilings_at_another_scale():
    good = scan()
    report = defects.inspect(good, 300, "front", other=good, with_severity=True,
                             limits_of={"corner_tip_review": "back bottom-right corner"})["defects"]
    assert report["corner_tip_review"] == "back bottom-right corner"
    assert report["ceiling"] is report["severity"]["baseline"] is None


def _archived_group(library, pattern, face, opposite_cut, *, repeat_exposure=0, turn_second=False):
    """Two checked JPEG pairs with real crop, original page and receipt checksums."""
    from card_grading import scanner_evidence

    (library / "images").mkdir()
    rows = []
    for number in (1, 2):
        cid = f"A-{number:04d}"
        row = source() | dict(card_id=cid, batch="A", position=str(number), scanned_at="2026-01-03", status="ok",
                              card_code="1991-TOPPS-1", player="TEST PLAYER", year="1991", brand="TOPPS",
                              card_number="1", price_product=prices.BY_HAND, price_ungraded="4", price_psa9="100",
                              own_grade="9")
        if number == 2:
            row.update(duplicate="rescan", same_as=rows[0]["card_id"])
        folder = library / f"pass-{number}"
        folder.mkdir()
        pages = []
        for page, side in enumerate(("front", "back"), 1):
            image = scan(300, pattern if number == 2 and side == face else "")
            image.paste((180, 68, 41), (204, 176, 459, 455 if side == "back" else 575))
            image.paste((241, 208, 32), (317, 616, 590, 819))
            if number == 2 and repeat_exposure:
                # An independent pass has new samples on both faces, even when the print is unchanged.
                image = image.point(lambda value: value + repeat_exposure)
            if number == 2 and turn_second:
                image = scans.rotated_card(image, 180)
            crop = library / "images" / f"{cid}-{side}.jpg"
            image.save(crop, quality=96, dpi=(300, 300), comment=image.info["comment"])
            row[side + "_file"] = str(crop.relative_to(library))
            row[side + "_crop_sha256"] = scanner_evidence.digest(crop)
            if opposite_cut and number == 2 and side != face:
                row[side + "_backing"] = json.dumps(scan_backing.read(row, side) | {"cut": True})

            # Preserve the original stream and exactly its decoded pixels.
            raw = Image.new("RGB", (1296, 1181), MAT)
            # The two pristine passes have identical crops but different
            # placement on the full page. Preserve the intentionally shared
            # original in the mismatched-partner tests.
            x = (raw.width - image.width) // 2
            raw.paste(image, (x + 8 if number == 2 and not pattern else x, 0))
            jpeg = folder / f"page_{page:04d}.jpg"
            tiff = jpeg.with_suffix(".tif")
            raw.save(jpeg, quality=100)
            with Image.open(jpeg) as saved:
                saved.save(tiff, dpi=(300, 300))
            pages.append(dict(page=page, side=side, transfer="JPEG", expected_lines=1181,
                              received_lines=1181, width=1296, bytes=jpeg.stat().st_size,
                              sha256=scanner_evidence.digest(jpeg), tiff_sha256=scanner_evidence.digest(tiff)))

        # These archived 300 dpi pairs use the saved duplex readback route.
        driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default",
                      advertised_modes=["native", "overscan-end"], overscan_requested=True,
                      verified_window_px=[625, 0, 1296, 1181], verified_dpi=300, verified_color_bits=24,
                      settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100,
                                "resolution": 300, "adf-crp": 0, "adf-skew": 0}, pages=pages)
        scanner_evidence.atomic_json(folder / "sane.json", driver)
        load = scanner_evidence.archive(folder, library, {})
        assert load.supports_margins()
        row.update(load_id=load.key, source_digest=load.record["source_digest"],
                   manifest_sha256=scanner_evidence.digest(load.pages[0].parent / "manifest.json"))
        for side, page in zip(("front", "back"), load.pages, strict=True):
            row[side + "_original"] = str(page.relative_to(library))
            row[side + "_input_sha256"] = load.record["files"][page.name]
            row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
        assert app_cards.intact_sources(library, row)
        rows.append(row)
    assert rows[0]["load_id"] != rows[1]["load_id"]
    return rows


_INTERRUPTIONS = [
    ("middle", "front", "turn"), ("tip", "back", "turn"),
    ("tip", "back", "note"), ("near", "front", "note"),
    ("tip", "back", "other"), ("near", "front", "other"),
]


def _linked_observations(tmp_path, pattern, side, edit, *, repeat_exposure):
    from threading import RLock

    from card_grading import app, app_settings, capture
    from card_grading.app_card_ops import CardOpsMixin

    class Review(CardOpsMixin):
        mac_reader_only = False
        require_external_services = app.CardApp.require_external_services
        library, lock = tmp_path, RLock()

        def _require_idle_writer(self):
            pass

        def settings(self):
            return app_settings.DEFAULT_SETTINGS

    api = Review()
    rows = _archived_group(tmp_path, pattern, side, edit == "other", repeat_exposure=repeat_exposure)
    assert app_cards.measure_centering(tmp_path, rows, rows) == 2
    app_settings.write_catalogue(tmp_path, list(rows[0]), rows)
    first, peer = rows
    if edit == "turn":
        api.rotate_card(peer["card_id"], side, 180)
    elif edit == "note":
        api.update_card(peer["card_id"], {"note": capture.NOTE_CUT_OFF})
    return api, first, peer


@pytest.mark.parametrize("pattern,side,edit", [*_INTERRUPTIONS, ("", "front", "turn")])
def test_linked_observations_survive_a_turn_or_a_cut_on_the_other_page(tmp_path, capsys, pattern, side, edit):
    from card_grading import app_settings, evidence_checks

    api, first, peer = _linked_observations(tmp_path, pattern, side, edit, repeat_exposure=-1 if pattern else 0)
    if pattern:
        assert all(first[s + "_input_sha256"] != peer[s + "_input_sha256"] for s in ("front", "back"))
    for _ in range(2):
        _, current = app_settings.read_catalogue(tmp_path)
        assert all(set(row["backing_sites"].split("|")) == scan_backing.SITES for row in current)
        view = api._card_result(current[0], current)
        if pattern:
            field = "corner_tip_review" if pattern == "tip" else "edge_review"
            assert view[field].startswith(side + " ") and not view["scan_grade"] and not view["grading_gain"]
            assert view["grade_review"]["ai_paused"]
        else:
            assert not evidence_checks.holds(tmp_path, current, grading=True)
            assert view["scan_grade"] == "9" and view["grading_gain"] == "71.00"
        assert api.measure_card(first["card_id"])["measurement_run"]["unchanged"] == 1
    prices.main(["--library", str(tmp_path)])
    assert (first["card_id"] in capsys.readouterr().out) == (not pattern)


@pytest.mark.parametrize("pattern,side,edit", _INTERRUPTIONS)
def test_same_original_with_different_partners_preserves_findings_but_holds_both_pairs(
        tmp_path, monkeypatch, pattern, side, edit):
    from card_grading import app_settings, evidence_checks, scanner_evidence

    api, first, peer = _linked_observations(tmp_path, pattern, side, edit, repeat_exposure=0)
    other = "front" if side == "back" else "back"
    assert first[other + "_input_sha256"] == peer[other + "_input_sha256"]
    assert first[side + "_input_sha256"] != peer[side + "_input_sha256"]

    def forbidden(*args, **kwargs):
        pytest.fail("An ambiguous pair reached the grader")

    api.grader_state = forbidden
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    monkeypatch.setattr(grader, "_request_grade", forbidden)
    _, saved = app_settings.read_catalogue(tmp_path)
    expected = {row["card_id"]: "pair" for row in (first, peer)}
    assert evidence_checks.holds(tmp_path, saved) == expected
    assert evidence_checks.holds(tmp_path, saved, grading=True) == expected
    field = "corner_tip_review" if pattern == "tip" else "edge_review"
    for row in saved:
        assert row[field].startswith(side + " ")
        if edit in ("turn", "note"):
            assert not row.get("scan_grade") and not row.get("condition_grade")
            assert not row.get("corners_seen") and not row.get("backing_sites")
        assert app_cards.intact_sources(tmp_path, row)
        view = api._card_result(row, saved)
        assert view["grade_review"]["ai_paused"] and not view["scan_grade"] and not view["grading_gain"]
        with pytest.raises(app_settings.ApiError):
            api.ai_grade_card(row["card_id"])
        with pytest.raises(app_settings.ApiError):
            api.measure_card(row["card_id"])
    _, reopened = app_settings.read_catalogue(tmp_path)
    assert reopened == saved
    for row in reopened:
        assert app_cards.intact_sources(tmp_path, row)
        for face in ("front", "back"):
            original = tmp_path / row[face + "_original"]
            assert scanner_evidence.digest(original) == row[face + "_input_sha256"]
            assert scanner_evidence.digest(tmp_path / row[face + "_file"]) == row[face + "_crop_sha256"]


def test_batch_reader_does_not_turn_a_linked_pair_with_a_reused_original(tmp_path, monkeypatch):
    from card_grading import app, evidence_checks, identify, page_identity

    rows = _archived_group(tmp_path, "middle", "front", False)
    for row in rows:
        row["card_code"] = "1991-TOPPS-1-PLAYER"
    assert app_cards.measure_centering(tmp_path, rows, rows) == 2
    assert rows[0]["edge_review"].startswith("front ")
    app.write_catalogue(tmp_path, list(rows[0]), rows)
    before = app.read_catalogue(tmp_path)[1]
    assert page_identity.disputed(tmp_path, before) == {r["card_id"] for r in rows}
    assert set(evidence_checks.holds(tmp_path, before, grading=True).values()) == {"pair"}
    monkeypatch.setattr(identify, "upright_rotation", lambda *a: pytest.fail("rotated disputed pages"))
    monkeypatch.setattr(identify, "read_card", lambda *a: pytest.fail("read disputed pages"))
    identify.identify_library(tmp_path, workers=1, redo=True)
    assert app.read_catalogue(tmp_path)[1] == before
    assert all(app_cards.intact_sources(tmp_path, row) for row in before)


@pytest.mark.parametrize("reader", ["device", "batch"])
def test_a_reader_turn_refreshes_only_the_previously_approved_group(tmp_path, reader, monkeypatch):
    from card_grading import app, evidence_checks, identify, page_identity

    # Keep the same rim defect, with independent exposure on both faces.
    rows = _archived_group(tmp_path, "middle", "front", False, repeat_exposure=-1)
    assert not page_identity.disputed(tmp_path, rows)
    for row in rows:
        row["card_code"] = "1991-TOPPS-1-PLAYER"
    assert app_cards.measure_centering(tmp_path, rows, rows) == 2
    assert rows[0]["edge_review"].startswith("front ")
    original = rows[1]["front_crop_sha256"]
    app.write_catalogue(tmp_path, list(rows[0]), rows)
    if reader == "device":
        api = app.CardApp(tmp_path, url="", grader_url="")
        try:
            fields = {key: rows[1][key] for key in app_cards.CODE_FIELDS}
            api.device_read_card(rows[1]["card_id"], fields | dict(front_rotation=180, read_by="Apple Vision"))
        finally:
            api.close()
    else:
        monkeypatch.setattr(identify, "upright_rotation", lambda *args: 180)
        monkeypatch.setattr(identify, "read_card", lambda *args: (
            dict(player="TEST PLAYER"), dict(player="TEST PLAYER", year="1991", brand="TOPPS", card_number="1")))
        identify.identify_library(tmp_path, workers=1, redo=True)
    _, current = app.read_catalogue(tmp_path)
    assert current[1]["front_crop_sha256"] != original
    assert current[1].get("image_revision") and current[1]["image_revision"] != rows[1].get("image_revision")
    assert evidence_checks.joint_measurement(tmp_path, current)
    assert all(row["edge_review"].startswith("front ") and not row["scan_grade"] for row in current)


@pytest.mark.parametrize(("pattern", "side", "field"), [
    ("near", "front", "edge_review"), ("tip", "back", "corner_tip_review"),
])
def test_only_current_joint_warnings_are_shown_before_another_review(tmp_path, pattern, side, field):
    from card_grading import app, app_settings, evidence_checks
    from test_protection_activity_restore import _open_app

    _, first, _ = _linked_observations(tmp_path, pattern, side, "turn", repeat_exposure=-1)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    columns, rows = app_settings.read_catalogue(tmp_path)
    assert evidence_checks.joint_measurement(tmp_path, rows)
    saved = rows[0][field]
    assert saved.startswith(side + " ")

    def projected(card):
        assert not card["scan_grade"] and not card["grading_gain"] and not card["ai_grade"]
        assert not card["corners_seen"] and not card["back_corners_seen"]
        assert card["grade_review"]["ai_paused"]
        return card[field]

    for valid in (True, False):
        if not valid:
            rows[1][scan_backing.MEASURE_MEDIA] = "b" * 64
            app_settings.write_catalogue(tmp_path, columns, rows)
            assert not evidence_checks.joint_measurement(tmp_path, rows)
        service = _open_app(tmp_path)
        try:
            single = service._card_result(rows[0], rows)
            state = next(card for card in service.state()["cards"] if card["card_id"] == first["card_id"])
            assert projected(single) == projected(state) == (saved if valid else "")
            if valid:
                assert scan_backing.REVIEW_SIGNALS[field] in single["grade_review"]["limiter"]
        finally:
            service.close()
        assert app_settings.read_catalogue(tmp_path)[1][0][field] == saved
