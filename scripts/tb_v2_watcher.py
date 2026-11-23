#!/usr/bin/env python3
"""Tail ConvNeXt v2 metrics_stream.jsonl + GPU telemetry into a dedicated TensorBoard run dir.

Designed to run inside the `card-tensorboard` container (`nvcr.io/nvidia/pytorch:26.02-py3`,
which ships with `torch.utils.tensorboard.SummaryWriter`), so live v2 curves are always
visible in TensorBoard even when the training container does not have `tensorboard` installed.

Safety guarantee:
- Only creates and writes to its own `--tb_logdir`.
- Never clears, modifies, or deletes any other run directory in `/work/tb_logs`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Protocol

# Ensure cache lookup never fails when running inside Docker as an unmapped UID (e.g. 1001)
os.environ.setdefault("USER", "nvidia")
os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", "/tmp/torchinductor")


class ScalarWriter(Protocol):
    def add_scalar(
        self,
        tag: str,
        scalar_value: float,
        global_step: int | None = None,
        walltime: float | None = None,
    ) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


def create_summary_writer(tb_logdir: Path) -> ScalarWriter:
    from torch.utils.tensorboard import SummaryWriter  # type: ignore[import-not-found]

    tb_logdir.mkdir(parents=True, exist_ok=True)
    return SummaryWriter(log_dir=str(tb_logdir))


def _clean_tag(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("_") or "other"


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _write_once(
    writer: ScalarWriter,
    written: set[tuple[str, int]],
    tag: str,
    value: float,
    step: int,
    walltime: float | None = None,
) -> bool:
    key = (tag, step)
    if key in written:
        return False
    writer.add_scalar(tag, value, global_step=step, walltime=walltime)
    written.add(key)
    return True


def _extract_eval_scalars(
    metrics: dict[str, Any],
    *,
    prefix: str,
    step: int,
    walltime: float | None,
    temperature: Any = None,
) -> list[tuple[str, float, int, float | None]]:
    out: list[tuple[str, float, int, float | None]] = []

    mae_val = _as_float(metrics.get("mae_cont"))
    if mae_val is None:
        mae_val = _as_float(metrics.get("mae"))
    if mae_val is not None:
        out.append((f"{prefix}/mae", mae_val, step, walltime))

    mae_int = _as_float(metrics.get("mae_int"))
    if mae_int is not None:
        out.append((f"{prefix}/mae_int", mae_int, step, walltime))

    rmse_val = _as_float(metrics.get("rmse_cont"))
    if rmse_val is None:
        rmse_val = _as_float(metrics.get("rmse"))
    if rmse_val is not None:
        out.append((f"{prefix}/rmse", rmse_val, step, walltime))

    for key in ("exact_acc", "within1_acc", "brier_psa6_10"):
        v = _as_float(metrics.get(key))
        if v is not None:
            out.append((f"{prefix}/{key}", v, step, walltime))

    temp_val = _as_float(temperature)
    if temp_val is None:
        temp_val = _as_float(metrics.get("temperature"))
    if temp_val is not None:
        out.append((f"{prefix}/temperature", temp_val, step, walltime))

    per_grade = metrics.get("per_grade_mae")
    if isinstance(per_grade, dict):
        for grade, info in per_grade.items():
            if isinstance(info, dict):
                v = _as_float(info.get("mae"))
                if v is not None:
                    out.append((f"{prefix}_grade_mae/psa_{_clean_tag(str(grade))}", v, step, walltime))

    per_source = metrics.get("per_source_mae")
    if isinstance(per_source, dict):
        for source, info in per_source.items():
            if isinstance(info, dict):
                v = _as_float(info.get("mae"))
                if v is not None:
                    out.append((f"{prefix}_source_mae/{_clean_tag(str(source))}", v, step, walltime))

    per_sport = metrics.get("per_sport_mae")
    if isinstance(per_sport, dict):
        for sport, info in per_sport.items():
            if isinstance(info, dict):
                v = _as_float(info.get("mae"))
                if v is not None:
                    out.append((f"{prefix}_sport_mae/{_clean_tag(str(sport))}", v, step, walltime))

    return out


def extract_event_scalars(event: dict[str, Any]) -> list[tuple[str, float, int, float | None]]:
    """Convert one parsed metrics_stream.jsonl event into (tag, value, step, walltime) tuples."""
    if not isinstance(event, dict):
        return []

    event_type = event.get("type")
    walltime = _as_float(event.get("ts"))

    if event_type == "step":
        step_raw = event.get("step")
        if step_raw is None:
            return []
        try:
            step = int(step_raw)
        except (TypeError, ValueError):
            return []
        out: list[tuple[str, float, int, float | None]] = []
        for field, tag in (
            ("train_loss", "train/loss"),
            ("lr_backbone", "train/lr_backbone"),
            ("lr_head", "train/lr_head"),
        ):
            v = _as_float(event.get(field))
            if v is not None:
                out.append((tag, v, step, walltime))
        return out

    if event_type == "epoch":
        epoch_raw = event.get("epoch")
        if epoch_raw is None:
            return []
        try:
            epoch = int(epoch_raw)
        except (TypeError, ValueError):
            return []
        out = []
        loss_epoch = _as_float(event.get("train_loss"))
        if loss_epoch is not None:
            out.append(("train/loss_epoch", loss_epoch, epoch, walltime))
        val_metrics = event.get("val")
        if isinstance(val_metrics, dict):
            out.extend(
                _extract_eval_scalars(
                    val_metrics,
                    prefix="val",
                    step=epoch,
                    walltime=walltime,
                    temperature=event.get("temp"),
                )
            )
        elif event.get("temp") is not None:
            temp_val = _as_float(event.get("temp"))
            if temp_val is not None:
                out.append(("val/temperature", temp_val, epoch, walltime))
        return out

    if event_type == "test":
        step_raw = event.get("epoch")
        if step_raw is None:
            step_raw = event.get("step", 1)
        try:
            step = int(step_raw)
        except (TypeError, ValueError):
            step = 1
        test_metrics = event.get("test")
        if isinstance(test_metrics, dict):
            return _extract_eval_scalars(
                test_metrics,
                prefix="test",
                step=step,
                walltime=walltime,
                temperature=event.get("temp"),
            )
        return []

    return []


def ingest_stream_file(
    stream_path: Path,
    writer: ScalarWriter,
    written: set[tuple[str, int]],
    *,
    offset: int = 0,
    allow_partial_eof: bool = False,
    total_steps: int | None = None,
    perf_state: dict[str, Any] | None = None,
    skip_base_before_step: int | None = None,
    skip_base_before_epoch: int | None = None,
) -> tuple[int, int]:
    """Read new JSONL lines from `stream_path` starting at byte `offset` and emit unique scalars.

    Returns `(new_offset, scalars_written)`.
    """
    if not stream_path.exists():
        return offset, 0

    file_size = stream_path.stat().st_size
    if file_size < offset:
        offset = 0

    scalars_written = 0
    with stream_path.open("rb") as f:
        f.seek(offset)
        while True:
            line_start = f.tell()
            raw_line = f.readline()
            if not raw_line:
                break

            has_newline = raw_line.endswith(b"\n")
            if not has_newline and not allow_partial_eof:
                f.seek(line_start)
                break

            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                offset = f.tell()
                continue

            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                if not has_newline:
                    f.seek(line_start)
                    break
                offset = f.tell()
                continue

            offset = f.tell()
            event_type = event.get("type") if isinstance(event, dict) else None
            skip_base = False
            if event_type == "step" and skip_base_before_step is not None:
                try:
                    if int(event.get("step", -1)) <= skip_base_before_step:
                        skip_base = True
                except (TypeError, ValueError):
                    pass
            elif event_type == "epoch" and skip_base_before_epoch is not None:
                try:
                    if int(event.get("epoch", -1)) <= skip_base_before_epoch:
                        skip_base = True
                except (TypeError, ValueError):
                    pass

            if not skip_base:
                for tag, val, step, walltime in extract_event_scalars(event):
                    if _write_once(writer, written, tag, val, step, walltime=walltime):
                        scalars_written += 1

            if perf_state is not None:
                for tag, val, step, walltime in extract_perf_scalars(
                    event, perf_state, total_steps=total_steps
                ):
                    if _write_once(writer, written, tag, val, step, walltime=walltime):
                        scalars_written += 1

    return offset, scalars_written


def extract_perf_scalars(
    event: dict[str, Any],
    state: dict[str, Any],
    *,
    total_steps: int | None = None,
) -> list[tuple[str, float, int, float | None]]:
    """Derive live throughput, epoch duration, progress, and ETA scalars from stream events."""
    if not isinstance(event, dict):
        return []

    event_type = event.get("type")
    walltime = _as_float(event.get("ts"))
    out: list[tuple[str, float, int, float | None]] = []

    if event_type == "step":
        try:
            step = int(event["step"])
            epoch = int(event.get("epoch", 0))
        except (KeyError, TypeError, ValueError):
            return []

        if total_steps and total_steps > 0:
            pct = min(100.0, max(0.0, 100.0 * step / total_steps))
            out.append(("perf/progress_pct", pct, step, walltime))

        prev_step = state.get("last_step")
        prev_ts = state.get("last_step_ts")
        prev_epoch = state.get("last_step_epoch")

        if (
            walltime is not None
            and isinstance(prev_step, int)
            and isinstance(prev_ts, (int, float))
            and prev_epoch == epoch
        ):
            dstep = step - prev_step
            dt = walltime - prev_ts
            # Guard against idle gaps/restarts while capturing clean intra-epoch step rates
            if 0 < dstep <= 100 and 1.0 <= dt <= 1800.0:
                sec_per_step = dt / dstep
                steps_per_min = 60.0 / sec_per_step
                out.append(("perf/sec_per_step", sec_per_step, step, walltime))
                out.append(("perf/steps_per_min", steps_per_min, step, walltime))

                # EMA-smoothed step rate for stable ETA curve
                ema_sps = state.get("ema_sec_per_step")
                ema_sps = sec_per_step if ema_sps is None else (0.25 * sec_per_step + 0.75 * ema_sps)
                state["ema_sec_per_step"] = ema_sps
                if total_steps and total_steps > step:
                    eta_min = ((total_steps - step) * ema_sps) / 60.0
                    out.append(("perf/eta_min", eta_min, step, walltime))

        state["last_step"] = step
        state["last_step_epoch"] = epoch
        if walltime is not None:
            state["last_step_ts"] = walltime
            state.setdefault("run_start_ts", walltime)
        return out

    if event_type == "epoch":
        try:
            epoch = int(event["epoch"])
        except (KeyError, TypeError, ValueError):
            return []
        if walltime is not None:
            prev_epoch_ts = state.get("last_epoch_ts")
            if prev_epoch_ts is None:
                prev_epoch_ts = state.get("run_start_ts")
            if isinstance(prev_epoch_ts, (int, float)):
                dur_min = (walltime - prev_epoch_ts) / 60.0
                if 0.5 <= dur_min <= 600.0:
                    out.append(("perf/epoch_duration_min", dur_min, epoch, walltime))
            state["last_epoch_ts"] = walltime
        return out

    return []


def parse_nvidia_smi_output(output: str) -> dict[str, float]:
    """Parse `nvidia-smi --query-gpu=utilization.gpu,power.draw,temperature.gpu --format=csv,noheader,nounits`."""
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = [p.strip() for p in stripped.split(",")]
        if len(parts) < 3:
            continue
        result: dict[str, float] = {}
        for key, raw in zip(("gpu_util", "power_w", "temp_c"), parts[:3], strict=True):
            v = _as_float(raw)
            if v is not None:
                result[key] = v
        return result
    return {}


def query_nvidia_smi(timeout: float = 5.0) -> dict[str, float]:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,power.draw,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    return parse_nvidia_smi_output(proc.stdout)


def fetch_status_gpu(status_url: str, timeout: float = 5.0) -> dict[str, float]:
    parsed = urllib.parse.urlparse(status_url)
    url = status_url if parsed.path not in ("", "/") else status_url.rstrip("/") + "/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    result: dict[str, float] = {}
    for key in ("gpu_util", "power_w", "temp_c"):
        v = _as_float(payload.get(key))
        if v is not None:
            result[key] = v
    return result


def poll_gpu_telemetry(
    writer: ScalarWriter,
    written: set[tuple[str, int]],
    tick: int,
    now: float,
    *,
    status_url: str | None = None,
    peer_status_url: str | None = None,
    primary_prefix: str = "gpu_spark2",
    peer_prefix: str = "gpu_spark1",
) -> int:
    stats = fetch_status_gpu(status_url) if status_url else query_nvidia_smi()
    count = 0
    for field, tag in (
        ("gpu_util", "gpu/utilization_pct"),
        ("power_w", "gpu/power_w"),
        ("temp_c", "gpu/temp_c"),
    ):
        val = stats.get(field)
        if val is not None and _write_once(writer, written, tag, float(val), tick, walltime=now):
            count += 1

    if peer_status_url:
        peer_stats = fetch_status_gpu(peer_status_url)
        for prefix, node_stats in ((primary_prefix, stats), (peer_prefix, peer_stats)):
            for field, suffix in (
                ("gpu_util", "utilization_pct"),
                ("power_w", "power_w"),
                ("temp_c", "temp_c"),
            ):
                val = node_stats.get(field)
                if val is not None and _write_once(
                    writer, written, f"{prefix}/{suffix}", float(val), tick, walltime=now
                ):
                    count += 1

        utils = [v for v in (stats.get("gpu_util"), peer_stats.get("gpu_util")) if v is not None]
        powers = [v for v in (stats.get("power_w"), peer_stats.get("power_w")) if v is not None]
        temps = [v for v in (stats.get("temp_c"), peer_stats.get("temp_c")) if v is not None]
        if utils and _write_once(
            writer, written, "gpu_cluster/mean_utilization_pct", sum(utils) / len(utils), tick, walltime=now
        ):
            count += 1
        if powers and _write_once(
            writer, written, "gpu_cluster/total_power_w", sum(powers), tick, walltime=now
        ):
            count += 1
        if temps and _write_once(
            writer, written, "gpu_cluster/max_temp_c", max(temps), tick, walltime=now
        ):
            count += 1

    return count


def run_watcher(
    *,
    stream_path: Path,
    tb_logdir: Path,
    interval: float = 15.0,
    status_url: str | None = None,
    peer_status_url: str | None = None,
    total_steps: int | None = None,
    initial_tick: int = 0,
    skip_base_before_step: int | None = None,
    skip_base_before_epoch: int | None = None,
    once: bool = False,
    writer: ScalarWriter | None = None,
) -> dict[str, int]:
    tb_logdir.mkdir(parents=True, exist_ok=True)
    owns_writer = writer is None
    active_writer = create_summary_writer(tb_logdir) if writer is None else writer
    written: set[tuple[str, int]] = set()
    perf_state: dict[str, Any] = {}
    offset = 0
    tick = max(0, int(initial_tick))
    loop_count = 0
    total_stream_scalars = 0
    total_gpu_scalars = 0

    try:
        while True:
            tick += 1
            loop_count += 1
            now = time.time()
            offset, n_stream = ingest_stream_file(
                stream_path,
                active_writer,
                written,
                offset=offset,
                allow_partial_eof=once,
                total_steps=total_steps,
                perf_state=perf_state,
                skip_base_before_step=skip_base_before_step,
                skip_base_before_epoch=skip_base_before_epoch,
            )
            n_gpu = poll_gpu_telemetry(
                active_writer,
                written,
                tick,
                now,
                status_url=status_url,
                peer_status_url=peer_status_url,
            )
            total_stream_scalars += n_stream
            total_gpu_scalars += n_gpu
            if n_stream > 0 or n_gpu > 0 or loop_count == 1:
                active_writer.flush()

            if once:
                print(
                    f"[tb_v2_watcher] once complete: stream_scalars={total_stream_scalars}, "
                    f"gpu_scalars={total_gpu_scalars}, tb_logdir={tb_logdir}",
                    flush=True,
                )
                break

            if loop_count == 1:
                print(
                    f"[tb_v2_watcher] watching {stream_path} -> {tb_logdir} "
                    f"(initial stream_scalars={n_stream}, gpu_scalars={n_gpu}, "
                    f"tick={tick}, peer={bool(peer_status_url)}, total_steps={total_steps}, interval={interval}s)",
                    flush=True,
                )
            time.sleep(max(1.0, interval))
    except KeyboardInterrupt:
        print("[tb_v2_watcher] stopped by signal.", flush=True)
    finally:
        active_writer.flush()
        if owns_writer:
            active_writer.close()

    return {
        "ticks": loop_count,
        "stream_scalars": total_stream_scalars,
        "gpu_scalars": total_gpu_scalars,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Tail ConvNeXt v2 metrics_stream.jsonl + dual-Spark GPU stats into TensorBoard."
    )
    parser.add_argument("--stream", type=Path, required=True, help="Path to metrics_stream.jsonl")
    parser.add_argument("--tb_logdir", type=Path, required=True, help="Target TensorBoard run directory")
    parser.add_argument("--interval", type=float, default=15.0, help="Poll interval in seconds (default: 15)")
    parser.add_argument(
        "--status_url",
        default=None,
        help="Optional HTTP status URL for primary Spark (falls back to local nvidia-smi if omitted)",
    )
    parser.add_argument(
        "--peer_status_url",
        default=None,
        help="Optional HTTP status URL for second DDP Spark node (emits gpu_spark1/gpu_spark2/gpu_cluster)",
    )
    parser.add_argument(
        "--total_steps",
        type=int,
        default=None,
        help="Total optimizer steps for progress_pct and eta_min calculation",
    )
    parser.add_argument(
        "--initial_tick",
        type=int,
        default=0,
        help="Starting tick offset for GPU telemetry (avoids step overlap when restarting on an existing run)",
    )
    parser.add_argument(
        "--skip_base_before_step",
        type=int,
        default=None,
        help="Skip emitting base train/* step scalars at or below this step while still backfilling perf/*",
    )
    parser.add_argument(
        "--skip_base_before_epoch",
        type=int,
        default=None,
        help="Skip emitting base val/* epoch scalars at or below this epoch while still backfilling perf/*",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process all currently written stream lines once and exit",
    )
    args = parser.parse_args(argv)
    run_watcher(
        stream_path=args.stream,
        tb_logdir=args.tb_logdir,
        interval=args.interval,
        status_url=args.status_url,
        peer_status_url=args.peer_status_url,
        total_steps=args.total_steps,
        initial_tick=args.initial_tick,
        skip_base_before_step=args.skip_base_before_step,
        skip_base_before_epoch=args.skip_base_before_epoch,
        once=args.once,
    )


if __name__ == "__main__":
    main()
