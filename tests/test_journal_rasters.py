"""Earlier edits without prior_pages still need the exact bytes saved by Activity."""

from collections import OrderedDict
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image, ImageFile

from card_grading import activity, capture, catalogue, page_history, page_identity, scanner_evidence


@pytest.fixture
def pairs(tmp_path):
    (tmp_path / "images").mkdir()
    rows = []
    for cid, colors in (("old", ("red", "blue")), ("new", ("green", "gold"))):
        row = dict(card_id=cid, batch=cid, scanned_at=cid)
        for side, color in zip(page_identity.SIDES, colors, strict=True):
            name = f"images/{cid}-{side}.jpg"
            face = Image.new("RGB", (64, 80), color)
            face.paste("white", (8, 17, 23, 45))
            face.save(tmp_path / name)
            row[side + "_file"] = name
            row[side + "_input_sha256"] = scanner_evidence.digest(tmp_path / name)
        rows.append(row)
    catalogue.write_catalogue(tmp_path / "cards.csv", [], rows)
    old, new = rows
    crops = {side: page_identity.pixels(tmp_path / old[side + "_file"]) for side in page_identity.SIDES}

    def replay():
        return page_identity.conflicts(tmp_path, [("front", "one"), ("back", "two")], rows, crops)

    def turn(card):
        with activity.media(tmp_path, activity.image_paths([card])) as saved:
            if card is new:
                page_history.remember(tmp_path, card)
            for side in page_identity.SIDES:
                capture.rotate_saved(tmp_path / card[side + "_file"], 90).close()
            card["image_revision"] = "turned"
            activity.commit(tmp_path, "Turn pair", ([], rows), images=saved)

    turn(old)
    return old, new, crops, replay, turn


def test_old_pairs_decode_once_across_new_edits(pairs, monkeypatch):
    old, new, crops, replay, turn = pairs
    monkeypatch.setattr(page_history, "_RASTERS", OrderedDict(), raising=False)
    raster = page_identity.raster
    decoded = []

    def count(image):
        journal = isinstance(image.fp, BytesIO)
        key = raster(image)
        if journal:
            decoded.append(key)
        return key

    monkeypatch.setattr(page_identity, "raster", count)
    assert replay() == {0, 1}
    turn(new)
    assert not old.get(page_history.COLUMN) and new[page_history.COLUMN]
    assert replay() == {0, 1}
    assert sorted(decoded) == sorted(crops.values())


def test_a_cached_raster_requires_the_exact_saved_bytes_after_replacement_and_restore(tmp_path, pairs):
    old, new, _, replay, _ = pairs
    db, backup = tmp_path / "cards.db", tmp_path / "backup.db"
    catalogue.backup_database(db, backup)
    assert replay() == {0, 1}
    wrong = (tmp_path / new["front_file"]).read_bytes()
    sql = "UPDATE activity_images SET body=? WHERE digest=?"
    catalogue.commit_review(tmp_path, lambda conn: conn.execute(sql, (wrong, old["front_input_sha256"])))
    assert replay() == {1}
    catalogue.commit_review(tmp_path, lambda conn: conn.execute("DELETE FROM activity_images"))
    assert replay() == set()
    backup.replace(db)
    assert replay() == {0, 1}


def test_permissive_decode_cannot_hide_a_truncated_journal_image(tmp_path, monkeypatch):
    face = BytesIO()
    Image.new("RGB", (64, 80), "teal").save(face, "JPEG")
    body = face.getvalue()[:-10]
    digest = sha256(body).hexdigest()
    sql = "INSERT INTO activity_images VALUES (?, ?)"
    catalogue.commit_review(tmp_path, lambda conn: conn.execute(sql, (digest, body)))
    with monkeypatch.context() as context:
        context.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
        assert page_history._saved_pixels(tmp_path, digest, {})
    assert not page_history._saved_pixels(tmp_path, digest, {})
