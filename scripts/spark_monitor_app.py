#!/usr/bin/env python3
"""Zero-dependency Dual-Spark Card Grading Monitor & PWA Dashboard.

Runs on Spark #1 (default 0.0.0.0:6007) and serves a live single-page web app
combining TensorBoard training metrics across both DGX Sparks, GPU telemetry,
Head-to-Head model comparisons, and live dataset collector progress.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

WHOLE_GRADES = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "10")
CARD_CONTAINER_PREFIXES = ("convnext-", "psa-grader-", "card-", "all-sports-")

HIGH_FREQ_EXACT = {
    "train/loss",
    "train/lr",
    "train/lr_backbone",
    "train/lr_head",
    "perf/progress_pct",
    "perf/eta_min",
    "perf/sec_per_step",
    "perf/steps_per_min",
}
HIGH_FREQ_PREFIXES = ("gpu/", "gpu_spark1/", "gpu_spark2/", "gpu_cluster/")

COLLECTOR_SPECS: tuple[dict[str, Any], ...] = (
    {
        "key": "rea",
        "name": "Robert Edward (REA)",
        "manifest": "datasets/external/rea/manifest.jsonl",
        "log": "logs/rea.log",
        "tmux": "card-rea",
        "dual_expected": True,
        "notes_default": "High-res vintage & low-to-mid grade slabs",
    },
    {
        "key": "fanatics_collect",
        "name": "Fanatics Collect (PWCC)",
        "manifest": "datasets/fanatics_collect/manifest.jsonl",
        "log": "logs/fanatics_collect.log",
        "status_file": "datasets/fanatics_collect/STATUS.txt",
        "tmux": "fanatics",
        "dual_expected": True,
        "notes_default": "~3000×5000 studio front + back scans",
    },
    {
        "key": "clean_sweep",
        "name": "Clean Sweep Auctions",
        "manifest": "datasets/external/clean_sweep/manifest.jsonl",
        "log": "logs/cleansweep.log",
        "tmux": "card-cs",
        "dual_expected": False,
        "notes_default": "Front-only auction archive (PSA 1–10)",
    },
    {
        "key": "huggins_and_scott",
        "name": "Huggins & Scott",
        "manifest": "datasets/external/huggins_and_scott/manifest.jsonl",
        "log": "logs/hs.log",
        "tmux": "card-hs",
        "dual_expected": True,
        "notes_default": "Full PSA 1–10 archive back to Sept 2005",
    },
)


def _normalize_grade(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(str(raw).strip())
    except ValueError:
        return str(raw).strip() or None
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:g}"


def _grade_sort_key(grade: str) -> tuple[int, float | str]:
    try:
        return (0, float(grade))
    except ValueError:
        return (1, grade)


def _sorted_grade_dict(counts: Counter[str] | dict[str, int]) -> dict[str, int]:
    return {k: int(counts[k]) for k in sorted(counts.keys(), key=_grade_sort_key)}


def _has_back_record(rec: dict[str, Any]) -> bool:
    paths = rec.get("paths")
    if isinstance(paths, dict) and paths.get("back"):
        return True
    if rec.get("back") or rec.get("has_back"):
        return True
    return False


class IncrementalManifestCounter:
    """Incrementally tallies total, back-present, and per-grade counts for append-only JSONL files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, Any]] = {}

    def read(self, path: Path) -> dict[str, Any]:
        """Return updated manifest counts by reading only newly appended complete lines."""
        key = str(path)
        try:
            st = path.stat()
        except OSError:
            with self._lock:
                self._state.pop(key, None)
            return {"exists": False, "total": 0, "with_back": 0, "grades": {}}

        with self._lock:
            entry = self._state.get(key)
            if entry is None or entry["inode"] != st.st_ino or st.st_size < entry["offset"]:
                entry = {
                    "inode": st.st_ino,
                    "offset": 0,
                    "total": 0,
                    "with_back": 0,
                    "grades": Counter(),
                }
                self._state[key] = entry

            offset = entry["offset"]
            if st.st_size > offset:
                try:
                    with path.open("rb") as fh:
                        fh.seek(offset)
                        chunk = fh.read()
                except OSError:
                    chunk = b""

                last_nl = chunk.rfind(b"\n")
                if last_nl >= 0:
                    complete = chunk[: last_nl + 1]
                    entry["offset"] = offset + len(complete)
                    for raw_line in complete.splitlines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except (ValueError, UnicodeDecodeError):
                            continue
                        if not isinstance(rec, dict):
                            continue
                        entry["total"] += 1
                        if _has_back_record(rec):
                            entry["with_back"] += 1
                        grade = _normalize_grade(rec.get("grade"))
                        if grade is not None:
                            entry["grades"][grade] += 1

            return {
                "exists": True,
                "total": int(entry["total"]),
                "with_back": int(entry["with_back"]),
                "grades": _sorted_grade_dict(entry["grades"]),
            }


def _count_lines_cached(path: Path, cache: dict[str, tuple[int, int, int]]) -> int:
    try:
        st = path.stat()
    except OSError:
        return 0
    key = str(path)
    sig = (st.st_mtime_ns, st.st_size)
    prev = cache.get(key)
    if prev is not None and prev[0] == sig[0] and prev[1] == sig[1]:
        return prev[2]
    count = 0
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                count += chunk.count(b"\n")
    except OSError:
        return 0
    cache[key] = (sig[0], sig[1], count)
    return count


def _read_tail_lines(path: Path, max_bytes: int = 8192, limit: int = 4) -> list[str]:
    try:
        st = path.stat()
    except OSError:
        return []
    start = max(0, st.st_size - max_bytes)
    try:
        with path.open("rb") as fh:
            fh.seek(start)
            data = fh.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if start > 0 and len(lines) > limit:
        lines = lines[1:]
    return lines[-limit:]


