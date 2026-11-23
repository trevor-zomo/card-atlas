"""Unit tests for scripts/tb_v2_watcher.py (metrics_stream.jsonl -> TensorBoard)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tb_v2_watcher as watcher  # noqa: E402


class FakeSummaryWriter:
    """In-memory stub matching torch.utils.tensorboard.SummaryWriter's scalar interface."""

    def __init__(self, log_dir: str = "") -> None:
        self.log_dir = log_dir
        self.scalars: list[tuple[str, float, int | None, float | None]] = []
        self.flush_count = 0
        self.closed = False

    def add_scalar(
        self,
        tag: str,
        scalar_value: float,
        global_step: int | None = None,
        walltime: float | None = None,
    ) -> None:
        self.scalars.append((tag, float(scalar_value), global_step, walltime))

    def flush(self) -> None:
        self.flush_count += 1

    def close(self) -> None:
        self.closed = True

    def as_map(self) -> dict[tuple[str, int | None], float]:
        return {(tag, step): val for tag, val, step, _ in self.scalars}


def _sample_stream_events() -> list[dict[str, Any]]:
    return [
        {
            "type": "step",
            "step": 25,
            "epoch": 1,
            "train_loss": 0.812345,
            "lr_backbone": 1.25e-5,
            "lr_head": 1.25e-4,
            "ts": 1732200001.5,
        },
        {
            "type": "step",
            "step": 50,
            "epoch": 1,
            "train_loss": 0.654321,
            "lr_backbone": 2.5e-5,
            "lr_head": 2.5e-4,
            "ts": 1732200025.0,
        },
        {
            "type": "epoch",
            "epoch": 1,
            "step": 64,
            "train_loss": 0.7012,
            "temp": 1.15,
            "ts": 1732200060.0,
            "val": {
                "tag": "epoch1_val",
                "n": 200,
                "temperature": 1.0,
                "mae_cont": 0.6123,
                "mae_int": 0.65,
                "rmse_cont": 0.8421,
                "exact_acc": 0.485,
                "within1_acc": 0.91,
                "brier_psa6_10": 0.3125,
                "per_grade_mae": {
                    "1": {"n": 4, "mae": 1.25},
                    "6": {"n": 20, "mae": 0.72},
                    "9": {"n": 80, "mae": 0.48},
                    "10": {"n": 96, "mae": 0.41},
                },
                "per_source_mae": {
                    "psa_cert": {"n": 120, "mae": 0.55},
                    "Goldin / Auction": {"n": 80, "mae": 0.705},
                },
                "per_sport_mae": {
                    "Baseball": {"n": 110, "mae": 0.59},
                    "Pokemon TCG": {"n": 90, "mae": 0.64},
                },
            },
        },
        {
            "type": "test",
            "epoch": 13,
            "step": 768,
            "best_epoch": 9,
            "temp": 1.05,
            "ts": 1732201200.0,
            "test": {
                "tag": "final_test",
                "n": 400,
                "temperature": 1.05,
                "mae_cont": 0.4912,
                "mae_int": 0.52,
                "rmse_cont": 0.7011,
                "exact_acc": 0.5725,
                "within1_acc": 0.945,
                "brier_psa6_10": 0.241,
                "per_grade_mae": {
                    "1": {"n": 5, "mae": 0.95},
                    "10": {"n": 180, "mae": 0.36},
                },
                "per_source_mae": {
                    "psa_cert": {"n": 250, "mae": 0.46},
                    "fanatics": {"n": 150, "mae": 0.54},
                },
                "per_sport_mae": {
                    "Basketball": {"n": 200, "mae": 0.47},
                    "Baseball": {"n": 200, "mae": 0.51},
                },
            },
        },
    ]


