"""Direct source and working-image checks must agree on padded edges."""

import csv
import io
import random
from contextlib import closing

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageFilter, ImageOps

from card_grading import app, app_cards, capture, grader, scan_backing
from test_export_backing import page


def extend(image, padding):
    inside = image.crop((2, 2, image.width - 2, image.height - 2))
    if padding == "edge":
        return Image.fromarray(np.pad(np.asarray(inside), ((2, 2), (2, 2), (0, 0)), mode="edge"))
    return ImageOps.expand(inside, 2, (198, 207, 215))


def compressed_hold(image):
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=80, dpi=(300, 300))
    with Image.open(output) as saved:
        return scan_backing.export_hold(saved, 300, copies_only=True)


@pytest.mark.parametrize("extension", ["jpg", "tif"])
@pytest.mark.parametrize("padding", ["", "edge", "flat"])
def test_outer_two_rows_of_a_direct_import(tmp_path, monkeypatch, extension, padding):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or model call")

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    library = tmp_path / "library"
    front, back = tmp_path / "card.jpg", tmp_path / f"card_b.{extension}"
    page(1, (778, 1078)).save(front, dpi=(300, 300), quality=100)
    image = page(3017, (762, 1062))
    if padding:
        image = extend(image, padding)
    image.save(back, dpi=(300, 300), quality=95)
    row, = capture.import_cards([capture.CardScan(front, back)], library, "Box", preserve_sides=True)
    assert row["scan_pairing"] == "direct" and bool(row.get("back_backing")) == bool(padding)
    assert (library / row["back_original"]).read_bytes() == back.read_bytes()
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        api.measure_card(cid)
        api.update_card(cid, {"triage": "submit"})

    with closing(app.CardApp(library, "", "")) as api:
        api.grader_state = forbidden
        _, rows = app.read_catalogue(library)
        view = api._card_result(rows[0], rows)
        exported, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
        assert app_cards.intact_sources(library, rows[0])
        assert view["corners_seen"] == view["back_corners_seen"] == "4"
        assert view["scan_grade"] == exported["scan_grade"]
        assert view["grade_review"]["ai_paused"] == bool(padding)
        if padding:
            assert not view["scan_grade"]
            with pytest.raises(app.ApiError):
                api.ai_grade_card(cid)
        else:
            assert view["scan_grade"]


@pytest.mark.parametrize("margin", [2, 3])
def test_narrow_real_surround_next_to_textured_ink_is_not_flat_fill(margin):
    image = page(71, (750 + 2 * margin, 1050 + 2 * margin))
    noise = Image.frombytes("L", (750, 1050), random.Random(72).randbytes(750 * 1050))
    image.paste(ImageOps.colorize(noise, (44, 21, 34), (220, 162, 147)), (margin, margin))
    assert not scan_backing.export_hold(image, 300, copies_only=True)


@pytest.mark.parametrize("padding", ["edge", "flat"])
def test_compressed_extension_with_mixed_margins(padding):
    size = (762, 1062)
    noise = Image.frombytes("L", size, random.Random(799).randbytes(size[0] * size[1]))
    image = ImageOps.colorize(noise, (175, 180, 188), (183, 188, 196))
    shading = Image.new("L", size)
    for i in range(8):
        shading.paste(i + 1, (i, i, image.width - i, image.height - i))
    image = ImageChops.add(image, shading.convert("RGB"))
    image.paste(page(3017, (750, 1050)), (6, 6))
    image.paste((202, 211, 219), (0, 0, image.width, 6))
    assert not compressed_hold(image)
    assert compressed_hold(extend(image, padding))


def test_smooth_backing_can_correlate_after_compression_without_an_extension():
    size = (775, 1075)
    noise = Image.frombytes("L", size, random.Random(87295).randbytes(size[0] * size[1]))
    image = ImageOps.colorize(noise.filter(ImageFilter.GaussianBlur(1)), (198, 204, 208), (208, 214, 218))
    image.paste((21, 23, 25), (12, 12, 762, 1062))
    assert not compressed_hold(image)
