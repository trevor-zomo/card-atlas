"""A device read must preserve both outgoing faces when the catalogue already has page history."""

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_card_ops,
    capture,
    page_history,
    page_identity,
    reader_images,
    scanner_evidence,
)
from test_device_review import api as fixture_api
from test_device_review import rows
from test_local_reader import KEEP_ORIGINAL, PAIR, ROTATE, answer, plan, post, wait

service = fixture_api


@pytest.fixture
def legacy(service, monkeypatch):
    monkeypatch.setattr(capture, "keep_original", KEEP_ORIGINAL)
    monkeypatch.setattr(capture, "rotate_saved", ROTATE)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: None)
    service.mac_reader = service.library / "fixture-reader"
    cards = []
    for cid, front, back in (("A", "purple", "olive"), ("B", "red", "teal")):
        row = dict(card_id=cid, batch=cid, scanned_at=cid, status="ok")
        for side, color in (("front", front), ("back", back)):
            face = Image.new("RGB", (180, 280), color)
            if side == "front":
                face.paste("white", (11, 17, 56, 97))
            name = f"images/{cid}-{side}.jpg"
            face.save(service.library / name)
            row[side + "_file"] = name
            row[side + "_input_sha256"] = scanner_evidence.digest(service.library / name)
        cards.append(row)
    app.write_catalogue(service.library, [], cards)
    return service


def test_each_rotated_pair_keeps_its_history_without_reconstructing_earlier_images(legacy, monkeypatch):
    root = legacy.library
    saved = {p.name: p.read_bytes() for p in (root / "images").iterdir()}
    outgoing = {p.name: page_identity.pixels(p) for p in (root / "images").iterdir()}
    fallback = page_history._saved_pixels
    calls = []

    def recover(library, digest, cache):
        calls.append(digest)
        return fallback(library, digest, cache)

    monkeypatch.setattr(page_history, "_saved_pixels", recover)
    answer(monkeypatch, payload=PAIR | {"front_rotation": 90, "back_rotation": 270})
    assert post(legacy)[0] == 200
    job = wait(legacy)
    assert job.card_ids == ["A", "B"] and not job.problem
    for row in rows(legacy):
        assert reader_images.current(root, row) and row["price_ungraded"] == "2.50"
        history = page_history.decode(row[page_history.COLUMN])
        assert len(history) == 2
        for side, other, face in zip(("front", "back"), ("back", "front"), history, strict=True):
            name = (root / row[side + "_file"]).name
            assert face.raw == row[side + "_input_sha256"] and face.partner == row[other + "_input_sha256"]
            assert face.crop == outgoing[name] and not face.retired
            assert (root / "originals" / name).read_bytes() == saved[name]
    assert not calls


def test_read_after_a_turn_retains_both_crops_and_undo_restores_the_previous_pair(legacy, monkeypatch):
    root = legacy.library
    front = root / "images/A-front.jpg"
    first = page_identity.pixels(front)
    legacy.rotate_card("A", "front", 90)
    second = page_identity.pixels(front)
    assert second and second != first
    before = rows(legacy)[0]
    saved = front.read_bytes()
    answer(monkeypatch, payload=PAIR | {"front_rotation": 180})
    selection = plan(legacy, "A")
    selection["targets"] = [item for item in selection["targets"] if item["card_id"] == "A"]
    assert post(legacy, body=selection)[0] == 200
    assert not wait(legacy).problem
    read = rows(legacy)[0]
    assert {first, second} <= {face.crop for face in page_history.decode(read[page_history.COLUMN])}
    assert front.read_bytes() != saved and reader_images.current(root, read)
    change = activity.recent(root)["items"][0]
    activity.undo(legacy, {"id": change["id"]})
    restored = rows(legacy)[0]
    assert front.read_bytes() == saved and activity.version(restored) == activity.version(before)
    # A new upload cannot reuse either former crop with another back, even after Undo.
    cards = rows(legacy)
    assert not page_identity.disputed(root, cards)
    assert not page_identity.conflicts(root, [("new", "other")], cards, {})
    for crop in (first, second):
        assert page_identity.conflicts(root, [("new", "other")], cards, {"new": crop}) == {0}
