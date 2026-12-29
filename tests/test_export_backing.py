"""A working JPEG or a changed raster must not gain corner support by being imported again."""

import random

import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    card_driver,
    grader,
    rescan_center,
    scan_backing,
    scanner_evidence,
    scans,
)
from synthetic_surround import textured_backing


@pytest.fixture
def api(tmp_path, monkeypatch):
    def forbidden(*args, **kw):
        pytest.fail("A scanner or model was reached on a held path")

    for method in ("find_scanner", "inspect_scanner", "list_scanners", "scan_pages"):
        monkeypatch.setattr(capture, method, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    service = app.CardApp(tmp_path / "lib", "", "")
    service.grader_state = service.reader_state = forbidden
    try:
        yield service
    finally:
        service.close()


def page(n, size=(1296, 1181), *, flat=False, sideways=False):
    if flat:
        image = Image.new("RGB", size, (198, 207, 215))
    else:
        image = textured_backing(size, n)
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    card.paste("crimson" if n == 1 else "navy", (40, 40, 710, 1010))
    card.paste("lime", (181, 278, 438, 646))
    card.paste("black", (258, 386, 375, 586))
    if sideways:
        card = card.transpose(Image.Transpose.ROTATE_90)
    image.paste(card, ((image.width - card.width) // 2, (image.height - card.height) // 2))
    return image


def held(api, view):
    assert not view["scan_grade"] and view["grade_review"]["ai_paused"]
    assert not view["grade_review"]["prediction"] and not view["grading_gain"]
    with pytest.raises(app.ApiError):
        api.ai_grade_card(view["card_id"])


@pytest.mark.parametrize("kind", ["scaled", "matte", "tint", "deskew", "pillarbox", "copy", "white"])
def test_untrusted_export_cannot_establish_all_eight_corners(api, tmp_path, kind):
    source = tmp_path / "source"
    source.mkdir()
    for n, name in enumerate(("raw.jpg", "raw_b.jpg"), 1):
        image = page(n, (778, 1078), flat=kind in ("matte", "deskew"))
        if kind == "scaled":
            image = page(n).resize((1284, 1170))
        elif kind == "matte":
            # Trim the picture, then paint a backing strip inside an exactly card-sized file.
            image = image.crop((14, 14, 764, 1064))
            image = ImageOps.expand(image.crop((8, 8, 742, 1042)), 8, (198, 207, 215))
        elif kind == "tint":
            image = image.crop((14, 14, 764, 1064)).resize((1500, 2100))
            image = ImageOps.expand(image.crop((6, 6, 1494, 2094)), 6, (218, 226, 242))
        elif kind == "deskew":
            image = image.rotate(1, Image.Resampling.BICUBIC, fillcolor="black")
        elif kind == "pillarbox":
            image = ImageOps.expand(image, (10, 0, 10, 0), "black")
        elif kind == "white":
            # A white editor frame can hide real scanner backing inside it.
            image = ImageOps.expand(image, 8, "white")
        elif kind == "copy":
            scans.mark_edge(image, "top")
        dpi = 600 if kind == "tint" else 300
        image.save(source / name, quality=95, dpi=(dpi, dpi), comment=image.info.get("comment", b""))
    row, = capture.import_folder(source, api.library, "Box")
    assert scan_backing.unverified(row) and app_cards.intact_sources(api.library, row)
    stripped = {k: v for k, v in row.items() if "backing" not in k}
    assert not app_cards.intact_sources(api.library, stripped)
    held(api, api.measure_card(row["card_id"]))
    held(api, api.swap_card(row["card_id"]))


def test_trimming_one_column_cannot_supply_evidence_through_linking_or_rotation(api, tmp_path):
    for i in range(2):
        folder = tmp_path / f"source{i}"
        folder.mkdir()
        for n, name in enumerate(("card.jpg", "card_b.jpg"), 1):
            image = page(n).crop((i, 0, 1295 + i, 1181))
            image.save(folder / name, quality=100, dpi=(300, 300))
        row, = capture.import_folder(folder, api.library, "Box", rescan={"second_look": "review"} if i else None)
        api.update_card(row["card_id"], dict(year="1991", brand="Topps", player="Test Player", card_number="5"))
        if not i:
            held(api, api.measure_card(row["card_id"]))
    _, (first, other) = app.read_catalogue(api.library)
    cid = first["card_id"]
    link = rescan_center.resolve(api, dict(card_id=other["card_id"], decision="link", stamp=other["scanned_at"],
                                          target_id=cid, target_stamp=first["scanned_at"], code=first["card_code"]))
    assert link["linked"]
    held(api, api.rotate_card(cid, "front", 180))
    _, (root, peer) = app.read_catalogue(api.library)
    assert peer["duplicate"] == "rescan" and peer["same_as"] == cid
    assert root["backing_sites"] == peer["backing_sites"] == "unverified"
    assert not grader.batch_eligible(root) and not grader.batch_eligible(peer)


@pytest.mark.parametrize("kind", ["thin", "flat", "clear"])
def test_sideways_transfer_still_needs_two_backed_edges_at_each_corner(api, tmp_path, kind):
    folder = tmp_path / "pages"
    folder.mkdir()
    pages = []
    for n in (1, 2):
        path = folder / f"page_{n:04}.jpg"
        height = 760 if kind == "thin" else 800
        page(n, (1296, height), sideways=True, flat=kind == "flat").save(path, quality=100)
        with Image.open(path) as image:
            image.save(path.with_suffix(".tif"), dpi=(300, 300))
        pages.append(dict(transfer="JPEG", expected_lines=height, received_lines=height, jpeg_lines=height,
                          width=1296, bytes=path.stat().st_size, jpeg_table_match=100))
    driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default",
                  advertised_modes=["native", "overscan-end"], overscan_requested=True,
                  verified_window_px=[625, 0, 1296, 1181], verified_dpi=300, verified_color_bits=24,
                  settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100,
                            "resolution": 300, "adf-crp": 0, "adf-skew": 0}, pages=pages,
                  **card_driver.Options(detail=True).fields())
    scanner_evidence.atomic_json(folder / "sane.json", driver)
    row, = capture.import_folder(folder, api.library, "Box")
    data = scan_backing.read(row, "front")
    assert data["paired"] is True
    view = api.measure_card(row["card_id"])
    if kind == "clear":
        assert set(view["backing_sites"].split("|")) == scan_backing.SITES
        assert view["scan_grade"] and not view["grade_review"]["ai_paused"]
    else:
        if kind == "thin":
            assert data["raw"]["leading"] == data["raw"]["trailing"] == 5
        else:
            assert data["issue"] == "padding"
        assert view["backing_sites"] == "none"
        assert view["grade_review"]["ai_paused"]
        with pytest.raises(app.ApiError):
            api.ai_grade_card(row["card_id"])


@pytest.mark.parametrize("kind", ["folder", "legacy", "photo"])
def test_textured_card_crops_and_phone_photos_keep_their_own_evidence_rules(api, tmp_path, kind):
    folder = tmp_path / "folder"
    folder.mkdir()
    for i, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        page(i, (778, 1078)).save(folder / name, quality=100, dpi=(300, 300))
    if kind == "legacy":
        pair = capture.CardScan(folder / "card.jpg", folder / "card_b.jpg")
        row, = capture.import_cards([pair], api.library, "Box")
    else:
        row, = capture.import_folder(folder, api.library, "Box", photo=kind == "photo")
    assert not row.get("front_backing") and not row.get("back_backing")
    view = api.measure_card(row["card_id"])
    assert view["grade_review"]["ai_paused"] == (kind == "photo")
    if kind != "photo":
        assert view["scan_grade"]


@pytest.mark.parametrize("kind", ["png", "tif", "turned", "enlarged", "trimmed", "direct"])
def test_working_crop_cannot_gain_missing_clearance_on_reimport(api, tmp_path, kind):
    raw, edited = tmp_path / "raw", tmp_path / "edited"
    raw.mkdir()
    edited.mkdir()
    for i, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        page(i).save(raw / name, quality=100, dpi=(300, 300))
    first, = capture.import_folder(raw, tmp_path / "other", "Raw")
    assert scan_backing.unverified(first)
    paths = []
    for side, stem in (("front", "card"), ("back", "card_b")):
        path = tmp_path / "other" / first[side + "_file"]
        if kind == "direct":
            paths.append(path)
            continue
        with Image.open(path) as original:
            assert scans.feed_edge(original)
            image = original.copy()
        dpi = 300
        if kind == "turned":
            image = image.transpose(Image.Transpose.ROTATE_90)
        if kind == "enlarged":
            image = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
            dpi = 600
        if kind == "trimmed":
            with Image.open(raw / (stem + ".jpg")) as original:
                image = original.crop((52, 0, 1244, 1181))
        dest = edited / (stem + (".tif" if kind == "tif" else ".png"))
        image.save(dest, dpi=(dpi, dpi))
        with Image.open(dest) as exported:
            assert not scans.feed_edge(exported)
    if paths:
        row, = capture.import_cards([capture.CardScan(*paths)], api.library, "Box")
    else:
        row, = capture.import_folder(edited, api.library, "Box")
        assert not app_cards.intact_sources(api.library, {k: v for k, v in row.items() if "backing" not in k})
    assert app_cards.intact_sources(api.library, row) and scan_backing.unverified(row)
    held(api, api.measure_card(row["card_id"]))


@pytest.mark.parametrize("margin", [5, 6, 14])
def test_camera_free_card_sized_input_checks_both_sides_of_the_half_mm_threshold(api, tmp_path, margin):
    folder = tmp_path / "folder"
    folder.mkdir()
    for i, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        inset = 14 if i == 1 else margin
        page(i, (750 + 2 * inset, 1050 + 2 * inset)).save(folder / name, quality=100, dpi=(300, 300))
    row, = capture.import_folder(folder, api.library, "Box")
    view = api.measure_card(row["card_id"])
    if margin < 6:
        held(api, view)
    else:
        assert not view["grade_review"]["ai_paused"] and view["scan_grade"]


@pytest.mark.parametrize("size", [(1296, 972), (972, 1296), (2592, 1944)])
def test_exposure_metadata_keeps_a_folder_photo_out_of_scanner_checks(api, tmp_path, size):
    folder = tmp_path / "folder"
    folder.mkdir()
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x829A] = 0.01  # ExposureTime
    exif[0x0112] = 6
    for n, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        page(n, size, sideways=size[0] > size[1]).save(folder / name, exif=exif, dpi=(300, 300))
    row, = capture.import_folder(folder, api.library, "Box")
    assert row["capture_source"] == "photo" and not row["dpi"] and not row["note"]
    assert not row.get("front_backing") and not row.get("back_backing")
    assert app_cards.intact_sources(api.library, row)
    with Image.open(api.library / row["front_file"]) as saved:
        assert saved.height > saved.width and scans.stated_dpi(saved) is None
    assert api.measure_card(row["card_id"])["grade_review"]["ai_paused"]


