#!/usr/bin/env python3
"""Bridge live training logs and GPU telemetry from both DGX Sparks into TensorBoard."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

# Ensure cache lookup never fails when running inside Docker as an unmapped UID (e.g. 1001)
os.environ.setdefault("USER", "nvidia")
os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", "/tmp/torchinductor")

from torch.utils.tensorboard import SummaryWriter  # noqa: E402

SPARK1_STEP_RE = re.compile(
    r"Epoch\s+(\d+)/(\d+)\s*\|\s*step\s+(\d+)/(\d+)\s*\|\s*loss=([0-9.]+)\s*\|\s*lr=([0-9.eE+-]+)"
)
SPARK1_EVAL_HEADER_RE = re.compile(r"===\s*(BASELINE_VAL|EPOCH(\d+)_VAL|FINAL_TEST)\s+METRICS\s*===")

SPARK2_EPOCH_RE = re.compile(
    r"Epoch\s+(\d+)/(\d+)\s*\|\s*train_loss=([0-9.]+)\s*\|\s*val_mae=([0-9.]+)\s*\(int=([0-9.]+)\)"
    r"\s*\|\s*exact=([0-9.]+)%\s*\|\s*within1=([0-9.]+)%\s*\|\s*brier=([0-9.]+)\s*\|\s*T=([0-9.]+)"
)
SPARK2_TEST_HEADER_RE = re.compile(r"===\s*FINAL HELD-OUT TEST METRICS\s*===")


def fetch_text(url: str, timeout: int = 10) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_json(url: str, timeout: int = 10) -> dict[str, Any]:
    return json.loads(fetch_text(url, timeout=timeout))


def _clean_tag(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "other"


def _write_once(
    writer: SummaryWriter,
    written: set[tuple[str, int]],
    tag: str,
    value: float,
    step: int,
    walltime: float | None = None,
) -> None:
    key = (tag, step)
    if key in written:
        return
    writer.add_scalar(tag, value, global_step=step, walltime=walltime)
    written.add(key)


def _extract_json_after(text: str, pos: int) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    brace = text.find("{", pos)
    if brace < 0:
        return None
    try:
        parsed, _ = decoder.raw_decode(text[brace:])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _write_eval_breakdown(
    writer: SummaryWriter,
    written: set[tuple[str, int]],
    metrics: dict[str, Any],
    *,
    prefix: str,
    step: int,
) -> None:
    for sport, info in (metrics.get("per_sport_mae") or {}).items():
        if isinstance(info, dict) and "mae" in info:
            _write_once(writer, written, f"{prefix}_sport_mae/{_clean_tag(sport)}", float(info["mae"]), step)
    for grade, info in (metrics.get("per_grade_mae") or {}).items():
        if isinstance(info, dict) and "mae" in info:
            _write_once(writer, written, f"{prefix}_grade_mae/psa_{_clean_tag(str(grade))}", float(info["mae"]), step)


def parse_spark1_logs(logs: str, writer: SummaryWriter, written: set[tuple[str, int]]) -> None:
    for m in SPARK1_STEP_RE.finditer(logs):
        step = int(m.group(3))
        loss = float(m.group(5))
        lr = float(m.group(6))
        _write_once(writer, written, "train/loss", loss, step)
        _write_once(writer, written, "train/lr", lr, step)

    for m in SPARK1_EVAL_HEADER_RE.finditer(logs):
        tag_name = m.group(1)
        metrics = _extract_json_after(logs, m.end())
        if metrics is None:
            continue
        if tag_name == "BASELINE_VAL":
            step = 0
            prefix = "val"
        elif tag_name == "FINAL_TEST":
            step = 400
            prefix = "test"
        else:
            step = int(m.group(2)) * 192
            prefix = "val"

        for key in ("mae", "rmse", "exact_acc", "within1_acc"):
            if key in metrics:
                _write_once(writer, written, f"{prefix}/{key}", float(metrics[key]), step)
        _write_eval_breakdown(writer, written, metrics, prefix=prefix, step=step)


def parse_spark2_logs(logs: str, writer: SummaryWriter, written: set[tuple[str, int]]) -> None:
    for m in SPARK2_EPOCH_RE.finditer(logs):
        epoch = int(m.group(1))
        _write_once(writer, written, "train/loss", float(m.group(3)), epoch)
        _write_once(writer, written, "val/mae", float(m.group(4)), epoch)
        _write_once(writer, written, "val/mae_int", float(m.group(5)), epoch)
        _write_once(writer, written, "val/exact_acc", float(m.group(6)) / 100.0, epoch)
        _write_once(writer, written, "val/within1_acc", float(m.group(7)) / 100.0, epoch)
        _write_once(writer, written, "val/brier_psa6_10", float(m.group(8)), epoch)
        _write_once(writer, written, "val/temperature", float(m.group(9)), epoch)

    for m in SPARK2_TEST_HEADER_RE.finditer(logs):
        metrics = _extract_json_after(logs, m.end())
        if metrics is None:
            continue
        step = 13
        if "mae_cont" in metrics:
            _write_once(writer, written, "test/mae", float(metrics["mae_cont"]), step)
        if "mae_int" in metrics:
            _write_once(writer, written, "test/mae_int", float(metrics["mae_int"]), step)
        if "rmse_cont" in metrics:
            _write_once(writer, written, "test/rmse", float(metrics["rmse_cont"]), step)
        for key in ("exact_acc", "within1_acc", "brier_psa6_10"):
            if key in metrics:
                _write_once(writer, written, f"test/{key}", float(metrics[key]), step)
        _write_eval_breakdown(writer, written, metrics, prefix="test", step=step)


def clear_stale_events(logdir: Path, run_names: tuple[str, ...]) -> None:
    for run in run_names:
        run_dir = logdir / run
        if run_dir.is_dir():
            for p in run_dir.glob("events.out.tfevents.*"):
                p.unlink(missing_ok=True)


def poll_gpu_status(
    base_url: str,
    writer: SummaryWriter,
    written: set[tuple[str, int]],
    tick: int,
    now: float,
) -> None:
    status = fetch_json(f"{base_url}/status")
    for field, tag in (
        ("gpu_util", "gpu/utilization_pct"),
        ("power_w", "gpu/power_w"),
        ("temp_c", "gpu/temp_c"),
    ):
        val = status.get(field)
        if val is not None:
            _write_once(writer, written, tag, float(val), tick, walltime=now)


def main() -> None:
    parser = argparse.ArgumentParser(description="Mirror dual-Spark Docker training logs into TensorBoard")
    parser.add_argument("--logdir", type=Path, required=True)
    parser.add_argument("--spark1", default="http://192.168.100.10:18765")
    parser.add_argument("--spark2", default="http://192.168.100.11:18765")
    parser.add_argument("--interval", type=int, default=15)
    args = parser.parse_args()

    run_s1 = "spark1_qwen25vl_lora"
    run_s2 = "spark2_convnext_v2_ordinal"
    args.logdir.mkdir(parents=True, exist_ok=True)
    clear_stale_events(args.logdir, (run_s1, run_s2))

    w1 = SummaryWriter(log_dir=str(args.logdir / run_s1))
    w2 = SummaryWriter(log_dir=str(args.logdir / run_s2))
    seen1: set[tuple[str, int]] = set()
    seen2: set[tuple[str, int]] = set()

    print(f"TensorBoard bridge started: logdir={args.logdir}, interval={args.interval}s", flush=True)
    tick = 0
    while True:
        tick += 1
        now = time.time()
        try:
            logs1 = fetch_text(f"{args.spark1}/logs")
            parse_spark1_logs(logs1, w1, seen1)
            poll_gpu_status(args.spark1, w1, seen1, tick, now)
            w1.flush()
        except Exception as err:
            print(f"[tick {tick}] spark1 poll warn: {err}", flush=True)

        try:
            logs2 = fetch_text(f"{args.spark2}/logs")
            parse_spark2_logs(logs2, w2, seen2)
            poll_gpu_status(args.spark2, w2, seen2, tick, now)
            w2.flush()
        except Exception as err:
            print(f"[tick {tick}] spark2 poll warn: {err}", flush=True)

        if tick == 1:
            print(
                f"[tick 1] Initial backfill written: spark1_scalars={len(seen1)}, spark2_scalars={len(seen2)}",
                flush=True,
            )
        time.sleep(max(2, args.interval))


if __name__ == "__main__":
    main()
