"""Photo uploads own the submitted bytes. Previews and working crops must not expose private tags."""

import base64
import hashlib
import io
from contextlib import closing

import pytest
from PIL import ExifTags, Image, features

from card_grading import (
    activity,
    app,
    app_cards,
    backup,
    capture,
    capture_quality,
    catalogue,
    grader,
    repairs,
    scans,
)
from test_import_publication import _service
from test_repairs import card

PRIVATE = b"camera-owner-45"


def photo(seed, kind="JPEG", *, camera=False):
    output = io.BytesIO()
    options = {}
    if kind == "JPEG":
        options.update(comment=PRIVATE, quality=91)
        if camera:
            tags = Image.Exif()
            tags[274] = 6
            tags[315] = PRIVATE.decode()
            tags.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.ExposureTime] = .01
            options.update(exif=tags, icc_profile=PRIVATE, dpi=(600, 600))
    card(seed).save(output, kind, **options)
    return output.getvalue() + (PRIVATE if kind == "JPEG" else b"")


def request(*submitted, **options):
    images = {side: base64.b64encode(raw).decode() for side, raw in zip(("front", "back"), submitted, strict=False)}
    return dict(cards=[images], batch="Box", preserve_sides=True, **options)


def check(api, row, *submitted):
    assert row["capture_source"] == "photo" and not row.get("card_size") and not row.get("dpi")
    assert not any(row.get(k) for k in ("source_digest", "manifest_sha256", "folder_originals"))
    assert not grader.archived_pair(row) and not grader.batch_eligible(row)
    assert app_cards.intact_sources(api.library, row)
    for side, raw in zip(("front", "back"), submitted, strict=False):
        source = api.library / row[side + "_original"]
        assert source.read_bytes() == raw
        assert row[side + "_input_sha256"] == hashlib.sha256(raw).hexdigest()
        working, _ = api.image(row[side + "_file"], None)
        assert row[side + "_crop_sha256"] == hashlib.sha256(working).hexdigest()
        preview = api.original_image(row["card_id"], side)
        assert PRIVATE not in preview and PRIVATE not in working
        with Image.open(io.BytesIO(preview)) as image, Image.open(io.BytesIO(raw)) as supplied:
            capture.turn_as_held(supplied)
            assert image.format == "JPEG" and image.size == supplied.size
            assert not image.getexif() and not image.info.get("icc_profile")
        with pytest.raises(app.ApiError, match="No such image"):
            api.image(row[side + "_original"], None)


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "BMP", "TIFF", "WEBP"])
def test_exact_upload_and_private_oriented_preview_survive_backup(tmp_path, kind):
    if kind == "WEBP" and not features.check("webp"):
        pytest.skip("This Pillow installation cannot open WebP")
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    raw = photo(1, camera=True), photo(2, kind)
    opts = request(*raw, upload_id="camera")
    with closing(_service(library)) as api:
        api.upload_cards(opts)
        assert api.upload_cards(opts)["already_added"]
        row, = app.read_catalogue(library)[1]
        check(api, row, *raw)
        assert (library / row["back_original"]).suffix == "." + capture.SOURCE_EXTENSIONS[kind]
        assert not (library / row["front_original"]).stat().st_mode & 0o077
        api.rotate_card(row["card_id"], "front", 180)
        api.swap_card(row["card_id"])
        updated, = app.read_catalogue(library)[1]
        check(api, updated, *reversed(raw))

    backup.back_up(library, copies)
    with closing(_service(copies / library.name)) as restored:
        saved, = app.read_catalogue(restored.library)[1]
        check(restored, saved, *reversed(raw))


def test_late_protection_and_rewrapped_reuse_keep_each_submitted_source(tmp_path):
    first = photo(33), photo(34)
    # A second file with the same decoded pixels has its own metadata and exact checksum.
    wrapped = tuple(raw.replace(PRIVATE, b"another-comment") for raw in first)
    with closing(_service(tmp_path)) as api:
        api.upload_cards(request(*first))
        api.update_card("Box-0001", {"protection": "manual"})
        api.upload_cards(request(*wrapped))
        old, new = app.read_catalogue(tmp_path)[1]
        assert old["protection"] == "manual" and new["protection"] == "reused"
        check(api, old, *first)
        check(api, new, *wrapped)
        assert b"another-comment" not in api.original_image(new["card_id"], "back")


@pytest.mark.parametrize("edge", ["top", "bottom", "left", "right"])
def test_private_comments_cannot_follow_a_marker_into_a_derivative(edge):
    image = card(3)
    scans.mark_edge(image, edge)
    valid = image.info["comment"]
    for comment in (valid, valid + PRIVATE, PRIVATE + valid, b"CardAtlas feed edge: diagonal"):
        image.info["comment"] = comment
        with Image.open(io.BytesIO(capture_quality.jpeg(image))) as result:
            assert result.info.get("comment", b"") == (valid if comment == valid else b"")


