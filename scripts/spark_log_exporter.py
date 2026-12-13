#!/usr/bin/env python3
"""Read-only HTTP exporter exposing docker logs, GPU telemetry, and Fanatics collector status on private QSFP IPs."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
from collections import Counter
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class ReuseHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server that allows immediate socket address reuse on restart."""

    allow_reuse_address = True


def _try_float(val: str) -> float | None:
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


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


class ManifestSummaryCache:
    """Thread-safe incremental JSONL manifest counter for Fanatics progress."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inode: int | None = None
        self._offset = 0
        self._total = 0
        self._with_back = 0
        self._grades: Counter[str] = Counter()

    def read(self, path: Path) -> dict[str, Any]:
        try:
            st = path.stat()
        except OSError:
            with self._lock:
                self._inode = None
                self._offset = 0
                self._total = 0
                self._with_back = 0
                self._grades.clear()
            return {"exists": False, "total": 0, "with_back": 0, "grades": {}}

        with self._lock:
            if self._inode != st.st_ino or st.st_size < self._offset:
                self._inode = st.st_ino
                self._offset = 0
                self._total = 0
                self._with_back = 0
                self._grades.clear()

            if st.st_size > self._offset:
                try:
                    with path.open("rb") as fh:
                        fh.seek(self._offset)
                        chunk = fh.read()
                except OSError:
                    chunk = b""
                last_nl = chunk.rfind(b"\n")
                if last_nl >= 0:
                    complete = chunk[: last_nl + 1]
                    self._offset += len(complete)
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
                        self._total += 1
                        if rec.get("back") or rec.get("has_back"):
                            self._with_back += 1
                        grade = _normalize_grade(rec.get("grade"))
                        if grade is not None:
                            self._grades[grade] += 1

            return {
                "exists": True,
                "total": int(self._total),
                "with_back": int(self._with_back),
                "grades": {k: int(self._grades[k]) for k in sorted(self._grades, key=_grade_sort_key)},
            }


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


def _tmux_has_session(name: str) -> bool:
    try:
        proc = subprocess.run(["tmux", "has-session", "-t", name], capture_output=True, text=True, timeout=3)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def read_fanatics_state(card_root: Path, manifest_cache: ManifestSummaryCache) -> dict[str, Any]:
    fc_dir = card_root / "datasets" / "fanatics_collect"
    status_path = fc_dir / "STATUS.txt"
    try:
        status_text = status_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        status_text = ""
    return {
        "tmux_running": _tmux_has_session("fanatics"),
        "status_text": status_text,
        "log_tail": _read_tail_lines(card_root / "logs" / "fanatics_collect.log", max_bytes=8192, limit=4),
        "manifest": manifest_cache.read(fc_dir / "manifest.jsonl"),
        "disk": _get_disk_stats(card_root),
    }


def read_container_logs(container: str) -> tuple[int, str]:
    proc = subprocess.run(
        ["docker", "logs", container],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    return proc.returncode, proc.stdout + proc.stderr


def read_hwmon_thermals() -> dict[str, Any]:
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
                    val = (
                        _try_float(fpath.read_text(encoding="utf-8", errors="replace").strip())
                        if fpath.is_file()
                        else None
                    )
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


def read_gpu_telemetry() -> dict[str, Any]:
    """Read fast GPU + fan + thermal telemetry without spawning docker."""
    gpu_util = power_w = temp_c = clock_mhz = None
    throttle_hex = ""
    sw_thermal_throttle = False
    hw_thermal_throttle = False
    try:
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,power.draw,temperature.gpu,clocks.gr,clocks_event_reasons.active",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        smi = None
    if smi is not None and smi.returncode == 0 and smi.stdout.strip():
        parts = [p.strip() for p in smi.stdout.strip().splitlines()[0].split(",")]
        if len(parts) >= 3:
            gpu_util = _try_float(parts[0])
            power_w = _try_float(parts[1])
            temp_c = _try_float(parts[2])
        if len(parts) >= 4:
            clock_mhz = _try_float(parts[3])
        if len(parts) >= 5:
            throttle_hex = parts[4]
            try:
                mask = int(throttle_hex, 16) if throttle_hex.startswith("0x") else int(throttle_hex)
                sw_thermal_throttle = bool(mask & 0x20)
                hw_thermal_throttle = bool(mask & 0x40)
            except ValueError:
                pass

    out: dict[str, Any] = {
        "gpu_util": gpu_util,
        "power_w": power_w,
        "temp_c": temp_c,
        "clock_mhz": clock_mhz,
        "throttle_hex": throttle_hex,
        "sw_thermal_throttle": sw_thermal_throttle,
        "hw_thermal_throttle": hw_thermal_throttle,
    }
    out.update(read_hwmon_thermals())
    return out


def read_status(container: str) -> dict[str, Any]:
    ps = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^/{container}$", "--format", "{{.Status}}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    container_status = ps.stdout.strip() or "missing"
    data = read_gpu_telemetry()
    data["container_status"] = container_status
    return data


class ExporterHandler(BaseHTTPRequestHandler):
    """Minimal read-only handler serving /logs, /status, and /fanatics."""

    def __init__(
        self,
        *args: Any,
        container: str,
        card_root: Path,
        manifest_cache: ManifestSummaryCache,
        **kwargs: Any,
    ) -> None:
        self.container = container
        self.card_root = card_root
        self.manifest_cache = manifest_cache
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/logs":
            code, text = read_container_logs(self.container)
            body = text.encode("utf-8")
            self.send_response(200 if code == 0 else 500)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/telemetry":
            body = json.dumps(read_gpu_telemetry()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/status":
            body = json.dumps(read_status(self.container)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/fanatics":
            body = json.dumps(read_fanatics_state(self.card_root, self.manifest_cache)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="Expose read-only Docker logs, GPU status, and Fanatics state")
    parser.add_argument("--bind", required=True, help="Bind IP address (e.g. 192.168.100.10)")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--container", required=True, help="Docker container name")
    parser.add_argument("--card-root", type=Path, default=Path("/home/nvidia/card-grading"))
    args = parser.parse_args()

    manifest_cache = ManifestSummaryCache()
    handler = partial(
        ExporterHandler,
        container=args.container,
        card_root=args.card_root.expanduser(),
        manifest_cache=manifest_cache,
    )
    server = ReuseHTTPServer((args.bind, args.port), handler)
    print(f"Exporting {args.container} on http://{args.bind}:{args.port} (card_root={args.card_root})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
