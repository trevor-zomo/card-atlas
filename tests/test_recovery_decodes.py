"""Repeated recovery checks on synthetic, short scanner pages. No scanner or service."""

import shutil
from unittest.mock import Mock

import pytest
from PIL import Image

from card_grading import (
    capture,
    recovery_archive,
    recovery_inventory,
    recovery_reservations,
    recovery_transfer,
    strict_jpeg,
)
from card_grading import scanner_evidence as evidence
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_archive import _decision
from test_recovery_inventory import _short_source
from test_recovery_inventory import images as images
from test_recovery_inventory import offline as offline
from test_recovery_inventory import pilot as pilot


@pytest.fixture
def decoder(monkeypatch):
    spy = Mock()
    monkeypatch.setattr(strict_jpeg, "verify", spy)
    return spy


@pytest.fixture
def review(tmp_path, pilot, decoder, monkeypatch):
    selected = _short_source(tmp_path, pilot, fragment=True)
    decision = _decision(inspect_pilot_source(tmp_path, **selected))
    decoder.reset_mock()

    def crop(source, dpi, kept, *_args, **_kwargs):
        with Image.open(source) as page:
            page.resize((48, 64)).save(kept)
        return capture.CroppedPage(kept, "", dpi, None, "", "", "", source=source,
                                   input_sha256=evidence.digest(source), surround={"dpi": dpi})

    monkeypatch.setattr(capture, "_crop_page", crop)
    return selected, decision


def test_previews_and_import_have_independent_pixel_checks_and_a_fresh_final_decode(
        tmp_path, review, decoder, monkeypatch):
    selected, decision = review
    for _ in range(2):
        assert recovery_transfer.compare(tmp_path, **selected)["source_revision"] == decision["source_revision"]
        assert decoder.call_count == 4
        decoder.reset_mock()

    def staged(*args, **kwargs):
        assert decoder.call_count == 4

    monkeypatch.setattr(capture.duplicates, "mark_look_alikes", staged)
    rows = recovery_transfer.recover(tmp_path, **selected, decision=decision)
    assert len(rows) == 2 and decoder.call_count == 8
    assert decoder.call_args_list[:4] == decoder.call_args_list[4:]


@pytest.mark.parametrize("fault", ["decoder", "live_receipt", "live_jpeg", "archive_receipt", "archive_tiff"])
def test_final_guard_rejects_decoder_failure_or_identical_replacement_after_staging(
        tmp_path, pilot, review, decoder, monkeypatch, fault):
    selected, decision = review
    folder, meta = pilot
    root = tmp_path / recovery_archive.RECOVERIES / selected["load_id"]
    paths = {"live_receipt": evidence._request_path(tmp_path, meta["request_id"]),
             "live_jpeg": folder / "page_0001.jpg", "archive_receipt": root / "sane.json.evidence",
             "archive_tiff": root / "page_0002.tif.evidence"}

    def staged(*args, **kwargs):
        assert decoder.call_count == 4
        if fault == "decoder":
            decoder.side_effect = strict_jpeg.Unavailable("strict decoder stopped")
        else:
            path = paths[fault]
            shutil.copy2(path, tmp_path / "same").replace(path)

    hook = Mock(side_effect=staged)
    monkeypatch.setattr(capture.duplicates, "mark_look_alikes", hook)
    with pytest.raises(CaptureError):
        recovery_transfer.recover(tmp_path, **selected, decision=decision)
    hook.assert_called_once()
    assert not capture.read_catalogue(tmp_path / capture.CATALOGUE_FILE)[1]
    assert not list((tmp_path / "images").rglob("*.jpg"))
    pin = recovery_reservations.records(tmp_path)[selected["load_id"]]
    assert not pin.published
    if fault == "decoder":
        assert decoder.call_count > 4
        decoder.side_effect = None
    # A later historical read is portable and checks its own originals against the durable digest.
    assert pin.matches(recovery_archive.read_recovery(tmp_path, pin.load_id, expected_digest=pin.digest))


def test_only_successful_pairs_with_the_complete_typed_readback_can_be_reused(tmp_path, pilot, decoder):
    folder, meta = pilot
    _short_source(tmp_path, pilot)
    records = evidence.read_object(folder / "sane.json")["pages"]
    hashes = evidence.read_object(evidence.intent_path(tmp_path, meta["load_id"]))["received"]["files"]
    checks = recovery_inventory._PairChecks()

    def verify():
        return recovery_inventory._page(folder, 1, set(hashes), hashes, records, "", checks)["status"]

    decoder.side_effect = strict_jpeg.Unavailable("missing")
    assert verify() == "blocked"
    decoder.side_effect = None
    assert verify() == verify() == "verified" and decoder.call_count == 2
    for number, value in enumerate((True, 1, 1.0), 3):
        records[0]["extra"] = {"reading": value}
        assert verify() == verify() == "verified" and decoder.call_count == number
    (folder / "page_0001.tif").write_bytes(b"changed")
    assert verify() == "failed"


def test_same_bytes_swapped_during_install_do_not_establish_an_archive_pin(tmp_path, review, monkeypatch):
    selected, decision = review
    install = recovery_archive._install

    def swapped(stage, target):
        install(stage, target)
        path = target / "confirmation.json.evidence"
        shutil.copy2(path, tmp_path / "same").replace(path)

    monkeypatch.setattr(recovery_archive, "_install", swapped)
    with pytest.raises(CaptureError):
        recovery_transfer.recover(tmp_path, **selected, decision=decision)
    assert not recovery_reservations.records(tmp_path)
    assert recovery_archive.read_recovery(tmp_path, selected["load_id"]).source_revision == decision["source_revision"]


@pytest.mark.parametrize("published", [False, True])
def test_compare_rechecks_archive_identity_even_after_a_receipt_was_published(
        tmp_path, review, monkeypatch, published):
    selected, decision = review
    if published:
        recovery_transfer.recover(tmp_path, **selected, decision=decision)
    else:
        source = inspect_pilot_source(tmp_path, **selected)
        recovery_reservations.reserve(tmp_path, source, decision)
    before = recovery_transfer.compare(tmp_path, **selected)
    assert before["published"] is published
    assert ("positions" in before) is not published
    historical = recovery_reservations.historical

    def swapped(*args, **kwargs):
        package = historical(*args, **kwargs)
        path = tmp_path / recovery_archive.RECOVERIES / package.load_id / "recovery.json"
        shutil.copy2(path, tmp_path / "same").replace(path)
        return package

    monkeypatch.setattr(recovery_reservations, "historical", swapped)
    with pytest.raises(CaptureError):
        recovery_transfer.compare(tmp_path, **selected)