def test_extract_event_scalars_all_event_types() -> None:
    events = _sample_stream_events()

    step_scalars = {(t, s): (v, w) for t, v, s, w in watcher.extract_event_scalars(events[0])}
    assert step_scalars[("train/loss", 25)] == (pytest.approx(0.812345), 1732200001.5)
    assert step_scalars[("train/lr_backbone", 25)] == (pytest.approx(1.25e-5), 1732200001.5)
    assert step_scalars[("train/lr_head", 25)] == (pytest.approx(1.25e-4), 1732200001.5)

    epoch_scalars = {(t, s): v for t, v, s, _ in watcher.extract_event_scalars(events[2])}
    assert epoch_scalars[("train/loss_epoch", 1)] == pytest.approx(0.7012)
    assert epoch_scalars[("val/mae", 1)] == pytest.approx(0.6123)
    assert epoch_scalars[("val/mae_int", 1)] == pytest.approx(0.65)
    assert epoch_scalars[("val/rmse", 1)] == pytest.approx(0.8421)
    assert epoch_scalars[("val/exact_acc", 1)] == pytest.approx(0.485)
    assert epoch_scalars[("val/within1_acc", 1)] == pytest.approx(0.91)
    assert epoch_scalars[("val/brier_psa6_10", 1)] == pytest.approx(0.3125)
    # Uses fitted temperature (1.15) rather than raw val["temperature"] (1.0)
    assert epoch_scalars[("val/temperature", 1)] == pytest.approx(1.15)
    assert epoch_scalars[("val_grade_mae/psa_1", 1)] == pytest.approx(1.25)
    assert epoch_scalars[("val_grade_mae/psa_10", 1)] == pytest.approx(0.41)
    assert epoch_scalars[("val_source_mae/psa_cert", 1)] == pytest.approx(0.55)
    assert epoch_scalars[("val_source_mae/Goldin_Auction", 1)] == pytest.approx(0.705)
    assert epoch_scalars[("val_sport_mae/Baseball", 1)] == pytest.approx(0.59)
    assert epoch_scalars[("val_sport_mae/Pokemon_TCG", 1)] == pytest.approx(0.64)

    test_scalars = {(t, s): v for t, v, s, _ in watcher.extract_event_scalars(events[3])}
    assert test_scalars[("test/mae", 13)] == pytest.approx(0.4912)
    assert test_scalars[("test/mae_int", 13)] == pytest.approx(0.52)
    assert test_scalars[("test/rmse", 13)] == pytest.approx(0.7011)
    assert test_scalars[("test/exact_acc", 13)] == pytest.approx(0.5725)
    assert test_scalars[("test/within1_acc", 13)] == pytest.approx(0.945)
    assert test_scalars[("test/brier_psa6_10", 13)] == pytest.approx(0.241)
    assert test_scalars[("test/temperature", 13)] == pytest.approx(1.05)
    assert test_scalars[("test_grade_mae/psa_1", 13)] == pytest.approx(0.95)
    assert test_scalars[("test_grade_mae/psa_10", 13)] == pytest.approx(0.36)
    assert test_scalars[("test_source_mae/psa_cert", 13)] == pytest.approx(0.46)
    assert test_scalars[("test_source_mae/fanatics", 13)] == pytest.approx(0.54)
    assert test_scalars[("test_sport_mae/Basketball", 13)] == pytest.approx(0.47)
    assert test_scalars[("test_sport_mae/Baseball", 13)] == pytest.approx(0.51)


def test_epoch_without_per_source_mae_omits_source_tags() -> None:
    event = {
        "type": "epoch",
        "epoch": 2,
        "train_loss": 0.5,
        "temp": 1.0,
        "val": {
            "mae_cont": 0.55,
            "per_sport_mae": {"Baseball": {"n": 10, "mae": 0.55}},
            "per_grade_mae": {"9": {"n": 10, "mae": 0.55}},
        },
    }
    tags = {t for t, _, _, _ in watcher.extract_event_scalars(event)}
    assert "val/mae" in tags
    assert "val_sport_mae/Baseball" in tags
    assert "val_grade_mae/psa_9" in tags
    assert not any(t.startswith("val_source_mae/") for t in tags)


def test_idempotent_replay_and_incremental_tail(tmp_path: Path) -> None:
    stream_path = tmp_path / "metrics_stream.jsonl"
    events = _sample_stream_events()
    stream_path.write_text("\n".join(json.dumps(e) for e in events[:2]) + "\n", encoding="utf-8")

    fake_writer = FakeSummaryWriter()
    written: set[tuple[str, int]] = set()

    # Initial ingest
    offset, count1 = watcher.ingest_stream_file(stream_path, fake_writer, written, offset=0)
    assert count1 == 6
    assert offset == stream_path.stat().st_size

    # Re-ingest from offset=0 with same `written` set -> completely idempotent (0 new writes)
    offset_replay, count_replay = watcher.ingest_stream_file(stream_path, fake_writer, written, offset=0)
    assert count_replay == 0
    assert offset_replay == offset
    assert len(fake_writer.scalars) == 6

    # Append a partial (non-newline-terminated) line -> skipped in continuous tail mode
    epoch_json = json.dumps(events[2])
    with stream_path.open("a", encoding="utf-8") as f:
        f.write(epoch_json[:20])
    offset_partial, count_partial = watcher.ingest_stream_file(
        stream_path, fake_writer, written, offset=offset, allow_partial_eof=False
    )
    assert count_partial == 0
    assert offset_partial == offset

    # Complete the line and add malformed garbage + test event
    with stream_path.open("a", encoding="utf-8") as f:
        f.write(epoch_json[20:] + "\n")
        f.write("{not valid json}\n")
        f.write(json.dumps(events[3]) + "\n")

    offset2, count2 = watcher.ingest_stream_file(
        stream_path, fake_writer, written, offset=offset_partial, allow_partial_eof=False
    )
    assert offset2 == stream_path.stat().st_size
    assert count2 == 16 + 13  # 16 epoch scalars + 13 test scalars
    scalar_map = fake_writer.as_map()
    assert scalar_map[("val/mae", 1)] == pytest.approx(0.6123)
    assert scalar_map[("test/mae", 13)] == pytest.approx(0.4912)


