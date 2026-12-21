"""Test the standalone FF-680W experiment without opening a physical scanner."""

import ctypes
import errno
import hashlib
import importlib.util
import io
import json
import select
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from card_grading import card_driver
from test_card_driver import CAPTURE_FLAGS, IDLE, POSITION_LIMITS, POSITION_VALUES, _simulate

pytest.importorskip("cv2")
SCRIPT = Path(__file__).resolve().parents[1] / "drivers/ff680w/lead_trial.py"
spec = importlib.util.spec_from_file_location("lead_trial", SCRIPT)
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)

DEVICE = "epsonds:net:127.0.0.1"
SERIAL = b"TESTONLY"
IDENTITY = hashlib.sha256(SERIAL).hexdigest()[:16]
APPLY = [b"#ADFTOPFi-000050", b"#ADFTOPBi-000050"]
RESTORE = [b"#ADFTOPFi0000000", b"#ADFTOPBi0000000"]
FEED = b"TRDTx0000000"


def _reference(library, pages=None):
    root = library / "calibration"
    folder = root / ("a" * 32) / ("b" * 32)
    folder.mkdir(parents=True)
    check = "c" * 32
    (root / "hardware").mkdir()
    inspection = {"id": check, "scanner_id": IDENTITY, "model": "FF-680W", "device": DEVICE,
                  "positions": {name: {"status": "reported", "range": [-limit, limit], "current": 0}
                                for name, limit in (("front", 118), ("back", 118), ("origin", 50))}}
    (root / "hardware" / (check + ".json")).write_text(json.dumps(inspection))
    driver = {"backend": "epsonds-card-v1", "mode": trial.MODE, "speed": "default", "overscan_requested": True,
              "verified_dpi": 600, "verified_color_bits": 24, "advertised_modes": [trial.MODE],
              "verified_window_px": [1251, 0, 2592, 2362], **trial.DETAIL.fields(),
              "pages": [{"transfer": "JPEG", "width": 2592, "expected_lines": 2146, "received_lines": 2362,
                         "jpeg_lines": 2362, "jpeg_table_match": 100}] * 2}
    report = {"session": folder.parent.name, "id": folder.name, "inspection_id": check, "device": DEVICE,
              "profile": trial.PROFILE, "feed": "short", "edge": "A", "card_count": 1, "flipped": False,
              "usable": True, "captured": "2026-12-20", "dpi": 600, "crop_margin_mm": 0.5, "area_mm": [110, 100],
              "driver": driver, **trial.DETAIL.fields(),
              "pages": pages or [{"number": n, "status": "thin", "raw": {"tight_px": 5}, "fingerprint": "0",
                                  "rotated": "f" * 64} for n in (1, 2)]}
    (folder / "report.json").write_text(json.dumps(report))
    return root / "lead-trials"


def test_offline_plan_and_confirmation_are_inert(tmp_path, monkeypatch):
    root = _reference(tmp_path)
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("No connection expected"))
    assert trial.execute(tmp_path, "plan")["target_rows"] == 12
    with pytest.raises(SystemExit) as error:
        trial.main(["--library", str(tmp_path), "one-card-trial"])
    assert error.value.code == 2 and not root.exists()
    for value in ("40", "-51", "0"):
        with pytest.raises(SystemExit) as error:
            trial.main(["--library", str(tmp_path), "one-card-trial", "--confirm-device-adjustment", value])
        assert error.value.code == 2 and not root.exists()
    with pytest.raises(RuntimeError, match="No pending"):
        trial.execute(tmp_path, "restore")
    (root / "pending.json").write_text("{}")
    with pytest.raises(RuntimeError, match="pending trial"):
        trial.execute(tmp_path, "one-card-trial")
    with pytest.raises(RuntimeError, match="recovery record"):
        trial.execute(tmp_path, "restore")


def test_app_driver_has_no_adjustment_interface():
    if not card_driver.PLUGIN.is_file():
        pytest.skip("Build the app plugin to check its exported interface")
    plugin = ctypes.CDLL(str(card_driver.PLUGIN))
    assert not hasattr(plugin, "sane_epsonds_trial_move_v1")
    assert not hasattr(plugin, "sane_epsonds_trial_move_v2")
    assert not hasattr(plugin, "sane_epsonds_trial_control_v1")


