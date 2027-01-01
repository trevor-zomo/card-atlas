"""A fragment of a printed border is not its full width, even after alignment."""

from contextlib import closing

import numpy as np
import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    catalogue,
    centering,
    evidence_checks,
    grader,
    measurement_review,
    prices,
    repairs,
    rescan_center,
    scan_backing,
    scans,
)
from prior_seal import prior_seal


def paper(top=100, bottom=100, *, clip="", amount=0, reverse=False):
    margin = 14
    card = Image.new("RGB", (1500, 2100), (244, 241, 226))
    card.paste((128, 30, 32) if not reverse else (33, 95, 125), (100, top, 1400, 2100 - bottom))
    card.paste((17, 77, 28), (400, 301, 805, 509))
    img = Image.new("RGB", (1500 + 2 * margin, 2100 + 2 * margin), (198, 207, 215))
    img.paste(card, (margin, margin))
    if clip:
        crop = margin + amount
        img = img.crop((0, crop if clip == "top" else 0, img.width, img.height - (crop if clip == "bottom" else 0)))
        scans.mark_edge(img, clip)
    return img


@pytest.mark.parametrize("rotate", range(4))
def test_complete_plain_edge_wins_over_a_fragment_in_every_orientation(rotate):
    readings = []
    for direction, pixels in (("", 0), ("top", 84)):
        image = paper(136, 64, clip=direction, amount=pixels).rotate(-90 * rotate, expand=True)
        loss = scan_backing.AXES[rotate] if direction else ""
        readings.append(centering.measure_centering(image, loss))
    a, b = readings
    assert a and b and not b.made_up
    assert a.worst == pytest.approx(68)
    for values in ([a, b], [b, a]):
        for support in (None, [set(), set()]):
            result = centering.combined(values, support=support)
            assert result.worst == pytest.approx(68)
            assert result.top_bottom == a.top_bottom and result.left_right == a.left_right


def test_plain_border_opposite_rescans_use_each_genuine_edge_exactly_once():
    first = paper(140, 60, clip="top", amount=60)
    second = paper(140, 60, clip="bottom", amount=15)
    raw = app_cards.measure_images([(first, None, True, 600), (second, None, True, 600)], 600)
    assert raw["centering_top_bottom"] == "70/30"
    assert not raw.get("centering_cropped") and not raw.get("centering_inferred")
    assert prices.centring_grade(raw) == 8


@pytest.mark.parametrize("face", ["front", "back"])
def test_a_clipped_rescan_cannot_promote_the_estimate_on_either_face(face):
    def pair(lost):
        front = (136, 64) if face == "front" else (100, 100)
        back = (160, 40) if face == "back" else (100, 100)
        side = "top" if lost else ""
        return (
            paper(*front, clip=side, amount=84 if face == "front" else 30),
            paper(*back, clip=side, amount=90 if face == "back" else 30, reverse=True),
            lost,
            600,
        )

    a, b = pair(False), pair(True)
    expected = 8 if face == "front" else 9
    baseline = app_cards.measure_images([a], 600)
    assert prices.scan_grade(baseline) == expected
    for images in ([a, b], [b, a]):
        result = app_cards.measure_images(images, 600)
        assert result["corners_seen"] == result["back_corners_seen"] == "4"
        assert result["centering_top_bottom"] == baseline["centering_top_bottom"]
        assert result["condition_grade"] == baseline["condition_grade"]
        assert prices.scan_grade(result) == expected


