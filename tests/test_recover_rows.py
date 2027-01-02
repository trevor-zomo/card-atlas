"""Repair saved passes offline, from generated cards. The scanner is never opened."""

import hashlib
import importlib
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import calibration, calibration_files, card_driver  # noqa: E402
from test_lead_trial import DEVICE, SCRIPT, _card, _saved_pair, _snapshot  # noqa: E402

OPTIONS = card_driver.Options(True)
END, ROWS = 2146, 2362


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    module = importlib.import_module("recover_rows")
    monkeypatch.setattr(module.lead_trial, "_connection", lambda *_: pytest.fail("A repair cannot reserve the scanner"))
    return module


def _cut_pass(library):
    """An ordinary pass from before the fix. The front has a shadow, so its TIFF stops at the marker."""
    folder = library / "calibration" / ("e" * 32) / ("f" * 32)
    folder.mkdir(parents=True)
    pages = []
    for n, gap, shadow, rows in ((1, 30, 60, END), (2, 24, 0, ROWS)):
        jpeg = folder / f"page_{n:04d}.jpg"
        jpeg.write_bytes(_card(n, gap, shadow=shadow))
        with Image.open(jpeg) as image:
            image.crop((0, 0, 2592, rows)).save(jpeg.with_suffix(".tif"), dpi=(600, 600))
        pages.append({"transfer": "JPEG", "width": 2592, "bytes": jpeg.stat().st_size, "expected_lines": END,
                      "received_lines": rows, "jpeg_lines": ROWS, "jpeg_table_match": 100})
    driver = {"backend": "epsonds-card-v1", "mode": "overscan-end", "advertised_modes": ["overscan-end"],
              "overscan_requested": True, "verified_window_px": [1251, 0, 2592, ROWS], "verified_dpi": 600,
              "verified_color_bits": 24, "settings": {"resolution": 600}, "pages": pages, **OPTIONS.fields()}
    request = {"session": folder.parent.name, "id": folder.name, "captured": "2026-12-20T10:00:00-05:00",
               "device": DEVICE, "profile": "600-overscan-end", "dpi": 600, "edge": "A", "feed": "short",
               "card_count": 1, "flipped": False, "readback_required": True, **OPTIONS.fields()}
    (folder / "sane.json").write_text(json.dumps(driver))
    (folder / "request.json").write_text(json.dumps(request))
    calibration.analyse_run(folder, request | {"scan_seconds": 15.2},
                            [folder / f"page_{n:04d}.tif" for n in (1, 2)], [])
    return folder


def _modes(folder, mode=None):
    if mode is not None:
        for path in folder.iterdir():
            path.chmod(mode)
    return {path.name: path.stat().st_mode & 0o777 for path in folder.iterdir()}


def _far_margins(folder):
    return [page["tight_mm"]["trailing"] for page in json.loads((folder / "report.json").read_text())["pages"]]


def test_repair_lists_first_then_saves_the_whole_page_and_keeps_the_short_one(tool, tmp_path, capsys):
    folder = _cut_pass(tmp_path)
    before, modes = _snapshot(folder), _modes(folder, 0o640)
    front, back = _far_margins(folder)
    assert front < 1 < 9 < back
    tool.main(["--library", str(tmp_path)])
    assert "page 1 can be whole" in capsys.readouterr().out and _snapshot(folder) == before
    tool.main(["--library", str(tmp_path), "--write"])
    assert "Repaired 1. Left 0" in capsys.readouterr().out
    assert _far_margins(folder) == [pytest.approx((ROWS - 2190) * 25.4 / 600, abs=0.1), back]
    with Image.open(folder / "page_0001.jpg") as source, Image.open(folder / "page_0001.tif") as saved:
        assert source.size == saved.size == (2592, ROWS) and source.tobytes() == saved.tobytes()
        assert round(saved.info["dpi"][0]) == 600
    after = _snapshot(folder)
    for name in ("page_0001.tif", "sane.json", "report.json"):
        assert after[name + ".original"] == before[name] and after[name][1] != before[name][1]
    for name in ("page_0001.jpg", "page_0002.jpg", "page_0002.tif", "request.json"):
        assert after[name] == before[name]
    assert _modes(folder).items() >= modes.items() and _modes(folder)["page_0001.tif.original"] == 0o640
    first, second = json.loads((folder / "sane.json").read_text())["pages"]
    assert (first["initial_lines"], first["received_lines"], first["backing_checked_from"]) == (END, ROWS, 2190)
    report = json.loads((folder / "report.json").read_text())
    assert "initial_lines" not in second and report["usable"] and report["scan_seconds"] == 15.2
    run, = calibration.history(tmp_path)["runs"]
    assert run["id"] == folder.name and run["usable"] and not run["issues"]
    tool.main(["--library", str(tmp_path), "--write"])
    assert "Repaired 0" in capsys.readouterr().out and _snapshot(folder) == after
    assert sorted(p.name for p in folder.parent.iterdir()) == [folder.name]  # No working copy stays behind.