def test_missing_stream_and_file_truncation_handling(tmp_path: Path) -> None:
    stream_path = tmp_path / "does_not_exist.jsonl"
    fake_writer = FakeSummaryWriter()
    written: set[tuple[str, int]] = set()

    offset, count = watcher.ingest_stream_file(stream_path, fake_writer, written, offset=0)
    assert (offset, count) == (0, 0)

    # Write a larger file, ingest, then replace with a smaller file (simulating fresh run)
    ev1 = {"type": "step", "step": 25, "epoch": 1, "train_loss": 0.9, "lr_backbone": 1e-5, "lr_head": 1e-4}
    stream_path.write_text(json.dumps(ev1) + "\n" + (" " * 100) + "\n", encoding="utf-8")
    offset, count = watcher.ingest_stream_file(stream_path, fake_writer, written, offset=0)
    assert count == 3
    assert offset > 100

    ev2 = {"type": "step", "step": 50, "epoch": 1, "train_loss": 0.8}
    stream_path.write_text(json.dumps(ev2) + "\n", encoding="utf-8")
    assert stream_path.stat().st_size < offset
    offset2, count2 = watcher.ingest_stream_file(stream_path, fake_writer, written, offset=offset)
    assert count2 == 1
    assert offset2 == stream_path.stat().st_size
    assert fake_writer.as_map()[("train/loss", 50)] == pytest.approx(0.8)


def test_gpu_telemetry_parsing_and_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    assert watcher.parse_nvidia_smi_output("97, 88.25, 64\n") == {
        "gpu_util": 97.0,
        "power_w": 88.25,
        "temp_c": 64.0,
    }
    assert watcher.parse_nvidia_smi_output("82, [N/A], 59\n") == {
        "gpu_util": 82.0,
        "temp_c": 59.0,
    }
    assert watcher.parse_nvidia_smi_output("") == {}

    fake_writer = FakeSummaryWriter()
    written: set[tuple[str, int]] = set()

    monkeypatch.setattr(watcher, "query_nvidia_smi", lambda: {"gpu_util": 91.0, "power_w": 75.5, "temp_c": 61.0})
    n_local = watcher.poll_gpu_telemetry(fake_writer, written, tick=1, now=1000.0)
    assert n_local == 3
    m = fake_writer.as_map()
    assert m[("gpu/utilization_pct", 1)] == pytest.approx(91.0)
    assert m[("gpu/power_w", 1)] == pytest.approx(75.5)
    assert m[("gpu/temp_c", 1)] == pytest.approx(61.0)

    monkeypatch.setattr(
        watcher, "fetch_status_gpu", lambda url: {"gpu_util": 44.0, "power_w": 30.0, "temp_c": 49.0}
    )
    n_http = watcher.poll_gpu_telemetry(
        fake_writer, written, tick=2, now=1015.0, status_url="http://192.168.100.11:18765"
    )
    assert n_http == 3
    m = fake_writer.as_map()
    assert m[("gpu/utilization_pct", 2)] == pytest.approx(44.0)
    assert m[("gpu/power_w", 2)] == pytest.approx(30.0)
    assert m[("gpu/temp_c", 2)] == pytest.approx(49.0)


