"""The older single-card Slow Mode export is verifiable without inventing session identifiers."""
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from card_grading import app_cards, capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402
from test_calibration_folder_import import hashes  # noqa: E402
from test_calibration_trial_import import restored_pair  # noqa: E402


def standalone(folder: Path) -> None:
    # Reuse the generated 600 dpi pair and inspections. This is a distinct non-trial export.
    restored_pair(folder, [-50, -50])
    original = evidence.read_object(folder / "report.json")
    request = evidence.read_object(folder / "request.json")
    for key in ("session", "id", "device", "reference", "inspection_id", "trial_top_codes"):
        del request[key]
    request.update(model="FF-680W", operator_slow_light=True, slow_light_source="operator confirmation only",
                   before={"same_scanner": True, "model": "FF-680W", "positions": dict(front=0, back=0, origin=0),
                           "advertised_speeds": [], "time": request["captured"]})
    (folder / "restored.json").unlink()
    evidence.atomic_json(folder / "request.json", request)
    report = request | {k: original[k] for k in ("driver", "issues", "pages", "summary", "usable", "channels")}
    report["scan_seconds"] = 12.25
    evidence.atomic_json(folder / "report.json", report)
    files = {p.name: {"sha256": evidence.digest(p), "pixels": [2592, 2362]} for p in folder.glob("page_*")}
    evidence.atomic_json(folder / "transfer.json", dict(files=files, scan_seconds=report["scan_seconds"]))
    evidence.atomic_json(folder / "report-before-fix.json", {"summary": {"corners": 2}})


def test_standalone_transfer_replays_all_evidence_and_keeps_the_previous_report(tmp_path):
    folder, library = tmp_path / "saved", tmp_path / "copies"
    standalone(folder)
    before = hashes(folder)
    (row,) = capture.import_folder(folder, library, "A")
    assert not capture.import_folder(folder, library, "Again")
    root = (library / row["front_original"]).parent
    assert hashes(folder) == before == evidence.read_object(root / "manifest.json")["files"]
    assert app_cards.intact_sources(library, row)
    (root / "report-before-fix.json").write_text("{}")
    assert not app_cards.intact_sources(library, row)


def test_standalone_export_cannot_hide_a_missing_session_or_replace_the_scanner_receipts(tmp_path):
    folder = tmp_path / "saved"
    standalone(folder)
    request = evidence.read_object(folder / "request.json")
    report = evidence.read_object(folder / "report.json")
    transfer = evidence.read_object(folder / "transfer.json")
    for i, edit in enumerate((
        {"session": "a" * 32}, {"id": ""}, {"operator_slow_light": 1},
        {"before": request["before"] | {"positions": dict(front=-50, back=-50, origin=0)}},
        {"before": request["before"] | {"same_scanner": False}},
        {"model": "Unknown"}, {"readback_required": False}, {"trial_top_codes": [-50, -50]},
    )):
        evidence.atomic_json(folder / "request.json", request | edit)
        evidence.atomic_json(folder / "report.json", report | edit)
        with pytest.raises(capture.CaptureError):
            evidence.archive(folder, tmp_path / f"invalid-{i}", {})
    evidence.atomic_json(folder / "request.json", request)
    for key, change in (("channels", []), ("summary", {"corners": 8}), ("scan_seconds", 55)):
        evidence.atomic_json(folder / "report.json", report | {key: change})
        with pytest.raises(capture.CaptureError):
            evidence.archive(folder, tmp_path / key, {})
    evidence.atomic_json(folder / "report.json", report)
    for key, change in (("pixels", [2592, 2200]), ("sha256", "e" * 64)):
        transfer["files"]["page_0001.tif"][key] = change
        evidence.atomic_json(folder / "transfer.json", transfer)
        with pytest.raises(capture.CaptureError):
            evidence.archive(folder, tmp_path / key, {})
        transfer["files"]["page_0001.tif"]["pixels"] = [2592, 2362]
    (folder / "transfer.json").unlink()
    with pytest.raises(capture.CaptureError):
        evidence.archive(folder, tmp_path / "missing-transfer", {})