def test_repaired_pass_stays_tied_to_its_short_page_and_first_receipt(tool, tmp_path):
    folder = _cut_pass(tmp_path)
    tool.main(["--library", str(tmp_path), "--write"])
    good = json.loads((folder / "report.json").read_text())

    def check(change):
        copy = tmp_path / change / folder.name
        shutil.copytree(folder, copy)
        report = json.loads(json.dumps(good))
        first, second = report["driver"]["pages"]
        short, receipt = copy / "page_0001.tif.original", copy / "sane.json.original"
        if change == "short page changed":
            with Image.open(short) as image:
                changed = image.copy()
            changed.putpixel((5, 5), (0, 0, 0))
            changed.save(short, format="TIFF", dpi=(600, 600))
        elif change == "short page missing":
            short.unlink()
        elif change == "second short page":
            shutil.copyfile(short, copy / "page_0002.tif.original")
        elif change == "first receipt changed":
            old = json.loads(receipt.read_text())
            old["pages"][0]["received_lines"] -= 1
            receipt.write_text(json.dumps(old))
        elif change == "first receipt missing":
            receipt.unlink()
        elif change == "undeclared":
            del first["initial_lines"]
        elif change == "crossing":
            first["card_crosses_paper_end"] = True
        elif change == "clean start moved":
            first["backing_checked_from"] += 1
        elif change == "clean start without extra rows":
            second.update(expected_lines=ROWS, backing_checked_from=ROWS)
        (copy / "sane.json").write_text(json.dumps(report["driver"]))
        issues = []
        return calibration_files.intact(copy, report, coverage_issues=issues), issues

    assert check("nothing") == (True, [])
    for change in ("short page changed", "short page missing", "second short page", "first receipt changed",
                   "first receipt missing", "undeclared", "crossing", "clean start without extra rows"):
        assert check(change) == (False, []), change
    faithful, issues = check("clean start moved")  # The pictures still match. They only lose their proof.
    assert faithful and "Could not verify backing" in issues[0]


@pytest.mark.parametrize("problem", ["changed-tiff", "damaged-jpeg", "other-card", "sealed", "refused", "rename"])
def test_any_problem_leaves_the_saved_pass_untouched(tool, tmp_path, capsys, monkeypatch, problem):
    folder = _cut_pass(tmp_path)
    if problem == "changed-tiff":
        with Image.open(folder / "page_0001.tif") as image:
            changed = image.copy()
        changed.putpixel((5, 5), (0, 0, 0))
        changed.save(folder / "page_0001.tif", dpi=(600, 600))
    elif problem == "damaged-jpeg":
        data = (folder / "page_0001.jpg").read_bytes()
        (folder / "page_0001.jpg").write_bytes(data[:len(data) // 2])
    elif problem == "other-card":  # A pass that counted must still count after the repair.
        monkeypatch.setattr(calibration, "_orientation_issue", lambda *_, **__: "Another card.")
    elif problem == "sealed":  # Checksums cover the short page. Nothing may replace it.
        request = json.loads((folder / "request.json").read_text())
        (folder / "request.json").write_text(json.dumps(request | {calibration_files.VERSION: 1}))
    elif problem == "refused":  # Never publish a repair that the calibration page would refuse.
        monkeypatch.setattr(calibration_files, "intact", lambda *_, **__: False)
    else:
        replace = Path.replace

        def fail(source, dest):
            if dest == folder / "report.json":
                raise OSError("rename failed")
            return replace(source, dest)

        monkeypatch.setattr(Path, "replace", fail)
    before = {p.name: hashlib.sha256(p.read_bytes()).digest() for p in folder.iterdir()}
    with pytest.raises(SystemExit) as error:
        tool.main(["--library", str(tmp_path), "--write"])
    assert error.value.code == 1 and "left as it was" in capsys.readouterr().out
    assert {p.name: hashlib.sha256(p.read_bytes()).digest() for p in folder.iterdir()} == before
    assert sorted(p.name for p in folder.parent.iterdir()) == [folder.name]


def test_trial_goes_through_its_own_check(tool, tmp_path, capsys):
    folder = _saved_pair(tmp_path, gap=30, shadow=60)
    driver = json.loads((folder / "sane.json").read_text())
    (folder / "sane.json").write_text(json.dumps(driver | {"settings": {"resolution": 600}}))
    (folder / "report.json").write_text('{"scan_seconds": 7}')
    (folder / "comparison.json").write_text("{}")
    before, modes = _snapshot(folder), _modes(folder, 0o600)
    tool.main(["--library", str(tmp_path), "--write"])
    assert "lead-trials" in capsys.readouterr().out
    assert json.loads((folder / "comparison.json").read_text())["all_edges_clear"]
    with Image.open(folder / "page_0001.tif") as saved:
        assert saved.height == ROWS
    # A trial keeps the same old files as an ordinary pass, and all of them stay private.
    after, archived = _snapshot(folder), ("page_0001.tif", "sane.json", "report.json", "comparison.json")
    assert {n for n in after if n.endswith(".original")} == {n + ".original" for n in archived}
    for name in archived:
        assert after[name + ".original"] == before[name] and after[name][1] != before[name][1]
    assert _modes(folder).items() >= modes.items() and all(_modes(folder)[n + ".original"] == 0o600 for n in archived)
    tool.main(["--library", str(tmp_path), "--write"])
    assert "Repaired 0" in capsys.readouterr().out and _snapshot(folder) == after
