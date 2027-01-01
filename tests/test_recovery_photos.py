"""A repaired card retains its history without attributing a phone photo to a feeder."""
import base64
import hashlib
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from card_grading import (
    activity,
    app_cards,
    backup,
    capture,
    capture_quality,
    evidence_checks,
    grader,
    protection,
    recovery_archive,
    recovery_reservations,
    recovery_transfer,
    repairs,
    scans,
)
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_settings import ApiError, LibraryLock, read_catalogue
from test_protection import page
from test_recovery_inventory import _snapshot
from test_recovery_transfer import images as images
from test_recovery_transfer import only_saved_pages as only_saved_pages
from test_recovery_transfer import pilot as pilot
from test_recovery_transfer import review as review
from test_repairs import card


@pytest.fixture
def library(tmp_path, review):
    selected, decision = review
    recovery_transfer.recover(tmp_path, **selected, decision=decision)
    columns, rows = read_catalogue(tmp_path)
    rows[0].update(read_by="hand", player="Collector entry", own_grade="7", ai_grade="9", scan_grade="10",
                   centering_worst="stale", feed_edge_ceilings="stale", feed_cut_before_edit="cut",
                   note=f"Collector note; {capture.NOTE_CUT_OFF}")
    capture.write_catalogue(tmp_path / "cards.csv", columns, rows)
    return SimpleNamespace(library=tmp_path, lock=LibraryLock(tmp_path), _require_idle_writer=lambda: None,
                           await_guide=lambda: None, _thumbnails_lock=threading.Lock(), _thumbnails={})


def _row(root):
    return read_catalogue(root)[1][0]


def _proposal(api, side, data):
    row = _row(api.library)
    return dict(card_id=row["card_id"], side=side, photo=base64.b64encode(data).decode(),
                version=repairs._version(api.library, row, {}))


def _replace(api, side, data):
    options = _proposal(api, side, data)
    preview = repairs.preview(api, options)
    result = repairs.apply(api, options | {"preview": preview["preview"], "verified": True})
    return result["activity_id"]


@pytest.mark.parametrize("protected", [False, True])
def test_repair_both_faces_preserves_the_published_receipt(library, review, tmp_path_factory, protected):
    root = library.library
    selected, _ = review
    disk = tmp_path_factory.mktemp("backup")
    reopened = disk / root.name
    published = recovery_transfer.compare(root, **selected)
    original = _row(root)
    before = _snapshot(root / recovery_archive.RECOVERIES)
    pins = recovery_reservations.records(root)
    first = capture_quality.jpeg(page(), dpi=(300, 300)) if protected else capture_quality.jpeg(card(10))
    photos = {}
    for side, data in (("front", first), ("back", capture_quality.jpeg(card(11))),
                       ("front", capture_quality.jpeg(card(12)))):
        photos[side] = data
        event = _replace(library, side, data)
        current = _row(root)
        assert _snapshot(root / recovery_archive.RECOVERIES) == before
        backup.back_up(root, disk)
        assert _row(reopened) == current and app_cards.intact_sources(reopened, current)
        assert recovery_reservations.records(reopened) == pins
        assert recovery_transfer.compare(reopened, **selected) == published
        assert current["capture_source"] == "photo" and not current["dpi"] and not current["card_size"]
        assert current["note"].startswith("Collector note") and not capture.is_cut_off(current)
        assert current["own_grade"] == "7" and not any(current.get(key) for key in grader.AI_GRADE_COLUMNS)
        assert current.get("centering_worst") != "stale" and current.get("feed_edge_ceilings") != "stale"
        assert protection.held(current) == protected
        if protected:
            assert not any(current.get(key) for key in app_cards.MEASURE_COLUMNS)
        if "back" not in photos:
            for field in ("original", "backing", "backing_sha256", "input_sha256", "crop_sha256"):
                assert current["back_" + field] == original["back_" + field]
        for face, photo in photos.items():
            assert not current.get(face + "_backing") and not current.get(face + "_backing_sha256")
            assert current[face + "_input_sha256"] == hashlib.sha256(photo).hexdigest()
            with Image.open(reopened / current[face + "_file"]) as image:
                assert not scans.feed_edge(image)
            source = capture.archived_source(reopened, current, face)
            if protected:
                assert source.read_bytes() == photo
                assert CardOpsMixin.original_image(library, current["card_id"], face)
            else:
                assert source is None and not current.get(face + "_original")
                with pytest.raises(ApiError, match="No original"):
                    CardOpsMixin.original_image(library, current["card_id"], face)
    activity.undo(library, {"id": event})
    assert _row(root)["front_input_sha256"] == hashlib.sha256(first).hexdigest()
    assert app_cards.intact_sources(root, _row(root))