def input_folder(parent, second=False):
    folder = parent / ("again" if second else "first")
    folder.mkdir()
    for s, amount in enumerate((84, 30), 1):
        img = paper(*((136, 64) if s == 1 else (100, 100)), reverse=s == 2)
        # Give the two simulated faces distinct, asymmetric artwork for registration.
        for j in range(7):
            x, y = 270 + (217 * j + s * 143) % 740, 340 + j * 194
            colors = ("gold", "blue", "lime", "magenta", "darkorange", "teal", "skyblue")
            img.paste(colors[j] if s == 1 else "gold", (x, y, x + 282, y + 125))
            img.paste((35, 28, 9), (x + 33, y + 22, x + 88, y + 88))
        rng = np.random.default_rng(s + 2 * second)
        texture = rng.integers(0, 10, size=(3200, 2400, 1), dtype=np.uint8)
        image = Image.fromarray(texture + np.array([180, 194, 211], dtype=np.uint8))
        image.paste(img.crop((14, 14, 1514, 2114)), (450, -amount if second else 480))
        image.save(folder / f"page_{s:04d}.tif", dpi=(600, 600))
    return folder


def linked(parent, measure_before):
    lib = parent / "Library"
    lib.mkdir()
    app.save_settings(lib, {"auto": False, "notify": False})
    (first,) = capture.import_folder(input_folder(parent), lib, "Box")
    code = dict(player="NOLAN RYAN", brand="FLEER", year="1981", card_number="533")
    cid = first["card_id"]
    with closing(app.CardApp(lib, "", "")) as api:
        api.update_card(cid, code)
        if measure_before:
            api.measure_card(cid)
        (first,) = app.read_catalogue(lib)[1]
        assert first["front_original"].endswith("page_0001.tif")
        assert not capture.is_cut_off(first)
        if measure_before:
            assert first["centering_top_bottom"] == "68/32" and prices.scan_grade(first) == 8
        delivery = rescan_center.prepare(
            lib,
            dict(
                batch="Box",
                second_look=True,
                rescan_target=cid,
                rescan_stamp=first["scanned_at"],
                rescan_code=first["card_code"],
            ),
        )
        capture.import_folder(input_folder(parent, True), lib, "Box")
        columns, rows = app.read_catalogue(lib)
        first, second = rows
        assert capture.is_cut_off(second), second.get("note")
        assert second["front_original"].endswith("page_0001.tif")
        # Simulate checking the saved edge reminders in Scan repair. The
        # independent physical cut marker must survive this acknowledgement.
        if second.get("capture_checks"):
            detail = repairs.detail(api, second["card_id"])
            repairs.dismiss_quality(api, dict(card_id=second["card_id"], version=detail["card"]["version"]))
            columns, rows = app.read_catalogue(lib)
            first, second = rows
            assert capture.is_cut_off(second)
        second.update(delivery)
        app.write_catalogue(lib, columns, rows)
        api.update_card(second["card_id"], code)
        first, second = app.read_catalogue(lib)[1]
        result = rescan_center.resolve(
            api,
            dict(
                card_id=second["card_id"],
                target_id=cid,
                decision="link",
                stamp=second["scanned_at"],
                target_stamp=first["scanned_at"],
                code=second["card_code"],
            ),
        )
        assert result["linked"]
        if result.get("run_id"):
            spec = measurement_review.history(lib, result["run_id"])
            (change,) = spec["changes"]
            if change["state"] == "pending":
                measurement_review.decide(api, dict(action="apply", run_id=result["run_id"], card_ids=[cid]))
    return lib


@pytest.mark.parametrize("measure_before", [False, True])
def test_accepted_second_look_keeps_the_complete_border_on_reopen(tmp_path, measure_before):
    lib = linked(tmp_path, measure_before)
    with closing(app.CardApp(lib, "", "")) as api:
        rows = app.read_catalogue(lib)[1]
        assert evidence_checks.joint_measurement(lib, rows)
        assert all(r.get("centering_top_bottom") == "68/32" for r in rows)
        row = next(r for r in api.state()["cards"] if r["card_id"] == rows[0]["card_id"])
        assert str(row["scan_grade"]) == "8"