@pytest.mark.parametrize("side,upload_id", [("front", ""), ("front", "single"), ("back", "single")])
def test_single_photo_retake_or_new_back_and_undo(tmp_path, side, upload_id):
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    raw, replacement = photo(4), photo(5, camera=True)
    with closing(_service(library)) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        api.upload_cards(request(raw, upload_id=upload_id))
        before, = app.read_catalogue(library)[1]
        check(api, before, raw)
        cid = before["card_id"]
        with pytest.raises(app.ApiError, match="No original"):
            api.original_image(cid, "back")
        version = repairs.detail(api, cid)["card"]["version"]
        options = dict(card_id=cid, version=version, side=side, photo=base64.b64encode(replacement).decode())
        preview = repairs.preview(api, options)
        assert PRIVATE not in base64.b64decode(preview["thumbnail"])
        event = repairs.apply(api, options | dict(verified=True, preview=preview["preview"]))["activity_id"]
        submitted = (replacement,) if side == "front" else (raw, replacement)
        after, = app.read_catalogue(library)[1]
        check(api, after, *submitted)
    backup.back_up(library, copies)
    with closing(_service(copies / library.name)) as restored:
        saved, = app.read_catalogue(restored.library)[1]
        check(restored, saved, *submitted)
        assert (restored.library / before["front_original"]).read_bytes() == raw
        activity.undo(restored, {"id": event})
        restored_row, = app.read_catalogue(restored.library)[1]
        check(restored, restored_row, raw)
        assert not restored_row.get("back_original")


def test_broken_photo_archive_blocks_replay_and_backup_without_touching_other_files(tmp_path):
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    raw = photo(6), photo(7)
    options = request(*raw, upload_id="test")
    with closing(_service(library)) as api:
        api.upload_cards(options)
        saved, = app.read_catalogue(library)[1]
        source = library / saved["back_original"]
        source.write_bytes(raw[1][:-len(PRIVATE)])
        assert not app_cards.intact_sources(library, saved)
        with pytest.raises(app.ApiError, match="original transfer"):
            api.original_image(saved["card_id"], "back")
        with pytest.raises(app.ApiError, match="saved images"):
            api.upload_cards(options)
        with pytest.raises(backup.BackupError):
            backup.back_up(library, copies)
        assert (library / saved["front_original"]).read_bytes() == raw[0]
        source.write_bytes(raw[1])
        assert api.upload_cards(options)["already_added"]
        check(api, saved, *raw)


def test_changed_original_after_review_cannot_publish_a_partial_upload(tmp_path, monkeypatch):
    raw = photo(8), photo(9)
    options = request(*raw, upload_id="interrupted")

    def change(pages, *_):
        original = pages[0][1].source
        assert original.read_bytes() == raw[1]
        original.write_bytes(raw[1][:-len(PRIVATE)])
        return {}

    with closing(_service(tmp_path)) as api:
        with monkeypatch.context() as patch:
            patch.setattr(capture_quality, "load_review", lambda *args: change)
            with pytest.raises(capture.CaptureError, match="staged original"):
                api.upload_cards(options)
        assert not app.read_catalogue(tmp_path)[1]
        assert not catalogue.upload_receipt(tmp_path, "interrupted")
        assert not list((tmp_path / "originals").rglob("*_source_*"))
        api.upload_cards(options)
        saved, = app.read_catalogue(tmp_path)[1]
        check(api, saved, *raw)


def test_same_photos_in_a_second_look_do_not_erase_a_separate_copy_or_its_value(tmp_path):
    pair = photo(10), photo(11)
    identity = dict(player="ROBIN SOTO", year="2021", brand="TOPPS", card_number="1")
    evidence = dict(front="ROBIN SOTO", back="ROBIN SOTO", number="1", sure=True, twin=False, warning="")
    with closing(_service(tmp_path)) as api:
        api.upload_cards(request(*pair, upload_id="first"))
        api.update_card("Box-0001", identity)
        api.upload_cards(request(*pair, upload_id="again", second_look=True))
        api.update_card("Box-0002", {"value": "77"})
        api.device_read_card("Box-0002", identity | {"evidence": evidence})
        first, second = app.read_catalogue(tmp_path)[1]
        assert second["second_look"] == "review" and not second.get("same_as")
        assert second["value"] == "77.00" and not first.get("value")
        check(api, first, *pair)
        check(api, second, *pair)


def test_legacy_photo_without_an_archive_never_returns_a_crop_as_the_original(tmp_path):
    raw = photo(12)
    source, library = tmp_path / "source.jpg", tmp_path / "library"
    source.write_bytes(raw)
    row, = capture.import_cards([capture.CardScan(source, None)], library, "Box", photo=True)
    assert row["capture_source"] == "photo" and not row.get("front_original")
    with closing(_service(library)) as api:
        assert app_cards.intact_sources(library, row)
        with pytest.raises(app.ApiError, match="No original") as error:
            api.original_image(row["card_id"], "front")
        assert error.value.status == 404
        assert source.read_bytes() == raw