def test_interruption_runs_restore_before_analysis(tmp_path, monkeypatch):
    root = _reference(tmp_path)
    pending = root / "pending.json"
    moves = []

    class Device:
        current = trial.ZERO

        def sane_epsonds_trial_move_v2(self, handle, restore, shift):
            assert pending.is_file() and shift == -50
            moves.append(restore)
            self.current = trial.ZERO if restore else trial.SHIFT
            return 0

    scanner = Device()

    @contextmanager
    def connection(device, identity):
        assert device == DEVICE and identity == IDENTITY
        yield scanner, None, scanner.current, {"duplex": True, "overscan": True, "paper_end": True,
                                              "jpeg_range": [1, 100]}

    def cancel(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(trial, "_connection", connection)
    monkeypatch.setattr(trial, "_capture", cancel)
    with pytest.raises(KeyboardInterrupt):
        trial.execute(tmp_path, "one-card-trial")
    assert moves == [False, True] and not pending.exists() and len(list(root.glob("*/restored.json"))) == 1


def test_recovery_limits_reconnections_and_never_retries_an_operation(tmp_path, monkeypatch):
    sleeps = []
    calls = []

    @contextmanager
    def unreachable(*args):
        calls.append(args)
        raise trial._ReservationError("Device I/O")
        yield

    monkeypatch.setattr(trial, "_connection", unreachable)
    monkeypatch.setattr(trial.time, "sleep", sleeps.append)
    with pytest.raises(trial._ReservationError), trial._recovery_connection(DEVICE, IDENTITY):
        pytest.fail("A failed reservation cannot perform an operation")
    assert len(calls) == 3 and sleeps == [2, 5]

    @contextmanager
    def connected(*args):
        calls.append(args)
        yield object()

    calls.clear()
    monkeypatch.setattr(trial, "_connection", connected)
    with pytest.raises(trial._ReservationError), trial._recovery_connection(DEVICE, IDENTITY):
        raise trial._ReservationError("Failure after entering the reservation")
    assert len(calls) == 1 and sleeps == [2, 5]


class Epson:
    """An instrumented maintenance responder. Only bind on loopback, never discover devices."""

    def __init__(self, library, *, pages=None, frames=None, failure=None):
        self.library = library
        self.root = _reference(library, pages)
        self.pending = self.root / "pending.json"
        self.values = [0, 0]
        self.commands = []
        self.writes = []
        self.frames = frames
        self.failure = failure
        self.reads = 0
        self.connections = 0

    def positions(self, request):
        cmd = request[:4]
        if cmd == b"INFO":
            return cmd, b"", b"#---"
        if cmd == b"CAPA":
            limits = POSITION_LIMITS + b"#---"
            return cmd, b"", limits.replace(b"118", b"117") if self.failure == "range" else limits
        if cmd == b"RESA":
            self.reads += 1
            if self.failure == "changed" and self.reads == 2:
                self.values = [40, 0]
            data = POSITION_VALUES % tuple(self.values) + b"#---"
            if self.failure == "wide":
                data = data.replace(b"d-50", b"i-000050")
            return cmd, b"#errADF BUSY" if self.failure == "busy" else b"", data
        if cmd == b"FIN ":
            return cmd, b"", b""
        assert request in APPLY + RESTORE
        assert json.loads(self.pending.read_text())["original"] == [0, 0]
        self.writes.append(request)
        if (self.failure == "reject" or (self.failure == "restore" and request in RESTORE)
                or (self.failure == "restore-back" and request == RESTORE[1])):
            return b"PARA", b"#parFAIL", b""
        self.values[int(request[7:8] == b"B")] = int(request[9:])
        missing = ((self.failure == "lost" and request == APPLY[0])
                   or (self.failure == "lost-restore" and request == RESTORE[0]))
        return b"PARA", b"" if missing else b"#parOK  ", b""

    def listen(self, listener, stop):
        while not stop.is_set():
            if select.select([listener], [], [], 0.05)[0]:
                self.connections += 1
                if self.failure == "reconnect" and self.connections in (3, 5):
                    # Lose the first restoration reservation and the first verification reservation.
                    channel, _ = listener.accept()
                    channel.close()
                    continue
                swapped = self.failure == "serial" or (self.failure == "replaced" and self.connections > 1)
                status = {"jam": b"#ERRADF PJ  ", "dfed": b"#ERRADF DFED", "empty": b"#ERRADF PE  ",
                          "records": b"#ERRPJ  PJ  PJ  PJ  PJ  "}.get(self.failure, b"")
                if self.connections >= 3:
                    status = b"#ERRADF PE  "  # A finished feed cannot block restoration.
                _simulate(listener, self.commands, positions=self.positions, speed=CAPTURE_FLAGS, idle=IDLE,
                          serial=b"SWAPPED!" if swapped else SERIAL, frames=self.frames, status=status,
                          transfer=b"#errADF PJ  " if self.frames is None else b"")

    def run(self, action="one-card-trial"):
        if not trial.PLUGIN.is_file():
            pytest.skip("Build drivers/ff680w/build.py --lead-trial to run the native trial tests")
        assert trial.reference(self.library)[0]["device"] == DEVICE
        args = [sys.executable, str(SCRIPT), "--library", str(self.library), action]
        if action == "one-card-trial":
            args.extend(["--confirm-device-adjustment", "-50"])
        with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("127.0.0.1", 1865))
            except OSError as error:
                if error.errno == errno.EADDRINUSE:
                    pytest.skip("Loopback test port is occupied")
                raise
            listener.listen(1)
            stop = threading.Event()
            worker = pool.submit(self.listen, listener, stop)
            try:
                return subprocess.run(args, capture_output=True, text=True, timeout=30)
            finally:
                stop.set()
                worker.result()