def test_the_linked_measurement_receipt_follows_intake_through_note_edits():
    clear = {"note": "undisturbed"}
    edited = {"note": capture.NOTE_CUT_OFF, "feed_cut_before_edit": "clear"}
    clipped = {"note": capture.NOTE_CUT_OFF}
    restored = {"note": "replaced", "feed_cut_before_edit": "cut"}
    assert capture.is_cut_off(edited) and not capture.intake_cut(edited)
    assert grader.measurement_seal("image", clear, {}) == grader.measurement_seal("image", edited, {})
    assert capture.intake_cut(restored) and capture.intake_cut(clipped)
    assert grader.measurement_seal("image", clipped, {}) == grader.measurement_seal("image", restored, {})
    assert grader.measurement_seal("image", clear, {}) != grader.measurement_seal("image", clipped, {})


@pytest.mark.parametrize("prior", [
    *(f"linked-frame-v{v}:cut-border-v{v+1}" for v in range(2, 11)),
    *(f"cut-border-v{v}" for v in range(3, 12)),
    "linked-frame-v1:cut-border-v2", "cut-border-v2", "cut-border-v1", "stock-frame-v9",
])
def test_previous_cut_border_receipt_pauses_a_combined_estimate(tmp_path, prior):
    lib = linked(tmp_path, True)
    columns, rows = app.read_catalogue(lib)
    first, second = rows
    assert evidence_checks.joint_measurement(lib, rows)
    assert capture.is_cut_off(second)
    source = grader.measurement_source(lib, second)
    assert grader.measurement_seal(source, second, second) in second[scan_backing.MEASURE_MEDIA]
    for row in rows:
        row.update(centering_top_bottom="59/41", centering_worst="59", scan_grade="10")
    old = prior_seal(source, second, second, prior)
    replacement = "|".join(sorted([grader.measurement_key(lib, first), old]))
    for row in rows:
        row[scan_backing.MEASURE_MEDIA] = replacement
    app.write_catalogue(lib, columns, rows)
    before = app.read_catalogue(lib)[1]
    with closing(app.CardApp(lib, "", "")) as api:
        assert not evidence_checks.joint_measurement(lib, rows)
        assert set(evidence_checks.holds(lib, rows, grading=True).values()) == {scan_backing.RECHECK}
        assert not any(r.get("scan_grade") for r in api.state()["cards"])
        assert app.read_catalogue(lib)[1] == before
        assert not api.waiting(rows)["grade"]
        run = api.measure_card(first["card_id"])["measurement_run"]
        assert run["pending"] == 1
        assert app.read_catalogue(lib)[1] == before
        decision = dict(run_id=run["id"], card_ids=[first["card_id"]])
        measurement_review.decide(api, decision | dict(action="apply"))
        current = app.read_catalogue(lib)[1]
        assert evidence_checks.joint_measurement(lib, current)
        assert all(row["centering_top_bottom"] == "68/32" for row in current)
        assert not evidence_checks.holds(lib, current, grading=True)
        measurement_review.decide(api, decision | dict(action="undo"))
        restored = app.read_catalogue(lib)[1]
        assert all(row["centering_top_bottom"] == "59/41" for row in restored)
        assert not any(row.get("scan_grade") for row in api.state()["cards"])


def test_lower_inconsistent_earlier_peer_limit_cannot_be_erased(tmp_path):
    lib = linked(tmp_path, True)
    with closing(app.CardApp(lib, "", "")) as api:
        columns, rows = app.read_catalogue(lib)
        for row in rows:
            row.update(centering_top_bottom="70/30", centering_worst="70", scan_grade="7")
        app.write_catalogue(lib, columns, rows)
        before = app.read_catalogue(lib)[1]
        cid = rows[0]["card_id"]
        _, run = measurement_review.measure(api, before, {cid}, "Disputed limit", preview=True)
        change, = measurement_review._load(lib, run["id"])["changes"]
        assert change["state"] == "protected" and change["unverified_prior"]
        assert change["after"]["centering_top_bottom"] == "68/32"
        with pytest.raises(app.ApiError) as error:
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[cid]))
        assert error.value.status == 409 and app.read_catalogue(lib)[1] == before