def _parse_fanatics_status_text(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    info: dict[str, Any] = {"raw_lines": [ln.strip() for ln in raw.splitlines() if ln.strip()]}
    if m := re.search(r"Written\s+([0-9-]+ [0-9:]+)", raw):
        info["written_at"] = m.group(1)
    if m := re.search(r"cards complete:\s*(\d+)", raw):
        info["cards_complete"] = int(m.group(1))
    if m := re.search(r"images:\s*([0-9.]+\s*[KMGT]?B)", raw):
        info["images_size"] = m.group(1)
    if m := re.search(r"([0-9.]+\s*h),\s*(\d+)\s*API requests\s*\((\d+)\s*refused\)", raw):
        info["run_hours"] = m.group(1)
        info["api_requests"] = int(m.group(2))
        info["api_refused"] = int(m.group(3))
    if m := re.search(r"one every\s*([0-9.]+\s*s)", raw):
        info["request_interval"] = m.group(1)
    if m := re.search(r"not taken:\s*(.+)", raw):
        info["not_taken"] = m.group(1).strip()
    return info


def _parse_fanatics_status(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return _parse_fanatics_status_text(raw)


def _get_tmux_sessions() -> set[str]:
    try:
        proc = subprocess.run(["tmux", "ls"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    sessions: set[str] = set()
    for line in proc.stdout.splitlines():
        if ":" in line:
            sessions.add(line.split(":", 1)[0].strip())
    return sessions


def _get_disk_stats(root: Path) -> dict[str, Any]:
    try:
        st = os.statvfs(str(root if root.exists() else Path.home()))
    except OSError:
        return {}
    total_b = st.f_blocks * st.f_frsize
    avail_b = st.f_bavail * st.f_frsize
    used_b = total_b - (st.f_bfree * st.f_frsize)
    gib = float(1024**3)
    used_pct = round((used_b / (used_b + avail_b) * 100.0), 1) if (used_b + avail_b) > 0 else 0.0
    return {
        "total_gb": round(total_b / gib, 1),
        "used_gb": round(used_b / gib, 1),
        "free_gb": round(avail_b / gib, 1),
        "used_pct": used_pct,
    }


def _try_float(val: str) -> float | None:
    try:
        return float(val.strip())
    except (TypeError, ValueError):
        return None


def _read_local_hwmon() -> dict[str, Any]:
    """Read local chassis fan RPMs and peak SoC/ACPI temperature from sysfs hwmon."""
    fans: list[int] = []
    soc_temps: list[float] = []
    hwmon_root = Path("/sys/class/hwmon")
    if hwmon_root.is_dir():
        for hdir in sorted(hwmon_root.glob("hwmon*")):
            try:
                name = (hdir / "name").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if name == "acpi_fan":
                for fpath in sorted(hdir.glob("fan*_input")):
                    try:
                        val = _try_float(fpath.read_text(encoding="utf-8", errors="replace").strip())
                    except OSError:
                        val = None
                    if val is not None:
                        fans.append(int(round(val)))
            elif name.startswith("acpitz"):
                for tpath in sorted(hdir.glob("temp*_input")):
                    try:
                        raw = _try_float(tpath.read_text(encoding="utf-8", errors="replace").strip())
                    except OSError:
                        raw = None
                    if raw is not None and raw > 0:
                        soc_temps.append(round(raw / 1000.0, 1))
    fan1 = fans[0] if len(fans) >= 1 else None
    fan2 = fans[1] if len(fans) >= 2 else None
    fan_avg = int(round(sum(fans) / len(fans))) if fans else None
    return {
        "fan1_rpm": fan1,
        "fan2_rpm": fan2,
        "fan_avg_rpm": fan_avg,
        "soc_temp_c": max(soc_temps) if soc_temps else None,
    }


def _get_local_gpu() -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,power.draw,temperature.gpu,memory.used,memory.total,clocks.gr,clocks_event_reasons.active",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 3:
        return {}
    throttle_hex = parts[6] if len(parts) > 6 else ""
    sw_throttle = False
    hw_throttle = False
    if throttle_hex:
        try:
            mask = int(throttle_hex, 16) if throttle_hex.startswith("0x") else int(throttle_hex)
            sw_throttle = bool(mask & 0x20)
            hw_throttle = bool(mask & 0x40)
        except ValueError:
            pass
    out: dict[str, Any] = {
        "gpu_util": _try_float(parts[0]),
        "power_w": _try_float(parts[1]),
        "temp_c": _try_float(parts[2]),
        "mem_used_mb": _try_float(parts[3]) if len(parts) > 3 else None,
        "mem_total_mb": _try_float(parts[4]) if len(parts) > 4 else None,
        "clock_mhz": _try_float(parts[5]) if len(parts) > 5 else None,
        "throttle_hex": throttle_hex,
        "sw_thermal_throttle": sw_throttle,
        "hw_thermal_throttle": hw_throttle,
    }
    out.update(_read_local_hwmon())
    return out


def _get_docker_containers() -> list[dict[str, str]]:
    try:
        proc = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        if "|" not in line:
            continue
        name, status = [part.strip() for part in line.split("|", 1)]
        if any(name.startswith(prefix) for prefix in CARD_CONTAINER_PREFIXES):
            state = "running" if status.lower().startswith("up") else "stopped"
            out.append({"name": name, "status": status, "state": state})
    return out


def _derive_collector_progress(key: str, tail: list[str], manifest_grades: dict[str, int]) -> str:
    joined = "\n".join(tail)
    if key == "fanatics_collect":
        matches = re.findall(r"PSA\s+([0-9.]+),\s*([0-9-]+):", joined)
        if matches:
            grade, yrs = matches[-1]
            return f"In PSA {grade} ({yrs})"
        if manifest_grades:
            top = sorted(manifest_grades.keys(), key=_grade_sort_key)[-1]
            return f"Reached PSA {top}"
    elif key == "rea":
        matches = re.findall(r"rea\s+y=(\d+)\s+g=([0-9.]+)", joined)
        if matches:
            yr, grade = matches[-1]
            return f"Year {yr} · PSA {grade}"
    elif key == "clean_sweep":
        if "COMPLETE" in joined:
            return "Full archive complete across PSA 1–10"
        matches = re.findall(r"cs\s+(/past-auctions/[^\s]+)\s+p=(\d+)", joined)
        if matches:
            auc, page = matches[-1]
            return f"{auc.rsplit('/', 1)[-1]} p.{page}"
    elif key == "huggins_and_scott":
        if "COMPLETE" in joined:
            return "Full archive complete back to Sept 2005"
    return tail[-1][:90] if tail else ""


def _compute_pool(collectors: list[dict[str, Any]], v1_stats: dict[str, Any]) -> dict[str, Any]:
    new_dual_whole: Counter[str] = Counter()
    new_all_whole: Counter[str] = Counter()
    half_grades: Counter[str] = Counter()
    total_new_raw = 0
    total_new_with_back = 0

    for c in collectors:
        total = int(c.get("total") or 0)
        with_back = int(c.get("with_back") or 0)
        dual = bool(c.get("dual_expected"))
        total_new_raw += total
        if dual:
            total_new_with_back += with_back
        for grade, cnt in (c.get("grades") or {}).items():
            cnt_i = int(cnt)
            if grade in WHOLE_GRADES:
                new_all_whole[grade] += cnt_i
                if dual:
                    new_dual_whole[grade] += cnt_i
            else:
                half_grades[grade] += cnt_i

    v1_whole = {g: int((v1_stats.get("grades") or {}).get(g, 0)) for g in WHOLE_GRADES}
    v1_total = int(v1_stats.get("total") or 0)
    return {
        "grades": list(WHOLE_GRADES),
        "v1_whole": v1_whole,
        "new_dual_whole": {g: int(new_dual_whole.get(g, 0)) for g in WHOLE_GRADES},
        "new_all_whole": {g: int(new_all_whole.get(g, 0)) for g in WHOLE_GRADES},
        "half_grades": _sorted_grade_dict(half_grades),
        "total_v1": v1_total,
        "total_new_raw": total_new_raw,
        "total_new_dual_back": total_new_with_back,
        "total_dual_with_v1": v1_total + total_new_with_back,
        "total_all_with_v1": v1_total + total_new_raw,
    }


def collect_spark1_state(
    card_root: Path,
    manifest_counter: IncrementalManifestCounter,
    line_cache: dict[str, tuple[int, int, int]],
) -> dict[str, Any]:
    """Gather Spark #1 manifests, collector status, GPU metrics, disk stats, and containers."""
    tmux_sessions = _get_tmux_sessions()
    collectors: list[dict[str, Any]] = []

    for spec in COLLECTOR_SPECS:
        m_stats = manifest_counter.read(card_root / spec["manifest"])
        tail = _read_tail_lines(card_root / spec["log"], max_bytes=8192, limit=4)
        tail_text = "\n".join(tail)

        running = spec["tmux"] in tmux_sessions
        complete = "COMPLETE saved=" in tail_text or "] COMPLETE" in tail_text
        if running:
            status = "running"
        elif complete:
            status = "complete"
        elif "Traceback" in tail_text or "HTTPError" in tail_text:
            status = "error"
        elif m_stats["exists"]:
            status = "stopped"
        else:
            status = "missing"

        status_info: dict[str, Any] = {}
        if "status_file" in spec:
            status_info = _parse_fanatics_status(card_root / spec["status_file"])

        grades = m_stats["grades"]
        collectors.append(
            {
                "key": spec["key"],
                "name": spec["name"],
                "host": "spark1",
                "status": status,
                "tmux_session": spec["tmux"],
                "dual_expected": spec["dual_expected"],
                "total": m_stats["total"],
                "with_back": m_stats["with_back"],
                "grades": grades,
                "progress": _derive_collector_progress(spec["key"], tail, grades) or spec["notes_default"],
                "status_info": status_info,
                "log_tail": tail,
            }
        )

    v1_stats = manifest_counter.read(card_root / "datasets/all_sports_psa/manifest.jsonl")
    v2_stats = manifest_counter.read(card_root / "datasets/all_sports_psa_v2/manifest.jsonl")
    v2_splits = {
        split: _count_lines_cached(card_root / f"datasets/all_sports_psa_v2/{split}.jsonl", line_cache)
        for split in ("train", "val", "test")
    }
    v3_stats = manifest_counter.read(card_root / "datasets/all_sports_psa_v3/manifest.jsonl")
    v3_splits = {
        split: _count_lines_cached(card_root / f"datasets/all_sports_psa_v3/{split}.jsonl", line_cache)
        for split in ("train", "val", "test")
    }
    current = {}
    for version in ("v6", "v7"):
        folder = card_root / f"datasets/all_sports_psa_{version}"
        splits = {}
        for split in ("train", "val", "calibration", "test"):
            path = folder / f"{split}.jsonl"
            splits[split] = (_count_lines_cached(path, line_cache) or None) if path.is_file() else None
        current[version] = {"splits": splits, "total": sum(splits.values()) if all(splits.values()) else None}

    v5_stats = manifest_counter.read(card_root / "datasets/all_sports_psa_v5/manifest.jsonl")
    v5_splits = {
        split: _count_lines_cached(card_root / f"datasets/all_sports_psa_v5/{split}.jsonl", line_cache)
        for split in ("train", "val", "test")
    }

    return {
        "tmux_sessions": sorted(tmux_sessions),
        "collectors": collectors,
        "datasets": {
            "v1": {
                "total": v1_stats["total"],
                "with_back": v1_stats["with_back"],
                "grades": v1_stats["grades"],
            },
            "v2": {
                "total": v2_stats["total"],
                "with_back": v2_stats["with_back"],
                "grades": v2_stats["grades"],
                "splits": v2_splits,
            },
            "v3": {
                "total": v3_stats["total"],
                "with_back": v3_stats["with_back"],
                "grades": v3_stats["grades"],
                "splits": v3_splits,
            },
            "v5": {
                "total": v5_stats["total"],
                "with_back": v5_stats["with_back"],
                "grades": v5_stats["grades"],
                "splits": v5_splits,
            },
            **current,
            "pool": _compute_pool(collectors, v1_stats),
        },
        "disk": _get_disk_stats(card_root),
        "spark1_gpu": _get_local_gpu(),
        "containers": _get_docker_containers(),
    }


def _fetch_json(url: str, timeout: float = 4.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _is_high_freq_tag(tag: str) -> bool:
    return tag in HIGH_FREQ_EXACT or tag.startswith(HIGH_FREQ_PREFIXES)


# The v7 queue runs two ranks with four cards per microbatch and two accumulation steps.
V7_STAGES = ("convnext", "dino_control", "dino_pairs")
V7_BATCH = 16
V7_STEPS = 3768
V7_EPOCHS = 8
V7_RUN = re.compile(r"v7-[0-9]{8}-[0-9]{4}")


def _v7_progress(series, container, now):
    """Use update numbers for progress. Validation and epoch losses use a different step axis."""
    loss = series.get("train/loss") or []
    validation = series.get("val/mae") or []
    completed = min(validation[-1]["step"], V7_EPOCHS) if validation else 0
    total = V7_STEPS * V7_EPOCHS
    step = min(total, max(completed * V7_STEPS, loss[-1]["step"] if loss else 0))
    epoch = min(V7_EPOCHS, max(completed + 1, math.ceil(step / V7_STEPS)))
    last = max((pts[-1]["wall"] for pts in series.values() if pts), default=None)
    running = container.get("state") == "running"
    if container.get("status", "").startswith("Exited (0)") and completed == V7_EPOCHS:
        state = "Complete"
    elif container and not running:
        state = "Stopped"
    elif not running:
        state = "History" if series else "Queued"
    elif last is None:
        state = "Starting"
    elif completed == V7_EPOCHS:
        state = "Finishing"
    elif 150 < now - last <= 1800 and 0 <= epoch * V7_STEPS - step < 25:
        state = "Awaiting validation"
    elif now - last > 300:
        state = "No recent metrics"
    else:
        state = "Training"

    # Measure recent throughput within one epoch. Never bridge a validation pause or an idle run.
    rate = None
    if state == "Training" and len(loss) > 1 and now - loss[-1]["wall"] <= 300:
        window = [pt for pt in loss[-6:] if pt["step"] > (epoch - 1) * V7_STEPS]
        for i in range(len(window) - 1, 0, -1):
            if window[i]["wall"] - window[i - 1]["wall"] > 300:
                window = window[i:]
                break
        if len(window) > 1:
            duration = window[-1]["wall"] - window[0]["wall"]
            delta = window[-1]["step"] - window[0]["step"]
            if duration > 0 and delta > 0:
                rate = V7_BATCH * delta / duration
    return {
        "status": state, "epoch": epoch, "step": step, "last_event": last,
        "cards_per_second": round(rate, 3) if rate else None,
        "next_validation": loss[-1]["wall"] + (epoch * V7_STEPS - step) * V7_BATCH / rate if rate else None,
    }


def _v7_snapshot(root, runs, containers, sessions, now):
    """Read queue state locally. Only rank zero on Spark 2 writes TensorBoard events."""
    by_name = {c["name"]: c for c in containers}
    ids = {key.split("/")[0] for key in runs} | set(sessions)
    ids.update(c.removeprefix("card-").rsplit("-", 1)[0] for c in by_name if c.startswith("card-v7-"))
    trials = {}
    queues = {}
    focus = None
    for run in sorted(k for k in ids if V7_RUN.fullmatch(k)):
        tail = _read_tail_lines(root / "runs" / run / "queue.log", limit=40)
        active = run in sessions
        complete = any("V7 runs and evaluation complete" in line for line in tail)
        finished = []
        for stage in V7_STAGES:
            name = f"{run}/{stage}"
            container = by_name.get(f"card-{run}-{stage}", {})
            progress = _v7_progress(runs.get(name, {}), container, now)
            if container.get("state") == "running":
                focus = name
            elif complete or any(line.endswith(f"Finished {stage}") for line in tail):
                progress.update(status="Complete", step=V7_STEPS * V7_EPOCHS, epoch=V7_EPOCHS)
            elif progress["status"] == "Queued" and not active:
                progress["status"] = "Not started"
            if progress["status"] == "Complete":
                finished.append(stage)
            trials[name] = progress
        evaluating = len(finished) == len(V7_STAGES) and active
        if active and not focus:
            focus = next((f"{run}/{s}" for s in V7_STAGES if s not in finished), f"{run}/{V7_STAGES[-1]}")
        evaluation = "Queued" if active else "Not started"
        if complete:
            evaluation = "Complete"
        elif evaluating:
            evaluation = "Running"
        elif len(finished) == len(V7_STAGES):
            evaluation = "Check logs"
        queues[run] = {"active": active, "evaluation": evaluation}
    return {
        "focus": focus, "trials": trials, "queues": queues,
        "epochs": V7_EPOCHS, "steps_per_epoch": V7_STEPS, "batch": V7_BATCH,
    }


def _downsample_points(raw_pts: list[Any], max_points: int = 120) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for pt in raw_pts:
        if not isinstance(pt, (list, tuple)) or len(pt) < 3:
            continue
        try:
            wall, step, value = float(pt[0]), int(pt[1]), float(pt[2])
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(wall) and math.isfinite(value):
            formatted.append({"wall": round(wall, 1), "step": step, "val": float(f"{value:.7g}")})
    n = len(formatted)
    if n <= max_points or max_points < 2:
        return formatted
    # Retain the most recent updates at full resolution for the rate calculation.
    tail = min(6, max_points - 1)
    indices = [i * (n - tail) // (max_points - tail) for i in range(max_points - tail)]
    return [formatted[i] for i in indices] + formatted[-tail:]


def fetch_tensorboard_state(tb_urls: list[str], spark2_exporter_url: str) -> dict[str, Any]:
    """Fetch all TensorBoard runs/scalars and live Spark #2 GPU telemetry."""
    warnings: list[str] = []
    active_tb_url: str | None = None
    tags_by_run: dict[str, Any] = {}

    for base in tb_urls:
        if not base:
            continue
        clean = base.rstrip("/")
        try:
            data = _fetch_json(f"{clean}/data/plugin/scalars/tags", timeout=4.0)
            if isinstance(data, dict):
                active_tb_url = clean
                tags_by_run = data
                break
        except (OSError, urllib.error.URLError, ValueError) as err:
            warnings.append(f"TB {clean}: {err}")

    runs_out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    if active_tb_url and tags_by_run:
        jobs: list[tuple[str, str]] = [
            (run, tag)
            for run, tag_map in tags_by_run.items()
            if isinstance(tag_map, dict)
            for tag in sorted(tag_map.keys())
        ]

        def load_one(item: tuple[str, str]) -> tuple[str, str, list[dict[str, Any]]]:
            run, tag = item
            q = urllib.parse.urlencode({"run": run, "tag": tag})
            try:
                pts = _fetch_json(f"{active_tb_url}/data/plugin/scalars/scalars?{q}", timeout=5.0)
            except (OSError, ValueError):
                warnings.append(f"Unavailable metric: {run}/{tag}")
                return run, tag, []
            max_pts = 120 if _is_high_freq_tag(tag) else 1000
            return run, tag, _downsample_points(pts if isinstance(pts, list) else [], max_points=max_pts)

        with ThreadPoolExecutor(max_workers=8) as pool:
            for fut_res in pool.map(load_one, jobs):
                run, tag, pts = fut_res
                runs_out.setdefault(run, {})[tag] = pts

    spark2_gpu: dict[str, Any] = {}
    remote_fanatics: dict[str, Any] | None = None
    if spark2_exporter_url:
        base_exp = spark2_exporter_url.rstrip("/")
        try:
            st = _fetch_json(f"{base_exp}/status", timeout=2.0)
            if isinstance(st, dict):
                spark2_gpu = {
                    "gpu_util": st.get("gpu_util"),
                    "power_w": st.get("power_w"),
                    "temp_c": st.get("temp_c"),
                    "clock_mhz": st.get("clock_mhz"),
                    "fan1_rpm": st.get("fan1_rpm"),
                    "fan2_rpm": st.get("fan2_rpm"),
                    "fan_avg_rpm": st.get("fan_avg_rpm"),
                    "soc_temp_c": st.get("soc_temp_c"),
                    "throttle_hex": st.get("throttle_hex") or "",
                    "sw_thermal_throttle": bool(st.get("sw_thermal_throttle")),
                    "hw_thermal_throttle": bool(st.get("hw_thermal_throttle")),
                    "container_status": st.get("container_status"),
                    "source": "exporter",
                }
        except (OSError, urllib.error.URLError, ValueError) as err:
            warnings.append(f"Spark2 exporter: {err}")
        try:
            rf = _fetch_json(f"{base_exp}/fanatics", timeout=2.0)
            if isinstance(rf, dict):
                remote_fanatics = rf
        except (OSError, urllib.error.URLError, ValueError):
            remote_fanatics = None

    if not spark2_gpu:
        for run_tags in runs_out.values():
            util_pts = run_tags.get("gpu_spark2/utilization_pct") or run_tags.get("gpu/utilization_pct")
            pow_pts = run_tags.get("gpu_spark2/power_w") or run_tags.get("gpu/power_w")
            tmp_pts = run_tags.get("gpu_spark2/temp_c") or run_tags.get("gpu/temp_c")
            if util_pts or pow_pts or tmp_pts:
                spark2_gpu = {
                    "gpu_util": util_pts[-1]["val"] if util_pts else None,
                    "power_w": pow_pts[-1]["val"] if pow_pts else None,
                    "temp_c": tmp_pts[-1]["val"] if tmp_pts else None,
                    "source": "tensorboard",
                }
                break

    return {
        "tb_active_url": active_tb_url,
        "runs": runs_out,
        "spark2_gpu": spark2_gpu,
        "remote_fanatics": remote_fanatics,
        "warnings": warnings,
    }


def _fetch_spark2_telemetry(spark2_exporter_url: str) -> dict[str, Any]:
    """Fast live telemetry fetch from Spark #2 exporter (/telemetry with /status fallback)."""
    if not spark2_exporter_url:
        return {}
    base = spark2_exporter_url.rstrip("/")
    for endpoint in ("/telemetry", "/status"):
        try:
            st = _fetch_json(f"{base}{endpoint}", timeout=1.8)
            if isinstance(st, dict):
                return {
                    "gpu_util": st.get("gpu_util"),
                    "power_w": st.get("power_w"),
                    "temp_c": st.get("temp_c"),
                    "clock_mhz": st.get("clock_mhz"),
                    "fan1_rpm": st.get("fan1_rpm"),
                    "fan2_rpm": st.get("fan2_rpm"),
                    "fan_avg_rpm": st.get("fan_avg_rpm"),
                    "soc_temp_c": st.get("soc_temp_c"),
                    "throttle_hex": st.get("throttle_hex") or "",
                    "sw_thermal_throttle": bool(st.get("sw_thermal_throttle")),
                    "hw_thermal_throttle": bool(st.get("hw_thermal_throttle")),
                    "source": "exporter",
                }
        except (OSError, urllib.error.URLError, ValueError):
            continue
    return {}


class MonitorState:
    """Thread-safe snapshot cache updated by a background daemon thread."""

    def __init__(
        self,
        *,
        card_root: Path,
        tb_urls: list[str],
        spark2_exporter: str,
        poll_seconds: int,
        telemetry_seconds: float = 2.0,
    ) -> None:
        self.card_root = card_root
        self.tb_urls = tb_urls
        self.spark2_exporter = spark2_exporter
        self.poll_seconds = max(3, poll_seconds)
        self.telemetry_seconds = max(1.0, float(telemetry_seconds))

        self._manifest_counter = IncrementalManifestCounter()
        self._line_cache: dict[str, tuple[int, int, int]] = {}
        self._lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._last_poll_ts = 0.0
        self._snapshot: dict[str, Any] = {}
        self._snapshot_bytes: bytes = b"{}"
        self._gpu_history: deque[dict[str, Any]] = deque(maxlen=360)

        self._telemetry_cond = threading.Condition()
        self._live_history: deque[dict[str, Any]] = deque(maxlen=900)
        self._live_seq = 0
        self._live_snapshot: dict[str, Any] = {}
        self._live_bytes: bytes = b"{}"
        self._live_event_bytes: bytes = b"{}"

        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="spark-monitor-poller", daemon=True)
        self._telemetry_thread = threading.Thread(
            target=self._telemetry_loop, name="spark-telemetry-stream", daemon=True
        )

    def sample_telemetry_once(self) -> dict[str, Any]:
        """Sample Spark #1 local + Spark #2 exporter in parallel (~25 ms over QSFP)."""
        now = time.time()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_get_local_gpu)
            f2 = pool.submit(_fetch_spark2_telemetry, self.spark2_exporter)
            s1 = f1.result()
            s2 = f2.result()

        point = {
            "wall": round(now, 2),
            "s1_temp": s1.get("temp_c"),
            "s2_temp": s2.get("temp_c"),
            "s1_power": s1.get("power_w"),
            "s2_power": s2.get("power_w"),
            "s1_clock": s1.get("clock_mhz"),
            "s2_clock": s2.get("clock_mhz"),
            "s1_fan": s1.get("fan_avg_rpm"),
            "s2_fan": s2.get("fan_avg_rpm"),
            "s1_fan1": s1.get("fan1_rpm"),
            "s1_fan2": s1.get("fan2_rpm"),
            "s2_fan1": s2.get("fan1_rpm"),
            "s2_fan2": s2.get("fan2_rpm"),
            "s1_soc": s1.get("soc_temp_c"),
            "s2_soc": s2.get("soc_temp_c"),
            "s1_util": s1.get("gpu_util"),
            "s2_util": s2.get("gpu_util"),
            "s1_throttle": bool(s1.get("sw_thermal_throttle") or s1.get("hw_thermal_throttle")),
            "s2_throttle": bool(s2.get("sw_thermal_throttle") or s2.get("hw_thermal_throttle")),
        }
        with self._telemetry_cond:
            self._live_history.append(point)
            self._live_seq += 1
            seq = self._live_seq
            snap = {
                "seq": seq,
                "updated_at": round(now, 2),
                "interval_s": self.telemetry_seconds,
                "spark1": s1,
                "spark2": s2,
                "point": point,
                "history": list(self._live_history),
            }
            event = {
                "seq": seq,
                "updated_at": round(now, 2),
                "interval_s": self.telemetry_seconds,
                "spark1": s1,
                "spark2": s2,
                "point": point,
            }
            self._live_snapshot = snap
            self._live_bytes = json.dumps(snap, separators=(",", ":")).encode("utf-8")
            self._live_event_bytes = json.dumps(event, separators=(",", ":")).encode("utf-8")
            self._telemetry_cond.notify_all()
        return snap

    def get_telemetry_bytes(self) -> bytes:
        with self._telemetry_cond:
            return self._live_bytes

    def wait_for_telemetry(self, last_seq: int, timeout: float = 15.0) -> tuple[int, bytes | None]:
        with self._telemetry_cond:
            if self._live_seq <= last_seq and not self._stop_event.is_set():
                self._telemetry_cond.wait(timeout=timeout)
            if self._live_seq > last_seq:
                return self._live_seq, self._live_event_bytes
            return last_seq, None

    def refresh_once(self) -> dict[str, Any]:
        """Collect all local + Spark #2 metrics into a fresh atomic JSON snapshot."""
        with self._poll_lock:
            now = time.time()
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_local = pool.submit(
                    collect_spark1_state,
                    self.card_root,
                    self._manifest_counter,
                    self._line_cache,
                )
                f_tb = pool.submit(fetch_tensorboard_state, self.tb_urls, self.spark2_exporter)
                local_state = f_local.result()
                tb_state = f_tb.result()

            self._gpu_history.append(
                {
                    "wall": round(now, 1),
                    "s1_temp": local_state["spark1_gpu"].get("temp_c"),
                    "s2_temp": tb_state["spark2_gpu"].get("temp_c"),
                    "s1_power": local_state["spark1_gpu"].get("power_w"),
                    "s2_power": tb_state["spark2_gpu"].get("power_w"),
                    "s1_clock": local_state["spark1_gpu"].get("clock_mhz"),
                    "s2_clock": tb_state["spark2_gpu"].get("clock_mhz"),
                    "s1_fan": local_state["spark1_gpu"].get("fan_avg_rpm"),
                    "s2_fan": tb_state["spark2_gpu"].get("fan_avg_rpm"),
                    "s1_util": local_state["spark1_gpu"].get("gpu_util"),
                    "s2_util": tb_state["spark2_gpu"].get("gpu_util"),
                }
            )
            gpu_history = list(self._gpu_history)

            rf = tb_state.get("remote_fanatics")
            spark2_disk = rf.get("disk") if isinstance(rf, dict) and isinstance(rf.get("disk"), dict) else {}
            if isinstance(rf, dict):
                rf_manifest = rf.get("manifest") if isinstance(rf.get("manifest"), dict) else {}
                rf_total = int(rf_manifest.get("total") or 0)
                rf_running = bool(rf.get("tmux_running"))
                local_fc = next(
                    (c for c in local_state["collectors"] if c.get("key") == "fanatics_collect"),
                    None,
                )
                local_fc_total = int(local_fc.get("total") or 0) if local_fc else 0
                if local_fc is not None and (
                    rf_running or rf_total >= local_fc_total > 0 or (rf_total > 0 and not local_fc_total)
                ):
                    tail = [str(ln) for ln in (rf.get("log_tail") or [])]
                    tail_text = "\n".join(tail)
                    complete = "COMPLETE saved=" in tail_text or "finished: every query" in tail_text
                    if rf_running:
                        r_status = "running"
                    elif complete:
                        r_status = "complete"
                    elif "Traceback" in tail_text:
                        r_status = "error"
                    elif rf_manifest.get("exists"):
                        r_status = "stopped"
                    else:
                        r_status = "missing"
                    r_grades = rf_manifest.get("grades") if isinstance(rf_manifest.get("grades"), dict) else {}
                    spec_fc = next(s for s in COLLECTOR_SPECS if s["key"] == "fanatics_collect")
                    remote_fc_entry = {
                        "key": "fanatics_collect",
                        "name": spec_fc["name"],
                        "host": "spark2",
                        "status": r_status,
                        "tmux_session": "fanatics",
                        "dual_expected": spec_fc["dual_expected"],
                        "total": rf_total,
                        "with_back": int(rf_manifest.get("with_back") or 0),
                        "grades": r_grades,
                        "progress": (
                            _derive_collector_progress("fanatics_collect", tail, r_grades)
                            or spec_fc["notes_default"]
                        ),
                        "status_info": _parse_fanatics_status_text(str(rf.get("status_text") or "")),
                        "log_tail": tail,
                    }
                    local_state["collectors"] = [
                        remote_fc_entry if c.get("key") == "fanatics_collect" else c
                        for c in local_state["collectors"]
                    ]
                    local_state["datasets"]["pool"] = _compute_pool(
                        local_state["collectors"], local_state["datasets"]["v1"]
                    )

            payload: dict[str, Any] = {
                "updated_at": now,
                "updated_iso": time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(now)),
                "poll_seconds": self.poll_seconds,
                "tensorboard_active_url": tb_state["tb_active_url"],
                "runs": tb_state["runs"],
                "v7": _v7_snapshot(
                    self.card_root, tb_state["runs"], local_state["containers"], local_state["tmux_sessions"], now
                ),
                "spark1_gpu": local_state["spark1_gpu"],
                "spark2_gpu": tb_state["spark2_gpu"],
                "gpu_history": gpu_history,
                "tmux_sessions": local_state["tmux_sessions"],
                "collectors": local_state["collectors"],
                "datasets": local_state["datasets"],
                "disk": local_state["disk"],
                "spark2_disk": spark2_disk,
                "containers": local_state["containers"],
                "warnings": tb_state["warnings"],
            }
            encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            with self._lock:
                self._snapshot = payload
                self._snapshot_bytes = encoded
                self._last_poll_ts = now
            return payload

    def get_snapshot_bytes(self, force_refresh: bool = False) -> bytes:
        if force_refresh and (time.time() - self._last_poll_ts) >= 3.0:
            try:
                self.refresh_once()
            except Exception:
                pass
        with self._lock:
            return self._snapshot_bytes

    def get_health(self) -> dict[str, Any]:
        with self._lock:
            snap = self._snapshot
        return {
            "ok": bool(snap),
            "updated_at": snap.get("updated_at"),
            "updated_iso": snap.get("updated_iso"),
            "runs": sorted((snap.get("runs") or {}).keys()),
            "collectors_count": len(snap.get("collectors") or []),
            "tensorboard_active_url": snap.get("tensorboard_active_url"),
        }

    def start(self) -> None:
        self.sample_telemetry_once()
        self.refresh_once()
        self._telemetry_thread.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._telemetry_cond:
            self._telemetry_cond.notify_all()

    def _telemetry_loop(self) -> None:
        while not self._stop_event.wait(self.telemetry_seconds):
            try:
                self.sample_telemetry_once()
            except Exception as err:
                print(f"[telemetry error] {err}", flush=True)

    def _loop(self) -> None:
        while not self._stop_event.wait(self.poll_seconds):
            try:
                self.refresh_once()
            except Exception as err:
                print(f"[poll error] {err}", flush=True)


APP_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#3b82f6"/>
      <stop offset="100%" stop-color="#a855f7"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="#0c0e13"/>
  <rect x="8" y="8" width="112" height="112" rx="22" fill="#14171f" stroke="#262b38" stroke-width="2"/>
  <rect x="26" y="68" width="16" height="32" rx="4" fill="#3b82f6"/>
  <rect x="50" y="48" width="16" height="52" rx="4" fill="#22c55e"/>
  <rect x="74" y="34" width="16" height="66" rx="4" fill="url(#g)"/>
  <path d="M26 52 L58 34 L84 40 L102 22" fill="none" stroke="#f59e0b"
        stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="102" cy="22" r="5" fill="#22c55e"/>
</svg>"""


def build_index_html(tensorboard_browser_url: str) -> str:
    """Return the self-contained single-page dashboard HTML."""
    tb_href = html_lib.escape(tensorboard_browser_url, quote=True)
    return (
        """<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
<meta name="theme-color" content="#0c0e13" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<title>Dual-Spark Card Grader Monitor</title>
<link rel="manifest" href="/manifest.webmanifest" />
<link rel="icon" type="image/svg+xml" href="/icon.svg" />
<style>
  :root {
    --radius: 10px;
    --font-sans: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", system-ui, sans-serif;
    --font-mono: ui-monospace, "SF Mono", Menlo, Monaco, Consolas, monospace;
  }
  html[data-theme="dark"] {
    --background: #0c0e13;
    --foreground: #eef2f7;
    --card: #14171f;
    --secondary: #1b1f2a;
    --border: #252b39;
    --muted-foreground: #8f9bb0;
    --success: #22c55e;
    --warning: #f59e0b;
    --info: #38bdf8;
    --danger: #ef4444;
    --chart-1: #3b82f6;
    --chart-2: #14b8a6;
    --chart-3: #f59e0b;
    --chart-4: #a855f7;
    --chart-5: #ec4899;
    --shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
  }
  html[data-theme="light"] {
    --background: #f3f5f8;
    --foreground: #0f172a;
    --card: #ffffff;
    --secondary: #eef2f6;
    --border: #dce2ec;
    --muted-foreground: #5b667a;
    --success: #16a34a;
    --warning: #d97706;
    --info: #0284c7;
    --danger: #dc2626;
    --chart-1: #2563eb;
    --chart-2: #0d9488;
    --chart-3: #d97706;
    --chart-4: #7c3aed;
    --chart-5: #db2777;
    --shadow: 0 6px 18px rgba(15, 23, 42, 0.08);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: var(--font-sans);
    background: var(--background);
    color: var(--foreground);
    line-height: 1.4;
    -webkit-font-smoothing: antialiased;
  }
  .shell {
    max-width: 1120px;
    margin: 0 auto;
    padding: 16px 18px 36px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .topbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 10px 14px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .brand-title {
    font-size: 14px;
    font-weight: 700;
    letter-spacing: -0.01em;
  }
  .live-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    font-family: var(--font-mono);
    background: var(--secondary);
    border: 1px solid var(--border);
    color: var(--foreground);
  }
  .dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    display: inline-block;
    background: var(--success);
  }
  .dot.pulse { animation: pulse 2s infinite; }
  @keyframes pulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.45; transform: scale(0.85); }
  }
  .controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .tabs {
    display: inline-flex;
    background: var(--secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 3px;
    gap: 2px;
  }
  .tab-btn {
    border: none;
    background: transparent;
    color: var(--muted-foreground);
    font-family: var(--font-sans);
    font-size: 12px;
    font-weight: 600;
    padding: 5px 11px;
    border-radius: 6px;
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }
  .tab-btn.active {
    background: var(--card);
    color: var(--foreground);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2);
  }
  .btn, .sel {
    background: var(--secondary);
    color: var(--foreground);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 11.5px;
    font-weight: 600;
    font-family: var(--font-sans);
    cursor: pointer;
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .btn:hover, .sel:hover { border-color: var(--chart-1); }
  .dash {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .status-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 12px;
    color: var(--muted-foreground);
  }
  .badges { display: flex; flex-wrap: wrap; gap: 6px; }
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: var(--card);
    border: 1px solid var(--border);
    color: var(--foreground);
  }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
  }
  @media (max-width: 680px) {
    .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
  }
  .kpi-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted-foreground);
    margin-bottom: 6px;
  }
  .kpi-val {
    font-size: 24px;
    font-weight: 700;
    font-family: var(--font-mono);
    letter-spacing: -0.02em;
    color: var(--foreground);
    line-height: 1.1;
  }
  .kpi-sub {
    margin-top: 6px;
    font-size: 11px;
    color: var(--muted-foreground);
  }
  .kpi-pill {
    display: inline-block;
    margin-top: 6px;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 10.5px;
    font-weight: 600;
    font-family: var(--font-mono);
    background: var(--secondary);
    color: var(--success);
  }
  .kpi-pill.warn { color: var(--warning); }
  .kpi-pill.info { color: var(--info); }
  .two-col-asym {
    display: grid;
    grid-template-columns: 1.35fr 0.85fr;
    gap: 12px;
  }
  .two-col {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
  @media (max-width: 720px) {
    .two-col-asym, .two-col { grid-template-columns: 1fr; }
  }
  .chart-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
    flex-wrap: wrap;
  }
  .chart-title { font-size: 13px; font-weight: 650; }
  .chart-sub { font-size: 11px; color: var(--muted-foreground); }
  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: 10px 14px;
    font-size: 11px;
    color: var(--muted-foreground);
    margin-bottom: 8px;
  }
  .legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .swatch { width: 11px; height: 3px; border-radius: 2px; display: inline-block; }
  .swatch-box { width: 9px; height: 9px; border-radius: 2px; display: inline-block; }
  svg { display: block; width: 100%; overflow: visible; }
  .thermals {
    margin-top: 8px;
    padding-top: 8px;
    border-top: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--muted-foreground);
  }
  .src-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  @media (max-width: 640px) {
    .src-grid { grid-template-columns: 1fr; }
  }
  .src-item {
    background: var(--secondary);
    border: 1px solid var(--border);
    border-radius: calc(var(--radius) - 2px);
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .src-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .src-name { font-size: 12.5px; font-weight: 650; }
  .src-count { font-family: var(--font-mono); font-size: 12.5px; font-weight: 700; }
  .src-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    font-size: 11px;
    color: var(--muted-foreground);
    font-family: var(--font-mono);
  }
  .ok { color: var(--success); font-weight: 600; }
  .live { color: var(--info); font-weight: 600; }
  .err { color: var(--danger); font-weight: 600; }
  .warn-txt { color: var(--warning); font-weight: 600; }
  .sport-rows { display: flex; flex-direction: column; gap: 10px; margin-top: 4px; }
  .sport-row {
    display: grid;
    grid-template-columns: 118px 1fr 78px;
    align-items: center;
    gap: 10px;
    font-size: 12px;
  }
  .sport-name { font-weight: 600; white-space: nowrap; }
  .sport-n { font-weight: 400; color: var(--muted-foreground); font-size: 11px; }
  .bar-stack { display: flex; flex-direction: column; gap: 4px; }
  .bar-track {
    width: 100%;
    height: 8px;
    background: var(--secondary);
    border-radius: 4px;
    overflow: hidden;
  }
  .bar-fill { height: 100%; border-radius: 4px; }
  .sport-nums {
    font-family: var(--font-mono);
    font-size: 11px;
    text-align: right;
    line-height: 1.3;
  }
  .progress-wrap {
    width: 100%;
    height: 9px;
    background: var(--secondary);
    border-radius: 999px;
    overflow: hidden;
    border: 1px solid var(--border);
  }
  .progress-fill {
    height: 100%;
    background: linear-gradient(90deg, var(--chart-1), var(--success));
    border-radius: 999px;
  }
  .tbl { width: 100%; border-collapse: collapse; font-size: 12px; }
  .tbl th, .tbl td {
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }
  .tbl th {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted-foreground);
  }
  .tbl td.num, .tbl th.num { text-align: right; font-family: var(--font-mono); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }
  .chip {
    font-family: var(--font-mono);
    font-size: 10.5px;
    padding: 2px 7px;
    border-radius: 5px;
    background: var(--card);
    border: 1px solid var(--border);
    color: var(--foreground);
  }
  .log-box {
    background: var(--background);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--muted-foreground);
    overflow-x: auto;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .tip {
    position: fixed;
    pointer-events: none;
    z-index: 9999;
    background: var(--card);
    color: var(--foreground);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 6px 9px;
    font-family: var(--font-mono);
    font-size: 11px;
    box-shadow: var(--shadow);
    display: none;
    max-width: 240px;
  }
  .empty {
    padding: 22px;
    text-align: center;
    color: var(--muted-foreground);
    font-size: 12.5px;
  }
  .live-strip {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
  }
  @media (max-width: 820px) {
    .live-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @media (max-width: 480px) {
    .live-strip { grid-template-columns: 1fr; }
  }
  .live-card {
    background: var(--secondary);
    border: 1px solid var(--border);
    border-radius: calc(var(--radius) - 2px);
    padding: 11px 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .live-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11px;
    color: var(--muted-foreground);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    font-weight: 600;
  }
  .pair-vals {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    font-family: var(--font-mono);
    font-size: 16px;
    font-weight: 700;
  }
  .s1-col { color: var(--warning); }
  .s2-col { color: var(--info); }
  .live-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--muted-foreground);
    flex-wrap: wrap;
  }
  .throt-ok {
    color: var(--success);
    font-weight: 600;
  }
  .throt-hot {
    color: var(--danger);
    font-weight: 700;
  }
  .controls, #nav-tabs, #run-sel { min-width: 0; max-width: 100%; }
  #nav-tabs, .run-table { overflow-x: auto; }
  #nav-tabs .tab-btn { flex: none; white-space: nowrap; }
  .run-table th, .run-table td { white-space: nowrap; }
  .run-stale { display: none; }
  .snapshot-old .run-stale, .run-notice {
    display: block; font-size: 13px; padding: 8px 12px; background: var(--secondary);
    border-left: 3px solid var(--warning); border-radius: 4px;
  }
  .run-summary { padding: 20px; }
  .run-summary h1 { margin: 3px 0 0; font-size: clamp(21px, 3vw, 27px); letter-spacing: -.03em; }
  .run-id { font: 12px var(--font-mono); color: var(--muted-foreground); overflow-wrap: anywhere; }
  .run-state {
    display: inline-flex; align-items: center; gap: 7px; padding: 5px 11px; border-radius: 20px;
    background: var(--secondary); font-weight: 650; font-size: 12px;
  }
  .run-state .dot { background: currentColor; }
  .run-state.current { color: var(--success); }
  .run-state.quiet, .run-warn, .snapshot-old .run-state.current { color: var(--warning); }
  .run-caption, .gpu-details {
    display: flex; align-items: baseline; justify-content: space-between; gap: 4px 10px;
    flex-wrap: wrap; font-variant-numeric: tabular-nums;
  }
  .run-caption:not(.chart-sub) { margin-top: 18px; font-size: 13px; }
  .run-summary progress {
    display: block; width: 100%; height: 8px; margin: 8px 0; background: var(--secondary);
    border-radius: 4px; border: 0; overflow: hidden; appearance: none; color: var(--chart-1);
  }
  .run-summary progress::-webkit-progress-bar { background: var(--secondary); }
  .run-summary progress::-webkit-progress-value { background: var(--chart-1); border-radius: 4px; }
  .run-summary progress::-moz-progress-bar { background: var(--chart-1); border-radius: 4px; }
  .run-metrics { margin-top: 18px; border-top: 1px solid var(--border); padding-top: 15px; }
  .run-metrics .kpi-val { font-size: clamp(19px, 2.4vw, 25px); }
  .run-queue {
    display: grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 14px;
    margin: 0; list-style: none; font-size: 13px;
  }
  .run-queue li { display: flex; gap: 10px; align-items: center; color: var(--muted-foreground); }
  .run-queue .current, .run-queue .done { color: var(--foreground); }
  .stage-num {
    flex: none; display: grid; place-items: center; width: 27px; height: 27px;
    border-radius: 50%; background: var(--secondary); font: 600 12px var(--font-mono);
  }
  .current .stage-num { background: var(--chart-1); color: white; }
  .done .stage-num { color: var(--success); }
  .run-queue .current .chart-sub { color: var(--info); }
  .run-hardware, .run-chart { min-width: 0; }
  .run-chart svg { display: block; height: auto; width: 100%; }
  .gpu-row { padding: 10px 0; font-size: 13px; }
  .gpu-row + .gpu-row { margin-top: 5px; padding-top: 15px; border-top: 1px solid var(--border); }
  .gpu-reading { font: 650 15px var(--font-mono); }
  .gpu-meter { height: 6px; background: var(--secondary); border-radius: 4px; }
  .gpu-meter i { display: block; height: 100%; background: var(--chart-1); border-radius: inherit; }
  .gpu-row + .gpu-row .gpu-meter i { background: var(--chart-2); }
  .gpu-details { color: var(--muted-foreground); font-size: 12px; margin-top: 7px; }
  .run-splits { margin: 14px 0; }
  .run-splits strong { display: block; margin-top: 3px; font: 600 17px var(--font-mono); }
  @media (max-width: 790px) {
    .run-queue { grid-template-columns: repeat(2, minmax(0,1fr)); }
  }
  @media (max-width: 660px) {
    #nav-tabs { flex: 1 0 100%; flex-wrap: wrap; }
    #nav-tabs .tab-btn { flex: 1 0 auto; min-height: 32px; padding: 5px 8px; }
    .run-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
    .run-table tbody, .run-table .tbl { display: block; }
    .run-table tr {
      display: grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 6px;
      padding: 10px 0; border-top: 1px solid var(--border);
    }
    .run-table td:first-child, .run-table td:nth-child(2) { grid-column: span 2; white-space: normal; }
    .run-table td:first-child { font-weight: 650; }
    .run-table td:nth-child(2) { color: var(--muted-foreground); text-align: right; }
    .run-table .tbl td { border: 0; padding: 0; }
    .run-table .tbl td.num { text-align: left; }
    .run-table .num::before { content: attr(data-label); display: block; color: var(--muted-foreground);
      font: 11px var(--font-sans); }
  }
  @media (max-width: 520px) {
    .shell { padding: 10px; }
    .run-summary, .run-queue, .topbar { padding: 12px; }
    .run-queue { font-size: 12px; gap: 10px; }
    .run-queue li { gap: 6px; }
    .run-caption { align-items: flex-start; flex-direction: column; }
    .stage-num { width: 21px; height: 21px; }
    .run-metrics .kpi-label { font-size: 10px; letter-spacing: .025em; }
    .controls { gap: 5px; }
    .controls .btn, .controls .sel { padding: 6px; }
    .run-chart svg text { font-size: 12px; }
  }
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <span class="brand-title">Dual-Spark Card Grader</span>
      <span class="live-pill" id="live-pill">
        <span class="dot pulse" id="live-dot"></span>
        <span id="live-text">Connecting...</span>
      </span>
    </div>
    <div class="controls">
      <div class="tabs" id="nav-tabs">
        <button class="tab-btn active" data-tab="overview">Overview</button>
        <button class="tab-btn" data-tab="thermals">Live Thermals</button>
        <button class="tab-btn" data-tab="training">Training</button>
        <button class="tab-btn" data-tab="h2h">Head-to-Head</button>
        <button class="tab-btn" data-tab="collectors">Collectors</button>
      </div>
      <select class="sel" id="poll-sel" title="Auto-refresh interval">
        <option value="10">Auto: 10s</option>
        <option value="30">Auto: 30s</option>
        <option value="0">Paused</option>
      </select>
      <button class="btn" id="btn-refresh">Refresh</button>
      <button class="btn" id="btn-theme">Light</button>
      <a class="btn" href=\""""
        + tb_href
        + """\" target="_blank" rel="noopener">TensorBoard ↗</a>
    </div>
  </header>
  <main id="app" class="dash">
    <div class="card empty">Loading live Spark telemetry...</div>
  </main>
