"""Do not let a plausible catalogue DPI turn a contradiction in either face into a grade."""

import pytest
from PIL import Image

from card_grading import app_card_ops, app_cards, app_settings, capture, evidence_checks, grader, scan_backing, scans
from independent_faces import independent_faces


def scanner_row(tmp_path):
    (tmp_path / "images").mkdir()
    for face in ("front", "back"):
        photo = Image.new("RGB", (750, 1050), "ivory")
        photo.paste("red" if face == "front" else "blue", (50, 45, 700, 1000))
        photo.save(tmp_path / "images" / (face + ".png"), dpi=(300, 300))
    return dict(card_id="old", capture_source="scanner", dpi="300", card_size="standard",
                front_file="images/front.png", back_file="images/back.png")


@pytest.mark.parametrize("dpi", ["inf", "nan", "-1", "0", "72", "bad", "600"])
def test_record_conflicts_are_holds_before_scaling_either_face(tmp_path, dpi):
    row = scanner_row(tmp_path) | {"dpi": dpi}
    assert app_cards.measured_row(tmp_path, row) == {scan_backing.COLUMN: "scale"}
    assert evidence_checks.problem(tmp_path, [row], "old") == "scale"


@pytest.mark.parametrize("axes", [(600, 600), (600, 300), (300, 600), (300, 96)])
def test_replaced_back_retracts_a_group_until_the_original_is_restored(tmp_path, axes):
    row = scanner_row(tmp_path) | dict(ai_grade="10", scan_grade="10", condition_grade="10",
                                       centering_worst="50", corners_seen="4", back_corners_seen="4",
                                       feed_edge_ceilings="[]", price_psa10="600")
    other = independent_faces(tmp_path, row | dict(card_id="again", duplicate="rescan", same_as="old"))
    path = tmp_path / other["back_file"]
    original = (tmp_path / row["back_file"]).read_bytes()
    assert path.read_bytes() == original
    rows = [row, other]
    app_settings.write_catalogue(tmp_path, list(other), rows)
    assert not evidence_checks.holds(tmp_path, rows)
    rev = evidence_checks.media_revision(tmp_path, "same")
    with Image.open(tmp_path / row["back_file"]) as back:
        back.save(path, dpi=axes)
    assert evidence_checks.media_revision(tmp_path, "same") != rev
    assert evidence_checks.holds(tmp_path, rows) == {"old": "scale", "again": "scale"}
    assert app_cards.measured_row(tmp_path, row, (other,)) == {scan_backing.COLUMN: "scale"}
    preview = app_cards.card_view(row, hold="scale")
    assert not preview["ai_grade"] and not preview["scan_grade"] and not preview["condition_grade"]
    assert not grader.batch_eligible(preview) and not preview["grade_review"]["dpi"]
    assert "resolution" in preview["grade_review"]["advice"]
    ops = app_card_ops.CardOpsMixin()
    ops.library = tmp_path
    with pytest.raises(app_settings.ApiError, match="resolution"):
        ops.inspect_boundary("again", "front", with_defects=True)
    with pytest.raises(app_settings.ApiError, match="resolution"):
        ops.inspect_card("again")
    path.write_bytes(original)
    assert not evidence_checks.holds(tmp_path, rows)
    assert row["ai_grade"] == row["scan_grade"] == "10"


def test_crop_size_checks_both_axes_but_does_not_assign_a_scale_to_photographs():
    image = Image.new("L", (2100, 1500))
    image.info["dpi"] = (600, 599.99)
    row = dict(card_size="standard", dpi="600")
    assert not scans.scale_conflict(row, image)
    assert scans.scale_conflict(row, image.crop((0, 0, 2100, 750)))
    image.info["dpi"] = (300, 300)
    assert scans.scale_conflict(row | {"dpi": "300"}, image)
    assert not scans.scale_conflict(row | {"capture_source": "photo"}, image)
    assert not scans.scale_conflict(dict(card_size="mini", dpi="300"), Image.new("L", (675, 938)))


def test_scanner_fallback_does_not_erase_unequal_axes(tmp_path):
    scanner_row(tmp_path)
    with Image.open(tmp_path / "images/front.png") as face:
        face.save(tmp_path / "page_0001.tif", dpi=(300, 600))
    page = capture._crop_page(tmp_path / "page_0001.tif", 300, tmp_path / "crop.tif", None)
    assert page.surround == {"issue": "dpi"}


def test_untyped_replacement_keeps_a_flagged_overlay_but_cannot_supply_evidence(tmp_path):
    row = scanner_row(tmp_path) | {"capture_source": "", "dpi": ""}
    with Image.open(tmp_path / row["front_file"]) as image:
        copy = image.copy()
    copy.save(tmp_path / row["front_file"], dpi=(600, 600))
    app_settings.write_catalogue(tmp_path, list(row), [row])
    ops = app_card_ops.CardOpsMixin()
    ops.library = tmp_path
    assert ops.inspect_boundary("old", "front")["scale_warning"] == scan_backing.SCALE_ADVICE
    assert app_cards.measured_row(tmp_path, row) == {scan_backing.COLUMN: "scale"}
    with pytest.raises(app_settings.ApiError, match="resolution"):
        ops.card_evidence("old", "front")
    row["capture_source"] = "scanner"
    app_settings.write_catalogue(tmp_path, list(row), [row])
    with pytest.raises(app_settings.ApiError, match="resolution"):
        ops.inspect_boundary("old", "front")


def test_additional_site_notes_are_bound_without_invalidating_older_seals():
    row = dict(card_id="a", dpi="600")
    old = scan_backing.assessment_key(row, {})
    assert old == scan_backing.assessment_key(row, {"centering_inferred": ""})
    assert old != scan_backing.assessment_key(row, {"centering_inferred": "bottom"})


@pytest.mark.parametrize("source", ["", "scanner"])
@pytest.mark.parametrize("print_density", [False, True])
def test_camera_replacement_cannot_inherit_a_scanner_scale(tmp_path, source, print_density):
    row = scanner_row(tmp_path) | dict(capture_source=source, back_file="images/back.jpg")
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x829A] = 0.01  # ExposureTime
    options = {"dpi": (300, 300)} if print_density else {}
    path = tmp_path / row["back_file"]
    with Image.open(tmp_path / "images/back.png") as back:
        back.save(path, exif=exif, **options)
    with Image.open(path) as back:
        assert scans._from_camera(back)
        assert not scans.scale_conflict(row | {"capture_source": "photo"}, back)
    assert evidence_checks.problem(tmp_path, [row], "old") == "scale"
    assert app_cards.measured_row(tmp_path, row) == {scan_backing.COLUMN: "scale"}