def test_once_mode_and_preserves_other_tb_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tb_root = tmp_path / "tb_logs"
    sibling_run = tb_root / "spark1_qwen25vl_lora"
    sibling_run.mkdir(parents=True)
    sibling_event = sibling_run / "events.out.tfevents.keepme"
    sibling_event.write_bytes(b"existing-run-data")

    target_run = tb_root / "spark2_convnext_v2_multisource"
    stream_path = tmp_path / "metrics_stream.jsonl"
    events = _sample_stream_events()
    # Deliberately omit trailing newline on last line to verify --once handles EOF cleanly
    stream_path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")

    created_writers: list[FakeSummaryWriter] = []

    def _fake_create_writer(tb_logdir: Path) -> FakeSummaryWriter:
        tb_logdir.mkdir(parents=True, exist_ok=True)
        w = FakeSummaryWriter(log_dir=str(tb_logdir))
        created_writers.append(w)
        return w

    monkeypatch.setattr(watcher, "create_summary_writer", _fake_create_writer)
    monkeypatch.setattr(watcher, "query_nvidia_smi", lambda: {"gpu_util": 88.0, "power_w": 92.0, "temp_c": 63.0})

    watcher.main(["--stream", str(stream_path), "--tb_logdir", str(target_run), "--once"])

    assert len(created_writers) == 1
    w = created_writers[0]
    assert w.log_dir == str(target_run)
    assert w.closed is True
    assert w.flush_count >= 1

    scalar_map = w.as_map()
    assert scalar_map[("train/loss", 25)] == pytest.approx(0.812345)
    assert scalar_map[("train/loss", 50)] == pytest.approx(0.654321)
    assert scalar_map[("train/loss_epoch", 1)] == pytest.approx(0.7012)
    assert scalar_map[("val/mae", 1)] == pytest.approx(0.6123)
    assert scalar_map[("val_source_mae/psa_cert", 1)] == pytest.approx(0.55)
    assert scalar_map[("test/mae", 13)] == pytest.approx(0.4912)
    assert scalar_map[("gpu/utilization_pct", 1)] == pytest.approx(88.0)

    # Sibling run directory and its event file must be completely untouched
    assert sibling_event.exists()
    assert sibling_event.read_bytes() == b"existing-run-data"


def test_dual_spark_gpu_telemetry_and_perf_backfill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream_path = tmp_path / "metrics_stream.jsonl"
    events = [
        {"type": "step", "step": 25, "epoch": 1, "train_loss": 0.9, "ts": 1000.0},
        {"type": "step", "step": 50, "epoch": 1, "train_loss": 0.8, "ts": 1150.0},  # 6.0 s/step -> 10 steps/min
        {"type": "epoch", "epoch": 1, "train_loss": 0.85, "temp": 1.2, "ts": 4150.0, "val": {"mae_cont": 1.0}},
        {"type": "step", "step": 75, "epoch": 2, "train_loss": 0.7, "ts": 4200.0},
        {"type": "step", "step": 100, "epoch": 2, "train_loss": 0.6, "ts": 4275.0},  # 3.0 s/step -> 20 steps/min
    ]
    stream_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    fake_writer = FakeSummaryWriter()

    def _fake_fetch(url: str) -> dict[str, float]:
        if "100.11" in url:
            return {"gpu_util": 96.0, "power_w": 50.0, "temp_c": 76.0}
        return {"gpu_util": 94.0, "power_w": 44.0, "temp_c": 80.0}

    monkeypatch.setattr(watcher, "fetch_status_gpu", _fake_fetch)

    watcher.run_watcher(
        stream_path=stream_path,
        tb_logdir=tmp_path / "tb_out",
        status_url="http://192.168.100.11:18765/status",
        peer_status_url="http://192.168.100.10:18765/status",
        total_steps=200,
        initial_tick=1040,
        skip_base_before_step=50,
        skip_base_before_epoch=1,
        once=True,
        writer=fake_writer,
    )

    m = fake_writer.as_map()
    # Base scalars skipped at/before thresholds, emitted after
    assert ("train/loss", 25) not in m
    assert ("train/loss", 50) not in m
    assert ("val/mae", 1) not in m
    assert m[("train/loss", 75)] == pytest.approx(0.7)
    assert m[("train/loss", 100)] == pytest.approx(0.6)

    # Perf scalars backfilled across all steps & epochs
    assert m[("perf/steps_per_min", 50)] == pytest.approx(10.0)
    assert m[("perf/steps_per_min", 100)] == pytest.approx(20.0)
    assert m[("perf/progress_pct", 100)] == pytest.approx(50.0)
    assert m[("perf/epoch_duration_min", 1)] == pytest.approx((4150.0 - 1000.0) / 60.0)
    assert ("perf/eta_min", 100) in m

    # Dual-Spark GPU telemetry emitted at initial_tick + 1
    assert m[("gpu/utilization_pct", 1041)] == pytest.approx(96.0)
    assert m[("gpu_spark2/utilization_pct", 1041)] == pytest.approx(96.0)
    assert m[("gpu_spark1/utilization_pct", 1041)] == pytest.approx(94.0)
    assert m[("gpu_cluster/mean_utilization_pct", 1041)] == pytest.approx(95.0)
    assert m[("gpu_cluster/total_power_w", 1041)] == pytest.approx(94.0)
    assert m[("gpu_cluster/max_temp_c", 1041)] == pytest.approx(80.0)