@pytest.mark.parametrize("failure", ["range", "busy", "serial", "changed"])
def test_unknown_device_or_positions_prevent_all_writes(tmp_path, failure):
    scanner = Epson(tmp_path, failure=failure)
    result = scanner.run()
    assert result.returncode == 1 and scanner.reads >= 1, result.stderr
    assert not scanner.writes and FEED not in scanner.commands and not scanner.pending.exists()
    if failure == "changed":
        assert scanner.values == [40, 0] and len(list(scanner.root.glob("*/untouched.json"))) == 1
    if failure == "busy":
        assert "current positions" in result.stderr


@pytest.mark.parametrize("failure", ["jam", "dfed", "empty", "records"])
def test_live_status_is_checked_before_changing_any_position(tmp_path, failure):
    scanner = Epson(tmp_path, failure=failure)
    result = scanner.run()
    assert result.returncode == 1 and "Live feeder status" in result.stderr, result.stderr
    assert scanner.commands.count(b"STATx0000000") == 1
    assert not scanner.writes and FEED not in scanner.commands and not scanner.pending.exists()


@pytest.mark.parametrize("failure", ["lost", "reject"])
def test_unconfirmed_first_change_never_feeds_or_replays(tmp_path, failure):
    scanner = Epson(tmp_path, failure=failure)
    result = scanner.run()
    assert result.returncode == 1 and "did not confirm" in result.stderr, result.stderr
    assert scanner.writes == APPLY[:1] + (RESTORE[:1] if failure == "lost" else [])
    assert scanner.values == [0, 0] and not scanner.pending.exists() and FEED not in scanner.commands


@pytest.mark.parametrize("failure", [None, "lost-restore", "wide"])
def test_feed_failure_restores_both_and_reconnects_to_verify(tmp_path, failure):
    scanner = Epson(tmp_path, failure=failure)
    result = scanner.run()
    assert result.returncode == 1 and "scan stopped" in result.stderr, result.stderr
    assert scanner.writes == APPLY + RESTORE and scanner.commands.count(FEED) == 1
    assert scanner.commands.count(b"STATx0000000") == 2
    assert scanner.commands.index(b"STATx0000000") < scanner.commands.index(APPLY[0])
    assert scanner.connections == 4 + int(failure == "lost-restore")
    assert scanner.values == [0, 0] and not scanner.pending.exists()


@pytest.mark.parametrize("failure", ["restore", "restore-back", "replaced"])
def test_failed_restore_blocks_new_feeds_and_recovery_only_restores(tmp_path, failure):
    scanner = Epson(tmp_path, failure=failure)
    result = scanner.run()
    assert result.returncode == 1 and "Restoration not confirmed" in result.stderr, result.stderr
    attempted = {"restore": RESTORE[:1], "restore-back": RESTORE, "replaced": []}
    assert scanner.writes == APPLY + attempted[failure]
    assert scanner.pending.exists() and scanner.values == ([0, -50] if failure == "restore-back" else [-50, -50])
    feeds = scanner.commands.count(FEED)
    assert feeds == int(failure != "replaced")
    scanner.failure = None
    result = scanner.run("restore")
    assert result.returncode == 0, result.stderr
    assert scanner.writes == APPLY + attempted[failure] + (RESTORE[1:] if failure == "restore-back" else RESTORE)
    assert scanner.values == [0, 0] and not scanner.pending.exists()
    assert scanner.commands.count(FEED) == feeds


