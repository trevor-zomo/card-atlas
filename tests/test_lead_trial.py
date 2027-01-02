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
from test_card_driver import CAPTURE_FLAGS, IDLE, POSITION_LIMITS, POSITION_VALUES, _shade, _simulate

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
    for args in (["analyse"], ["review"], ["plan", "--run", "d" * 32], ["restore"],
                 ["one-card-trial", "--confirm-device-adjustment", "-50"],
                 ["one-card-trial", "--confirm-device-adjustment", "-50", "--confirm-loo"],
                 ["one-card-trial", "--confirm-loose"],
                 ["analyse", "--run", "d" * 32, "--confirm-device-adjustment", "-50"],
                 ["review", "--run", "d" * 32, "--confirm-device-adjustment", "-50"]):
        with pytest.raises(SystemExit) as error:
            trial.main(["--library", str(tmp_path), *args])
        assert error.value.code == 2 and not root.exists()
    for value in ("40", "-51", "0"):
        with pytest.raises(SystemExit) as error:
            trial.main(["--library", str(tmp_path), "one-card-trial", "--confirm-device-adjustment", value])
        assert error.value.code == 2 and not root.exists()
    with pytest.raises(RuntimeError, match="No pending"):
        trial.execute(tmp_path, "restore")
    with pytest.raises(RuntimeError, match="separately"):
        trial.execute(tmp_path, "one-card-trial", confirm_device_adjustment=-50)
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
        trial.execute(tmp_path, "one-card-trial", confirm_device_adjustment=-50, confirm_loose=True)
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
            args.extend(["--confirm-device-adjustment", "-50", "--confirm-loose"])
        elif action == "restore":
            args.append("--confirm-restore")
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


