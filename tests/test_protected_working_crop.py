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
