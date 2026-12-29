"""Reject already claimed pages before asking anyone to recheck a stopped load by hand."""

import shutil
from contextlib import closing

import pytest

from card_grading import activity, app, capture, catalogue, dashboard, recovery_archive, recovery_transfer
from card_grading import recovery_reservations as reservations
from card_grading import scanner_evidence as evidence
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_archive import _decision
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import images as images
from test_recovery_inventory import offline as offline
from test_recovery_inventory import pilot as pilot


def _check(library, selected, reason):
    with closing(app.CardApp(library, url="", grader_url="")) as api:
        options = selected | {"library_key": dashboard.source(library)["key"]}
        before = _snapshot(library)
        report = api.inspect_failed_scan(options)
        assert report["verified_positions"] == [1, 2] and report["verified_prefix"] == 2
        assert reason in report["recovery_issue"] and "issue" not in report
        with pytest.raises(app.ApiError, match=reason) as exc:
            api.compare_failed_scan(options)
        assert exc.value.status == 409 and api.jobs["scan"] is None
        assert _snapshot(library) == before


@pytest.mark.parametrize("owner", ["number", "front", "back", "undo", "fragment", "repeat"])
def test_complete_prefix_keeps_its_inventory_but_cannot_offer_one_claimed_page(
        tmp_path, pilot, monkeypatch, owner):
    folder, meta = pilot
    if owner == "repeat":
        # One repeated back across two otherwise separate positions.
        for suffix in (".jpg", ".tif"):
            shutil.copyfile(folder / ("page_0002" + suffix), folder / ("page_0004" + suffix))
        driver = evidence.read_object(folder / "sane.json")
        first = driver["pages"][1]
        driver["pages"][3].update({k: first[k] for k in ("bytes", "sha256", "tiff_sha256")})
        evidence.atomic_json(folder / "sane.json", driver)
    selected = _short_source(tmp_path, pilot, fragment=True)
    monkeypatch.setattr(recovery_transfer, "_preview", lambda *_: pytest.fail("claimed pages cannot be offered"))
    if owner == "repeat":
        _check(tmp_path, selected, "same saved image")
        return
    card = {"card_id": "Earlier-0001", "load_id": meta["load_id"] if owner == "number" else "b" * 32}
    if owner != "number":
        field = "front_input_sha256" if owner == "front" else "back_input_sha256"
        card[field] = evidence.digest(folder / ("page_0005.part" if owner == "fragment" else "page_0004.tif"))
    path = tmp_path / catalogue.CATALOGUE_FILE
    capture.write_catalogue(path, list(card), [card])
    if owner == "undo":
        activity.commit(tmp_path, "Remove earlier card", (capture.read_catalogue(path)[0], []), kind="delete")
    _check(tmp_path, selected, "overlap")
    assert not reservations.records(tmp_path) and not (tmp_path / recovery_archive.RECOVERIES).exists()


def test_a_different_page_is_distinct_and_conflicts_are_rechecked_at_each_step(tmp_path, pilot):
    selected = _short_source(tmp_path, pilot, fragment=True)
    source = inspect_pilot_source(tmp_path, **selected)
    path = tmp_path / catalogue.CATALOGUE_FILE
    # A matching name and card number alone do not identify the same saved page.
    row = {"card_id": "Old-0001", "player": "CLABO", "card_number": "46", "front_input_sha256": "f" * 64}
    capture.write_catalogue(path, list(row), [row])
    with closing(app.CardApp(tmp_path, url="", grader_url="")) as api:
        assert not api.inspect_failed_scan(selected).get("recovery_issue")
        current = recovery_transfer.compare(tmp_path, **selected)
        assert not current["published"] and current["source_revision"] == _decision(source)["source_revision"]
        row["front_input_sha256"] = dict(source.sealed)["page_0003.jpg"]
        capture.write_catalogue(path, list(row), [row])
        with pytest.raises(CaptureError, match="overlap"):
            recovery_transfer.compare(tmp_path, **selected)
        with pytest.raises(CaptureError, match="overlap"):
            reservations.reserve(tmp_path, source, _decision(source))


def test_csv_only_conflict_never_migrates_the_catalogue(tmp_path, pilot):
    selected = _short_source(tmp_path, pilot, fragment=True)
    (tmp_path / catalogue.CATALOGUE_FILE).write_text("card_id,load_id\nEarlier-0001," + selected["load_id"] + "\n")
    before = _snapshot(tmp_path)
    with pytest.raises(CaptureError, match="overlap"):
        recovery_transfer.compare(tmp_path, **selected)
    assert _snapshot(tmp_path) == before


def test_pending_recovery_allows_its_own_pages_only_and_protects_every_other_prefix(tmp_path, pilot):
    selected = _short_source(tmp_path, pilot, fragment=True)
    source = inspect_pilot_source(tmp_path, **selected)
    reservations.reserve(tmp_path, source, _decision(source))
    before = _snapshot(tmp_path)
    assert not recovery_transfer.compare(tmp_path, **selected)["published"]
    with pytest.raises(CaptureError, match="overlap"):
        reservations.preflight(tmp_path, "b" * 32, source.sealed, ())
    with pytest.raises(CaptureError, match="overlap"):
        reservations.preflight(tmp_path, source.load_id, source.sealed, ())
    assert _snapshot(tmp_path) == before