def _card(seed, gap, angle=0, *, turned=False, streak=False, shadow=0):
    source = np.random.default_rng(seed)
    image = Image.new("RGB", (2592, 2362), (198, 207, 215))
    for start, rows in ((0, 64), (2102, 260)):
        texture = source.integers(-4, 5, (rows, 2592, 1))
        image.paste(Image.fromarray((texture + (198, 207, 215)).astype(np.uint8)), (0, start))
    card = Image.new("RGB", (1500, 2100), (245, 245, 238))
    art = Image.fromarray(source.integers(0, 256, (30, 21, 3), dtype=np.uint8))
    card.paste(art.resize((1380, 1980)), (60, 60))
    if turned:
        card = card.transpose(Image.Transpose.ROTATE_180)
    # Hold the center of the leading edge fixed while tilting the two faces in opposite directions.
    if angle:
        tilted = card.convert("RGBA").rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        image.paste(tilted, ((image.width - tilted.width) // 2, gap + (card.height - tilted.height) // 2), tilted)
    else:
        image.paste(card, (546, gap))
    if streak:
        image.paste((155, 164, 172), (1170, 2176, 1172, 2188))
    if shadow:
        _shade(image, 546, gap + card.height, 546 + card.width, shadow)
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


@pytest.mark.parametrize("defect", ["none", "short", "long", "fill", "repeat", "patch", "another-sheet"])
def test_crossing_needs_a_single_card_and_real_backing(defect):
    gap = {"short": 24, "long": 84}.get(defect, 52)
    with Image.open(io.BytesIO(_card(2, gap))) as image:
        if defect == "fill":
            image.paste((198, 207, 215), (0, 2180, image.width, image.height))
        elif defect == "repeat":
            image.paste(image.crop((0, 2145, image.width, 2146)), (0, 2146))
        elif defect == "patch":
            image.paste((245, 245, 238), (80, 2163, 130, 2169))
        elif defect == "another-sheet":
            image.paste((245, 245, 238), (546, 2250, 2046, image.height))
        assert trial.epson_trial.crosses_paper_end(image, 2146) is (defect == "none")


def _saved_pair(library, codes=trial.SHIFT, *, turned=(), streak=False, gap=52, shadow=0):
    original = library / "earlier"
    original.mkdir()
    for n in (1, 2):
        with Image.open(io.BytesIO(_card(n, 4, turned=n in turned))) as image:
            image.save(original / f"page_{n:04d}.tif", dpi=(600, 600))
    root = _reference(library, trial.calibration.analyse_pair(original, 600))
    baseline, identity = trial.reference(library)
    folder = root / ("d" * 32)
    folder.mkdir(parents=True)
    request = {key: baseline[key] for key in trial.REFERENCE_FIELDS}
    request.update(id=folder.name, reference=baseline["id"], captured=baseline["captured"], flipped=False,
                   driver_crop_requested=False, readback_required=True, trial_top_codes=list(codes),
                   **trial.DETAIL.fields())
    recovery = {"id": folder.name, "reference": baseline["id"], "device": DEVICE, "scanner_id": identity,
                "original": [0, 0], "trial": list(codes)}
    driver = baseline["driver"]
    for n, page in enumerate(driver["pages"], 1):
        data = _card(n, gap, streak=streak, shadow=shadow) if n == 1 else _card(n, 24)
        path = folder / f"page_{n:04d}.jpg"
        path.write_bytes(data)
        height = 2146 if n == 1 else 2362
        page.update(received_lines=height, bytes=len(data))
        with Image.open(path) as image:
            image.crop((0, 0, 2592, height)).save(path.with_suffix(".tif"), dpi=(600, 600))
    for name, obj in (("sane", driver), ("request", request), ("restored", recovery)):
        (folder / (name + ".json")).write_text(json.dumps(obj, indent=2))
    return folder


def _snapshot(folder):
    return {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
            for p in folder.iterdir() if p.is_file()}


def test_review_preserves_excluded_trial_and_exports_both_complete_frames(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("Review must stay offline"))
    folder = _saved_pair(tmp_path, turned=(1, 2), streak=True)
    scored = trial.execute(tmp_path, "analyse", run=folder.name)
    assert not scored["all_edges_clear"] and "other edge" in scored["issues"][0]
    assert scored["captured"][0]["tight_mm"]["trailing"] < .5
    before = _snapshot(folder)
    result = trial.execute(tmp_path, "review", run=folder.name)
    assert result["review_only"] and "all_edges_clear" not in result
    assert result["requested_edge"] == "A" and result["observed_edge"] == "B"
    assert result["manual_channels"] == [1] and result["original_tiff_rows"] == [2146, 2362]
    assert all(p["corners"] == 4 and p["status"] == "clear" for p in result["captured"])
    pages = Path(result.pop("folder"))
    assert json.loads((pages.parent / "review.json").read_text()) == result
    assert sorted(p.name for p in pages.iterdir()) == ["page_0001.tif", "page_0002.tif"]
    for path in pages.iterdir():
        assert not path.samefile(folder / path.name)
        with Image.open(folder / (path.stem + ".jpg")) as jpeg, Image.open(path) as full:
            assert full.size == jpeg.size and full.tobytes() == jpeg.tobytes()
            assert trial.epson_trial.scans.stated_dpi(full) == 600
    assert _snapshot(folder) == before
    with pytest.raises(ValueError, match="already exists"):
        trial.execute(tmp_path, "review", run=folder.name)
    assert _snapshot(folder) == before


def test_review_still_requires_a_restored_matching_pair_and_clear_leading_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("No scanner access"))
    folder = _saved_pair(tmp_path)
    run = folder.name
    with pytest.raises(ValueError, match="run ID"):
        trial.execute(tmp_path, "review", run="../" + run)
    pending = folder.parent / "pending.json"
    (folder / "restored.json").rename(pending)
    with pytest.raises(RuntimeError, match="pending"):
        trial.execute(tmp_path, "review", run=run)
    pending.rename(folder / "restored.json")
    before = _snapshot(folder)
    with monkeypatch.context() as m:
        m.setattr(trial, "_textured_start", lambda _: False)
        with pytest.raises(ValueError, match="clear edges"):
            trial.execute(tmp_path, "review", run=run)
    assert not (folder / "frame-review").exists() and _snapshot(folder) == before
    result = trial.execute(tmp_path, "review", run=run)
    assert result["observed_edge"] == "A" and not result["manual_channels"]
    assert _snapshot(folder) == before


@pytest.mark.parametrize("legacy", [True, False])
def test_review_rejects_legacy_adjustment_and_disagreement_between_sides(tmp_path, legacy):
    folder = _saved_pair(tmp_path, trial.LEGACY_SHIFT) if legacy else _saved_pair(tmp_path, turned=(1,))
    before = _snapshot(folder)
    with pytest.raises(ValueError, match="full frame" if legacy else "Both faces"):
        trial.execute(tmp_path, "review", run=folder.name)
    assert not (folder / "frame-review").exists() and _snapshot(folder) == before


def test_manual_streak_check_rejects_material_padding_and_marks_outside_the_short_band():
    with Image.open(io.BytesIO(_card(1, 52, streak=True))) as original:
        assert not trial.epson_trial.crosses_paper_end(original, 2146)
        assert trial.epson_trial._review_streak(original, 2146)
        for colour, box in (
                ((155, 164, 172), (1170, 2176, 1173, 2180)),  # too wide
                ((155, 164, 172), (1170, 2220, 1172, 2225)),  # beyond 1 mm
                ((155, 164, 172), (300, 2183, 301, 2185)),  # separate mark
                ((250, 250, 250), (1170, 2181, 1172, 2185)),
                ((100, 130, 152), (1170, 2181, 1172, 2185)),
                ((10, 10, 10), (1170, 2181, 1172, 2185)),
                ((198, 207, 215), (0, 2180, 2592, 2183)),  # flat rows
                ((245, 245, 238), (546, 2260, 2046, 2362))):
            damaged = original.copy()
            damaged.paste(colour, box)
            assert not trial.epson_trial._review_streak(damaged, 2146), (colour, box)
        repeated = original.copy()
        repeated.paste(original.crop((0, 2182, original.width, 2183)), (0, 2183))
        assert not trial.epson_trial._review_streak(repeated, 2146)
    with Image.open(io.BytesIO(_card(1, 24, streak=True))) as short:
        assert not trial.epson_trial._review_streak(short, 2146)


def test_longer_streak_needs_stable_single_column_contrast_through_clean_backing():
    end = 2146
    stop = end + trial.epson_trial.ADVANCE_ROWS
    x = 1187
    with Image.open(io.BytesIO(_card(1, 52))) as source:
        image = source.copy()
        # A shadow darkens both the streak and its neighbours. The streak
        # continues in the same column even when the backing gets brighter.
        image.paste((178, 187, 195), (x, stop, x + 1, image.height))
        image.paste((178, 187, 195), (x - 8, stop, x + 9, stop + 36))
        image.paste((158, 167, 175), (x, stop, x + 1, stop + 36))
        assert not trial.epson_trial.crosses_paper_end(image, end)
        assert trial.epson_trial._review_streak(image, end)
        for box, colour in (
                ((x, stop + 36, x + 1, image.height), (198, 207, 215)),  # ends with shadow
                ((x, stop + 68, x + 1, stop + 88), (198, 207, 215)),  # interruption
                ((x, stop + 90, x + 1, image.height), (188, 197, 205)),  # unstable contrast
                ((x + 1, stop, x + 2, stop + 36), (158, 167, 175)),  # too wide
                ((x, image.height - 8, x + 1, image.height), (158, 167, 175)),  # unverified tail
                ((x, stop, x + 1, stop + 1), (178, 187, 195)),  # late start
                ((x - 6, stop + 60, x, stop + 78), (178, 187, 195))):  # only one bright flank
            changed = image.copy()
            changed.paste(colour, box)
            assert not trial.epson_trial._review_streak(changed, end), box


def test_offline_analysis_recovers_original_pixels_once_without_a_feed(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("Offline analysis cannot reserve the scanner"))
    folder = _saved_pair(tmp_path)
    before = _snapshot(folder)
    summary = trial.execute(tmp_path, "analyse", run=folder.name)
    assert summary["all_edges_clear"] and summary["verified_top_codes"] == [0, 0]
    report = json.loads((folder / "report.json").read_text())
    first, second = report["driver"]["pages"]
    assert first["expected_lines"] == first["initial_lines"] == 2146 and first["received_lines"] == 2362
    assert first["card_crosses_paper_end"] and first["backing_checked_from"] == 2176
    assert "initial_lines" not in second
    with Image.open(folder / "page_0001.jpg") as source, Image.open(folder / "page_0001.tif") as saved:
        assert source.size == saved.size and source.tobytes() == saved.tobytes()
    after = _snapshot(folder)
    for name in ("request.json", "restored.json", "page_0001.jpg", "page_0002.jpg", "page_0002.tif"):
        assert before[name] == after[name]
    # The first analysis had no report to replace.
    assert {n for n in after if n.endswith(".original")} == {"page_0001.tif.original", "sane.json.original"}
    assert all(after[n + ".original"] == before[n] for n in ("page_0001.tif", "sane.json"))
    assert trial.execute(tmp_path, "analyse", run=folder.name) == summary
    assert _snapshot(folder) == after
    # A full TIFF in a different trial cannot bypass the paper-end test.
    for name, key in (("request", "trial_top_codes"), ("restored", "trial")):
        path = folder / (name + ".json")
        path.write_text(json.dumps({**json.loads(path.read_text()), key: [40, 40]}))
    with pytest.raises(ValueError, match="Unverified trial rows"):
        trial.execute(tmp_path, "analyse", run=folder.name)
    assert _snapshot(folder)["comparison.json"] == after["comparison.json"]


def test_offline_analysis_recovers_rows_behind_a_shadow(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("Offline analysis cannot reserve the scanner"))
    folder = _saved_pair(tmp_path, gap=30, shadow=60)  # The card itself ends 16 rows before the marker.
    review = trial.execute(tmp_path, "review", run=folder.name)
    assert not review["manual_channels"] and review["original_tiff_rows"] == [2146, 2362]
    summary = trial.execute(tmp_path, "analyse", run=folder.name)
    assert summary["all_edges_clear"], summary
    first, second = json.loads((folder / "report.json").read_text())["driver"]["pages"]
    assert (first["initial_lines"], first["received_lines"], first["backing_checked_from"]) == (2146, 2362, 2190)
    assert "card_crosses_paper_end" not in first and "initial_lines" not in second
    with Image.open(folder / "page_0001.jpg") as source, Image.open(folder / "page_0001.tif") as saved:
        assert source.size == saved.size and source.tobytes() == saved.tobytes()
    # A new pass saves the whole page at once. Its replay must accept the same rows.
    after = _snapshot(folder)
    assert trial.execute(tmp_path, "analyse", run=folder.name) == summary and _snapshot(folder) == after


def test_offline_analysis_never_expands_a_legacy_trial(tmp_path):
    folder = _saved_pair(tmp_path, trial.LEGACY_SHIFT)
    before = _snapshot(folder)
    result = trial.execute(tmp_path, "analyse", run=folder.name)
    assert not result["all_edges_clear"] and result["trial_top_codes"] == [40, 40]
    assert _snapshot(folder)["page_0001.tif"] == before["page_0001.tif"]


def test_replay_rejects_unverified_or_mixed_inputs_before_replacing_any_results(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "_connection", lambda *_: pytest.fail("No connection expected"))
    folder = _saved_pair(tmp_path)
    run = folder.name
    with pytest.raises(ValueError, match="run ID"):
        trial.execute(tmp_path, "analyse", run="../" + run)
    pending = folder.parent / "pending.json"
    pending.write_text("{}")
    with pytest.raises(RuntimeError, match="pending"):
        trial.execute(tmp_path, "analyse", run=run)
    pending.unlink()
    (folder / "report.json").write_text('{"scan_seconds": 7}')
    for name, key, value in (("restored", "original", [0, 1]), ("restored", "scanner_id", "0" * 16),
                             ("request", "edge", "B"), ("request", "readback_required", False),
                             ("sane", "verified_window_px", [1250, 0, 2592, 2362])):
        path = folder / (name + ".json")
        previous = path.read_text()
        path.write_text(json.dumps({**json.loads(previous), key: value}))
        with pytest.raises(ValueError, match="do not match"):
            trial.execute(tmp_path, "analyse", run=run)
        path.write_text(previous)
    jpeg = folder / "page_0002.jpg"
    original = jpeg.read_bytes()
    jpeg.write_bytes(original[:-2])
    with pytest.raises(ValueError, match="Missing or changed"):
        trial.execute(tmp_path, "analyse", run=run)
    jpeg.write_bytes(original)
    tiff = jpeg.with_suffix(".tif")
    with Image.open(tiff) as image:
        altered = image.copy()
    altered.putpixel((0, 0), (0, 0, 0))
    altered.save(tiff, dpi=(600, 600))
    before = _snapshot(folder)
    with pytest.raises(ValueError, match="disagree"):
        trial.execute(tmp_path, "analyse", run=run)
    assert _snapshot(folder) == before


def test_failed_replacement_preserves_previous_trial_outputs(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    for path in (tmp_path / "report.json", tmp_path / "sane.json"):
        path.write_text("old")
    for name in ("sane.json", "comparison.json", "report.json", "crop_1.jpg"):
        (stage / name).write_text("new")
    bad = tmp_path / "comparison.json"
    bad.symlink_to(tmp_path / "report.json")
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="output path"):
        trial.epson_trial.publish(stage, tmp_path)
    assert _snapshot(tmp_path) == before
    bad.unlink()
    before = _snapshot(tmp_path)
    replace = Path.replace

    def fail_report(source, dest):
        if source == stage / "report.json":
            raise OSError("rename failed")
        return replace(source, dest)

    monkeypatch.setattr(Path, "replace", fail_report)
    with pytest.raises(OSError, match="rename failed"):
        trial.epson_trial.publish(stage, tmp_path)
    assert _snapshot(tmp_path) == before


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
    log = [json.loads(line) for line in (original.parent / "replies.jsonl").read_text().splitlines()]
    assert "transfer failed" in log[-1]["error"] and "#errADF PE" in "".join(entry.get("header", "") for entry in log)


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
    # The real early-start back continued past the firmware marker, while the front ended before it.
    images = [_card(1, 52 if tilt == 0 else 24, tilt), _card(2, 24, -tilt)]
    scanner = Epson(tmp_path, pages=pages, frames=list(_frames(images, 2146 if tilt == 0 else 2362)),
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
    if tilt == 0:
        back, front = json.loads((folder / "sane.json").read_text())["pages"]
        assert back["initial_lines"] == 2146 and back["received_lines"] == front["received_lines"] == 2362
    for n, image in enumerate(images, 1):
        assert (folder / f"page_{n:04d}.jpg").read_bytes() == image
    assert (folder / "restored.json").exists()