@pytest.mark.parametrize("receipt", ["v2", "old", "v9", "absent", "swapped"])
def test_saved_proposal_needs_current_evidence_before_writing(tmp_path, receipt):
    lib = linked(tmp_path, True)
    with closing(app.CardApp(lib, "", "")) as api:
        columns, rows = app.read_catalogue(lib)
        first, second = rows
        for row in rows:
            # The 70/30 reading limits the scan to 8. Do not introduce a
            # second, unrelated dispute about a lower limit on the peer.
            row.update(centering_top_bottom="70/30", centering_worst="70", scan_grade="8")
        app.write_catalogue(lib, columns, rows)
        before = app.read_catalogue(lib)[1]
        _, run = measurement_review.measure(api, before, {first["card_id"]}, "Old proposal", preview=True)
        saved = measurement_review._load(lib, run["id"])
        (change,) = saved["changes"]
        assert change["state"] == "pending"
        after = change["after"]
        assert after["centering_top_bottom"] == "68/32"
        after.update(centering_top_bottom="59/41", centering_worst="59", scan_grade="10")
        change["new"] = 10
        full = grader.measurement_seal(grader.measurement_source(lib, first), first, after)
        if receipt in ("v2", "old", "v9"):
            version = {"v2": "cut-border-v2", "old": "cut-border-v1", "v9": "stock-frame-v9"}[receipt]
            old = prior_seal(grader.measurement_source(lib, second), second, after, version)
            after[scan_backing.MEASURE_MEDIA] = "|".join(sorted([old, full]))
        elif receipt == "absent":
            after.pop(scan_backing.MEASURE_MEDIA)
        # The last case keeps the current seals but changes the proposed reading.
        catalogue.commit_review(lib, lambda db: measurement_review._store(saved, db))
    with closing(app.CardApp(lib, "", "")) as api:
        options = dict(run_id=run["id"], card_ids=[first["card_id"]])
        (display,) = measurement_review.history(lib, run["id"])["changes"]
        assert display["state"] == "pending" and display["remeasure"] and display["new"] is None
        assert "Measure again" in display["reason"]
        with pytest.raises(app.ApiError, match="Measure again") as error:
            measurement_review.decide(api, options | dict(action="apply"))
        assert error.value.status == 409
        assert app.read_catalogue(lib)[1] == before
        assert measurement_review._load(lib, run["id"]) == saved
        measurement_review.decide(api, options | dict(action="dismiss"))
        assert app.read_catalogue(lib)[1] == before
        assert api.state()["stale_measurements"] == 1
        _, repeat = measurement_review.measure(api, before, {first["card_id"]}, "New proposal", preview=True)
        (current,) = measurement_review.history(lib, repeat["id"])["changes"]
        assert not current.get("remeasure") and current["new"] == 8
        measurement_review.decide(api, options | dict(action="dismiss", run_id=repeat["id"]))
        assert api.state()["stale_measurements"] == 0
        _, repeat = measurement_review.measure(api, before, {first["card_id"]}, "Explicit request", preview=True)
        measurement_review.decide(api, options | dict(action="apply", run_id=repeat["id"]))
        assert all(row["centering_top_bottom"] == "68/32" for row in app.read_catalogue(lib)[1])


def test_same_direction_repeats_do_not_supply_the_missing_width():
    a = centering.measure_centering(paper(136, 64, clip="top", amount=84), "top")
    b = centering.measure_centering(paper(136, 64, clip="top", amount=27), "top")
    assert a.cropped == b.cropped == "top"
    assert a.top != b.top
    for x, y in [(a, b), (b, a)]:
        result = centering.combined([x, y])
        assert result.top == x.top and result.cropped == "top" and not result.made_up