@pytest.mark.parametrize("axes,unit,conflict", [((600, 300), 2, True), ((600, 600), 2, True),
                                               ((118, 118), 3, False), ((300, 300), 2, False)])
def test_jfif_cannot_hide_an_exif_scale_contradiction(api, tmp_path, axes, unit, conflict):
    folder = tmp_path / "folder"
    folder.mkdir()
    tags = Image.Exif()
    tags[282], tags[283], tags[296] = *axes, unit
    for n, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        page(n, (778, 1078)).save(folder / name, quality=100, exif=tags if n == 2 else b"", dpi=(300, 300))
    row, = capture.import_folder(folder, api.library, "Box")
    assert app_cards.intact_sources(api.library, row)
    if conflict:
        assert scan_backing.issue(row) == "dpi"
        assert not app_cards.intact_sources(api.library, {k: v for k, v in row.items() if "backing" not in k})
        assert not grader.batch_eligible(row)
    else:
        assert not scan_backing.issue(row)
        assert not api.measure_card(row["card_id"])["grade_review"]["ai_paused"]


@pytest.mark.parametrize("method", ["flat", "edge", "symmetric", "wrap", "genuine"])
def test_compressed_editor_fill_cannot_add_two_pixels_to_each_margin(api, tmp_path, method):
    import numpy as np

    folder = tmp_path / "folder"
    folder.mkdir()
    for i, name in enumerate(("card.jpg", "card_b.jpg"), 1):
        card = page(i, (760, 1060))  # Five pixels of real backing.
        if method == "flat":
            image = ImageOps.expand(card, 2, (198, 207, 215))
        elif method == "genuine":
            image = page(i, (764, 1064))
        else:
            image = Image.fromarray(np.pad(np.asarray(card), ((2, 2), (2, 2), (0, 0)), mode=method))
        image.save(folder / name, quality=95, dpi=(300, 300))
    row, = capture.import_folder(folder, api.library, "Box")
    view = api.measure_card(row["card_id"])
    if method == "genuine":
        assert not view["grade_review"]["ai_paused"] and view["scan_grade"]
    else:
        held(api, view)


