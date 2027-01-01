"""Capture commands use stubs only, including selection and driver setup."""

import contextlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from card_grading import capture, card_driver, sane_client

USB = "epsonds:libusb:001:004"


def unexpected(*args, **kwargs):
    pytest.fail("Unexpected scanner selection, driver load or process launch")


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    for name in ("find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, unexpected)
    monkeypatch.setattr(capture, "_epsonds_sane_env", lambda **kw: contextlib.nullcontext({}))
    monkeypatch.setattr(capture.subprocess, "Popen", unexpected)
    monkeypatch.setattr(capture.subprocess, "run", unexpected)
    monkeypatch.setattr(sane_client, "_load_libsane", unexpected)
    monkeypatch.setattr(sane_client, "find_libsane", unexpected)


@pytest.mark.parametrize("name", ["100%", "load_%04d", "two%%"])
@pytest.mark.parametrize("device", [None, USB])
def test_scanimage_batch_path_is_checked_before_selection_or_launch(tmp_path, name, device):
    folder = tmp_path / name / "out"
    with pytest.raises(capture.CaptureError, match=r"scanimage.*%.*No feed started"):
        capture.scan_pages(folder, device=device, operator_confirmed=True)
    assert not folder.exists()


@pytest.mark.parametrize("selector", [[], [f"--device={USB}"]])
def test_invalid_batch_path_never_claims_a_load(tmp_path, selector):
    library = tmp_path / "100%"
    with pytest.raises(SystemExit, match=r"scanimage.*%.*No feed started"):
        capture.main([f"--library={library}", "--batch=Box", "--confirm-loose", *selector])
    assert not library.exists()


def test_direct_wifi_worker_accepts_a_literal_percent(tmp_path, monkeypatch):
    folder = tmp_path / "100%"
    device = "epsonds:net:192.0.2.1"
    monkeypatch.setattr(sane_client, "find_libsane", lambda: "stub")
    run = Mock(side_effect=capture.CaptureError("stubbed launch"))
    monkeypatch.setattr(capture.subprocess, "run", run)
    monkeypatch.setattr(capture, "_REAL_SUBPROCESS_RUN", run)
    monkeypatch.setattr(capture, "_REAL_SUBPROCESS_POPEN", unexpected)
    capture.check_scanimage_output(folder, device)
    with pytest.raises(capture.CaptureError, match="stubbed launch"):
        capture.scan_pages(folder, device=device, operator_confirmed=True, extra_options=("--depth=8",))
    command = run.call_args.args[0]
    assert "card_grading.sane_client" in command and "--extra-option=--depth=8" in command
    assert command[command.index("--output-dir") + 1] == str(folder)


def test_saved_image_paths_stay_literal_with_attached_values(tmp_path, capsys):
    folder, library = tmp_path / "originals %d", tmp_path / "100% saved"
    folder.mkdir()
    Image.new("RGB", (750, 1050), "gray").save(folder / "card.png", dpi=(300, 300))
    capture.main([f"-l{library}", "-b=Box", f"--from_folder={folder}", "--single_sided", "--protected"])
    assert (library / "images/Box/Box-0001_front.jpg").is_file()
    assert "1 protected" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [
    ["--library="], ["-l="], ["--from_folder= "], ["--device="], ["--scanimage_option="],
    ["--scanimage_option=--depth=8"] * 2, ["--full_area", "--scan_area", "110", "100"],
])
def test_cli_rejects_empty_or_duplicate_settings_before_work(tmp_path, monkeypatch, extra):
    monkeypatch.setattr(capture, "scan_into_library", unexpected)
    monkeypatch.setattr(capture, "import_folder", unexpected)
    library = [] if extra[0] in ("-l=", "--library=") else [f"--library={tmp_path}"]
    with pytest.raises(SystemExit) as exc:
        capture.main([*library, "-bBox", "--confirm-loose", *extra])
    assert exc.value.code == 2


@pytest.mark.parametrize("extra", [
    ["--output-dir="], ["--pilot-cards="], ["--extra-option="], ["--extra-option=--depth=8"] * 2,
    ["--pilot-cards=1", "--pilot-cards=10"],
])
def test_helper_rejects_empty_or_duplicate_settings(tmp_path, extra):
    output = [] if extra == ["--output-dir="] else [f"--output-dir={tmp_path}"]
    with pytest.raises(SystemExit) as exc:
        sane_client.main(["scan", "--confirm-loose", f"--device={USB}", *output, *extra])
    assert exc.value.code == 2


def test_single_pilot_and_ordinary_stack_have_distinct_bounds(tmp_path, monkeypatch, sane_profile):
    plugin = tmp_path / "stub"
    plugin.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        raise capture.CaptureError("stubbed launch")

    monkeypatch.setattr(capture.subprocess, "run", run)
    pilot, ordinary = tmp_path / "load %d", tmp_path / "ordinary"
    for output, count in ((pilot, 1), (ordinary, 0)):
        output.mkdir()
        with pytest.raises(capture.CaptureError, match="stubbed launch"):
            capture.scan_pages(output, device=USB, resolution=600, pilot_cards=count, operator_confirmed=True)
    bounded, stack = commands
    assert bounded[bounded.index("--pilot-cards") + 1] == "1"
    assert "--batch-count=2" in bounded and "--calibration" in bounded and "--one-card" not in bounded
    assert "--calibration-cards" not in bounded
    assert stack[0] == "scanimage" and f"--batch={ordinary}/page_%04d.tif" in stack
    assert not any(arg.startswith("--batch-count") for arg in stack)

    # Exercise the generated argv through the helper, including its actual pair limit.
    lib = SimpleNamespace(sane_init=Mock(return_value=0), sane_open=Mock(return_value=0),
                          sane_start=Mock(return_value=0), sane_exit=Mock(), sane_epsonds_card_applied_v1=Mock())
    monkeypatch.setattr(sane_client, "_load_libsane", lambda path: lib)
    monkeypatch.setattr(sane_client, "_calibration_settings", lambda *a: {"adf-crp": 0, "adf-skew": 0})
    monkeypatch.setattr(card_driver, "prepare", lambda *a: {})
    for name in ("arm_pilot", "record_window", "receive_pair"):
        monkeypatch.setattr(card_driver, name, Mock())
    assert sane_client.main(bounded[3:]) == 0
    lib.sane_start.assert_called_once()
    card_driver.arm_pilot.assert_called_once()
    card_driver.receive_pair.assert_called_once()
    assert card_driver.receive_pair.call_args.args[2:5] == (pilot, 600, {"pilot_cards": 1})