def test_a_clipped_strip_cannot_win_by_having_a_backing_label_or_higher_dpi():
    full = centering.Centering(50, 50, 68, 32)
    fragment = centering.measure_centering(paper(136, 64, clip="top", amount=84), "top")
    combined = centering.combined([full, fragment.scaled(0.5)], support=[set(), set(scan_backing.AXES)])
    assert combined == full


def test_inspect_card_marks_clipped_plain_border_and_discloses_linked_single_exposure(tmp_path):
    lib = tmp_path / "Library"
    (lib / "images").mkdir(parents=True)
    app.save_settings(lib, {"auto": False, "notify": False})

    def textured(top, bottom, *, clip="", amount=0, reverse=False):
        img = paper(top, bottom, reverse=reverse)
        for j in range(7):
            x, y = 270 + (217 * j + (2 if reverse else 1) * 143) % 740, 340 + j * 194
            colors = ("gold", "blue", "lime", "magenta", "darkorange", "teal", "skyblue")
            img.paste(colors[j] if not reverse else "gold", (x, y, x + 282, y + 125))
            img.paste((35, 28, 9), (x + 33, y + 22, x + 88, y + 88))
        if clip:
            crop = 14 + amount
            img = img.crop((0, crop if clip == "top" else 0, img.width, img.height - (crop if clip == "bottom" else 0)))
            scans.mark_edge(img, clip)
        return img

    # Earlier exposure clipped on top (~45/55 visible) paired with complete 66/34 rescan.
    clipped_front = textured(132, 68, clip="top", amount=77)
    full_front = textured(132, 68)
    back = textured(100, 100, reverse=True)
    clipped_front.save(lib / "images/first_front.jpg", dpi=(600, 600), quality=95,
                       comment=clipped_front.info.get("comment", b""))
    back.save(lib / "images/first_back.jpg", dpi=(600, 600), quality=95)
    full_front.save(lib / "images/second_front.jpg", dpi=(600, 600), quality=95)
    back.save(lib / "images/second_back.jpg", dpi=(600, 600), quality=95)

    first = dict(
        card_id="Box-0001", batch="Box", front_file="images/first_front.jpg",
        back_file="images/first_back.jpg", dpi="600", status="ok", note=capture.NOTE_CUT_OFF,
    )
    second = dict(
        card_id="Box-0002", batch="Box", front_file="images/second_front.jpg",
        back_file="images/second_back.jpg", dpi="600", status="ok", note="",
        duplicate="rescan", same_as="Box-0001",
    )
    app_cards.measure_centering(lib, [first, second], [first, second])
    assert first["centering_top_bottom"] == "66/34"
    assert not first.get("centering_cropped") and not first.get("centering_inferred")
    app.write_catalogue(lib, list(first | second), [first, second])

    with closing(app.CardApp(lib, "", "")) as api:
        earlier = api.inspect_card("Box-0001")
        assert earlier["measured"] is True
        assert earlier["cropped_edge"] == "top"
        assert "inferred_edge" not in earlier
        assert earlier["top_ratio"] == pytest.approx(44.7, abs=0.8)
        assert earlier["left_ratio"] == pytest.approx(50.0, abs=0.5)

        # Boundary inspection keeps genuine non-feed corners and corner loupe crops intact.
        boundary_view = api.inspect_boundary("Box-0001", "front")
        assert boundary_view["cut_edge"] == "top"
        assert boundary_view["print_path"] is None
        assert boundary_view["corners_seen"] == 2
        assert boundary_view["corners"]["tl"]["point"] is None
        assert boundary_view["corners"]["tr"]["point"] is None
        assert boundary_view["corners"]["bl"]["point"] is not None
        assert boundary_view["corners"]["br"]["point"] is not None
        for code in ("tl", "tr", "bl", "br"):
            crop, _ = api.corner_image("Box-0001", "front", code)
            assert len(crop) > 0

        complete = api.inspect_card("Box-0002")
        assert complete["measured"] is True
        assert "cropped_edge" not in complete and "inferred_edge" not in complete
        assert complete["top_ratio"] == pytest.approx(66.0, abs=0.8)