@pytest.mark.parametrize("quality,stock,fill", [
    (None, "black", "white"),
    (95, "black", "white"),
    (100, (240, 215, 177), (237, 243, 248)),
    (95, (110, 36, 60), "white"),
])
def test_flat_white_fill_over_trimmed_print_cannot_supply_eligible_corners(tmp_path, quality, stock, fill):
    from card_grading import prices

    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("raw", "raw_b"), 1):
        card = page(n, (750, 1050))
        inside = card.crop((40, 40, 710, 1010))
        card.paste(stock, (0, 0, 750, 1050))
        card.paste(inside, (40, 40))
        # No exterior pixels were captured. Replace each missing strip with editor fill.
        edited = ImageOps.expand(card.crop((8, 8, 742, 1042)), 8, fill)
        suffix = ".jpg" if quality else ".png"
        edited.save(source / (stem + suffix), quality=quality or 100, dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    result = row | app_cards.measured_row(library, row)
    assert scan_backing.unverified(result)
    assert result["backing_sites"] == "unverified"
    assert not prices.scan_grade(result) and not grader.batch_eligible(result)


def test_flat_print_without_scanner_backing_preserves_centering(tmp_path):
    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("raw", "raw_b"), 1):
        card = page(n, (750, 1050))
        card.paste("crimson" if n == 1 else "navy", (30, 40, 710, 1010))
        card.save(source / (stem + ".jpg"), dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    result = row | app_cards.measured_row(library, row)
    assert not row.get("front_backing") and not row.get("back_backing")
    assert result["centering_worst"]
    assert result["corners_seen"] == result["back_corners_seen"] == "0"
    assert not grader.batch_eligible(result)


@pytest.mark.parametrize("fill", ["white", (198, 207, 215)])
def test_flat_rim_outside_normal_edge_search_cannot_support_a_framed_print(tmp_path, fill):
    from card_grading import prices

    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("raw", "raw_b"), 1):
        # This edge is 40px in. The ordinary 5% inset is 38px but the wear fit reaches 47px.
        image = Image.new("RGB", (750, 1050), fill)
        image.paste((235, 120, 30), (40, 40, 710, 525))
        image.paste((60, 120, 220), (40, 525, 710, 1010))
        image.paste((250, 250, 250), (85, 205, 665, 925))
        image.paste((60, 110, 70) if n == 1 else (160, 65, 30), (91, 211, 659, 919))
        image.save(source / (stem + ".png"), dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    result = row | app_cards.measured_row(library, row)
    assert result["backing_sites"] == "unverified"
    assert not prices.scan_grade(result) and not grader.batch_eligible(result)


@pytest.mark.parametrize("top", [4, 6])
def test_cool_platen_and_warm_stock_cannot_move_one_thin_edge_to_the_inner_artwork(tmp_path, top):
    from card_grading import prices

    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("raw", "raw_b"), 1):
        size = 762, 1056 + top
        noise = Image.frombytes("L", size, random.Random(n).randbytes(size[0] * size[1]))
        image = ImageOps.colorize(noise, (211, 217, 221), (219, 225, 229))
        # The red channel differs by 31, while red minus blue differs by 34.
        image.paste((246, 239, 222), (6, top, 756, top + 1050))
        image.paste("crimson" if n == 1 else "navy", (36, top + 30, 726, top + 1020))
        image.paste("lime", (181, 278, 438, 646))
        image.paste("black", (258, 386, 375, 586))
        image.save(source / (stem + ".png"), dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    result = row | app_cards.measured_row(library, row)
    assert result["corners_seen"] == result["back_corners_seen"] == "4"
    if top == 4:
        assert result["backing_sites"] == "unverified"
        assert not prices.scan_grade(result) and not grader.batch_eligible(result)
    else:
        assert prices.scan_grade(result) and grader.batch_eligible(result)


def test_one_clipped_edge_with_white_fill_cannot_borrow_three_genuine_margins(tmp_path):
    from card_grading import prices

    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("raw", "raw_b"), 1):
        image = page(n, (766, 1066))
        if n == 1:
            image = ImageOps.expand(image.crop((0, 16, 766, 1066)), (0, 16, 0, 0), "white")
        image.save(source / (stem + ".jpg"), quality=95, dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    result = row | app_cards.measured_row(library, row)
    assert result["backing_sites"] == "unverified"
    assert not prices.scan_grade(result) and not grader.batch_eligible(result)


@pytest.mark.parametrize("quality,ext", [(75, "jpg"), (80, "png"), (85, "tif")])
@pytest.mark.parametrize("filled", [False, True])
def test_recompressed_back_cannot_replace_the_sixth_pixel_of_backing(tmp_path, quality, ext, filled):
    from card_grading import prices

    source, library = tmp_path / "in", tmp_path / "library"
    source.mkdir()
    page(1, (762, 1062)).save(source / "card.jpg", quality=100, dpi=(300, 300))
    original, exported = tmp_path / "original.jpg", tmp_path / "exported.jpg"
    page(11, (762, 1062)).save(original, quality=100, dpi=(300, 300))
    with Image.open(original) as back:
        # Only the outside pixel changes. The unedited six pixels meet 0.5 mm at 300 DPI.
        edited = ImageOps.expand(back.crop((1, 1, 761, 1061)), 1, (198, 207, 215)) if filled else back
        edited.save(exported, quality=quality, dpi=(300, 300))
    dest = source / f"card_b.{ext}"
    if ext == "jpg":
        exported.rename(dest)
    else:
        with Image.open(exported) as decoded:
            decoded.save(dest, dpi=(300, 300))
    row, = capture.import_folder(source, library, "Box")
    assert app_cards.intact_sources(library, row)
    result = row | app_cards.measured_row(library, row)
    assert result["corners_seen"] == result["back_corners_seen"] == "4"
    if filled:
        assert (result.get("backing_sites"), prices.scan_grade(result), grader.batch_eligible(result)) == (
            "unverified", None, False)
    else:
        assert not row.get("front_backing") and not row.get("back_backing")
        assert prices.scan_grade(result) and grader.batch_eligible(result)


@pytest.mark.parametrize("mode,quality", [("symmetric", 80), ("wrap", 75)])
def test_jpeg_preserves_evidence_of_two_copied_rows(tmp_path, mode, quality):
    import numpy as np

    original = page(1, (764, 1064))
    # Keep the same five inner pixels of backing and the same JPEG block grid.
    # Only the two outside rows and columns change.
    trimmed = np.asarray(original)[2:-2, 2:-2]
    edited = Image.fromarray(np.pad(trimmed, ((2, 2), (2, 2), (0, 0)), mode=mode))
    for image, held_back in ((original, False), (edited, True)):
        path = tmp_path / "export.jpg"
        image.save(path, quality=quality, dpi=(300, 300))
        with Image.open(path) as decoded:
            assert bool(scan_backing.export_hold(decoded, scans.stated_dpi(decoded))) == held_back


@pytest.mark.parametrize("method,seed,quality", [("symmetric", 3018, 80), ("wrap", 3020, 75)])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("copied", [False, True])
def test_two_repeated_rows_cannot_complete_a_six_pixel_export(api, tmp_path, method, seed, quality, direct, copied):
    from contextlib import closing

    import numpy as np

    folder = tmp_path / "source"
    folder.mkdir()
    front, back = folder / "card.jpg", folder / "card_b.jpg"
    page(1, (778, 1078)).save(front, dpi=(300, 300), quality=100)
    reverse = page(seed, (762, 1062))
    if copied:
        # Four pixels of real backing plus a repeated pair still look six pixels wide.
        trimmed = np.asarray(reverse)[2:-2, 2:-2]
        reverse = Image.fromarray(np.pad(trimmed, ((2, 2), (2, 2), (0, 0)), mode=method))
    reverse.save(back, dpi=(300, 300), quality=quality)
    if direct:
        row, = capture.import_cards([capture.CardScan(front, back)], api.library, "Box")
    else:
        row, = capture.import_folder(folder, api.library, "Box")
    view = api.measure_card(row["card_id"])
    assert view["corners_seen"] == view["back_corners_seen"] == "4"
    with closing(app.CardApp(api.library, "", "")) as reopened:
        reopened.grader_state = api.grader_state
        _, rows = app.read_catalogue(reopened.library)
        card, = rows
        assert app_cards.intact_sources(reopened.library, card)
        saved = reopened._card_result(card, rows)
        if copied:
            assert card["backing_sites"] == "unverified" and not grader.batch_eligible(card)
            held(reopened, saved)
        else:
            assert not card.get("backing_sites") and grader.batch_eligible(card)
            assert saved["scan_grade"] and not saved["grade_review"]["ai_paused"]
