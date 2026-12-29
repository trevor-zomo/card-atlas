"""A registered panel can contradict a pair without identifying a player or copy."""

from contextlib import closing
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import (
    app,
    capture,
    identity_drafts,
    identity_review,
    match_evidence,
    prices,
    reader_images,
    reader_pair,
)
from test_device_review import api as fixture_api
from test_device_review import rows
from test_local_reader import answer, post, wait
from test_reader_pair import _back

service = fixture_api


def encoded(image):
    buf = BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def partial(image, padded):
    panel = image.crop((0, 0, image.width, round(.45 * image.height)))
    if not padded:
        return panel
    frame = Image.new("L", image.size, 255)
    frame.paste(panel)
    return frame


@pytest.mark.parametrize("padded", [True, False])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_partial_back_and_complete_back_in_either_order(padded, turn):
    whole = _back(3)
    strip = partial(whole, padded).rotate(turn, expand=True)
    with Image.open(BytesIO(encoded(strip))) as a, Image.open(BytesIO(encoded(whole))) as b:
        assert reader_pair.repeated_face(a, b)
        assert reader_pair.repeated_face(b, a)


def test_header_and_blank_area_cannot_outweigh_different_statistics():
    with Image.open(BytesIO(encoded(partial(_back(3), True)))) as a, Image.open(BytesIO(encoded(_back(4)))) as b:
        assert not reader_pair.repeated_face(a, b)
        assert not reader_pair.repeated_face(b, a)
    blank = Image.new("L", (480, 672), 234)
    ImageDraw.Draw(blank).line((30, 50, 450, 50), fill=213)
    assert not reader_pair.repeated_face(_back(3), blank)


def test_an_isolated_logo_or_off_card_panel_cannot_supply_a_strip():
    page = reader_pair._grey(_back(7))
    panel = page[50:160, 40:130]
    shift = np.float32([[1, 0, 40], [0, 1, 50]])
    assert not reader_pair._panel_match(panel, page, shift)
    assert not reader_pair._panel_match(page[:120], page, np.float32([[1, 0, 0], [0, 1, -65]]))


@pytest.mark.parametrize("same", [False, True])
def test_an_older_mac_read_is_rechecked_on_its_own_archived_pair(tmp_path, same):
    folder, library = tmp_path / "pages", tmp_path / "test"
    folder.mkdir()
    for side, image in (("", partial(_back(3), True)), ("_b", _back(3 if same else 4))):
        image.convert("RGB").save(folder / f"scan_01{side}.jpg", quality=90, dpi=(192, 192))
    capture.import_folder(folder, library, "A", preserve_sides=True)
    columns, (row,) = app.read_catalogue(library)
    assert row["scan_pairing"] == "named"
    fields = dict(year="1975", brand="TOPPS", card_number="86", player="TEST PLAYER")
    row.update(**fields, card_code="1975-TOPPS-86-PLAYER", read_by="Mac", read_source="device",
               read_front="TEST PLAYER", read_back="TEST PLAYER", read_number="86", sides="checked",
               price_ungraded="1.25", price_product="price guide: TEST PLAYER #86 (private test)")
    app.write_catalogue(library, columns, [row])
    app.save_settings(library, {"auto": False, "notify": False})
    before = {k: (library / row[k]).read_bytes() for k in
              ("front_file", "back_file", "front_original", "back_original")}
    for refresh in (True, False):
        with closing(app.CardApp(library, "", "")) as api:
            saved = app.read_catalogue(library)[1][0]
            assert not saved.get(reader_images.MEDIA)
            state = api.state()
            (card,) = state["cards"]
            assert bool(card["card_code"]) is not same
            assert bool(card.get("price_ungraded")) is not same
            assert bool(state["identity_queue"]["items"]) is same
            assert app.read_catalogue(library)[1][0] == saved
            if same:
                (item,) = state["identity_queue"]["items"]
                assert item["check_pair"] and item["pair_hint"] == match_evidence.REPEATED_FACE
                assert state["scan_repairs"][0]["kind"] == "pair"
                assert not card["submission_eligible"] and state["totals"]["value"] == "0.00"
                with pytest.raises(app.ApiError, match="Scan repair"):
                    identity_review.apply_identity(api, saved, {}, fields, checked_pair=True)
            if refresh and same:
                prices.price_library(library, redo=True)
                stored = app.read_catalogue(library)[1][0]
                assert stored["card_code"] == row["card_code"] and not stored["price_ungraded"]
    assert all((library / row[k]).read_bytes() == original for k, original in before.items())


def test_saved_partial_pair_stops_before_reading_and_pricing(service, monkeypatch):
    service.mac_reader = service.library / "fixture-reader"
    a = _back(3)
    (service.library / "images/A-front.jpg").write_bytes(encoded(partial(a, True)))
    (service.library / "images/A-back.jpg").write_bytes(encoded(a))
    answer(monkeypatch, callback=lambda: pytest.fail("Unexpected recognition request"))
    assert post(service)[0] == 200
    job = wait(service)
    assert job.state == "done" and not job.problem
    saved = rows(service)[0]
    assert not saved.get("card_code") and not saved.get("price_ungraded")
    draft = identity_drafts.records(service.library)["A"]
    assert draft["reading"]["read_warning"] == match_evidence.REPEATED_FACE
    assert not draft["suggestions"]
    item, = service.state()["identity_queue"]["items"]
    assert item["check_pair"] and not item["can_read_local"]