def test_inspect_card_keeps_inferred_edge_and_legacy_cropped_and_blocks_conflicts_and_holds(tmp_path):
    from PIL import ImageDraw, ImageOps

    lib = tmp_path / "Library"
    (lib / "images").mkdir(parents=True)
    app.save_settings(lib, {"auto": False, "notify": False})

    def two_color(margins):
        left, right, top, bottom = margins
        img = Image.new("RGB", (700, 980), (171, 29, 63))
        img.paste((25, 130, 192), (0, top + round(0.6 * (980 - top - bottom)), 700, 980))
        ImageDraw.Draw(img).rectangle((left, top, 699 - right, 979 - bottom),
                                      fill=(54, 106, 123), outline=(243, 239, 226), width=7)
        return ImageOps.expand(img, 12, (185, 198, 206))

    # 1. Framed clipped card keeps inferred_edge semantics (no cropped_edge).
    framed_scan = two_color((34, 46, 148, 75)).crop((24, 0, 724, 1004))
    scans.mark_edge(framed_scan, "left")
    framed_scan.save(lib / "images/framed.jpg", dpi=(300, 300), quality=95,
                     comment=framed_scan.info.get("comment", b""))

    # 2. Legacy plain card with saved centering_cropped but cleared note still emits cropped_edge.
    legacy_plain = paper(132, 68, clip="top", amount=77)
    legacy_plain.save(lib / "images/legacy.jpg", dpi=(600, 600), quality=95)

    # 3. Disputed two-color framed header conflict never publishes measured: True.
    two_color((34, 46, 82, 141)).save(lib / "images/conflict.jpg", dpi=(600, 600), quality=95)

    rows = [
        dict(card_id="framed-1", batch="Box", front_file="images/framed.jpg", dpi="300", note=capture.NOTE_CUT_OFF),
        dict(card_id="legacy-1", batch="Box", front_file="images/legacy.jpg", dpi="600",
             note="", centering_cropped="top"),
        dict(card_id="conflict-1", batch="Box", front_file="images/conflict.jpg", dpi="600", note=""),
        dict(card_id="protected-1", batch="Box", front_file="images/legacy.jpg", dpi="600",
             note=capture.NOTE_CUT_OFF, protection="manual"),
        dict(card_id="miscut-1", batch="Box", front_file="images/legacy.jpg", dpi="600",
             note=capture.NOTE_CUT_OFF, miscut="review"),
    ]
    app.write_catalogue(lib, list({k for r in rows for k in r}), rows)

    with closing(app.CardApp(lib, "", "")) as api:
        f = api.inspect_card("framed-1")
        assert f["measured"] is True and f["framed"] is True
        assert f["inferred_edge"] == "left" and "cropped_edge" not in f

        leg = api.inspect_card("legacy-1")
        assert leg["measured"] is True and leg["cropped_edge"] == "top" and "inferred_edge" not in leg

        c = api.inspect_card("conflict-1")
        assert c["measured"] is False
        assert c["print_frame"]["conflict"] is True
        assert "left_ratio" not in c and "top_ratio" not in c

        p = api.inspect_card("protected-1")
        assert p["measured"] is False and p["protection"] == "manual"

        m = api.inspect_card("miscut-1")
        assert m["measured"] is False and m["miscut"] == "review"


