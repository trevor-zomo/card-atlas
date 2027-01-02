"""A pixel-identical scan in another container cannot validate a second, different pairing."""

import json
from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, evidence_checks, page_identity
from test_export_backing import page


@pytest.fixture
def scans(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or model access")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    folder = tmp_path / "pages"
    folder.mkdir()
    paths = [folder / name for name in ("card.jpg", "card_b.jpg", "other.jpg", "other_b.jpg")]
    for i, path in enumerate(paths, 1):
        image = page(i, (778, 1078))
        image.paste(("navy", "lime", "tomato", "gold")[i - 1], (180, 190, 550, 460))
        image.save(path, quality=98, dpi=(300, 300))
    return paths


@pytest.mark.parametrize("turn", range(4))
def test_raster_key_uses_every_sample_even_on_uniform_borders(tmp_path, turn):
    src = tmp_path / "src.tiff"
    copy = tmp_path / "copy.png"
    image = Image.new("RGB", (186, 237), "ivory")
    image.putpixel((71, 19), (70, 71, 75))
    image.save(src)
    image.rotate(turn * 90, expand=True).save(copy)
    key = page_identity.pixels(src)
    # The original NumPy quarter-turn algorithm selected the minimum of all
    # tied full-image hashes. Existing catalogue vetoes depend on the exact key.
    assert key == "186x237:24cd854f293d5699f1e857bee5b003854480b3978986ba79a26fdc913ce349a2"
    assert key and page_identity.pixels(copy) == key
    image.putpixel((71, 19), (70, 71, 74))
    image.rotate(turn * 90, expand=True).save(copy)
    assert page_identity.pixels(copy) != key
    copy.write_bytes(b"bad")
    assert page_identity.pixels(copy) == ""


@pytest.mark.parametrize("folder", [True, False])
@pytest.mark.parametrize("within_load", [True, False])
def test_changed_container_and_partner_require_review_without_auto_link(tmp_path, scans, folder, within_load):
    library = tmp_path / "lib"
    front, back, other, alternate = scans
    dest = tmp_path / "incoming"
    dest.mkdir()
    partner = dest / "next_b.tif"
    with Image.open(back) as im:
        im.transpose(Image.Transpose.ROTATE_180).save(partner, dpi=(300, 300))
    other.rename(dest / "next.jpg")
    alternate.unlink()

    def add(path):
        if folder:
            return capture.import_folder(path, library, "Box")
        return capture.import_cards(capture.pair_scans(list(path.iterdir())), library, "Box")

    if within_load:
        for path in (front, back):
            path.rename(dest / path.name)
        first, second = add(dest)
    else:
        first, = add(front.parent)
        second, = add(dest)
    assert capture.pair_flagged(first) == within_load
    assert capture.pair_flagged(second) and any(
        item["code"] == "reuse" for item in json.loads(second["capture_checks"]))
    with closing(app.CardApp(library, "", "")) as api:
        rows = app.read_catalogue(library)[1]
        assert len(rows) == 2 and not any(row.get("duplicate") for row in rows)
        assert evidence_checks.problem(library, rows, second["card_id"], grading=True) == "pair"
        assert not api._card_result(rows[1], rows)["scan_grade"]
        assert not page_identity.disputed(library, rows)
        if not within_load:
            assert app_cards.intact_sources(library, rows[0])
            assert evidence_checks.problem(library, rows, first["card_id"], grading=True) != "pair"


def test_archive_and_working_copy_are_independently_verified_on_recheck(tmp_path, scans):
    library = tmp_path / "lib"
    a, b = capture.import_cards(capture.pair_scans(scans), library, "Box")
    with closing(app.CardApp(library, "", "")) as api:
        assert api.measure_card(a["card_id"])["scan_grade"]
        working = library / a["back_file"]
        saved = working.read_bytes()
        working.write_bytes((library / b["back_file"]).read_bytes())
        assert not api.measure_card(a["card_id"])["scan_grade"]
        rows = app.read_catalogue(library)[1]
        assert not page_identity.disputed(library, rows)
        assert app_cards.intact_sources(library, rows[1])
        assert not api._card_result(rows[0], rows)["scan_grade"]
        working.write_bytes(saved)
        assert api.measure_card(a["card_id"])["scan_grade"]
        assert app_cards.intact_sources(library, app.read_catalogue(library)[1][0])


def test_exact_repeats_stay_separate_and_unsealed_legacy_swaps_block(tmp_path, scans):
    library = tmp_path / "lib"
    first, second = capture.import_cards(capture.pair_scans(scans), library, "Box")
    repeat, = capture.import_cards(capture.pair_scans(scans[:2]), library, "Box")
    assert not capture.pair_flagged(repeat) and not repeat.get("duplicate")
    assert not capture.pair_flagged(first) and not capture.pair_flagged(second)
    assert not page_identity.disputed(library, [first, second, repeat])
    for row in (first, second):
        for side in ("front", "back"):
            row.pop(side + "_crop_sha256")
    working = library / first["back_file"]
    working.write_bytes((library / second["back_file"]).read_bytes())
    assert page_identity.disputed(library, [first, second]) == {first["card_id"], second["card_id"]}
