"""Camera exposure metadata must not silently discard either submitted page."""

import csv
import io
from contextlib import closing

import pytest
from PIL import ExifTags, Image

from card_grading import app, app_cards, backup, capture, grader, rescan_center, scanner_evidence
from test_page_identity import scans as scans


def exposure(path):
    tags = Image.Exif()
    tags.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.ExposureTime] = 0.01
    with Image.open(path) as image:
        image.convert("RGB").save(path, quality=95, exif=tags, dpi=(300, 300))


@pytest.mark.parametrize("fallback", [300, 600])
@pytest.mark.parametrize("marker", [False, True])
@pytest.mark.parametrize("inside", [True, False])
def test_missing_resolution_fallback_cannot_relabel_a_camera_as_scanner(tmp_path, scans, fallback, marker, inside):
    library = tmp_path / "library"
    paths = scans[:2]
    exposure(paths[1])
    if marker:
        raw = paths[1].read_bytes()
        data = b"CardAtlas feed edge: top"
        paths[1].write_bytes(raw[:2] + b"\xff\xfe" + (len(data) + 2).to_bytes(2, "big") + data + raw[2:])
    if inside:
        drop = library / "drop"
        drop.mkdir(parents=True)
        paths = [p.rename(drop / p.name) for p in paths]
    inputs = [p.read_bytes() for p in paths]
    row, = capture.import_cards([capture.CardScan(*paths)], library, "Box", dpi=fallback, preserve_sides=True)
    assert row["capture_source"] == "photo"
    assert not row["dpi"] and not row.get("back_backing")
    assert not grader.batch_eligible(row)
    assert [p.read_bytes() for p in paths] == inputs
    assert app_cards.intact_sources(library, row)


@pytest.mark.parametrize("local", [None, "front", "back"])
@pytest.mark.parametrize("tagged", ["front", "back"])
def test_camera_inference_keeps_both_pages_but_grants_no_scanner_evidence(tmp_path, scans, local, tagged):
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    paths = {"front": scans[0], "back": scans[1]}
    if local:
        (library / "drop").mkdir(parents=True)
        paths[local] = paths[local].rename(library / "drop" / paths[local].name)
    exposure(paths[tagged])
    original = {side: path.read_bytes() for side, path in paths.items()}

    def review(pages, *args):
        for side, page in zip(paths, pages[0], strict=True):
            assert page.camera == (side == tagged)
            assert page.source != paths[side] and page.source.read_bytes() == original[side]
            paths[side].unlink()
        return {}

    row, = capture.import_cards([capture.CardScan(**paths)], library, "Box", preserve_sides=True, on_check=review)
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        assert api.measure_card(cid)["grade_review"]["ai_paused"]
        api.update_card(cid, {"triage": "submit"})
    backup.back_up(library, copies)
    for root in (library, copies / library.name):
        saved, = app.read_catalogue(root)[1]
        assert app_cards.intact_sources(root, saved)
        assert saved["capture_source"] == "photo" and saved["scan_pairing"] == "direct"
        assert not any(saved.get(k) for k in ("source_digest", "folder_originals", "manifest_sha256", "card_size"))
        assert not grader.archived_pair(saved) and not grader.batch_eligible(saved)
        assert not rescan_center._exact_replay(root, saved, saved)
        with closing(app.CardApp(root, "", "")) as api:
            for side, data in original.items():
                source = root / saved[side + "_original"]
                assert source.read_bytes() == data and scanner_evidence.matches(source, saved[side + "_input_sha256"])
                assert scanner_evidence.matches(root / saved[side + "_file"], saved[side + "_crop_sha256"])
                with Image.open(io.BytesIO(api.original_image(cid, side))) as preview:
                    assert not preview.getexif()
            line, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
            assert not line["scan_grade"] and not line["judged_grade"]
            source = root / saved[tagged + "_original"]
            source.write_bytes(original[tagged][:-5])
            assert not app_cards.intact_sources(root, saved)
            with pytest.raises(app.ApiError, match="original transfer"):
                api.original_image(cid, tagged)
            source.write_bytes(original[tagged])
            assert app_cards.intact_sources(root, saved)


@pytest.mark.parametrize("kind", ["single", "odd", "photo", "replacement", "protected", "folder"])
def test_camera_metadata_preserves_the_callers_ownership_choice(tmp_path, scans, kind):
    library = tmp_path / "library"
    front, back = scans[:2]
    exposure(front)
    if kind == "folder":
        scans[2].unlink()
        scans[3].unlink()
        row, = capture.import_folder(front.parent, library, "Box", preserve_sides=True)
    else:
        pair = capture.CardScan(front, None if kind in ("single", "odd") else back, replacement=kind == "replacement")
        row, = capture.import_cards([pair], library, "Box", preserve_sides=True, odd_pages=kind == "odd",
                                    photo=kind == "photo", protected=kind == "protected")
    assert row["capture_source"] == "photo" and not row.get("source_digest")
    assert bool(row.get("direct_front_only")) == (kind == "single")
    assert (row.get("scan_pairing") == "direct") == (kind in ("single", "odd"))
    assert bool(row.get("folder_originals")) == (kind == "folder")
    assert bool(row.get("protection")) == (kind == "protected")
    expected = {"single": 1, "odd": 1, "protected": 2, "folder": 2}.get(kind, 0)
    assert len(list((library / "originals").rglob("*_source_*"))) == expected
    if expected:
        assert (library / row["front_original"]).read_bytes() == front.read_bytes()
    assert app_cards.intact_sources(library, row) == (kind != "odd")