def _plain_passes(root, *, clipped):
    rows = []
    (root / "images/box").mkdir(parents=True)
    for i, amount in enumerate((84, 10), 1):
        row = dict(card_id=f"box-{i:04d}", batch="box", player="SAMPLE PLAYER",
                   card_code="1981-TOPPS-10-SAMPLE", dpi="600", scanned_at=f"2026-01-0{i}",
                   note=capture.NOTE_CUT_OFF if clipped else "", duplicate="rescan" if i == 2 else "",
                   same_as="box-0001" if i == 2 else "")
        for side in ("front", "back"):
            image = paper(136 if side == "front" else 100, 64 if side == "front" else 100,
                          reverse=side == "back")
            # Keep landmarks in fixed artwork coordinates through both feed cuts.
            image.paste((50, 165, 85), (700, 956, 1160, 1376))
            image.paste((240, 232, 210), (310, 1550, 860, 1690))
            if clipped:
                image = image.crop((0, 14 + amount, image.width, image.height))
                scans.mark_edge(image, "top")
            name = f"images/box/{i}_{side}.jpg"
            image.save(root / name, quality=95, dpi=(600, 600), comment=image.info.get("comment", b""))
            row[f"{side}_file"] = name
        rows.append(row)
    return rows


@pytest.mark.parametrize("missing", [0, 1])
@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("clipped", [False, True])
def test_repair_an_incomplete_link_before_measuring_again(tmp_path, missing, preview, clipped):
    rows = _plain_passes(tmp_path, clipped=clipped)
    filename = rows[missing]["back_file"]
    rows[missing]["back_file"] = ""
    app.write_catalogue(tmp_path, [], rows)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        _, before = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, before, {"box-0001"}, "Linked", preview=preview)
        change, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert change["state"] == "protected" and change["new"] is None
        assert "Scan repair" in change["reason"] and not change.get("remeasure")
        assert app.read_catalogue(tmp_path)[1] == before
        with pytest.raises(app.ApiError):
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=["box-0001"]))
        assert filename and (tmp_path / filename).is_file()
        columns, repaired = app.read_catalogue(tmp_path)
        repaired[missing]["back_file"] = filename
        app.write_catalogue(tmp_path, columns, repaired)
        _, current = measurement_review.measure(api, repaired, {"box-0001"}, "Restored", preview=True)
        assert current["pending"] == 1
        measurement_review.decide(api, dict(action="apply", run_id=current["id"], card_ids=["box-0001"]))
        saved = app.read_catalogue(tmp_path)[1]
        expected = "66/34" if clipped else "68/32"
        assert all(r["centering_top_bottom"] == expected and r["scan_grade"] == "8" for r in saved)
        assert evidence_checks.joint_measurement(tmp_path, saved)


@pytest.mark.parametrize("omit", [False, True])
def test_uncut_linked_results_need_matching_border_checks_too(tmp_path, omit):
    rows = _plain_passes(tmp_path, clipped=False)
    app.write_catalogue(tmp_path, [], rows)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        columns, original = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, original, {"box-0001"}, "Linked", preview=True)
        saved = measurement_review._load(tmp_path, run["id"])
        change, = saved["changes"]
        assert change["state"] == "pending"
        after = change["after"]
        old = [grader._measurement_tokens(grader.measurement_source(tmp_path, row), row, after)[1] for row in original]
        assert list(sorted(old)) != after[scan_backing.MEASURE_MEDIA].split("|")
        # Legacy uncut receipts are indistinguishable from two independent
        # single-pass receipts. Neither these nor a missing seal can suffice.
        assert old == [grader.measurement_seal(grader.measurement_source(tmp_path, row), row,
                                               after | {scan_backing.MEASURE_MEDIA: ""}) for row in original]
        after[scan_backing.MEASURE_MEDIA] = "" if omit else "|".join(sorted(old))
        catalogue.commit_review(tmp_path, lambda db: measurement_review._store(saved, db))
        shown, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert shown["remeasure"] and shown["new"] is None
        with pytest.raises(app.ApiError, match="Measure again"):
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=["box-0001"]))
        assert app.read_catalogue(tmp_path)[1] == original
        app.write_catalogue(tmp_path, columns, [r | after for r in original])
        stale = app.read_catalogue(tmp_path)[1]
        assert not evidence_checks.joint_measurement(tmp_path, stale)
        assert set(evidence_checks.holds(tmp_path, stale, grading=True).values()) == {scan_backing.RECHECK}