</div>
<div id="tip" class="tip"></div>

<script>
(function() {
  const NS = "http://www.w3.org/2000/svg";
  const tip = document.getElementById("tip");
  let snap = null;
  const requestedTab = new URLSearchParams(location.search).get("tab");
  const knownTabs = Array.from(document.querySelectorAll("#nav-tabs [data-tab]"), b => b.dataset.tab);
  let activeTab = knownTabs.includes(requestedTab) ? requestedTab : localStorage.getItem("spark_mon_tab");
  if (!knownTabs.includes(activeTab)) activeTab = "overview";
  let selectedRun = localStorage.getItem("spark_mon_run") || "";
  function primaryRunName(runs) {
    let latest = "", lastWall = -1;
    for (const [name, series] of Object.entries(runs || {}).sort()) {
      let stamp = 0;
      for (const points of Object.values(series || {})) {
        if (Array.isArray(points)) for (const point of points) stamp = Math.max(stamp, Number(point.wall) || 0);
      }
      if (stamp >= lastWall) { lastWall = stamp; latest = name; }
    }
    return latest;
  }
  function chosenRun(runs, active = "") {
    return selectedRun && Object.hasOwn(runs, selectedRun) ? selectedRun : active || primaryRunName(runs);
  }
  let poolMode = localStorage.getItem("spark_mon_pool") || "dual";
  let tempRange = localStorage.getItem("spark_mon_temp_range") || "ddp";
  let liveWinSec = Number(localStorage.getItem("spark_mon_live_win") || "900");
  let livePaused = false;
  let liveTel = { seq: 0, updated_at: 0, interval_s: 2, spark1: {}, spark2: {}, history: [], connected: false };
  let liveEventSource = null;
  let liveFallbackTimer = null;
  let pollMs = Number(localStorage.getItem("spark_mon_poll") || "10") * 1000;
  let pollTimer = null;
  let refreshFailed = false;
  let fetching = false;

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[c]);
  }
  function el(tag, attrs, text) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, String(v));
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function showTip(evt, label) {
    tip.textContent = label;
    tip.style.display = "block";
    const x = Math.min(window.innerWidth - 250, evt.clientX + 12);
    const y = Math.min(window.innerHeight - 60, evt.clientY + 12);
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  function hideTip() { tip.style.display = "none"; }
  function bindTip(node, label) {
    node.style.cursor = "crosshair";
    node.addEventListener("mousemove", e => showTip(e, label));
    node.addEventListener("mouseleave", hideTip);
  }
  function fmtNum(v, d = 3) {
    return v === null || v === undefined ? "—" : Number(v).toFixed(d);
  }
  function fmtPct(v) {
    return v === null || v === undefined ? "—" : (Number(v) * 100).toFixed(1) + "%";
  }
  function fmtInt(v) {
    return v === null || v === undefined ? "—" : Number(v).toLocaleString();
  }
  function fmtClock(wallSec, withSec) {
    const d = new Date(Number(wallSec) * 1000);
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    if (!withSec) return hh + ":" + mm;
    const ss = String(d.getSeconds()).padStart(2, "0");
    return hh + ":" + mm + ":" + ss;
  }
  function toWallPts(tbPts) {
    return (tbPts || [])
      .filter(p => p.wall !== undefined && p.val !== null && p.val !== undefined)
      .map(p => ({ wall: p.wall, val: p.val }));
  }
  function mergeHistoryPts(tbPts, histField) {
    const base = toWallPts(tbPts);
    const lastWall = base.length ? base[base.length - 1].wall : 0;
    const hist = (snap && snap.gpu_history) || [];
    hist.forEach(h => {
      const v = h[histField];
      if (v !== null && v !== undefined && h.wall > lastWall) {
        base.push({ wall: h.wall, val: v });
      }
    });
    return base;
  }
  function buildGpuTempSeries(rangeMode) {
    const runs = (snap && snap.runs) || {};
    const pri = runs[primaryRunName(runs)] || {};
    const qw = runs.spark1_qwen25vl_lora || {};
    const v1 = runs.spark2_convnext_v2_ordinal || {};
    const s1Base = rangeMode === "full"
      ? (qw["gpu/temp_c"] || pri["gpu_spark1/temp_c"] || [])
      : (pri["gpu_spark1/temp_c"] || []);
    const s2Base = rangeMode === "full"
      ? (v1["gpu/temp_c"] || pri["gpu_spark2/temp_c"] || [])
      : (pri["gpu_spark2/temp_c"] || []);
    return [
      { label: "Spark #1", color: "var(--warning)", width: 2.1, pts: mergeHistoryPts(s1Base, "s1_temp") },
      { label: "Spark #2", color: "var(--info)", width: 2.1, pts: mergeHistoryPts(s2Base, "s2_temp") },
    ];
  }
  function lastPt(runObj, tag) {
    const arr = (runObj || {})[tag];
    return arr && arr.length ? arr[arr.length - 1] : null;
  }
  function bestPt(runObj, tag) {
    const arr = (runObj || {})[tag];
    if (!arr || !arr.length) return null;
    return arr.reduce((best, cur) => (cur.val < best.val ? cur : best), arr[0]);
  }
  function ptAtStep(runObj, tag, step) {
    const arr = (runObj || {})[tag];
    if (!arr || !arr.length) return null;
    return arr.find(p => p.step === step) || null;
  }
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("spark_mon_theme", theme);
    document.getElementById("btn-theme").textContent = theme === "dark" ? "Light" : "Dark";
  }
  applyTheme(localStorage.getItem("spark_mon_theme") || "dark");
  document.getElementById("btn-theme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  document.querySelectorAll("#nav-tabs .tab-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.tab === activeTab);
    btn.addEventListener("click", () => {
      activeTab = btn.dataset.tab;
      localStorage.setItem("spark_mon_tab", activeTab);
      const url = new URL(location.href);
      url.searchParams.set("tab", activeTab);
      history.replaceState(null, "", url);
      document.querySelectorAll("#nav-tabs .tab-btn").forEach(
        b => b.classList.toggle("active", b === btn)
      );
      render();
    });
  });

  const pollSel = document.getElementById("poll-sel");
  pollSel.value = String(pollMs / 1000);
  pollSel.addEventListener("change", () => {
    const secs = Number(pollSel.value);
    localStorage.setItem("spark_mon_poll", String(secs));
    pollMs = secs * 1000;
    schedulePoll();
    updateLiveAge();
  });
  document.getElementById("btn-refresh").addEventListener("click", () => loadSnapshot(true));

  function updateLiveAge() {
    if (!snap?.updated_at) return;
    const age = Math.max(0, Math.round(Date.now() / 1000 - snap.updated_at));
    const stale = age > Math.max(45, pollMs / 1000 * 2);
    const mode = refreshFailed ? "Offline" : !pollMs ? "Paused" : stale ? "Stale" : "Live";
    document.getElementById("live-text").textContent = mode + " · " + age + "s ago";
    const dot = document.getElementById("live-dot");
    dot.style.background = mode === "Live" ? "var(--success)" : "var(--warning)";
    dot.classList.toggle("pulse", mode === "Live");
    document.body.classList.toggle("snapshot-old", stale || refreshFailed || !pollMs);
  }
  setInterval(updateLiveAge, 1000);

  function schedulePoll() {
    if (pollTimer) clearInterval(pollTimer);
    if (pollMs > 0) pollTimer = setInterval(() => loadSnapshot(false), pollMs);
  }
  async function loadSnapshot(force) {
    if (fetching) return;
    fetching = true;
    try {
      const url = force ? "/api/snapshot?refresh=1" : "/api/snapshot";
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      snap = await res.json();
      refreshFailed = false;
      updateLiveAge();
      const selector = document.activeElement;
      if (selector?.id === "run-sel") {
        selector.onblur = () => setTimeout(() => { if (selector.isConnected) render(); }, 0);
      } else render();
    } catch (err) {
      refreshFailed = true;
      document.getElementById("live-text").textContent = "Refresh failed";
      document.getElementById("live-dot").style.background = "var(--danger)";
      if (!snap) document.getElementById("app").textContent = "Dashboard unavailable. Retrying on refresh.";
      console.warn("Dashboard refresh failed", err);
    } finally {
      fetching = false;
    }
  }

  function renderMultiLineChart(svgEl, seriesList, opts) {
    const W = opts.width || 400, H = opts.height || 180;
    const pad = { l: opts.scientific ? 52 : 34, r: 18, t: 12, b: 22 };
    const cw = W - pad.l - pad.r, ch = H - pad.t - pad.b;
    const allPts = seriesList.flatMap(s => s.pts || []);
    if (!allPts.length) {
      svgEl.appendChild(el(
        "text",
        {
          x: W / 2, y: H / 2, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 11,
        },
        "No scalar data yet"
      ));
      return;
    }
    const xs = allPts.map(p => p.step);
    const ys = allPts.map(p => p.val);
    if (opts.refVal !== undefined) ys.push(opts.refVal);
    let xMin = Math.min(...xs), xMax = Math.max(...xs);
    if (xMin === xMax) xMax = xMin + 1;
    let yMin = opts.yMin !== undefined ? opts.yMin : Math.min(...ys) * 0.92;
    let yMax = opts.yMax !== undefined ? opts.yMax : Math.max(...ys) * 1.08;
    if (yMin === yMax) yMax = yMin + 1;

    const x = s => pad.l + ((s - xMin) / (xMax - xMin)) * cw;
    const y = v => pad.t + (1 - (v - yMin) / (yMax - yMin)) * ch;

    const ticks = 4;
    for (let i = 0; i <= ticks; i++) {
      const tv = yMin + (i / ticks) * (yMax - yMin);
      const yy = y(tv);
      svgEl.appendChild(el("line", {
        x1: pad.l, x2: pad.l + cw, y1: yy, y2: yy,
        stroke: "var(--border)", "stroke-width": 1,
      }));
      svgEl.appendChild(el(
        "text",
        {
          x: pad.l - 5, y: yy + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9.5,
          "font-family": "var(--font-mono)",
        },
        opts.scientific && tv ? tv.toExponential(1) : tv.toFixed(opts.yDec ?? 1)
      ));
    }

    const xSteps = Array.from(new Set(xs)).sort((a, b) => a - b);
    const labelSteps = xSteps.length <= 6
      ? xSteps
      : [xMin, xSteps[Math.floor(xSteps.length / 2)], xSteps.at(-1)];
    labelSteps.forEach(st => {
      svgEl.appendChild(el(
        "text",
        {
          x: x(st), y: H - 4, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 9.5,
          "font-family": "var(--font-mono)",
        },
        (opts.xPrefix || "") + st
      ));
    });

    if (opts.refVal !== undefined) {
      const ry = y(opts.refVal);
      svgEl.appendChild(el("line", {
        x1: pad.l, x2: pad.l + cw, y1: ry, y2: ry,
        stroke: "var(--muted-foreground)", "stroke-width": 1.1,
        "stroke-dasharray": "4 3", opacity: 0.75,
      }));
      if (opts.refLabel) {
        svgEl.appendChild(el(
          "text",
          {
            x: pad.l + cw - 2, y: ry - 4, "text-anchor": "end",
            fill: "var(--muted-foreground)", "font-size": 9,
            "font-family": "var(--font-mono)",
          },
          opts.refLabel
        ));
      }
    }

    seriesList.forEach(s => {
      const pts = (s.pts || []).slice().sort((a, b) => a.step - b.step);
      if (!pts.length) return;
      const d = pts.map(
        (p, i) => `${i === 0 ? "M" : "L"} ${x(p.step).toFixed(1)} ${y(p.val).toFixed(1)}`
      ).join(" ");
      svgEl.appendChild(el("path", {
        d, fill: "none", stroke: s.color, "stroke-width": s.width || 2.1,
        "stroke-linejoin": "round", "stroke-linecap": "round",
      }));
      pts.forEach((p, idx) => {
        const isLast = idx === pts.length - 1;
        const c = el("circle", {
          cx: x(p.step), cy: y(p.val), r: isLast ? 3.5 : 2.3, fill: s.color,
        });
        bindTip(c, `${s.label} · ${(opts.xPrefix || "step ")}${p.step}: ${p.val}`);
        svgEl.appendChild(c);
      });
    });
  }

  function renderTimeLineChart(svgEl, seriesList, opts) {
    if (!svgEl) return;
    svgEl.replaceChildren();
    const W = opts.width || 400, H = opts.height || 175;
    const pad = { l: opts.padLeft || 38, r: 14, t: 14, b: 22 };
    const cw = W - pad.l - pad.r, ch = H - pad.t - pad.b;
    const allPts = seriesList.flatMap(s => s.pts || []);
    if (!allPts.length) {
      svgEl.appendChild(el(
        "text",
        {
          x: W / 2, y: H / 2, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 11,
        },
        "No telemetry points yet"
      ));
      return;
    }
    const ws = allPts.map(p => p.wall);
    const ys = allPts.map(p => p.val);
    let wMin = Math.min(...ws), wMax = Math.max(...ws);
    if (wMin === wMax) wMax = wMin + 60;
    let yMin = opts.yMin !== undefined ? opts.yMin : Math.min(...ys) * 0.92;
    let yMax = opts.yMax !== undefined ? opts.yMax : Math.max(...ys) * 1.08;
    if (opts.refVal !== undefined) {
      yMax = Math.max(yMax, opts.refVal + 2);
      yMin = Math.min(yMin, opts.refVal - 2);
    }
    if (yMin === yMax) yMax = yMin + 1;

    const x = w => pad.l + ((w - wMin) / (wMax - wMin)) * cw;
    const y = v => pad.t + (1 - (v - yMin) / (yMax - yMin)) * ch;
    const unit = opts.yUnit || "";
    const withSec = !!opts.showSeconds;

    for (let i = 0; i <= 4; i++) {
      const tv = yMin + (i / 4) * (yMax - yMin);
      const yy = y(tv);
      svgEl.appendChild(el("line", {
        x1: pad.l, x2: pad.l + cw, y1: yy, y2: yy,
        stroke: "var(--border)", "stroke-width": 1,
      }));
      svgEl.appendChild(el(
        "text",
        {
          x: pad.l - 5, y: yy + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9.5,
          "font-family": "var(--font-mono)",
        },
        tv.toFixed(opts.yDec ?? 0) + unit
      ));
    }

    [wMin, (wMin + wMax) / 2, wMax].forEach(w => {
      svgEl.appendChild(el(
        "text",
        {
          x: x(w), y: H - 4, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 9.5,
          "font-family": "var(--font-mono)",
        },
        fmtClock(w, withSec)
      ));
    });

    if (opts.refVal !== undefined) {
      const ry = y(opts.refVal);
      const rCol = opts.refColor || "var(--danger)";
      svgEl.appendChild(el("line", {
        x1: pad.l, x2: pad.l + cw, y1: ry, y2: ry,
        stroke: rCol, "stroke-width": 1.2,
        "stroke-dasharray": "4 3", opacity: 0.85,
      }));
      if (opts.refLabel) {
        svgEl.appendChild(el(
          "text",
          {
            x: pad.l + cw - 2, y: ry - 4, "text-anchor": "end",
            fill: rCol, "font-size": 9, "font-weight": 600,
            "font-family": "var(--font-mono)",
          },
          opts.refLabel
        ));
      }
    }

    seriesList.forEach(s => {
      const pts = (s.pts || []).slice().sort((a, b) => a.wall - b.wall);
      if (!pts.length) return;
      const d = pts.map(
        (p, i) => `${i === 0 ? "M" : "L"} ${x(p.wall).toFixed(1)} ${y(p.val).toFixed(1)}`
      ).join(" ");
      svgEl.appendChild(el("path", {
        d, fill: "none", stroke: s.color, "stroke-width": s.width || 2.1,
        "stroke-linejoin": "round", "stroke-linecap": "round",
      }));
      const rDot = pts.length > 50 ? 1.8 : 2.3;
      const stride = pts.length > 90 ? Math.ceil(pts.length / 60) : 1;
      pts.forEach((p, idx) => {
        const isLast = idx === pts.length - 1;
        if (!isLast && idx % stride !== 0) return;
        const c = el("circle", {
          cx: x(p.wall), cy: y(p.val), r: isLast ? 3.5 : rDot, fill: s.color,
        });
        bindTip(c, `${s.label} · ${fmtClock(p.wall, withSec)}: ${p.val}${unit}`);
        svgEl.appendChild(c);
      });
    });
  }

  const v7Names = {
    convnext: "ConvNeXt V2 Large", dino_control: "DINOv2 control", dino_pairs: "DINOv2 ranking"
  };

  function v7Comparison(id) {
    const rows = Object.entries(v7Names).map(([key, title]) => {
      const name = id + "/" + key;
      const series = snap.runs[name] || {};
      const best = bestPt(series, "val/mae");
      const score = tag => best ? fmtPct(ptAtStep(series, tag, best.step)?.val) : "—";
      return `<tr><td>${title}</td><td>${esc(snap.v7.trials[name].status)}</td>
        <td class="num" data-label="Epoch">${best?.step ?? "—"}</td>
        <td class="num" data-label="MAE">${fmtNum(best?.val)}</td>
        <td class="num" data-label="Exact">${score("val/exact_acc")}</td>
        <td class="num" data-label="Within ±1">${score("val/within1_acc")}</td></tr>`;
    });
    return `<section class="card">
      <div class="chart-head"><h2 class="chart-title">V7 validation results</h2>
        <span class="chart-sub">${esc(id)} · ${fmtInt(snap.datasets.v7?.splits.val)} validation cards</span></div>
      <div class="run-table"><table class="tbl">
        <thead><tr><th>Model</th><th>Stage</th><th class="num">Best epoch</th>
          <th class="num">MAE</th><th class="num">Exact</th><th class="num">Within ±1</th></tr></thead>
        <tbody>${rows.join("")}</tbody></table></div>
      <p class="kpi-sub">Each row uses the epoch with the lowest mean absolute grade error.
        Validation runs at the end of each epoch. The test set stays reserved for final scoring.</p>
    </section>`;
  }

  function gpuRow(number, gpu) {
    const util = gpu.gpu_util;
    const present = Number.isFinite(util);
    const heat = gpu.sw_thermal_throttle || gpu.hw_thermal_throttle;
    const temp = Number.isFinite(gpu.temp_c) ? Math.round(gpu.temp_c) + "°C" : "—";
    return `<div class="gpu-row">
      <div class="chart-head"><strong>Spark ${number}</strong>
        <span class="gpu-reading">${present ? Math.round(util) + "%" : "Unavailable"}</span></div>
      <div class="gpu-meter"><i style="width:${present ? Math.min(100, Math.max(0, util)) : 0}%"></i></div>
      <div class="gpu-details"><span>${temp}</span><span>${fmtNum(gpu.power_w, 1)} W</span>
        <span>${fmtInt(gpu.clock_mhz)} MHz</span>${heat ? '<strong class="run-warn">Throttling</strong>' : ""}
      </div></div>`;
  }

  function v7Queue(id, stage) {
    const queue = snap.v7.queues[id];
    const stages = {...v7Names, evaluation: "Final evaluation"};
    return Object.entries(stages).map(([key, label], i) => {
      const status = key === "evaluation" ? queue.evaluation : snap.v7.trials[id + "/" + key].status;
      const current = (key === stage && status !== "Complete") || status === "Running";
      return `<li class="${current ? "current" : ""} ${status === "Complete" ? "done" : ""}">
        <span class="stage-num">${status === "Complete" ? "✓" : i + 1}</span>
        <div><strong>${label}</strong><div class="chart-sub">${esc(status)}</div></div></li>`;
    }).join("");
  }

  function v7Metric(label, value, description) {
    return `<div><div class="kpi-label">${label}</div><div class="kpi-val">${value}</div>
      <div class="kpi-sub">${description}</div></div>`;
  }

  function renderV7(root, name, options = "") {
    const [id, stage] = name.split("/");
    const series = snap.runs[name] || {};
    const {trials, epochs, steps_per_epoch: steps, batch} = snap.v7;
    const trial = trials[name];
    const active = name === snap.v7.focus;
    const loss = lastPt(series, "train/loss");
    const best = bestPt(series, "val/mae");
    const total = steps * epochs;
    const inEpoch = Math.max(0, trial.step - (trial.epoch - 1) * steps);
    const next = active ? trial.next_validation : null;
    const estimate = next && next > snap.updated_at
      ? new Date(1000 * next).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"}) : null;
    const split = snap.datasets.v7?.splits || {};
    const validation = best ? "Best at epoch " + best.step : active ? "After the first epoch" : "No validation logged";
    const missing = !snap.tensorboard_active_url
      ? "TensorBoard is unavailable. Training metrics will retry automatically."
      : (snap.warnings || []).some(w => w.startsWith("Unavailable metric: " + name + "/"))
        ? "Some training metrics are unavailable. The dashboard will retry automatically." : "";
    const delayed = ["No recent metrics", "Stopped", "History"].includes(trial.status);
    const tag = missing || delayed ? "quiet" : active ? "current" : "";
    const showTime = trial.last_event ? fmtClock(trial.last_event, true) : "pending";
    const stat = trial.status === "Complete" ? "All epochs validated"
      : active ? "After step " + fmtInt(trial.epoch * steps) : "No live estimate";
    const chart = (id, label) => `<svg id="${id}" viewBox="0 0 460 172" role="img" aria-label="${label}"></svg>`;
    const learningRate = key => lastPt(series, key)?.val.toExponential(2) ?? "—";
    const dataset = ["train", "val", "calibration", "test"].map((k, i) => {
      const label = ["Training", "Validation", "Calibration", "Test"][i];
      return `<div><span class="kpi-label">${label}</span><strong>${fmtInt(split[k])}</strong></div>`;
    }).join("");
    root.innerHTML = `
      ${options ? `<div class="status-row">
        <label for="run-sel">Training run</label><select class="sel" id="run-sel">${options}</select>
      </div>` : ""}
      <div class="run-stale">Snapshot updates are paused or delayed. Showing the last received training data.</div>
      ${missing ? `<div class="run-notice" role="status">${missing}</div>` : ""}
      <section class="card run-summary">
        <div class="chart-head"><div>
          <div class="run-id">${esc(id)} · ${esc(stage)}</div>
          <h1>${v7Names[stage]}</h1>
        </div><div class="run-state ${tag}"><span class="dot"></span>${esc(trial.status)}</div></div>
        <div class="run-caption"><strong>Epoch ${trial.epoch} of ${epochs}</strong>
          <span>${fmtInt(inEpoch)} / ${fmtInt(steps)} steps · ${fmtPct(inEpoch / steps)}</span></div>
        <progress max="${steps}" value="${inEpoch}" aria-label="Epoch progress"></progress>
        <div class="run-caption chart-sub">
          <span>Model progress · ${fmtInt(trial.step)} / ${fmtInt(total)} steps (${fmtPct(trial.step / total)})</span>
          <span>Last metric ${showTime}</span>
        </div>
        <div class="kpi-grid run-metrics">
          ${v7Metric("Training loss", fmtNum(loss?.val, 4),
            loss ? "At step " + fmtInt(loss.step) : "Waiting for a step")}
          ${v7Metric("Cards / second", fmtNum(trial.cards_per_second, 2), "Batch of " + batch + " across both GPUs")}
          ${v7Metric("Next validation", estimate ? "~" + estimate : "—", stat)}
          ${v7Metric("Best validation MAE", fmtNum(best?.val), validation)}
        </div>
      </section>
      <ol class="card run-queue" aria-label="Training queue">${v7Queue(id, stage)}</ol>
      <div class="${options ? "two-col" : "two-col-asym"}">
        <section class="card run-chart">
          <div class="chart-head"><h2 class="chart-title">Training loss</h2>
            <span class="chart-sub">Optimizer steps</span></div>
          ${chart("run-loss", "Training loss by optimizer step")}
        </section>
        ${options ? `<section class="card run-chart"><h2 class="chart-title">Learning rates</h2>
          <div class="legend"><span class="legend-item"><i class="swatch" style="background:var(--chart-1)"></i>
            Backbone ${learningRate("train/lr_backbone")}</span>
          <span class="legend-item"><i class="swatch" style="background:var(--chart-2)"></i>
            Head ${learningRate("train/lr_head")}</span></div>
          ${chart("run-lr", "Learning rates by optimizer step")}
        </section>` : `<section class="card run-hardware">
          <div class="chart-head"><h2 class="chart-title">GPU utilization</h2>
            <button class="btn" id="run-thermal">Live thermals →</button></div>
          <div id="v7-hardware"></div><div class="kpi-sub" id="ov-live-sub"></div></section>`}
      </div>
      ${options ? v7Comparison(id) : `<section class="card">
        <div class="chart-head"><h2 class="chart-title">V7 dataset · ${fmtInt(snap.datasets.v7?.total)} cards</h2>
          <button class="btn" id="run-details">Training details →</button></div>
        <div class="kpi-grid run-splits">${dataset}</div>
        <p class="kpi-sub">Free storage · Spark 1 ${fmtInt(snap.disk?.free_gb)} GiB
          · Spark 2 ${fmtInt(snap.spark2_disk?.free_gb)} GiB</p>
      </section>`}
      ${best ? `<div class="two-col">
        <section class="card"><div class="chart-title">Validation MAE by source</div>
          <div class="legend" id="run-source-key"></div>
          ${chart("run-source", "Validation error by epoch and card source")}</section>
        <section class="card"><div class="chart-title">Latest validation MAE by grade</div>
          <svg id="run-grade" viewBox="0 0 360 180" aria-label="Validation error by grade"></svg></section>
      </div><section class="card"><div class="chart-title">Latest validation MAE by sport</div>
        <div id="run-sports" class="sport-rows"></div></section>` : ""}
    `;
    const opts = {width: 460, height: 172, yDec: 2};
    renderMultiLineChart(document.getElementById("run-loss"), [
      {label: "Loss", color: "var(--chart-1)", pts: series["train/loss"] || []}
    ], opts);
    if (options) {
      bindRunSelector();
      renderMultiLineChart(document.getElementById("run-lr"), [
        {label: "Backbone", color: "var(--chart-1)", pts: series["train/lr_backbone"] || []},
        {label: "Head", color: "var(--chart-2)", pts: series["train/lr_head"] || []}
      ], {...opts, scientific: true, yMin: 0});
    } else {
      updateLiveTelemetryUI();
      document.getElementById("run-thermal").onclick = () => document.querySelector('[data-tab="thermals"]').click();
      document.getElementById("run-details").onclick = () => {
        selectedRun = "";
        localStorage.removeItem("spark_mon_run");
        document.querySelector('[data-tab="training"]').click();
      };
    }
    if (best) {
      const sources = Object.keys(series).filter(k => k.startsWith("val_source_mae/")).sort().map((k, i) => ({
        label: k.split("/")[1].toUpperCase().replace(/^HS$/, "H&S"), color: `var(--chart-${i % 5 + 1})`,
        pts: series[k]
      }));
      sources.push({label: "Overall", color: "var(--foreground)", pts: series["val/mae"]});
      document.getElementById("run-source-key").innerHTML = sources.map(s =>
        `<span class="legend-item"><i class="swatch" style="background:${s.color}"></i>${esc(s.label)}</span>`
      ).join("");
      renderMultiLineChart(document.getElementById("run-source"), sources, {...opts, xPrefix: "E", yMin: 0});
      renderSimpleGradeBars(document.getElementById("run-grade"), series, "val_grade_mae/psa_");
      renderSimpleSportBars(document.getElementById("run-sports"), series, "val_sport_mae/");
    }
  }

  function renderOverview(root) {
    const runs = snap.runs || {};
    const priName = snap.v7?.focus || primaryRunName(runs);
    if (snap.v7?.trials[priName]) return renderV7(root, priName);
    const priLabel = esc(priName || "No run");
    const v2 = runs[priName] || {};
    const v1 = runs.spark2_convnext_v2_ordinal || {};
    const ds = snap.datasets || {};
    const pool = ds.pool || {};
    const dsKey = priName.match(/(?:^|_)(v[0-9]+)(?:-|_|$)/)?.[1];
    const v2Splits = ds[dsKey]?.splits || {};

    const v2TestMae = lastPt(v2, "test/mae");
    const v2BestVal = bestPt(v2, "val/mae");
    const v2BestEp = v2BestVal ? v2BestVal.step : null;
    const v2BestInt = v2BestEp !== null ? ptAtStep(v2, "val/mae_int", v2BestEp) : null;
    const v2BestExact = v2BestEp !== null ? ptAtStep(v2, "val/exact_acc", v2BestEp) : null;
    const v2BestW1 = v2BestEp !== null ? ptAtStep(v2, "val/within1_acc", v2BestEp) : null;

    const v2TestInt = lastPt(v2, "test/mae_int");
    const v2TestExact = lastPt(v2, "test/exact_acc");
    const v2TestW1 = lastPt(v2, "test/within1_acc");

    const pct = lastPt(v2, "perf/progress_pct");
    const eta = lastPt(v2, "perf/eta_min");
    const epDur = v2["perf/epoch_duration_min"] || [];
    const lastEpDur = epDur.length ? epDur[epDur.length - 1] : null;
    const hsPt = lastPt(v2, "val_source_mae/hs");
    const ccPt = lastPt(v2, "val_source_mae/cc");
    const reaPt = lastPt(v2, "val_source_mae/rea");
    const fcPt = lastPt(v2, "val_source_mae/fc");
    const v2ValNow = lastPt(v2, "val/mae");

    const activeC = (snap.collectors || []).filter(c => c.status === "running").length;
    const doneC = (snap.collectors || []).filter(c => c.status === "complete").length;
    const s1gpu = snap.spark1_gpu || {};
    const s2gpu = snap.spark2_gpu || {};
    const tempSeries = buildGpuTempSeries(tempRange);
    const s1TempPts = tempSeries[0].pts || [];
    const s2TempPts = tempSeries[1].pts || [];
    const allTemps = [...s1TempPts, ...s2TempPts].map(p => p.val);
    const peak1 = s1TempPts.length ? Math.max(...s1TempPts.map(p => p.val)) : null;
    const peak2 = s2TempPts.length ? Math.max(...s2TempPts.map(p => p.val)) : null;
    const cur1 = s1gpu.temp_c ?? (s1TempPts.length ? s1TempPts[s1TempPts.length - 1].val : null);
    const cur2 = s2gpu.temp_c ?? (s2TempPts.length ? s2TempPts[s2TempPts.length - 1].val : null);
    const v2T = lastPt(v2, "val/temperature");
    const v1T = lastPt(v1, "val/temperature");

    const lastWall = Math.max(0, ...Object.values(v2).map(points => points.at(-1)?.wall || 0));
    const recent = Date.now() / 1000 - lastWall < 300;
    const pctLabel = (pct ? pct.val.toFixed(1) + "%" : "No progress estimate") + (recent ? "" : " · No recent events");
    const etaLabel = recent && eta ? " (~" + Math.round(eta.val) + "m ETA)" : "";
    const epCount = lastPt(v2, "val/mae")?.step ?? "—";
    const trainBadge = v2TestMae
      ? `<span class="badge"><span class="dot" style="background:var(--success)"></span>`
        + `${priLabel} DDP Training: ${epCount} Done (Test MAE ${fmtNum(v2TestMae.val, 3)})</span>`
      : `<span class="badge"><span class="dot pulse" style="background:var(--info)"></span>`
        + `${priLabel} DDP Training: ${pctLabel}${etaLabel}</span>`;

    const headlineMae = v2TestMae
      ? fmtNum(v2TestMae.val, 3)
      : (v2BestVal ? fmtNum(v2BestVal.val, 3) : "—");
    const headlineTitle = v2TestMae ? `${priLabel} Held-Out Test MAE` : `${priLabel} Best Val MAE`;
    const headlineSub = v2TestMae
      ? `Int ${fmtNum(v2TestInt && v2TestInt.val, 3)} · `
        + `${fmtPct(v2TestW1 && v2TestW1.val)} ±1 · ${fmtPct(v2TestExact && v2TestExact.val)} exact`
      : `Int ${fmtNum(v2BestInt && v2BestInt.val, 3)} · `
        + `${fmtPct(v2BestW1 && v2BestW1.val)} ±1 · ${fmtPct(v2BestExact && v2BestExact.val)} exact`;
    const splitN = v2TestMae ? v2Splits.test : v2Splits.val;
    const headlinePill = v2TestMae
      ? `n=${fmtInt(splitN)} · Test`
      : `n=${fmtInt(splitN)} · Ep ${v2BestEp ?? "—"}`;
    const disk = snap.disk || {};
    const s2disk = snap.spark2_disk || {};
    const diskPill = s2disk.free_gb
      ? `S1 ${fmtNum(disk.free_gb, 0)}G · S2 ${fmtNum(s2disk.free_gb, 0)}G free`
      : `${fmtNum(disk.free_gb, 0)} GB free (${fmtNum(disk.used_pct, 0)}%)`;

    root.innerHTML = `
      <div class="status-row">
        <div class="badges">
          ${trainBadge}
          <span class="badge"><span class="dot" style="background:var(--success)"></span>`
          + `Collectors: ${doneC} Done · ${activeC} Active</span>
        </div>
        <span>Snapshot: <strong>${esc(snap.updated_iso || "")}</strong> · Dual-Spark</span>
      </div>
      <div class="kpi-grid">
        <div class="card">
          <div class="kpi-label">${headlineTitle}</div>
          <div class="kpi-val">${headlineMae}</div>
          <div class="kpi-sub">${headlineSub}</div>
          <span class="kpi-pill">${headlinePill}</span>
        </div>
        <div class="card">
          <div class="kpi-label">Clean H&amp;S MAE</div>
          <div class="kpi-val">${hsPt ? fmtNum(hsPt.val, 3) : "—"}</div>
          <div class="kpi-sub">All PSA 1–10 · CC: ${ccPt ? fmtNum(ccPt.val, 2) : "—"}`
          + ` · FC: ${fcPt ? fmtNum(fcPt.val, 2) : "—"}</div>
          <span class="kpi-pill warn">Watch source shortcut</span>
        </div>
        <div class="card">
          <div class="kpi-label">2-Spark DDP Speed</div>
          <div class="kpi-val">${lastEpDur ? lastEpDur.val.toFixed(1) + "m" : "—"}</div>
          <div class="kpi-sub">Per epoch (was ~52.6m on 1 GPU)</div>
          <span class="kpi-pill info">`
          + `S1 ${s1gpu.gpu_util ?? "—"}% / S2 ${s2gpu.gpu_util ?? "—"}% GPU</span>
        </div>
        <div class="card">
          <div class="kpi-label">Raw Cards Saved</div>
          <div class="kpi-val">${((pool.total_new_raw || 0) / 1000).toFixed(1)}k</div>
          <div class="kpi-sub">${((pool.total_dual_with_v1 || 0) / 1000).toFixed(1)}k dual-sided w/ v1</div>
          <span class="kpi-pill">${diskPill}</span>
        </div>
      </div>

      <div class="card">
        <div class="chart-head">
          <div>
            <div class="chart-title">Live Dual-Spark Telemetry (2s Stream)</div>
            <div class="chart-sub" id="ov-live-sub">Connecting to 2s telemetry stream...</div>
          </div>
          <button class="btn" id="btn-open-thermals">Live Charts →</button>
        </div>
        <div class="live-strip" id="ov-live-strip"></div>
      </div>

      <div class="two-col-asym">
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">${priLabel} Val MAE by Data Source &amp; Overall</div>
            <div class="chart-sub">Lower is better</div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--foreground)"></span>`
            + `Overall (${v2ValNow ? fmtNum(v2ValNow.val, 3) : "—"})</span>
            <span class="legend-item"><span class="swatch" style="background:var(--chart-4)"></span>`
            + `CC (${ccPt ? fmtNum(ccPt.val, 2) : "—"})</span>
            <span class="legend-item"><span class="swatch" style="background:var(--success)"></span>`
            + `H&amp;S (${hsPt ? fmtNum(hsPt.val, 2) : "—"})</span>
            <span class="legend-item"><span class="swatch" style="background:var(--chart-1)"></span>`
            + `REA (${reaPt ? fmtNum(reaPt.val, 2) : "—"})</span>
            <span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>`
            + `FC (${fcPt ? fmtNum(fcPt.val, 2) : "—"})</span>
          </div>
          <svg id="ov-src-svg" viewBox="0 0 420 182" style="height:182px;"></svg>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Epoch Time (DDP Kick-In)</div>
            <div class="chart-sub">Minutes / epoch</div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch-box" style="background:var(--chart-4)"></span>`
            + `1 Spark (E1–3)</span>
            <span class="legend-item"><span class="swatch-box" style="background:var(--chart-1)"></span>`
            + `2-Spark DDP (E4+)</span>
          </div>
          <svg id="ov-perf-svg" viewBox="0 0 260 150" style="height:150px;"></svg>
          <div class="thermals">
            <span>Spark #1: ${s1gpu.gpu_util ?? "—"}% · ${s1gpu.temp_c ?? "—"}°C`
            + ` · ${s1gpu.power_w ? s1gpu.power_w.toFixed(0) + "W" : "—"}</span>
            <span>Spark #2: ${s2gpu.gpu_util ?? "—"}% · ${s2gpu.temp_c ?? "—"}°C`
            + ` · ${s2gpu.power_w ? s2gpu.power_w.toFixed(0) + "W" : "—"}</span>
          </div>
        </div>
      </div>

      <div class="two-col-asym">
        <div class="card">
          <div class="chart-head">
            <div>
              <div class="chart-title">Dual-Spark GPU Temperature (°C)</div>
              <div class="chart-sub">`
              + `S1: ${cur1 ?? "—"}°C (peak ${peak1 ?? "—"}°C) · `
              + `S2: ${cur2 ?? "—"}°C (peak ${peak2 ?? "—"}°C)</div>
            </div>
            <div class="tabs">
              <button class="tab-btn ${tempRange === "ddp" ? "active" : ""}" id="temp-ddp">DDP</button>
              <button class="tab-btn ${tempRange === "full" ? "active" : ""}" id="temp-full">12h Full</button>
            </div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>`
            + `Spark #1 (°C)</span>
            <span class="legend-item"><span class="swatch" style="background:var(--info)"></span>`
            + `Spark #2 (°C)</span>
            <span class="legend-item"><span class="swatch" style="background:var(--danger)"></span>`
            + `85°C watch</span>
          </div>
          <svg id="ov-temp-svg" viewBox="0 0 420 175" style="height:175px;"></svg>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Calibration Temperature (T)</div>
            <div class="chart-sub">`
            + `${priLabel} ${v2T ? "E" + v2T.step + ": T=" + v2T.val : "—"} · `
            + `v1: T=${v1T ? v1T.val : "—"}</div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--chart-1)"></span>`
            + `${priLabel} Multi-Source</span>
            <span class="legend-item"><span class="swatch" style="background:var(--chart-4)"></span>`
            + `v1 ConvNeXt</span>
          </div>
          <svg id="ov-calt-svg" viewBox="0 0 260 175" style="height:175px;"></svg>
        </div>
      </div>

      <div class="card">
        <div class="chart-head">
          <div>
            <div class="chart-title">Combined PSA 1–10 Pool: v1 Baseline vs. Live Collectors</div>
            <div class="chart-sub" id="pool-sub"></div>
          </div>
          <div class="tabs">
            <button class="tab-btn ${poolMode === "dual" ? "active" : ""}" id="pool-dual">Front+Back Sources</button>
            <button class="tab-btn ${poolMode === "all" ? "active" : ""}" id="pool-all">All Raw (incl. CS)</button>
          </div>
        </div>
        <div class="legend">
          <span class="legend-item"><span class="swatch-box" style="background:var(--chart-4)"></span>`
          + `v1 Collector Crypt (${fmtInt(pool.total_v1)})</span>
          <span class="legend-item"><span class="swatch-box" style="background:var(--chart-1)"></span>`
          + `+ New Collectors</span>
        </div>
        <svg id="ov-pool-svg" viewBox="0 0 700 212" style="height:212px;"></svg>
      </div>

      <div class="card">
        <div class="chart-head">
          <div class="chart-title">Data Collectors (${fmtInt(pool.total_new_raw)} New Cards)</div>
          <div class="chart-sub">`
          + `Built datasets: v2 ${fmtInt((ds.v2 || {}).total)}`
          + `${(ds.v3 || {}).total ? ` · v3 ${fmtInt(ds.v3.total)}` : ""} cards</div>
        </div>
        <div class="src-grid" id="ov-collectors"></div>
      </div>
    `;

    document.getElementById("btn-open-thermals").addEventListener("click", () => {
      activeTab = "thermals";
      localStorage.setItem("spark_mon_tab", activeTab);
      document.querySelectorAll("#nav-tabs .tab-btn").forEach(
        b => b.classList.toggle("active", b.dataset.tab === activeTab)
      );
      render();
    });
    updateLiveTelemetryUI();

    const v1BestVal = bestPt(v1, "val/mae");
    renderMultiLineChart(
      document.getElementById("ov-src-svg"),
      [
        { label: "CC", color: "var(--chart-4)", width: 1.9, pts: v2["val_source_mae/cc"] || [] },
        { label: "H&S", color: "var(--success)", width: 2.1, pts: v2["val_source_mae/hs"] || [] },
        { label: "REA", color: "var(--chart-1)", width: 1.9, pts: v2["val_source_mae/rea"] || [] },
        { label: "FC", color: "var(--warning)", width: 1.9, pts: v2["val_source_mae/fc"] || [] },
        { label: "Overall", color: "var(--foreground)", width: 2.6, pts: v2["val/mae"] || [] },
      ],
      {
        width: 420,
        height: 182,
        yMin: 0,
        xPrefix: "E",
        refVal: v1BestVal ? v1BestVal.val : undefined,
        refLabel: v1BestVal ? `v1 best ${v1BestVal.val.toFixed(3)}` : undefined,
      }
    );

    renderEpochBars(document.getElementById("ov-perf-svg"), epDur);
    renderTimeLineChart(
      document.getElementById("ov-temp-svg"),
      tempSeries,
      {
        width: 420,
        height: 175,
        yMin: 40,
        yMax: Math.max(92, (allTemps.length ? Math.max(...allTemps) : 88) + 4),
        yUnit: "°C",
        yDec: 0,
        refVal: 85,
        refLabel: "85°C watch",
        refColor: "var(--danger)",
      }
    );
    renderMultiLineChart(
      document.getElementById("ov-calt-svg"),
      [
        { label: priLabel + " T", color: "var(--chart-1)", width: 2.2, pts: v2["val/temperature"] || [] },
        { label: "v1 T", color: "var(--chart-4)", width: 1.9, pts: v1["val/temperature"] || [] },
      ],
      {
        width: 260,
        height: 175,
        yMin: 0.8,
        xPrefix: "E",
        yDec: 1,
        refVal: 1.0,
        refLabel: "T=1.0 uncal",
      }
    );
    renderPoolChart(pool);
    renderCollectorSummaryCards(document.getElementById("ov-collectors"), snap.collectors || []);

    document.getElementById("temp-ddp").addEventListener("click", () => {
      tempRange = "ddp";
      localStorage.setItem("spark_mon_temp_range", "ddp");
      render();
    });
    document.getElementById("temp-full").addEventListener("click", () => {
      tempRange = "full";
      localStorage.setItem("spark_mon_temp_range", "full");
      render();
    });

    document.getElementById("pool-dual").addEventListener("click", () => {
      poolMode = "dual";
      localStorage.setItem("spark_mon_pool", "dual");
      render();
    });
    document.getElementById("pool-all").addEventListener("click", () => {
      poolMode = "all";
      localStorage.setItem("spark_mon_pool", "all");
      render();
    });
  }

  function renderEpochBars(svg, epDur) {
    if (!epDur || !epDur.length) {
      svg.appendChild(el(
        "text",
        {
          x: 130, y: 75, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 11,
        },
        "No epoch timings yet"
      ));
      return;
    }
    const pad = { l: 28, r: 8, t: 16, b: 20 };
    const W = 260 - pad.l - pad.r, H = 150 - pad.t - pad.b;
    const yMax = Math.max(60, Math.ceil(Math.max(...epDur.map(p => p.val)) / 10) * 10);
    const y = v => pad.t + (1 - v / yMax) * H;
    const step = W / epDur.length;
    [0, Math.round(yMax / 2), yMax].forEach(t => {
      svg.appendChild(el("line", {
        x1: pad.l, x2: pad.l + W, y1: y(t), y2: y(t),
        stroke: "var(--border)", "stroke-width": 1,
      }));
      svg.appendChild(el(
        "text",
        {
          x: pad.l - 5, y: y(t) + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9,
          "font-family": "var(--font-mono)",
        },
        t + "m"
      ));
    });
    const bw = Math.max(8, Math.min(20, step * 0.68));
    epDur.forEach((p, i) => {
      const cx = pad.l + i * step + step / 2;
      const h = Math.max(2, y(0) - y(p.val));
      const r = el("rect", {
        x: cx - bw / 2, y: y(p.val), width: bw, height: h, rx: 3,
        fill: p.step >= 4 ? "var(--chart-1)" : "var(--chart-4)",
      });
      bindTip(r, `Epoch ${p.step}: ${p.val.toFixed(1)} min (${p.step >= 4 ? "2-Spark DDP" : "1 Spark"})`);
      svg.appendChild(r);
      svg.appendChild(el(
        "text",
        {
          x: cx, y: y(p.val) - 4, "text-anchor": "middle",
          fill: "var(--foreground)", "font-size": 8.5, "font-weight": 650,
          "font-family": "var(--font-mono)",
        },
        Math.round(p.val)
      ));
      svg.appendChild(el(
        "text",
        {
          x: cx, y: 144, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 8.5,
          "font-family": "var(--font-mono)",
        },
        "E" + p.step
      ));
    });
  }

  function renderPoolChart(pool) {
    const svg = document.getElementById("ov-pool-svg");
    const grades = pool.grades || [];
    const v1Map = pool.v1_whole || {};
    const nwMap = (poolMode === "all" ? pool.new_all_whole : pool.new_dual_whole) || {};
    const rows = grades.map(
      g => ({ g, v1: v1Map[g] || 0, nw: nwMap[g] || 0, tot: (v1Map[g] || 0) + (nwMap[g] || 0) })
    );
    const grandTotal = rows.reduce((acc, r) => acc + r.tot, 0);
    const lowTotal = rows.slice(0, 5).reduce((acc, r) => acc + r.tot, 0);
    const halfEntries = Object.entries(pool.half_grades || {})
      .map(([k, v]) => `PSA ${k}: ${fmtInt(v)}`)
      .join(" · ");
    document.getElementById("pool-sub").textContent =
      `${fmtInt(grandTotal)} whole-grade cards (PSA 1–5: ${fmtInt(lowTotal)}, was 251)`
      + (halfEntries ? ` · + ${halfEntries}` : "");

    const pad = { l: 40, r: 10, t: 24, b: 32 };
    const W = 700 - pad.l - pad.r, H = 212 - pad.t - pad.b;
    const maxTot = Math.max(1000, ...rows.map(r => r.tot));
    const yMax = Math.ceil(maxTot / 1000) * 1000;
    const y = v => pad.t + (1 - v / yMax) * H;
    const step = W / Math.max(1, rows.length);

    for (let i = 0; i <= 4; i++) {
      const tick = (yMax * i) / 4;
      svg.appendChild(el("line", {
        x1: pad.l, x2: pad.l + W, y1: y(tick), y2: y(tick),
        stroke: "var(--border)", "stroke-width": 1,
      }));
      svg.appendChild(el(
        "text",
        {
          x: pad.l - 6, y: y(tick) + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9.5,
          "font-family": "var(--font-mono)",
        },
        tick === 0 ? "0" : (tick / 1000).toFixed(1) + "k"
      ));
    }

    const bw = 38;
    rows.forEach((d, i) => {
      const cx = pad.l + i * step + step / 2;
      const hV1 = Math.max(d.v1 > 0 ? 2 : 0, y(0) - y(d.v1));
      const hNw = Math.max(0, y(d.v1) - y(d.tot));
      const r1 = el("rect", {
        x: cx - bw / 2, y: y(0) - hV1, width: bw, height: hV1, rx: 2, fill: "var(--chart-4)",
      });
      const r2 = el("rect", {
        x: cx - bw / 2, y: y(d.tot), width: bw, height: hNw, rx: 3, fill: "var(--chart-1)",
      });
      const lbl = `PSA ${d.g}: ${fmtInt(d.tot)} total (v1: ${fmtInt(d.v1)} + new: ${fmtInt(d.nw)})`;
      bindTip(r1, lbl);
      bindTip(r2, lbl);
      svg.appendChild(r1);
      svg.appendChild(r2);
      svg.appendChild(el(
        "text",
        {
          x: cx, y: y(d.tot) - 5, "text-anchor": "middle",
          fill: "var(--foreground)", "font-size": 9.5, "font-weight": 700,
          "font-family": "var(--font-mono)",
        },
        fmtInt(d.tot)
      ));
      svg.appendChild(el(
        "text",
        {
          x: cx, y: 196, "text-anchor": "middle",
          fill: "var(--foreground)", "font-size": 10.5, "font-weight": 600,
          "font-family": "var(--font-mono)",
        },
        "PSA " + d.g
      ));
      svg.appendChild(el(
        "text",
        {
          x: cx, y: 208, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 8.8,
          "font-family": "var(--font-mono)",
        },
        "was " + d.v1
      ));
    });
  }

  function statusTagHtml(status) {
    if (status === "running") return '<span class="live">● LIVE</span>';
    if (status === "complete") return '<span class="ok">✓ DONE</span>';
    if (status === "error") return '<span class="err">✕ ERROR</span>';
    return '<span class="warn-txt">■ STOPPED</span>';
  }

  function renderCollectorSummaryCards(container, list) {
    container.innerHTML = list.map(c => {
      const backPct = c.total > 0 ? Math.round((c.with_back / c.total) * 100) : 0;
      const si = c.status_info || {};
      const fcLine = c.key === "fanatics_collect" && si.api_requests !== undefined
        ? `<span class="ok">${si.api_refused ?? 0} refused / ${fmtInt(si.api_requests)} reqs</span>`
          + `<span>${esc(si.images_size || "")}</span>`
        : "";
      const backTxt = c.dual_expected
        ? `${fmtInt(c.with_back)} backs (${backPct}%)`
        : "Front-only (0 backs)";
      return `
        <div class="src-item">
          <div class="src-top">
            <span class="src-name">${esc(c.name)}</span>
            <span class="src-count">${fmtInt(c.total)} ${statusTagHtml(c.status)}</span>
          </div>
          <div class="src-meta">
            <span>${backTxt}</span>
            ${fcLine}
            <span>${esc(c.progress)}</span>
          </div>
        </div>
      `;
    }).join("");
  }

  function bindRunSelector() {
    document.getElementById("run-sel").addEventListener("change", e => {
      selectedRun = e.target.value;
      localStorage.setItem("spark_mon_run", selectedRun);
      render();
    });
  }

  function renderTraining(root) {
    const runs = snap.runs || {};
    const active = snap.v7?.focus;
    const runNames = Object.keys(runs).sort((a, b) => b.localeCompare(a));
    if (active && !runNames.includes(active)) runNames.unshift(active);
    if (!runNames.length) {
      root.innerHTML = '<div class="card empty">No TensorBoard runs detected yet.</div>';
      return;
    }
    const displayedRun = chosenRun(runs, active);
    const runOpts = '<option value="">Follow latest run</option>' + runNames.map(
      r => `<option value="${esc(r)}" ${r === selectedRun ? "selected" : ""}>${esc(r)}</option>`
    ).join("");
    if (snap.v7?.trials[displayedRun]) return renderV7(root, displayedRun, runOpts);
    const run = runs[displayedRun] || {};
    const pct = lastPt(run, "perf/progress_pct");
    const eta = lastPt(run, "perf/eta_min");
    const spm = lastPt(run, "perf/steps_per_min");
    const testBrier = lastPt(run, "test/brier_psa6_10");
    const hasCal = Boolean(
      (run["val/brier_psa6_10"] || []).length || (run["val/temperature"] || []).length
    );

    const progressHtml = pct ? `
      <div class="card">
        <div class="chart-head">
          <div class="chart-title">Run Progress: ${esc(displayedRun)}</div>
          <div class="chart-sub">${pct.val.toFixed(1)}% · `
          + `${spm ? spm.val.toFixed(1) + " steps/min" : ""}`
          + `${eta ? " · ETA " + Math.round(eta.val) + "m" : ""}</div>
        </div>
        <div class="progress-wrap">
          <div class="progress-fill" style="width:${Math.min(100, pct.val).toFixed(1)}%"></div>
        </div>
      </div>` : "";

    const calTitle = hasCal ? "Loss, Brier &amp; Calibration" : "Train Loss &amp; Learning Rate";
    const calSub = testBrier ? "Calibrated Test Brier: " + fmtNum(testBrier.val, 3) : "Live curve";
    const calLegend = hasCal
      ? '<span class="legend-item"><span class="swatch" style="background:var(--danger)"></span>'
        + 'Raw Val Brier</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--info)"></span>'
        + 'Temp T/5</span>'
      : "";
    const hasDualGpu = Boolean(
      (run["gpu_spark1/temp_c"] || []).length || (run["gpu_spark2/temp_c"] || []).length
    );
    const pwrLegend = hasDualGpu
      ? '<span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>'
        + 'Spark #1 W</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--info)"></span>'
        + 'Spark #2 W</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--chart-1)"></span>'
        + 'Mean Util %</span>'
      : '<span class="legend-item"><span class="swatch" style="background:var(--success)"></span>'
        + 'Power W</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--chart-1)"></span>'
        + 'Util %</span>';
    const tempLegend = hasDualGpu
      ? '<span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>'
        + 'Spark #1 (°C)</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--info)"></span>'
        + 'Spark #2 (°C)</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--danger)"></span>'
        + '85°C watch</span>'
      : '<span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>'
        + 'GPU Temp (°C)</span>'
        + '<span class="legend-item"><span class="swatch" style="background:var(--danger)"></span>'
        + '85°C watch</span>';

    root.innerHTML = `
      <div class="status-row">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span style="font-weight:600;color:var(--foreground)">Select Run:</span>
          <select class="sel" id="run-sel">${runOpts}</select>
        </div>
        <span>${Object.keys(run).length} scalar series loaded</span>
      </div>
      ${progressHtml}
      <div class="two-col">
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Validation MAE &amp; Accuracy</div>
            <div class="chart-sub">MAE lower is better · Acc higher is better</div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--chart-1)"></span>Val MAE</span>
            <span class="legend-item"><span class="swatch" style="background:var(--success)"></span>Within ±1</span>
            <span class="legend-item"><span class="swatch" style="background:var(--chart-4)"></span>Exact Match</span>
          </div>
          <svg id="tr-mae-svg" viewBox="0 0 360 180" style="height:180px;"></svg>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">${calTitle}</div>
            <div class="chart-sub">${calSub}</div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--chart-3)"></span>Train Loss</span>
            ${calLegend}
          </div>
          <svg id="tr-loss-svg" viewBox="0 0 360 180" style="height:180px;"></svg>
        </div>
      </div>

      <div class="two-col">
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Per-Grade MAE (PSA 1–10)</div>
            <div class="chart-sub" id="tr-grade-sub"></div>
          </div>
          <svg id="tr-grade-svg" viewBox="0 0 360 180" style="height:180px;"></svg>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Per-Sport MAE</div>
            <div class="chart-sub" id="tr-sport-sub"></div>
          </div>
          <div id="tr-sport-bars" class="sport-rows"></div>
        </div>
      </div>

      <div class="two-col">
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">GPU Temperature (°C)</div>
            <div class="chart-sub" id="tr-temp-sub">Live &amp; peak thermals</div>
          </div>
          <div class="legend">${tempLegend}</div>
          <svg id="tr-temp-svg" viewBox="0 0 360 165" style="height:165px;"></svg>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">GPU Power (W) &amp; Utilization (%)</div>
            <div class="chart-sub">Clock-aligned hardware load</div>
          </div>
          <div class="legend">${pwrLegend}</div>
          <svg id="tr-pwr-svg" viewBox="0 0 360 165" style="height:165px;"></svg>
        </div>
      </div>
    `;

    bindRunSelector();

    const testMae = lastPt(run, "test/mae");
    renderMultiLineChart(
      document.getElementById("tr-mae-svg"),
      [
        { label: "Val MAE", color: "var(--chart-1)", pts: run["val/mae"] || [] },
        { label: "Within ±1", color: "var(--success)", pts: run["val/within1_acc"] || [] },
        { label: "Exact Acc", color: "var(--chart-4)", pts: run["val/exact_acc"] || [] },
      ],
      {
        width: 360, height: 180, yMin: 0,
        refVal: testMae ? testMae.val : undefined,
        refLabel: testMae ? `Test MAE ${testMae.val.toFixed(3)}` : undefined,
      }
    );

    const lossPts = (run["train/loss_epoch"] && run["train/loss_epoch"].length)
      ? run["train/loss_epoch"]
      : (run["train/loss"] || []);
    const calSeries = [{ label: "Train Loss", color: "var(--chart-3)", pts: lossPts }];
    if ((run["val/brier_psa6_10"] || []).length) {
      calSeries.push({ label: "Raw Val Brier", color: "var(--danger)", pts: run["val/brier_psa6_10"] });
    }
    if ((run["val/temperature"] || []).length) {
      calSeries.push({
        label: "Temp T/5",
        color: "var(--info)",
        pts: run["val/temperature"].map(p => ({ step: p.step, val: Number((p.val / 5).toFixed(4)) })),
      });
    }
    renderMultiLineChart(
      document.getElementById("tr-loss-svg"),
      calSeries,
      {
        width: 360, height: 180, yMin: 0,
        refVal: testBrier ? testBrier.val : undefined,
        refLabel: testBrier ? `Cal. Test Brier ${testBrier.val.toFixed(3)}` : undefined,
      }
    );

    const useTest = Object.keys(run).some(k => k.startsWith("test_grade_mae/"));
    const gradePrefix = useTest ? "test_grade_mae/psa_" : "val_grade_mae/psa_";
    document.getElementById("tr-grade-sub").textContent =
      useTest ? "Held-out test split" : "Latest validation epoch";
    renderSimpleGradeBars(document.getElementById("tr-grade-svg"), run, gradePrefix);

    const hasTestSp = Object.keys(run).some(k => k.startsWith("test_sport_mae/"));
    const sportPrefix = hasTestSp ? "test_sport_mae/" : "val_sport_mae/";
    document.getElementById("tr-sport-sub").textContent =
      hasTestSp ? "Held-out test split" : "Latest validation epoch";
    renderSimpleSportBars(document.getElementById("tr-sport-bars"), run, sportPrefix);

    const isV2Live = displayedRun === primaryRunName(runs);
    const tempSeries = hasDualGpu
      ? [
          {
            label: "Spark #1",
            color: "var(--warning)",
            pts: isV2Live
              ? mergeHistoryPts(run["gpu_spark1/temp_c"] || [], "s1_temp")
              : toWallPts(run["gpu_spark1/temp_c"] || []),
          },
          {
            label: "Spark #2",
            color: "var(--info)",
            pts: isV2Live
              ? mergeHistoryPts(run["gpu_spark2/temp_c"] || [], "s2_temp")
              : toWallPts(run["gpu_spark2/temp_c"] || []),
          },
        ]
      : [{ label: "GPU Temp", color: "var(--warning)", pts: toWallPts(run["gpu/temp_c"] || []) }];

    const trTemps = tempSeries.flatMap(s => (s.pts || []).map(p => p.val));
    const tSubParts = tempSeries
      .map(s => {
        if (!s.pts || !s.pts.length) return null;
        const cur = s.pts[s.pts.length - 1].val;
        const pk = Math.max(...s.pts.map(p => p.val));
        return `${s.label}: ${cur}°C (peak ${pk}°C)`;
      })
      .filter(Boolean);
    document.getElementById("tr-temp-sub").textContent =
      tSubParts.length ? tSubParts.join(" · ") : "Live & peak thermals";

    renderTimeLineChart(
      document.getElementById("tr-temp-svg"),
      tempSeries,
      {
        width: 360,
        height: 165,
        yMin: 40,
        yMax: Math.max(92, (trTemps.length ? Math.max(...trTemps) : 88) + 4),
        yUnit: "°C",
        yDec: 0,
        refVal: 85,
        refLabel: "85°C watch",
        refColor: "var(--danger)",
      }
    );

    const pwrSeries = hasDualGpu
      ? [
          {
            label: "Spark #1 W",
            color: "var(--warning)",
            pts: isV2Live
              ? mergeHistoryPts(run["gpu_spark1/power_w"] || [], "s1_power")
              : toWallPts(run["gpu_spark1/power_w"] || []),
          },
          {
            label: "Spark #2 W",
            color: "var(--info)",
            pts: isV2Live
              ? mergeHistoryPts(run["gpu_spark2/power_w"] || [], "s2_power")
              : toWallPts(run["gpu_spark2/power_w"] || []),
          },
          {
            label: "Mean Util %",
            color: "var(--chart-1)",
            pts: toWallPts(run["gpu_cluster/mean_utilization_pct"] || run["gpu/utilization_pct"] || []),
          },
        ]
      : [
          { label: "Power W", color: "var(--success)", pts: toWallPts(run["gpu/power_w"] || []) },
          { label: "Util %", color: "var(--chart-1)", pts: toWallPts(run["gpu/utilization_pct"] || []) },
        ];
    renderTimeLineChart(
      document.getElementById("tr-pwr-svg"),
      pwrSeries,
      { width: 360, height: 165, yMin: 0, yDec: 0 }
    );
  }

  function renderSimpleGradeBars(svg, run, prefix) {
    const pad = { l: 28, r: 8, t: 14, b: 22 };
    const W = 360 - pad.l - pad.r, H = 180 - pad.t - pad.b;
    const vals = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"].map(g => {
      const p = lastPt(run, prefix + g);
      return { g, val: p ? p.val : null };
    });
    const nums = vals.filter(v => v.val !== null).map(v => v.val);
    if (!nums.length) {
      svg.appendChild(el(
        "text",
        {
          x: 180, y: 90, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 11,
        },
        "No per-grade breakdown yet"
      ));
      return;
    }
    const yMax = Math.max(1.5, Math.ceil(Math.max(...nums) * 1.15));
    const y = v => pad.t + (1 - v / yMax) * H;
    const step = W / vals.length;
    [0, 1, 2, 3].filter(t => t <= yMax).forEach(t => {
      svg.appendChild(el("line", {
        x1: pad.l, x2: pad.l + W, y1: y(t), y2: y(t), stroke: "var(--border)", "stroke-width": 1,
      }));
      svg.appendChild(el(
        "text",
        {
          x: pad.l - 5, y: y(t) + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9, "font-family": "var(--font-mono)",
        },
        t
      ));
    });
    const bw = 20;
    vals.forEach((d, i) => {
      const cx = pad.l + i * step + step / 2;
      if (d.val !== null) {
        const h = Math.max(2, y(0) - y(d.val));
        const r = el("rect", {
          x: cx - bw / 2, y: y(d.val), width: bw, height: h, rx: 3, fill: "var(--chart-1)",
        });
        bindTip(r, `PSA ${d.g} MAE: ${d.val.toFixed(3)}`);
        svg.appendChild(r);
        svg.appendChild(el(
          "text",
          {
            x: cx, y: y(d.val) - 4, "text-anchor": "middle",
            fill: "var(--foreground)", "font-size": 8.5, "font-weight": 650,
            "font-family": "var(--font-mono)",
          },
          d.val.toFixed(2)
        ));
      }
      svg.appendChild(el(
        "text",
        {
          x: cx, y: 174, "text-anchor": "middle",
          fill: "var(--muted-foreground)", "font-size": 9.5, "font-family": "var(--font-mono)",
        },
        d.g
      ));
    });
  }

  function renderSimpleSportBars(wrap, run, prefix) {
    const items = Object.keys(run)
      .filter(k => k.startsWith(prefix))
      .map(k => ({ name: k.slice(prefix.length).replace(/_/g, " "), val: (lastPt(run, k) || {}).val }))
      .filter(x => x.val !== undefined)
      .sort((a, b) => a.val - b.val);
    if (!items.length) {
      wrap.innerHTML = '<div class="chart-sub">No per-sport breakdown yet</div>';
      return;
    }
    const maxV = Math.max(1.5, ...items.map(i => i.val));
    wrap.innerHTML = items.map(s => `
      <div class="sport-row">
        <div class="sport-name">${esc(s.name)}</div>
        <div class="bar-track">
          <div class="bar-fill" style="width:${(s.val / maxV * 100).toFixed(1)}%;background:var(--chart-2)"></div>
        </div>
        <div class="sport-nums">${s.val.toFixed(3)}</div>
      </div>
    `).join("");
  }

  function renderH2H(root) {
    const runs = snap.runs || {};
    const active = snap.v7?.focus || primaryRunName(runs);
    const qw = runs.spark1_qwen25vl_lora || {};
    const v1 = runs.spark2_convnext_v2_ordinal || {};
    const v2 = runs.spark2_convnext_v2_multisource || {};
    const v3 = runs.spark2_convnext_v3_multisource || null;

    const v2Test = Boolean(lastPt(v2, "test/mae"));
    const v2Best = bestPt(v2, "val/mae");
    const v2Step = v2Test ? lastPt(v2, "test/mae").step : (v2Best ? v2Best.step : null);
    const hasStep = v2Step !== null;

    const v3Test = v3 ? Boolean(lastPt(v3, "test/mae")) : false;
    const v3Best = v3 ? bestPt(v3, "val/mae") : null;
    const v3Step = v3Test ? lastPt(v3, "test/mae").step : (v3Best ? v3Best.step : null);

    const rows = [
      {
        name: "Zero-Shot Qwen2.5-VL-7B",
        split: "Val (n=150)",
        mae: (ptAtStep(qw, "val/mae", 0) || {}).val,
        exact: (ptAtStep(qw, "val/exact_acc", 0) || {}).val,
        within1: (ptAtStep(qw, "val/within1_acc", 0) || {}).val,
        brier: null,
      },
      {
        name: "Spark #1 Qwen2.5-VL-7B LoRA",
        split: "Test (n=277)",
        mae: (lastPt(qw, "test/mae") || {}).val,
        exact: (lastPt(qw, "test/exact_acc") || {}).val,
        within1: (lastPt(qw, "test/within1_acc") || {}).val,
        brier: null,
      },
      {
        name: "Spark #2 ConvNeXt-V2 v1 (CC)",
        split: "Test (n=277)",
        mae: (lastPt(v1, "test/mae_int") || lastPt(v1, "test/mae") || {}).val,
        exact: (lastPt(v1, "test/exact_acc") || {}).val,
        within1: (lastPt(v1, "test/within1_acc") || {}).val,
        brier: (lastPt(v1, "test/brier_psa6_10") || {}).val,
      },
      {
        name: "Dual-Spark ConvNeXt-V2 v2 (Multi-Source)",
        split: v2Test ? "Test (n=792)" : `Live Best Val Ep ${v2Step ?? "—"} (n=792)`,
        mae: v2Test
          ? (lastPt(v2, "test/mae_int") || lastPt(v2, "test/mae") || {}).val
          : (v2Best ? v2Best.val : null),
        exact: v2Test
          ? (lastPt(v2, "test/exact_acc") || {}).val
          : (hasStep ? (ptAtStep(v2, "val/exact_acc", v2Step) || {}).val : null),
        within1: v2Test
          ? (lastPt(v2, "test/within1_acc") || {}).val
          : (hasStep ? (ptAtStep(v2, "val/within1_acc", v2Step) || {}).val : null),
        brier: v2Test
          ? (lastPt(v2, "test/brier_psa6_10") || {}).val
          : (hasStep ? (ptAtStep(v2, "val/brier_psa6_10", v2Step) || {}).val : null),
      },
    ];
    if (v3) {
      rows.push({
        name: "Dual-Spark ConvNeXt-V2 v3 (Uncapped Clean)",
        split: v3Test ? "Test" : `Live Best Val Ep ${v3Step ?? "—"}`,
        mae: v3Test
          ? (lastPt(v3, "test/mae_int") || lastPt(v3, "test/mae") || {}).val
          : (v3Best ? v3Best.val : null),
        exact: v3Test
          ? (lastPt(v3, "test/exact_acc") || {}).val
          : (v3Step !== null ? (ptAtStep(v3, "val/exact_acc", v3Step) || {}).val : null),
        within1: v3Test
          ? (lastPt(v3, "test/within1_acc") || {}).val
          : (v3Step !== null ? (ptAtStep(v3, "val/within1_acc", v3Step) || {}).val : null),
        brier: v3Test
          ? (lastPt(v3, "test/brier_psa6_10") || {}).val
          : (v3Step !== null ? (ptAtStep(v3, "val/brier_psa6_10", v3Step) || {}).val : null),
      });
    }

    root.innerHTML = `
      ${snap.v7?.trials[active] ? v7Comparison(active.split("/")[0]) : ""}
      <div class="card">
        <div class="chart-head">
          <div class="chart-title">Historical model results</div>
          <div class="chart-sub">v1 on 277-card test split · v2 on 792-card multi-source split</div>
        </div>
        <div style="overflow-x:auto;">
          <table class="tbl">
            <thead>
              <tr>
                <th>Model</th><th>Split</th>
                <th class="num">MAE ↓</th><th class="num">Within ±1 ↑</th>
                <th class="num">Exact ↑</th><th class="num">Brier ↓</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map(r => `
                <tr>
                  <td><strong>${esc(r.name)}</strong></td>
                  <td>${esc(r.split)}</td>
                  <td class="num">${fmtNum(r.mae, 3)}</td>
                  <td class="num">${fmtPct(r.within1)}</td>
                  <td class="num">${fmtPct(r.exact)}</td>
                  <td class="num">${fmtNum(r.brier, 3)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="chart-head">
          <div class="chart-title">Per-Grade MAE Comparison (PSA 1–10)</div>
          <div class="chart-sub">`
          + `Qwen LoRA (Test), ConvNeXt v1 (Test), and ConvNeXt v2 (${v2Test ? "Test" : "Val"})</div>
        </div>
        <div class="legend">
          <span class="legend-item"><span class="swatch-box" style="background:var(--chart-4)"></span>`
          + `Qwen2.5-VL LoRA (v1 Test)</span>
          <span class="legend-item"><span class="swatch-box" style="background:var(--chart-1)"></span>`
          + `ConvNeXt v1 (v1 Test)</span>
          <span class="legend-item"><span class="swatch-box" style="background:var(--success)"></span>`
          + `ConvNeXt v2 Multi-Source</span>
        </div>
        <svg id="h2h-grade-svg" viewBox="0 0 700 205" style="height:205px;"></svg>
      </div>

      <div class="card">
        <div class="chart-head">
          <div class="chart-title">Per-Sport MAE: ConvNeXt v1 vs. Qwen LoRA vs. ConvNeXt v2</div>
          <div class="chart-sub">Lower bar = more accurate</div>
        </div>
        <div id="h2h-sport-bars" class="sport-rows"></div>
      </div>
    `;

    renderH2HGrades(document.getElementById("h2h-grade-svg"), qw, v1, v2, v2Test);
    renderH2HSports(document.getElementById("h2h-sport-bars"), qw, v1, v2, v2Test);
  }

  function renderH2HGrades(svg, qw, v1, v2, v2Test) {
    const pad = { l: 32, r: 10, t: 18, b: 28 };
    const W = 700 - pad.l - pad.r, H = 205 - pad.t - pad.b;
    const v2Prefix = v2Test ? "test_grade_mae/psa_" : "val_grade_mae/psa_";
    const grades = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"];
    const data = grades.map(g => ({
      g,
      qw: (lastPt(qw, "test_grade_mae/psa_" + g) || {}).val ?? null,
      v1: (lastPt(v1, "test_grade_mae/psa_" + g) || {}).val ?? null,
      v2: (lastPt(v2, v2Prefix + g) || {}).val ?? null,
    }));
    const allV = data.flatMap(d => [d.qw, d.v1, d.v2]).filter(v => v !== null);
    const yMax = Math.max(3.6, Math.ceil(Math.max(...allV, 1) * 1.1));
    const y = v => pad.t + (1 - v / yMax) * H;
    const step = W / grades.length;

    const bandX = pad.l + 4 * step + 2;
    svg.appendChild(el("rect", {
      x: bandX, y: pad.t - 4, width: 6 * step - 4, height: H + 4, rx: 6,
      fill: "var(--secondary)", opacity: 0.45,
    }));
    svg.appendChild(el(
      "text",
      {
        x: bandX + (6 * step - 4) / 2, y: pad.t + 8, "text-anchor": "middle",
        fill: "var(--muted-foreground)", "font-size": 9.5, "font-weight": 600,
      },
      "PSA 5–10 CORE TIERS"
    ));

    [0, 1, 2, 3].forEach(t => {
      svg.appendChild(el("line", {
        x1: pad.l, x2: pad.l + W, y1: y(t), y2: y(t),
        stroke: "var(--border)", "stroke-width": 1, "stroke-dasharray": t === 1 ? "3 3" : "none",
      }));
      svg.appendChild(el(
        "text",
        {
          x: pad.l - 6, y: y(t) + 3.5, "text-anchor": "end",
          fill: "var(--muted-foreground)", "font-size": 9.5, "font-family": "var(--font-mono)",
        },
        t
      ));
    });

    const bw = 13;
    data.forEach((d, i) => {
      const cx = pad.l + i * step + step / 2;
      [
        { k: "Qwen LoRA", val: d.qw, dx: -bw * 1.5 - 2, color: "var(--chart-4)" },
        { k: "ConvNeXt v1", val: d.v1, dx: -bw * 0.5, color: "var(--chart-1)" },
        { k: "ConvNeXt v2", val: d.v2, dx: bw * 0.5 + 2, color: "var(--success)" },
      ].forEach(bar => {
        if (bar.val === null) return;
        const h = Math.max(2, y(0) - y(bar.val));
        const r = el("rect", {
          x: cx + bar.dx, y: y(bar.val), width: bw, height: h, rx: 2.5, fill: bar.color,
        });
        bindTip(r, `PSA ${d.g} · ${bar.k}: ${bar.val.toFixed(3)} MAE`);
        svg.appendChild(r);
      });
      svg.appendChild(el(
        "text",
        {
          x: cx, y: 196, "text-anchor": "middle", fill: "var(--foreground)",
          "font-size": 10, "font-weight": 600, "font-family": "var(--font-mono)",
        },
        "PSA " + d.g
      ));
    });
  }

  function renderH2HSports(wrap, qw, v1, v2, v2Test) {
    const sports = ["Football", "Baseball", "Basketball", "Soccer", "Hockey"];
    const v2Prefix = v2Test ? "test_sport_mae/" : "val_sport_mae/";
    const rows = sports.map(s => ({
      s,
      qw: (lastPt(qw, "test_sport_mae/" + s) || {}).val ?? null,
      v1: (lastPt(v1, "test_sport_mae/" + s) || {}).val ?? null,
      v2: (lastPt(v2, v2Prefix + s) || {}).val ?? null,
    }));
    const maxV = Math.max(1.4, ...rows.flatMap(r => [r.qw || 0, r.v1 || 0, r.v2 || 0]));
    const mkBar = (val, color) => val !== null
      ? `<div class="bar-track"><div class="bar-fill" style="width:${(val / maxV * 100).toFixed(1)}%;`
        + `background:${color}"></div></div>`
      : "";
    wrap.innerHTML = rows.map(r => `
      <div class="sport-row">
        <div class="sport-name">${esc(r.s)}</div>
        <div class="bar-stack">
          ${mkBar(r.qw, "var(--chart-4)")}
          ${mkBar(r.v1, "var(--chart-1)")}
          ${mkBar(r.v2, "var(--success)")}
        </div>
        <div class="sport-nums">
          <div style="color:var(--success);font-weight:700">${fmtNum(r.v2, 3)}</div>
          <div>${fmtNum(r.v1, 3)} / ${fmtNum(r.qw, 3)}</div>
        </div>
      </div>
    `).join("");
  }

  function renderCollectors(root) {
    const disk = snap.disk || {};
    const s2disk = snap.spark2_disk || {};
    const list = snap.collectors || [];
    const containers = snap.containers || [];
    const diskSub = `${fmtNum(disk.used_gb, 0)} GB used / `
      + `${fmtNum(disk.free_gb, 0)} GB free (${fmtNum(disk.used_pct, 1)}%)`;
    const s2DiskSub = s2disk.total_gb
      ? ` · Spark #2: ${fmtNum(s2disk.free_gb, 0)} GB free (${fmtNum(s2disk.used_pct, 1)}%)`
      : "";
    const cChips = containers.map(c => {
      const col = c.state === "running" ? "var(--success)" : "var(--muted-foreground)";
      return `<span class="chip"><span class="dot" style="background:${col};margin-right:4px"></span>`
        + `${esc(c.name)} (${esc(c.status)})</span>`;
    }).join("");

    root.innerHTML = `
      <div class="two-col">
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Disk Capacity (Spark #1${s2disk.total_gb ? " &amp; Spark #2" : ""})</div>
            <div class="chart-sub">${diskSub}${s2DiskSub}</div>
          </div>
          <div class="progress-wrap">
            <div class="progress-fill" style="width:${Math.min(100, disk.used_pct || 0)}%"></div>
          </div>
        </div>
        <div class="card">
          <div class="chart-head">
            <div class="chart-title">Docker Workloads on Spark #1</div>
            <div class="chart-sub">${containers.length} card-grading containers</div>
          </div>
          <div class="chips">${cChips}</div>
        </div>
      </div>

      <div class="src-grid">
        ${list.map(c => {
          const backPct = c.total > 0 ? Math.round((c.with_back / c.total) * 100) : 0;
          const gradeChips = Object.entries(c.grades || {})
            .map(([g, n]) => `<span class="chip">PSA ${esc(g)}: ${fmtInt(n)}</span>`)
            .join("");
          const si = c.status_info || {};
          const extra = c.key === "fanatics_collect" && si.api_requests !== undefined
            ? `<div class="src-meta"><span class="ok">${si.api_refused ?? 0} refused / `
              + `${fmtInt(si.api_requests)} reqs (${esc(si.request_interval || "")})</span>`
              + `<span>${esc(si.images_size || "")}</span></div>`
            : "";
          const hostTag = c.host === "spark2" ? ' <span class="chip">Spark #2</span>' : "";
          const backLabel = c.dual_expected
            ? `${fmtInt(c.with_back)} with back (${backPct}%)`
            : "Front-only";
          return `
            <div class="card" style="display:flex;flex-direction:column;gap:8px;">
              <div class="src-top">
                <span class="src-name" style="font-size:14px">${esc(c.name)}${hostTag}</span>
                <span class="src-count">${fmtInt(c.total)} ${statusTagHtml(c.status)}</span>
              </div>
              <div class="src-meta">
                <span>${backLabel}</span>
                <span>${esc(c.progress)}</span>
              </div>
              ${extra}
              <div class="chips">${gradeChips}</div>
              <div class="log-box">${esc((c.log_tail || []).join("\\n") || "No recent log output")}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  function fmtDelta(a, b, unit, dec = 0) {
    if (a === null || a === undefined || b === null || b === undefined) return "Δ —";
    const d = Number(a) - Number(b);
    const sign = d > 0 ? "+" : "";
    return `Δ ${sign}${d.toFixed(dec)}${unit}`;
  }

  function throttleTag(gpu) {
    if (!gpu) return "";
    if (gpu.hw_thermal_throttle) return '<span class="throt-hot">HW THROTTLE</span>';
    if (gpu.sw_thermal_throttle) return '<span class="throt-hot">SW THROTTLE</span>';
    return '<span class="throt-ok">No throttle</span>';
  }

  function liveCardsMarkup(s1, s2) {
    const f1a = s1.fan1_rpm !== null && s1.fan1_rpm !== undefined ? s1.fan1_rpm : "—";
    const f1b = s1.fan2_rpm !== null && s1.fan2_rpm !== undefined ? s1.fan2_rpm : "—";
    const f2a = s2.fan1_rpm !== null && s2.fan1_rpm !== undefined ? s2.fan1_rpm : "—";
    const f2b = s2.fan2_rpm !== null && s2.fan2_rpm !== undefined ? s2.fan2_rpm : "—";
    const totW = (s1.power_w != null && s2.power_w != null)
      ? (Number(s1.power_w) + Number(s2.power_w)).toFixed(1) + "W total"
      : "—";
    return `
      <div class="live-card">
        <div class="live-card-head">
          <span>GPU Temp</span>
          <span>${fmtDelta(s1.temp_c, s2.temp_c, "°C", 0)}</span>
        </div>
        <div class="pair-vals">
          <span class="s1-col">${s1.temp_c != null ? Number(s1.temp_c).toFixed(0) + "°C" : "—"}</span>
          <span class="s2-col">${s2.temp_c != null ? Number(s2.temp_c).toFixed(0) + "°C" : "—"}</span>
        </div>
        <div class="live-meta">
          <span>SoC ${s1.soc_temp_c ?? "—"}° / ${s2.soc_temp_c ?? "—"}°</span>
          <span>S1 ${throttleTag(s1)}</span>
        </div>
      </div>
      <div class="live-card">
        <div class="live-card-head">
          <span>GPU Power</span>
          <span>${fmtDelta(s1.power_w, s2.power_w, "W", 1)}</span>
        </div>
        <div class="pair-vals">
          <span class="s1-col">${s1.power_w != null ? Number(s1.power_w).toFixed(1) + "W" : "—"}</span>
          <span class="s2-col">${s2.power_w != null ? Number(s2.power_w).toFixed(1) + "W" : "—"}</span>
        </div>
        <div class="live-meta">
          <span>${totW}</span>
          <span>Util ${s1.gpu_util ?? "—"}% / ${s2.gpu_util ?? "—"}%</span>
        </div>
      </div>
      <div class="live-card">
        <div class="live-card-head">
          <span>GPU Clock</span>
          <span>${fmtDelta(s1.clock_mhz, s2.clock_mhz, " MHz", 0)}</span>
        </div>
        <div class="pair-vals">
          <span class="s1-col">${s1.clock_mhz != null ? Math.round(s1.clock_mhz) + " MHz" : "—"}</span>
          <span class="s2-col">${s2.clock_mhz != null ? Math.round(s2.clock_mhz) + " MHz" : "—"}</span>
        </div>
        <div class="live-meta">
          <span>Spark #1 (orange)</span>
          <span>Spark #2 (blue)</span>
        </div>
      </div>
      <div class="live-card">
        <div class="live-card-head">
          <span>Fan Speed</span>
          <span>${fmtDelta(s1.fan_avg_rpm, s2.fan_avg_rpm, " RPM", 0)}</span>
        </div>
        <div class="pair-vals">
          <span class="s1-col">${s1.fan_avg_rpm != null ? fmtInt(s1.fan_avg_rpm) + " RPM" : "—"}</span>
          <span class="s2-col">${s2.fan_avg_rpm != null ? fmtInt(s2.fan_avg_rpm) + " RPM" : "—"}</span>
        </div>
        <div class="live-meta">
          <span>S1 ${f1a}/${f1b}</span>
          <span>S2 ${f2a}/${f2b}</span>
        </div>
      </div>
    `;
  }

  function renderThermals(root) {
    root.innerHTML = `
      <div class="status-row">
        <div class="badges">
          <span class="badge" id="th-stream-badge">
            <span class="dot pulse" id="th-stream-dot" style="background:var(--success)"></span>
            <span id="th-stream-text">Connecting 2s stream...</span>
          </span>
          <span class="badge" id="th-sample-badge">0 samples</span>
        </div>
        <div class="controls">
          <div class="tabs">
            <button class="tab-btn ${liveWinSec === 300 ? "active" : ""}" data-win="300">5m</button>
            <button class="tab-btn ${liveWinSec === 900 ? "active" : ""}" data-win="900">15m</button>
            <button class="tab-btn ${liveWinSec === 1800 ? "active" : ""}" data-win="1800">30m</button>
          </div>
          <button class="btn" id="btn-live-pause">${livePaused ? "Resume" : "Pause"}</button>
        </div>
      </div>

      <div class="card">
        <div class="live-strip" id="th-live-strip"></div>
      </div>

      <div class="two-col">
        <div class="card">
          <div class="chart-head">
            <div>
              <div class="chart-title">GPU Temperature (°C)</div>
              <div class="chart-sub" id="th-temp-sub">Spark #1 vs Spark #2</div>
            </div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>Spark #1 (°C)</span>
            <span class="legend-item"><span class="swatch" style="background:var(--info)"></span>Spark #2 (°C)</span>
            <span class="legend-item"><span class="swatch" style="background:var(--danger)"></span>85°C watch</span>
          </div>
          <svg id="th-temp-svg" viewBox="0 0 420 180" style="height:180px;"></svg>
        </div>

        <div class="card">
          <div class="chart-head">
            <div>
              <div class="chart-title">GPU Power Draw (W)</div>
              <div class="chart-sub" id="th-power-sub">Spark #1 vs Spark #2</div>
            </div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch" style="background:var(--warning)"></span>Spark #1 (W)</span>
            <span class="legend-item"><span class="swatch" style="background:var(--info)"></span>Spark #2 (W)</span>
          </div>
          <svg id="th-power-svg" viewBox="0 0 420 180" style="height:180px;"></svg>
        </div>

        <div class="card">
          <div class="chart-head">
            <div>
              <div class="chart-title">GPU Graphics Clock (MHz)</div>
              <div class="chart-sub" id="th-clock-sub">Spark #1 vs Spark #2</div>
            </div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch"
              style="background:var(--warning)"></span>Spark #1 (MHz)</span>
            <span class="legend-item"><span class="swatch"
              style="background:var(--info)"></span>Spark #2 (MHz)</span>
          </div>
          <svg id="th-clock-svg" viewBox="0 0 420 180" style="height:180px;"></svg>
        </div>

        <div class="card">
          <div class="chart-head">
            <div>
              <div class="chart-title">Chassis Fan Speed (RPM)</div>
              <div class="chart-sub" id="th-fan-sub">Average of dual blowers</div>
            </div>
          </div>
          <div class="legend">
            <span class="legend-item"><span class="swatch"
              style="background:var(--warning)"></span>Spark #1 (RPM)</span>
            <span class="legend-item"><span class="swatch"
              style="background:var(--info)"></span>Spark #2 (RPM)</span>
          </div>
          <svg id="th-fan-svg" viewBox="0 0 420 180" style="height:180px;"></svg>
        </div>
      </div>
    `;

    root.querySelectorAll("[data-win]").forEach(btn => {
      btn.addEventListener("click", () => {
        liveWinSec = Number(btn.dataset.win);
        localStorage.setItem("spark_mon_live_win", String(liveWinSec));
        root.querySelectorAll("[data-win]").forEach(b => b.classList.toggle("active", b === btn));
        updateLiveTelemetryUI();
      });
    });
    document.getElementById("btn-live-pause").addEventListener("click", () => {
      livePaused = !livePaused;
      document.getElementById("btn-live-pause").textContent = livePaused ? "Resume" : "Pause";
      updateLiveTelemetryUI();
    });
    updateLiveTelemetryUI();
  }

  function updateLiveTelemetryUI() {
    const s1 = (liveTel.spark1 && Object.keys(liveTel.spark1).length)
      ? liveTel.spark1 : ((snap && snap.spark1_gpu) || {});
    const s2 = (liveTel.spark2 && Object.keys(liveTel.spark2).length)
      ? liveTel.spark2 : ((snap && snap.spark2_gpu) || {});
    const cardsHtml = liveCardsMarkup(s1, s2);

    const v7Hardware = document.getElementById("v7-hardware");
    if (v7Hardware) {
      // The historical TensorBoard fallback may come from a previous training run.
      const fresh = liveTel.updated_at && Date.now() / 1000 - liveTel.updated_at < 10;
      const first = fresh ? liveTel.spark1 : snap.spark1_gpu;
      const second = fresh ? liveTel.spark2 : snap.spark2_gpu;
      v7Hardware.innerHTML = gpuRow(1, first || {}) +
        gpuRow(2, second?.source === "tensorboard" ? {} : second || {});
    }
    const ovStrip = document.getElementById("ov-live-strip");
    if (ovStrip) ovStrip.innerHTML = cardsHtml;
    const ovSub = document.getElementById("ov-live-sub");
    if (ovSub) {
      const ts = liveTel.updated_at ? fmtClock(liveTel.updated_at, true) : "—";
      const lag = Date.now() / 1000 - liveTel.updated_at;
      const feed = livePaused ? "Paused" : lag > 10 ? "Waiting for telemetry"
        : liveTel.connected ? "Streaming every " + (liveTel.interval_s || 2) + "s" : "Polling";
      ovSub.textContent = feed
        + " · Last tick " + ts + " · " + (liveTel.history || []).length + " pts";
    }

    const thStrip = document.getElementById("th-live-strip");
    if (!thStrip) return;
    thStrip.innerHTML = cardsHtml;

    const stText = document.getElementById("th-stream-text");
    const stDot = document.getElementById("th-stream-dot");
    const sampleBadge = document.getElementById("th-sample-badge");
    const histAll = liveTel.history || [];
    const cutoff = (liveTel.updated_at || (Date.now() / 1000)) - liveWinSec;
    const hist = histAll.filter(p => p.wall >= cutoff);

    if (stText) {
      const ts = liveTel.updated_at ? fmtClock(liveTel.updated_at, true) : "—";
      stText.textContent = livePaused
        ? "Stream Paused · Last " + ts
        : (liveTel.connected ? "LIVE 2s Stream · " + ts : "Polling 2s · " + ts);
    }
    if (stDot) {
      stDot.style.background = livePaused ? "var(--warning)" : (liveTel.connected ? "var(--success)" : "var(--info)");
    }
    if (sampleBadge) {
      sampleBadge.textContent = `${hist.length} samples (${Math.round(liveWinSec / 60)}m window)`;
    }

    const mkPts = field => hist
      .filter(p => p[field] !== null && p[field] !== undefined)
      .map(p => ({ wall: p.wall, val: Number(p[field]) }));

    const t1 = mkPts("s1_temp"), t2 = mkPts("s2_temp");
    const p1 = mkPts("s1_power"), p2 = mkPts("s2_power");
    const c1 = mkPts("s1_clock"), c2 = mkPts("s2_clock");
    const f1 = mkPts("s1_fan"), f2 = mkPts("s2_fan");

    const pk = arr => arr.length ? Math.max(...arr.map(x => x.val)) : null;
    const tempSub = document.getElementById("th-temp-sub");
    if (tempSub) {
      tempSub.textContent = `S1 ${s1.temp_c ?? "—"}°C (peak ${pk(t1) ?? "—"}°C)`
        + ` · S2 ${s2.temp_c ?? "—"}°C (peak ${pk(t2) ?? "—"}°C)`;
    }
    const powerSub = document.getElementById("th-power-sub");
    if (powerSub) {
      powerSub.textContent = `S1 ${s1.power_w != null ? Number(s1.power_w).toFixed(1) + "W" : "—"}`
        + ` · S2 ${s2.power_w != null ? Number(s2.power_w).toFixed(1) + "W" : "—"}`;
    }
    const clockSub = document.getElementById("th-clock-sub");
    if (clockSub) {
      clockSub.textContent = `S1 ${s1.clock_mhz != null ? Math.round(s1.clock_mhz) + " MHz" : "—"}`
        + ` · S2 ${s2.clock_mhz != null ? Math.round(s2.clock_mhz) + " MHz" : "—"}`;
    }
    const fanSub = document.getElementById("th-fan-sub");
    if (fanSub) {
      fanSub.textContent = `S1 ${s1.fan1_rpm ?? "—"}/${s1.fan2_rpm ?? "—"} RPM`
        + ` · S2 ${s2.fan1_rpm ?? "—"}/${s2.fan2_rpm ?? "—"} RPM`;
    }

    const allT = [...t1, ...t2].map(p => p.val);
    renderTimeLineChart(
      document.getElementById("th-temp-svg"),
      [
        { label: "Spark #1", color: "var(--warning)", pts: t1 },
        { label: "Spark #2", color: "var(--info)", pts: t2 },
      ],
      {
        width: 420, height: 180, padLeft: 42, showSeconds: true,
        yMin: Math.min(35, ...(allT.length ? [Math.floor(Math.min(...allT) - 5)] : [35])),
        yMax: Math.max(92, (allT.length ? Math.max(...allT) : 88) + 4),
        yUnit: "°C", yDec: 0, refVal: 85, refLabel: "85°C watch", refColor: "var(--danger)",
      }
    );

    const allP = [...p1, ...p2].map(p => p.val);
    renderTimeLineChart(
      document.getElementById("th-power-svg"),
      [
        { label: "Spark #1", color: "var(--warning)", pts: p1 },
        { label: "Spark #2", color: "var(--info)", pts: p2 },
      ],
      {
        width: 420, height: 180, padLeft: 42, showSeconds: true,
        yMin: 0, yMax: Math.max(80, (allP.length ? Math.max(...allP) : 75) + 8),
        yUnit: "W", yDec: 0,
      }
    );

    const allC = [...c1, ...c2].map(p => p.val);
    renderTimeLineChart(
      document.getElementById("th-clock-svg"),
      [
        { label: "Spark #1", color: "var(--warning)", pts: c1 },
        { label: "Spark #2", color: "var(--info)", pts: c2 },
      ],
      {
        width: 420, height: 180, padLeft: 50, showSeconds: true,
        yMin: allC.length ? Math.max(0, Math.floor((Math.min(...allC) - 100) / 100) * 100) : 1800,
        yMax: allC.length ? Math.ceil((Math.max(...allC) + 100) / 100) * 100 : 2600,
        yUnit: "", yDec: 0,
      }
    );

    const allF = [...f1, ...f2].map(p => p.val);
    renderTimeLineChart(
      document.getElementById("th-fan-svg"),
      [
        { label: "Spark #1", color: "var(--warning)", pts: f1 },
        { label: "Spark #2", color: "var(--info)", pts: f2 },
      ],
      {
        width: 420, height: 180, padLeft: 50, showSeconds: true,
        yMin: allF.length ? Math.max(0, Math.floor((Math.min(...allF) - 300) / 200) * 200) : 1600,
        yMax: allF.length ? Math.max(3200, Math.ceil((Math.max(...allF) + 300) / 200) * 200) : 5000,
        yUnit: "", yDec: 0,
      }
    );
  }

  function applyLiveInit(data) {
    if (!data || typeof data !== "object") return;
    liveTel.seq = data.seq || 0;
    liveTel.updated_at = data.updated_at || (Date.now() / 1000);
    liveTel.interval_s = data.interval_s || 2;
    liveTel.spark1 = data.spark1 || {};
    liveTel.spark2 = data.spark2 || {};
    liveTel.history = Array.isArray(data.history) ? data.history.slice(-900) : [];
    if (!livePaused) updateLiveTelemetryUI();
  }

  function applyLiveTick(data) {
    if (!data || typeof data !== "object") return;
    liveTel.seq = data.seq || liveTel.seq + 1;
    liveTel.updated_at = data.updated_at || (Date.now() / 1000);
    liveTel.interval_s = data.interval_s || liveTel.interval_s;
    if (data.spark1) liveTel.spark1 = data.spark1;
    if (data.spark2) liveTel.spark2 = data.spark2;
    if (data.point) {
      liveTel.history.push(data.point);
      if (liveTel.history.length > 900) liveTel.history = liveTel.history.slice(-900);
    }
    if (!livePaused) updateLiveTelemetryUI();
  }

  async function pollTelemetryFallback() {
    try {
      const res = await fetch("/api/telemetry", { cache: "no-store" });
      if (res.ok) applyLiveInit(await res.json());
    } catch (_) {}
  }

  function startTelemetryStream() {
    if (typeof EventSource === "undefined") {
      pollTelemetryFallback();
      liveFallbackTimer = setInterval(pollTelemetryFallback, 2000);
      return;
    }
    try {
      liveEventSource = new EventSource("/api/telemetry/stream");
      liveEventSource.addEventListener("init", e => {
        liveTel.connected = true;
        if (liveFallbackTimer) { clearInterval(liveFallbackTimer); liveFallbackTimer = null; }
        applyLiveInit(JSON.parse(e.data));
      });
      liveEventSource.addEventListener("tick", e => {
        liveTel.connected = true;
        applyLiveTick(JSON.parse(e.data));
      });
      liveEventSource.onerror = () => {
        liveTel.connected = false;
        if (!liveFallbackTimer) {
          pollTelemetryFallback();
          liveFallbackTimer = setInterval(pollTelemetryFallback, 2000);
        }
      };
    } catch (_) {
      pollTelemetryFallback();
      liveFallbackTimer = setInterval(pollTelemetryFallback, 2000);
    }
  }

  function render() {
    if (!snap && activeTab !== "thermals") return;
    const root = document.getElementById("app");
    if (activeTab === "overview") renderOverview(root);
    else if (activeTab === "thermals") renderThermals(root);
    else if (activeTab === "training") renderTraining(root);
    else if (activeTab === "h2h") renderH2H(root);
    else if (activeTab === "collectors") renderCollectors(root);
  }

  startTelemetryStream();
  loadSnapshot(false);
  schedulePoll();
})();
</script>
</body>
</html>
"""
    )


class MonitorHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the Dual-Spark monitor SPA, JSON API, and PWA manifest."""

    def __init__(
        self,
        *args: Any,
        state: MonitorState,
        index_bytes: bytes,
        manifest_bytes: bytes,
        icon_bytes: bytes,
        **kwargs: Any,
    ) -> None:
        self.state = state
        self.index_bytes = index_bytes
        self.manifest_bytes = manifest_bytes
        self.icon_bytes = icon_bytes
        super().__init__(*args, **kwargs)

    def _send(self, code: int, content_type: str, body: bytes, cache: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        if route in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", self.index_bytes, "no-cache")
            return
        if route == "/api/snapshot":
            qs = urllib.parse.parse_qs(parsed.query)
            force = qs.get("refresh", ["0"])[0] == "1"
            body = self.state.get_snapshot_bytes(force_refresh=force)
            self._send(200, "application/json; charset=utf-8", body, "no-store")
            return
        if route == "/api/telemetry":
            body = self.state.get_telemetry_bytes()
            self._send(200, "application/json; charset=utf-8", body, "no-store")
            return
        if route == "/api/telemetry/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            try:
                init_bytes = self.state.get_telemetry_bytes()
                init_seq = int(json.loads(init_bytes).get("seq") or 0) if init_bytes else 0
                self.wfile.write(b"event: init\ndata: " + init_bytes + b"\n\n")
                self.wfile.flush()
                seq = init_seq
                while not self.state._stop_event.is_set():
                    next_seq, payload = self.state.wait_for_telemetry(seq, timeout=15.0)
                    if payload is not None:
                        seq = next_seq
                        self.wfile.write(b"event: tick\ndata: " + payload + b"\n\n")
                        self.wfile.flush()
                    else:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        if route == "/health":
            body = json.dumps(self.state.get_health()).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body, "no-store")
            return
        if route == "/manifest.webmanifest":
            self._send(200, "application/manifest+json; charset=utf-8", self.manifest_bytes, "public, max-age=3600")
            return
        if route == "/icon.svg":
            self._send(200, "image/svg+xml; charset=utf-8", self.icon_bytes, "public, max-age=3600")
            return
        self.send_error(404)

    def log_message(self, format: str, *args: Any) -> None:
        return


class ReuseThreadingHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server with immediate socket reuse."""

    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Dual-Spark Card Grading Monitor Web App")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=6007)
    parser.add_argument("--tensorboard-url", default="http://192.168.100.11:6006")
    parser.add_argument("--tensorboard-fallback-url", default="http://192.168.4.26:6006")
    parser.add_argument("--tensorboard-browser-url", default="http://192.168.4.26:6006")
    parser.add_argument("--spark2-exporter", default="http://192.168.100.11:18765")
    parser.add_argument("--card-root", type=Path, default=Path.home() / "card-grading")
    parser.add_argument("--poll-seconds", type=int, default=10)
    parser.add_argument("--telemetry-seconds", type=float, default=2.0)
    args = parser.parse_args()

    state = MonitorState(
        card_root=args.card_root.expanduser(),
        tb_urls=[args.tensorboard_url, args.tensorboard_fallback_url],
        spark2_exporter=args.spark2_exporter,
        poll_seconds=args.poll_seconds,
        telemetry_seconds=args.telemetry_seconds,
    )
    state.start()

    manifest = {
        "name": "Dual-Spark Grader Monitor",
        "short_name": "Spark Monitor",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0c0e13",
        "theme_color": "#0c0e13",
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
    }
    handler = partial(
        MonitorHandler,
        state=state,
        index_bytes=build_index_html(args.tensorboard_browser_url).encode("utf-8"),
        manifest_bytes=json.dumps(manifest, indent=2).encode("utf-8"),
        icon_bytes=APP_ICON_SVG.encode("utf-8"),
    )
    server = ReuseThreadingHTTPServer((args.host, args.port), handler)
    print(f"Dual-Spark Monitor serving on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.stop()
        server.server_close()


if __name__ == "__main__":
    main()
