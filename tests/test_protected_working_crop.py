"""A re-imported working crop is evidence about its source even if the original was larger."""

import base64
from contextlib import closing
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import activity, app, app_cards, capture, grader, page_identity, protection, scans
from test_protection_activity_restore import (
    _ai_result,
    _catalogue_columns,
    _jpeg_bytes,
    _open_app,
    _snapshot_library,
)
from test_protection_activity_restore import _block_physical_and_network as _block_physical_and_network


def _sharp_full_page(seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    w, h = 1500 + 400, 2100 + 400
    bg = np.clip(
        np.array([198, 207, 215], dtype=np.int16) + rng.integers(-5, 6, size=(h, w, 3)),
        0,
        255,
    ).astype(np.uint8)
    page = Image.fromarray(bg)
    draw = ImageDraw.Draw(page)
    x0, y0, cw, ch = 200, 200, 1500, 2100
    draw.rectangle((x0, y0, x0 + cw - 1, y0 + ch - 1), fill=(245, 245, 238))
    b = 110
    color = ((36 + seed * 17) % 200, (72 + seed * 29) % 200, (138 + seed * 13) % 200)
    draw.rectangle((x0 + b, y0 + b, x0 + cw - b - 1, y0 + ch - b - 1), fill=color)
    tiles = rng.integers(25, 225, size=(12, 8, 3), dtype=np.uint8)
    art = Image.fromarray(tiles).resize((cw - 2 * (b + 60), ch - 2 * (b + 60)), Image.Resampling.NEAREST)
    page.paste(art, (x0 + b + 60, y0 + b + 60))
    return page


def _upload(api, batch, front, back, *, protected):
    api.upload_cards(dict(
        batch=batch, upload_id=f"pair-{batch}", protected=protected, preserve_sides=True,
        cards=[dict(front=base64.b64encode(front).decode(), back=base64.b64encode(back).decode())],
    ))


@pytest.mark.parametrize("action", ["restore", "unmark"])
@pytest.mark.parametrize("turn", [False, True])
def test_protected_copy_of_a_crop_cannot_reactivate_source_grade(tmp_path, action, turn):
    with closing(_open_app(tmp_path)) as api:
        api.start = lambda title, fn, **kw: fn(app.Job(title, False))
        _upload(api, "Box1", _jpeg_bytes(_sharp_full_page(201)), _jpeg_bytes(_sharp_full_page(202)), protected=False)
        columns, rows = app.read_catalogue(tmp_path)
        row, = rows
        cid = row["card_id"]
        row.update(sides=capture.SIDES_CHECKED, status=capture.STATUS_OK, capture_source="", dpi="600",
                   card_size=scans.STANDARD, year="1989", brand="TOPPS", card_number="1",
                   player="PLAYER D", card_code="1989-TOPPS-1-PLAYERD", read_by="hand")
        app_cards.measure_centering(tmp_path, rows, rows)
        grader.apply_grade_to_row(row, _ai_result(9), media=grader.pair_digest(tmp_path, row))
        app.write_catalogue(tmp_path, list(dict.fromkeys(_catalogue_columns() + columns)), rows)
        assert row["scan_grade"] == "9" and row["back_input_sha256"] != row["back_crop_sha256"]
        crop = tmp_path / row["back_file"]
        assert page_identity.pixels(crop) != page_identity.pixels(tmp_path / row["back_original"])
        payload = crop.read_bytes()
        if turn:
            rotated = BytesIO()
            with Image.open(crop) as image:
                image.transpose(Image.Transpose.ROTATE_90).save(rotated, format="PNG", dpi=(600, 600))
            payload = rotated.getvalue()
        current, = app.read_catalogue(tmp_path)[1]
        if action == "restore":
            edit = api.delete_card(cid, version=activity.version(current))
        else:
            edit = api.update_card(cid, {"protection": protection.MANUAL})
        _upload(api, "Box2", _jpeg_bytes(_sharp_full_page(203)), payload, protected=True)
        before = _snapshot_library(tmp_path)
        with pytest.raises(app.ApiError, match="protected") as err:
            activity.undo(api, {"id": edit["activity_id"]})
        assert err.value.status == 409
        assert _snapshot_library(tmp_path) == before
    with closing(_open_app(tmp_path)) as again:
        for card in again.state()["cards"]:
            assert not card.get("scan_grade") and not card.get("ai_grade")


@pytest.mark.parametrize("source", ["rotated", "legacy"])
@pytest.mark.parametrize("deleted", [False, True])
def test_protected_upload_of_an_earlier_crop_holds_the_current_or_restored_card(tmp_path, source, deleted):
    with closing(_open_app(tmp_path)) as api:
        api.start = lambda title, fn, **kw: fn(app.Job(title, False))
        _upload(api, "Box1", _jpeg_bytes(_sharp_full_page(231)), _jpeg_bytes(_sharp_full_page(232)), protected=False)
        cols, rows = app.read_catalogue(tmp_path)
        first, = rows
        cid = first["card_id"]
        first.update(sides=capture.SIDES_CHECKED, status=capture.STATUS_OK, capture_source="", dpi="600",
                     card_size=scans.STANDARD, year="1989", brand="TOPPS", card_number="1",
                     player="PLAYER R", card_code="1989-TOPPS-1-PLAYERR", read_by="hand")
        payload = (tmp_path / first["back_file"]).read_bytes()
        before = page_identity.pixels(tmp_path / first["back_file"])
        if source == "legacy":
            first["scan_pairing"] = ""
            for side in ("front", "back"):
                for field in ("_original", "_page_pixels", "_crop_sha256"):
                    first[side + field] = ""
            assert page_identity.unarchived(rows) == rows
        app.write_catalogue(tmp_path, list(dict.fromkeys(_catalogue_columns() + cols)), rows)
        if source == "rotated":
            api.rotate_card(cid, "back", 90)
        cols, rows = app.read_catalogue(tmp_path)
        first, = rows
        if source == "rotated":
            assert page_identity.pixels(tmp_path / first["back_file"]) != before
        app_cards.measure_centering(tmp_path, rows, rows)
        grader.apply_grade_to_row(first, _ai_result(9), media=grader.pair_digest(tmp_path, first))
        app.write_catalogue(tmp_path, cols, rows)
        assert first["scan_grade"] and first["ai_grade"] == "9"
        if deleted:
            edit = api.delete_card(cid, version=activity.version(app.read_catalogue(tmp_path)[1][0]))
        _upload(api, "Box2", _jpeg_bytes(_sharp_full_page(233)), payload, protected=True)
        if deleted:
            snapshot = _snapshot_library(tmp_path)
            with pytest.raises(app.ApiError, match="protected") as err:
                activity.undo(api, {"id": edit["activity_id"]})
            assert err.value.status == 409
            assert _snapshot_library(tmp_path) == snapshot
        else:
            _, rows = app.read_catalogue(tmp_path)
            saved = next(r for r in rows if r["card_id"] == cid)
            assert saved["protection"] == protection.REUSED
            assert page_identity.protected_inputs(saved) == {first["back_input_sha256"]}
            assert not saved["scan_grade"] and not saved["ai_grade"]
    with closing(_open_app(tmp_path)) as again:
        assert all(not card.get("scan_grade") and not card.get("ai_grade") for card in again.state()["cards"])


def test_earlier_crop_moves_with_an_exchanged_back_and_never_with_its_former_front(tmp_path):
    from test_protected_exchange import _exchange

    def payload(seed):
        return base64.b64encode(_jpeg_bytes(_sharp_full_page(seed))).decode()

    with closing(_open_app(tmp_path)) as api:
        api.start = lambda title, fn, **kw: fn(app.Job(title, False))
        api.upload_cards(dict(batch="Box1", upload_id="exchange-test", protected=False, preserve_sides=True,
                              cards=[dict(front=payload(n), back=payload(n + 1)) for n in (301, 303)]))
        a, b = app.read_catalogue(tmp_path)[1]
        original = (tmp_path / a["back_file"]).read_bytes()
        before = page_identity.pixels(tmp_path / a["back_file"])
        api.rotate_card(a["card_id"], "back", 90)
        _exchange(api, a, b)
        moved = {row["card_id"]: row for row in app.read_catalogue(tmp_path)[1]}
        target = moved[b["card_id"]]
        assert target["back_input_sha256"] == a["back_input_sha256"]
        assert page_identity.pixels(tmp_path / target["back_file"]) != before
        _upload(api, "Box2", _jpeg_bytes(_sharp_full_page(305)), original, protected=True)
        saved = {row["card_id"]: row for row in app.read_catalogue(tmp_path)[1]}
        assert saved[b["card_id"]]["protection"] == protection.REUSED
        assert page_identity.protected_inputs(saved[b["card_id"]]) == {a["back_input_sha256"]}
        assert not saved[a["card_id"]].get("protection")


@pytest.mark.parametrize("move", [False, True])
def test_earlier_protected_crop_survives_rotation_swap_and_retirement(tmp_path, move):
    from card_grading import repairs
    from test_protected_exchange import _exchange

    def image(seed):
        return _jpeg_bytes(_sharp_full_page(seed))

    def rows():
        return {row["card_id"]: row for row in app.read_catalogue(tmp_path)[1]}

    with closing(_open_app(tmp_path)) as api:
        api.start = lambda title, fn, **kw: fn(app.Job(title, False))
        cards = [dict(front=base64.b64encode(image(i)).decode(), back=base64.b64encode(image(i + 1)).decode())
                 for i in (401, 404)]
        api.upload_cards(dict(batch="Box1", upload_id="retirement", protected=False, preserve_sides=True,
                              cards=cards))
        owner, peer = rows().values()
        api.update_card(owner["card_id"], {"protection": protection.MANUAL})
        earlier = (tmp_path / owner["back_file"]).read_bytes()
        _upload(api, "Box2", image(403), earlier, protected=False)
        copy = "Box2-0001"
        assert rows()[copy]["protection"] == protection.REUSED
        api.rotate_card(owner["card_id"], "back", 90)
        if move:
            _exchange(api, owner, peer)
            api.update_card(owner["card_id"], {"protection": ""})
            owner = peer
        cid = owner["card_id"]
        api.swap_card(cid)
        version = repairs.detail(api, cid)["card"]["version"]
        request = dict(card_id=cid, side="front", version=version, photo=base64.b64encode(image(406)).decode())
        shown = repairs.preview(api, request)
        repairs.apply(api, request | dict(preview=shown["preview"], verified=True))
        assert protection.shared(tmp_path, list(rows().values()))[copy] == cid
        with pytest.raises(app.ApiError, match="Check the protected image"):
            api.update_card(copy, {"protection": ""})
        _upload(api, "Box4", image(407), earlier, protected=False)
        assert rows()["Box4-0001"]["protection"] == protection.REUSED