@pytest.mark.parametrize("current,ok", [([40, 40], True), ([-50, -50], False), ([0, 40], True)])
def test_legacy_restore_requires_matching_codes(tmp_path, current, ok):
    scanner = Epson(tmp_path)
    scanner.values = current.copy()
    run = "e" * 32
    (scanner.root / run).mkdir(parents=True)
    trial._journal(scanner.pending, {"id": run, "reference": "b" * 32, "device": DEVICE, "scanner_id": IDENTITY,
                                     "original": [0, 0], "trial": [40, 40]})
    result = scanner.run("restore")
    assert (result.returncode == 0) is ok and FEED not in scanner.commands
    assert scanner.values == ([0, 0] if ok else current)
    assert scanner.writes == ([cmd for n, cmd in enumerate(RESTORE) if current[n]] if ok else [])
    assert scanner.pending.exists() is not ok


def _frames(images, end):
    for face, data in zip((b"A", b"B"), images, strict=True):
        for start in range(0, len(data), 65536):
            piece = data[start:start + 65536]
            marker = b"#peni0002592i%07d" % end if start + len(piece) == len(data) else b""
            yield b"#typIM0" + face + marker, piece


def _card(seed, gap, angle=0):
    source = np.random.default_rng(seed)
    image = Image.new("RGB", (2592, 2362), (198, 207, 215))
    texture = source.integers(-4, 5, (32, 2592, 1))
    image.paste(Image.fromarray((texture + (198, 207, 215)).astype(np.uint8)), (0, 0))
    card = Image.new("RGB", (1500, 2100), (245, 245, 238))
    art = Image.fromarray(source.integers(0, 256, (30, 21, 3), dtype=np.uint8))
    card.paste(art.resize((1380, 1980)), (60, 60))
    # Hold the center of the leading edge fixed while tilting the two faces in opposite directions.
    if angle:
        tilted = card.convert("RGBA").rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        image.paste(tilted, ((image.width - tilted.width) // 2, gap + (card.height - tilted.height) // 2), tilted)
    else:
        image.paste(card, (546, gap))
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=100, subsampling=1)
    return data.getvalue()


def test_leading_padding_is_not_clearance(tmp_path):
    image = Image.new("L", (100, 20), 207)
    path = tmp_path / "test.tif"
    image.save(path)
    assert not trial._textured_start(path)
    image.paste(198, (0, 0, 10, 20))
    image.save(path)
    assert not trial._textured_start(path)


def test_lost_second_face_keeps_first_and_restores_without_another_feed(tmp_path):
    if not trial.PLUGIN.is_file():
        pytest.skip("Build the standalone lead trial first")
    image = _card(1, 28)
    frames = [(tokens, data) for tokens, data in _frames([image, b""], 2362)]
    scanner = Epson(tmp_path, frames=frames + [(b"#errADF PE  ", b"")])
    result = scanner.run()
    assert result.returncode == 1 and "transfer failed" in result.stderr, result.stderr
    assert scanner.writes == APPLY + RESTORE and scanner.commands.count(FEED) == 1
    assert scanner.values == [0, 0] and not scanner.pending.exists()
    original, = scanner.root.glob("*/page_*.jpg")
    assert original.read_bytes() == image and not (original.parent / "comparison.json").exists()


@pytest.mark.parametrize("tilt,clear", [(0, True), (0.87, True), (1.0, False)])
def test_600_dpi_trial_scores_both_original_images_after_restore(tmp_path, tilt, clear):
    if not trial.PLUGIN.is_file():
        pytest.skip("Build the standalone lead trial first")
    original = tmp_path / "earlier"
    original.mkdir()
    for number in (1, 2):
        with Image.open(io.BytesIO(_card(number, 4))) as image:
            image.save(original / f"page_{number:04d}.tif")
    pages = trial.calibration.analyse_pair(original, 600)
    images = [_card(1, 24, tilt), _card(2, 24, -tilt)]
    scanner = Epson(tmp_path, pages=pages, frames=list(_frames(images, 2362)),
                    failure="reconnect" if tilt == 0 else None)
    result = scanner.run()
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert not summary["issues"] and summary["verified_top_codes"] == [0, 0], summary
    assert summary["all_edges_clear"] is clear
    for side in summary["captured"]:
        # The tilted card can show all four corners and still fall short of the 0.5 mm target.
        assert side["corners"] == 4 and (side["leading_rows"] >= 12) is clear
        assert side["status"] == ("clear" if clear else "thin")
    assert scanner.writes == APPLY + RESTORE and scanner.commands.count(FEED) == 1
    assert scanner.connections == (6 if tilt == 0 else 4)
    assert scanner.values == [0, 0] and not scanner.pending.exists()
    folder = Path(summary["report"]).parent
    for n, image in enumerate(images, 1):
        assert (folder / f"page_{n:04d}.jpg").read_bytes() == image
    assert (folder / "restored.json").exists()
