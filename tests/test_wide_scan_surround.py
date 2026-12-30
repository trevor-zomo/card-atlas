"""A wide neutral band can be scanner surround or a grayscale border. Neither proves a centered card."""

from contextlib import closing
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import app, app_cards, centering, condition, prices, scan_backing


def page(margin, mode, *, stock=(244, 241, 226), rim=(198, 207, 215), turn=0):
    face = Image.new("RGB", (750, 1050), stock)
    face.paste((168, 45, 32), (45, 70, 695, 1020))
    face.paste((17, 77, 28), (200, 200, 450, 450))
    image = ImageOps.expand(face, margin, rim).rotate(turn, expand=True)
    if mode == "textured":
        pixels = np.asarray(image).astype(np.int16)
        pixels += np.random.default_rng(151).integers(-3, 4, pixels.shape, dtype=np.int16)
        image = Image.fromarray(pixels.astype(np.uint8))
    if mode == "jpeg":
        fp = BytesIO()
        image.save(fp, quality=95, format="JPEG", dpi=(300, 300))
        fp.seek(0)
        image = Image.open(fp)
    return image


@pytest.mark.parametrize("mode", ["flat", "jpeg", "textured"])
@pytest.mark.parametrize("margin", [36, 50, 90, 118])
@pytest.mark.parametrize("turn", [0, 90])
def test_neutral_backing_cannot_become_a_printed_frame(margin, mode, turn):
    image = page(margin, mode, turn=turn)
    reading = centering.measure_centering(image)
    if reading:
        # A real independently located edge can support the actual print. The
        # outer strip itself cannot supply a ratio, even on a padded export.
        assert sorted((reading.left, reading.right, reading.top, reading.bottom)) == [30, 45, 55, 70]
    raw = app_cards.measure_images([(image, None, False, 300)], 300)
    if not reading:
        assert raw.get(scan_backing.PRINT_CONFLICT) == "front"
        assert not raw.get("centering_worst") and prices.centring_grade(raw) is None
        assert prices.scan_grade(raw) is None
    else:
        assert raw["centering_worst"] == "70"


def test_neutral_band_is_not_a_guide_or_a_clean_corner(tmp_path):
    folder = tmp_path / "images"
    folder.mkdir()
    image = page(50, "flat")
    image.save(folder / "page.jpg", dpi=(300, 300), quality=95)
    row = dict(card_id="one", batch="batch", front_file="images/page.jpg", dpi="300")
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        geometry = api.inspect_card("one")
    assert not geometry["measured"] and "left_ratio" not in geometry
    assert geometry["print_frame"] == {"conflict": True, "status": "unresolved", "reason": "landmark"}
    result = condition.assess_scans([(image, None, False, None)], 300)
    assert not result.corners_seen and result.grade is None


@pytest.mark.parametrize("margin", [10, 18, 22])
@pytest.mark.parametrize("mode", ["flat", "jpeg", "textured"])
def test_measured_paper_inside_ordinary_visible_backing_retains_true_print(margin, mode):
    image = page(margin, mode)
    assert centering.measure_centering(image) == centering.Centering(45, 55, 70, 30)


@pytest.mark.parametrize("stock", [(244, 241, 226), (236, 154, 72), (194, 209, 220)])
def test_real_plain_border_without_an_inner_band_of_light_paper_survives(stock):
    image = page(0, "flat", stock=stock)
    assert centering.measure_centering(image) == centering.Centering(45, 55, 70, 30)
