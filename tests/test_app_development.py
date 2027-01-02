"""A new checkout must be usable without a personal collection or a scanner."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run(tmp_path, *args, error=None):
    out = tmp_path / "response.json"
    result = subprocess.run(
        [sys.executable, ROOT / "scripts/pretend_server.py", "--state-out", out, *args], cwd=tmp_path,
        capture_output=True, text=True, timeout=40)
    if error:
        assert result.returncode != 0 and error in result.stderr, result.stderr
        return
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text())


def test_demo_and_first_launch_are_self_contained(tmp_path):
    folder = tmp_path / "example"
    sample = _run(tmp_path, "--demo", "--clone", folder)
    assert len(sample["cards"]) == 6 and len(sample["scan_repairs"]) == 1
    assert len(sample["identity_queue"]["items"]) == 3
    assert all("image_revision" in card for card in sample["cards"])
    assert sample["home"]["source"]["label"] == "Demo" and sample["scanner"]
    assert not sample["settings"]["auto"]
    (folder / "pretend.json").write_text('{"scanner": false}')
    assert not _run(tmp_path, "--demo", "--clone", folder, "--auto", "on")["scanner"]
    assert not _run(tmp_path, "--demo", "--clone", folder, "--auto", "off")["settings"]["auto"]
    assert not _run(tmp_path, "--empty", "--clone", folder, "--fresh")["cards"]


def test_benchmark_uses_a_temporary_library_and_reports_only_measurements(tmp_path):
    source = tmp_path / "my-private-library"
    source.mkdir()
    guide = source / "price_guide.csv"
    contents = "year,brand,card_number,player,price_ungraded,source\n1991,TOPPS,130,TEST PLAYER,3.50,private note\n"
    guide.write_text(contents)
    command = [sys.executable, ROOT / "scripts/pretend_server.py", "--benchmark", "--library", source]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=40, check=True)
    stats = json.loads(result.stdout)
    assert stats["price_rows"] == 1 and stats["cards"] == 0 and stats["guide_version"]
    assert {"first_state", "guide_ready", "reopened_guide", "repeat_state", "repeat_jobs", "index",
            "search #130", "search Topps", "search a"} == stats["milliseconds"].keys()
    assert stats["milliseconds"]["guide_ready"] >= stats["milliseconds"]["first_state"]
    assert all(ms >= 0 for ms in stats["milliseconds"].values())
    assert not any(value in result.stdout for value in (str(source), "TEST PLAYER", "private note"))
    assert list(source.iterdir()) == [guide] and guide.read_text() == contents
    refused = subprocess.run([*command, "--clone", source], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert refused.returncode and "temporary copy" in refused.stderr
    assert list(source.iterdir()) == [guide] and guide.read_text() == contents


def test_edit_benchmark_only_runs_on_disposable_data_and_verifies_deltas(tmp_path):
    command = [sys.executable, ROOT / "scripts/pretend_server.py", "--demo", "--benchmark-edit"]
    destination = tmp_path / "persistent"
    refused = subprocess.run([*command, "--clone", destination], capture_output=True, text=True, timeout=10)
    assert refused.returncode and "temporary copy" in refused.stderr and not destination.exists()
    run = subprocess.run([*command, "--benchmark"], capture_output=True, text=True, check=True, timeout=60)
    stats = json.loads(run.stdout)["edit"]
    assert stats["save_ms"] >= 0 and stats["refresh_ms"] >= 0 and stats["repeats"] == 7
    assert 0 < stats["delta_bytes"] < stats["full_bytes"] and "Benchmark shelf" not in run.stdout


def test_benchmark_waits_for_late_guide_and_rejects_inconsistent_versions(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from scripts import benchmark_library

    def snapshot(version):
        return {"guide_version": version, "cards": [], "price_db": {"guide_rows": 0, "checklist_rows": 0}}

    for first, ready in (("", "one"), ("wrong", "one"), ("", "wrong"), ("", "")):
        states = iter([snapshot(first), snapshot(ready), snapshot(ready)])
        api = SimpleNamespace(state=states.__next__, job_progress=dict, guide=lambda: (b'{"sets":[]}', "one"))
        if first or ready != "one":
            with pytest.raises(RuntimeError, match="guide"):
                benchmark_library.measure_library(api, repeats=1)
        else:
            report = benchmark_library.measure_library(api, repeats=1)
            assert report["guide_version"] == ready and not report["initial_guide_ready"]


def test_ui_checks_reject_existing_output_or_network_mode_before_creating_a_library(tmp_path):
    output = tmp_path / "comps"
    output.mkdir()
    note = output / "notes.txt"
    note.write_text("keep")
    library = tmp_path / "example"
    for options, message in (([output], "new output folder"), ([tmp_path / "other", "--lan"], "runs locally")):
        result = subprocess.run(
            [sys.executable, ROOT / "scripts/pretend_server.py", "--demo", "--clone", library, "--check-ui", *options],
            cwd=tmp_path, capture_output=True, text=True, timeout=10)
        assert result.returncode and message in result.stderr
    assert note.read_text() == "keep" and not library.exists()


def test_fresh_does_not_remove_unowned_folders_or_source(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    original = private / "cards.csv"
    original.write_text("keep me")
    link = tmp_path / "shortcut"
    link.symlink_to(private, target_is_directory=True)
    _run(tmp_path, "--demo", "--clone", private, "--fresh", error="unmarked")
    _run(tmp_path, "--library", private, "--clone", private, "--fresh", error="separate")
    _run(tmp_path, "--empty", "--clone", link, "--fresh", error="symlink")
    assert original.read_text() == "keep me"


# The default command, and the scenarios it leaves out that no other test starts.
@pytest.mark.parametrize("flag", ["", "--identity-faces", "--poll-scan", "--pricing-evidence", "--pricing-handling",
                                  "--shared-review"])
def test_browser_harness_default_command(tmp_path, js_runtime, flag):
    result = subprocess.run([js_runtime, ROOT / "tests/page_harness.js", *flag.split()],
                            env={**os.environ, "PYTHON": sys.executable},
                            cwd=tmp_path, capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["cards"] == 6 and not report["errors"] and report["shown"] == ["home"]
