"""The inspection API maps only the marks seen in this exposure onto the original pixels."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, centering, scans
from test_clipped_centering import paper
from test_framed_rotation import MARGINS, scan


def inspect(folder, image, dpi=600, *, save_marker=True, **fields):
    (folder / "images").mkdir()
    file = "images/front.jpg"
    comment = image.info.get("comment", b"") if save_marker else b""
    image.save(folder / file, dpi=(dpi, dpi), quality=100, subsampling=0, comment=comment)
    row = dict(card_id="page", front_file=file, batch="Trial", dpi=str(dpi)) | fields
    app.write_catalogue(folder, [], [row])
    with closing(app.CardApp(folder, "", "")) as api:
        data = api.inspect_card("page")
    assert data["measured"]
    return data


def box(data):
    mapping = data["alignment"]
    a, c, b, d, u, v = mapping["matrix"]
    w, h = mapping["width"], mapping["height"]
    left, top, right, bottom = (data[side] for side in ("left", "top", "right", "bottom"))
    return [(a*x + b*y + u, c*x + d*y + v) for x, y in (
        (left, top), (w-right, top), (w-right, h-bottom), (left, h-bottom))]


@pytest.mark.parametrize("top,bottom,rounded", [(105, 95, "52/48"), (121, 79, "60/40"), (123, 77, "62/38")])
def test_upright_offsets_and_canonical_splits(tmp_path, top, bottom, rounded):
    data = inspect(tmp_path, paper(top, bottom))
    assert box(data) == [(114, 14 + top), (1414, 14 + top), (1414, 2114 - bottom), (114, 2114 - bottom)]
    assert data["top_ratio"] == top / 2
    assert data["top_bottom"] == rounded and data["left_right"] == "50/50"
    assert data["observed_borders"] is True
    assert "cropped_edge" not in data and "inferred_edge" not in data


@pytest.mark.parametrize("turn,side", [(0, "top"), (90, "right"), (180, "bottom"), (270, "left")])
@pytest.mark.parametrize("style", ["black", "colour"])
def test_print_rule_at_real_pixels_despite_inferred_header(tmp_path, turn, side, style):
    left, right, top, bottom = MARGINS[style]
    whole = scan(style)
    clipped = whole.crop((0, 10 + top - 35, whole.width, whole.height))
    scans.mark_edge(clipped, "top")
    image = scans.rotated_card(clipped, turn)
    model = centering.measure_centering(image, side)
    assert model and model.made_up == side and getattr(model, side) == top
    data = inspect(tmp_path, image, 300, note=capture.NOTE_CUT_OFF)
    assert data["framed"] and data["inferred_edge"] == side and "cropped_edge" not in data
    assert data["feed_edge"] == side
    assert data[side] == 35
    assert data["observed_borders"] is True
    assert data["top_bottom"] == data["left_right"] == "50/50"
    expected = {(x, y) for x in (left + 10, clipped.width - 10 - right)
                for y in (35, clipped.height - 10 - bottom)}
    width, height = clipped.size
    for _ in range(turn // 90):
        expected = {(height-y, x) for x, y in expected}
        width, height = height, width
    assert set(box(data)) == expected


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_intact_printed_frame_does_not_report_a_cropped_plain_border(tmp_path, turn):
    whole = scan("black")
    intact = whole.crop((0, 8, whole.width, whole.height))
    scans.mark_edge(intact, "top")
    image = scans.rotated_card(intact, turn)
    raw = app_cards.measure_images([(image, None, True, 300)], 300)
    assert raw["centering_top_bottom"] == raw["centering_left_right"] == "50/50"
    assert not raw.get("centering_cropped") and not raw.get("centering_inferred")
    data = inspect(tmp_path, image, 300, note=capture.NOTE_CUT_OFF, centering_cropped="top")
    assert data["framed"] and not data.get("cropped_edge") and not data.get("inferred_edge")
    assert data["feed_edge"] == ("top", "right", "bottom", "left")[turn // 90]
    assert data["observed_borders"] is True


@pytest.mark.parametrize("turn,side", [(0, "top"), (90, "right"), (180, "bottom"), (270, "left")])
def test_legacy_saved_side_cannot_relabel_a_rotated_exposure(tmp_path, turn, side):
    photo = paper(136, 64, clip="top", amount=10)
    image = photo.rotate(-turn, expand=True)
    data = inspect(tmp_path, image, save_marker=False, centering_cropped="top",
                   centering_left_right="50/50", centering_top_bottom="66/34")
    assert data["cropped_edge"] == side
    assert data[side] == 126
    assert data["alignment"]["matrix"][4:] == [0 if side == "left" else 14, 0 if side == "top" else 14]
    assert "inferred_edge" not in data


def test_cropped_legacy_label_with_no_resolvable_edge_cannot_tag_an_intact_axis(tmp_path):
    image = paper().crop((14, 14, 1514, 2114))
    assert len(centering.scan_start_candidates(image)) == 4
    data = inspect(tmp_path, image, centering_cropped="top")
    assert not data.get("cropped_edge") and data.get("uncertain_edge") is True
    assert "feed_edge" not in data


def test_unequal_backing_insets_are_not_removed_from_the_artwork(tmp_path):
    im = Image.new("RGB", (1534, 2129), (198, 207, 215))
    im.paste(paper().crop((14, 14, 1514, 2114)), (13, 22))
    data = inspect(tmp_path, im)
    assert box(data) == [(113, 122), (1413, 122), (1413, 2022), (113, 2022)]
