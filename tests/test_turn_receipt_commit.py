"""Identity and turns must still refer to the original and edited bytes at commit."""

import io
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import activity, app, app_cards, capture, scanner_evidence, sets
from test_acquisition_positions import _ordinary
from test_clipped_centering import _plain_passes
from test_independent_decisions import row as plain_card
from test_measurement_commit_media import snapshot
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id, _open_app


def _input(root, mode):
    app.save_settings(root, {"auto": False, "notify": False})
    if mode == "legacy":
        card = plain_card(root, "Stack-0001", shade=10)
        (root / "old_cards").mkdir()
        for side in ("front", "back"):
            name = f"old_cards/{side}.jpg"
            (root / card[side + "_file"]).rename(root / name)
            card[side + "_file"] = name
        manifest = None
    else:
        single = mode.startswith("single")
        crops = _plain_passes(root, clipped=False)[0]
        folder, pages = _ordinary(root, single=single, record=False)
        card = crops | pages[0] | {"position": "1", "dpi": "300"}
        manifest = folder / "manifest.json"
        if single:
            card["back_file"] = ""
        for side in ("front", "back"):
            if name := card.get(side + "_file"):
                scanner_evidence.record_crop(root, card, side)
    card.update(status="ok", year="", brand="", card_number="", player="", card_code="", read_by="")
    assert app_cards.intact_sources(root, card)
    sets.add_set(root, "1989", "TOPPS", ["PLAYER A #1|2.00|80.00|200.00"], "test")
    app.write_catalogue(root, [], [card])
    return card, manifest


def _act(api, cid, mode):
    if mode == "manual":
        return api.rotate_card(cid, "front", 90)
    data = dict(year="1989", brand="TOPPS", card_number="1", player="PLAYER A", read_by="Mac")
    if mode == "single-turn":
        data["front_rotation"] = 90
    if mode == "legacy":
        data["evidence"] = dict(front="PLAYER A", back="PLAYER A", number="1", warning="", sure=True, twin=False)
    return api.device_read_card(cid, data)


@pytest.mark.parametrize("mode", ["manual", "single-turn", "single", "legacy"])
def test_an_unchanged_source_can_be_reviewed_or_turned(tmp_path, mode):
    card, _ = _input(tmp_path, mode)
    cid = card["card_id"]
    front = tmp_path / card["front_file"]
    original = front.read_bytes()
    with closing(_open_app(tmp_path)) as api:
        _act(api, cid, mode)
    saved = _by_id(tmp_path)[cid]
    assert app_cards.intact_sources(tmp_path, saved)
    if mode != "manual":
        assert saved["card_code"]
    if mode in ("manual", "single-turn"):
        expected = io.BytesIO()
        capture.render_turn(io.BytesIO(original), expected, 90)
        assert front.read_bytes() == expected.getvalue() != original
        assert (tmp_path / "originals" / front.relative_to(tmp_path / "images")).read_bytes() == original
    else:
        assert front.read_bytes() == original


@pytest.mark.parametrize(("mode", "target"), [
    ("manual", "manifest"), ("manual", "front"), ("manual", "back"), ("manual", "kept"),
    ("single-turn", "manifest"), ("single-turn", "front"), ("single-turn", "kept"),
    ("single", "manifest"), ("single", "front"), ("legacy", "front"), ("legacy", "back"),
])
def test_late_change_rolls_back_identity_grades_and_turn(tmp_path, monkeypatch, mode, target):
    card, manifest = _input(tmp_path, mode)
    front = Path(card["front_file"])
    event = activity._event
    fired = []

    def change(*args, **kwargs):
        result = event(*args, **kwargs)
        if not fired:
            fired.append(True)
            if target == "manifest":
                manifest.unlink()
            elif target == "kept":
                (tmp_path / "originals" / front.relative_to("images")).write_bytes(b"changed")
            else:
                (tmp_path / card[target + "_file"]).write_bytes(b"changed")
        return result

    with closing(_open_app(tmp_path)) as api:
        before = snapshot(tmp_path)
        prior = (tmp_path / front).read_bytes()
        monkeypatch.setattr(activity, "_event", change)
        with pytest.raises(app.ApiError) as raised:
            _act(api, card["card_id"], mode)
        assert fired and raised.value.status == 409
        assert snapshot(tmp_path) == before
        if mode in ("manual", "single-turn"):
            assert (tmp_path / front).read_bytes() == prior
            assert not (tmp_path / "originals" / front.relative_to("images")).exists()
