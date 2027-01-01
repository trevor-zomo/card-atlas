"""Exercise a historical full-width restoration with generated, offline JPEGs only."""

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app_cards, calibration, capture, card_driver, evidence_checks, strict_jpeg  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402
from test_calibration import BACKING, page  # noqa: E402
from test_calibration_folder_import import hashes  # noqa: E402


def restored_pair(folder, codes):
    folder.mkdir()
    paths, readings = [], []
    for n in (1, 2):
        path = page(folder / f"page_{n:04d}.tif", gap=24, seed=n + 20, dpi=600)
        jpeg = path.with_suffix(".jpg")
        with Image.open(path) as image:
            card = image.crop((246, 24, 2346, 1524)).transpose(Image.Transpose.ROTATE_90)
        frame = Image.new("RGB", (2592, 2362), BACKING)
        frame.paste(card, (546, 24))
        frame.save(jpeg, quality=100)
        with Image.open(jpeg) as image:
            image.save(path, dpi=(600, 600))
        paths.append(path)
        readings.append(dict(transfer="JPEG", width=2592, expected_lines=2362, received_lines=2362,
                             bytes=jpeg.stat().st_size, jpeg_lines=2362, jpeg_table_match=100))
    options = card_driver.Options(detail=True).fields()
    driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default", pages=readings,
                  advertised_modes=["overscan-end"], overscan_requested=True, verified_window_px=[1251, 0, 2592, 2362],
                  verified_dpi=600, verified_color_bits=24, settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100,
                  "adf-crp": 0, "adf-skew": 0, "resolution": 600}, **options)
    evidence.atomic_json(folder / "sane.json", driver)
    proof = dict(id="b" * 32, reference="c" * 32, device="offline:test")
    request = dict(session="a" * 32, inspection_id="e" * 32, captured="2026-11-15T12:00:00",
                   profile="600-overscan-end", edge="A", dpi=600, flipped=False, feed="short", area_mm=[110, 100],
                   card_count=1, crop_margin_mm=capture.EXTRACT_SURROUND_MM, driver_crop_requested=False,
                   readback_required=True, trial_top_codes=codes, **proof, **options)
    evidence.atomic_json(folder / "request.json", request)
    evidence.atomic_json(folder / "restored.json", dict(scanner_id="d" * 16, original=[0, 0], trial=codes, **proof))
    report = calibration.analyse_run(folder, dict(request, restored_top_codes=[0, 0]), paths, [])
    assert report["usable"]


@pytest.mark.parametrize("codes", ([-50, -50], [40, 40]))
def test_verify_restoration_and_both_original_streams_before_import(tmp_path, codes, monkeypatch):
    folder, library = tmp_path / "saved", tmp_path / "library"
    restored_pair(folder, codes)
    before = hashes(folder)
    row, = capture.import_folder(folder, library, "Test")
    root = (library / row["front_original"]).parent
    assert hashes(folder) == before == evidence.read_object(root / "manifest.json")["files"]
    assert app_cards.intact_sources(library, row)
    evidence.archive(root, tmp_path / "copy", {}).verify()
    revision = evidence_checks.media_revision(library, "unchanged")
    (root / "restored.json").write_text("{}")
    assert evidence_checks.media_revision(library, "unchanged") != revision
    assert not app_cards.intact_sources(library, row)

    def missing():
        raise strict_jpeg.Unavailable("Strict JPEG validation is unavailable.")

    monkeypatch.setattr(strict_jpeg, "decoder", missing)
    with pytest.raises(capture.CaptureError, match="Strict JPEG validation"):
        evidence.archive(folder, tmp_path / "decoder", {})


def test_missing_disputed_or_interrupted_restoration_cannot_release_a_pair(tmp_path):
    source, rejected = tmp_path / "trial", tmp_path / "rejected"
    restored_pair(source, [-50, -50])
    saved = source / "restored.json"
    proof = evidence.read_object(saved)
    saved.unlink()
    with pytest.raises(capture.CaptureError):
        evidence.archive(source, rejected, {})
    for conflict in (dict(id="f" * 32), dict(device="other"), dict(reference="a" * 32), dict(trial=[-55, -55]),
                     dict(original=[0, False]), dict(scanner_id=""), dict(trial=[40, 40])):
        evidence.atomic_json(saved, proof | conflict)
        with pytest.raises(capture.CaptureError):
            evidence.archive(source, rejected, {})
    evidence.atomic_json(saved, proof)
    evidence.atomic_json(source / "pending.json", proof)
    with pytest.raises(capture.CaptureError):
        evidence.archive(source, rejected, {})
    assert not list(rejected.rglob("manifest.json"))