def test_only_independent_photos_can_replace_a_recovered_face(library, pilot):
    root = library.library
    current = _row(root)
    retired = (root / current["front_file"]).read_bytes()
    for path in (pilot[0] / "page_0001.jpg", pilot[0] / "page_0002.tif", root / current["front_file"]):
        with pytest.raises(ApiError, match="overlap|independent photo"):
            repairs.preview(library, _proposal(library, "front", path.read_bytes()))
    assert _row(root) == current
    _replace(library, "front", capture_quality.jpeg(card(27)))
    mixed = _row(root)
    with pytest.raises(ApiError, match="independent photo"):
        repairs.preview(library, _proposal(library, "front", retired))
    for bad in ({"front_original": current["front_original"]}, {"front_backing": current["front_backing"]},
                {"front_input_sha256": current["front_input_sha256"]}, {"front_crop_sha256": ""},
                {"back_original": current["front_original"]}, {"dpi": "600"}, {"capture_source": "scanner"},
                {"sides": capture.SIDES_CHECKED}, {"image_revision": ""}):
        assert not app_cards.intact_sources(root, mixed | bad), bad
    # A later retake must not erase the last evidence of a mismatched reference.
    columns, rows = read_catalogue(root)
    rows[0]["back_original"] = current["front_original"]
    capture.write_catalogue(root / "cards.csv", columns, rows)
    with pytest.raises(ApiError, match="recovery evidence"):
        _replace(library, "back", capture_quality.jpeg(card(28)))
    assert _row(root)["back_original"] == current["front_original"]


def test_retake_only_card_still_depends_on_its_archive_and_protected_original(library, tmp_path_factory):
    root = library.library
    columns, rows = read_catalogue(root)
    rows[0]["protection"] = protection.MANUAL
    # Simulate a load with just one surviving card. No other reference should wake the cache.
    capture.write_catalogue(root / "cards.csv", columns, [rows[0]])
    _replace(library, "back", capture_quality.jpeg(card(41)))
    _replace(library, "front", capture_quality.jpeg(card(42)))
    row = _row(root)
    assert row["protection"] == protection.MANUAL and app_cards.intact_sources(root, row)
    for field in ("recovery_position", "scanned_at", "source_digest", "manifest_sha256", "front_input_sha256"):
        assert not app_cards.intact_sources(root, row | {field: ""}), field
    assert not app_cards.intact_sources(root, row | {"back_original": row["front_original"]})
    unrelated = root / "originals/Review/Review-0042_source_1.jpg"
    unrelated.write_bytes((root / row["front_original"]).read_bytes())
    assert not app_cards.intact_sources(root, row | {"front_original": str(unrelated.relative_to(root))})
    for path in (root / row["front_original"],
                 root / recovery_archive.RECOVERIES / row["load_id"] / "page_0005.part.evidence"):
        initial = evidence_checks.media_revision(root, "stable")
        saved = path.rename(root / "other")
        assert evidence_checks.media_revision(root, "stable") != initial
        assert not app_cards.intact_sources(root, row)
        with pytest.raises(backup.BackupError):
            backup.back_up(root, tmp_path_factory.mktemp("invalid"))
        saved.rename(path)
        assert app_cards.intact_sources(root, row)


def test_photo_crop_never_sets_a_feed_axis():
    original = page()
    photo, _, _ = capture.isolate_photo(original)
    assert not scans.feed_edge(photo)
    # The photo branch also drops a comment on an already card-sized source.
    source = card(65)
    scans.mark_edge(source, "right")
    crop, _, _ = capture.isolate_photo(source)
    assert not scans.feed_edge(crop)
    assert scans.feed_edge(source) == "right"
