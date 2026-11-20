"""Apple Silicon Local AI / MLX hardware detection, endpoint discovery, and AI config persistence.

Detects host hardware capabilities (Apple Silicon / CPU / RAM / ML packages),
recommends an appropriate quantized MLX vision-language model for the host's RAM,
probes local OpenAI-compatible & Ollama model servers in parallel without blocking,
checks cloud API key presence as booleans only (never exposing secrets), and persists
library-scoped AI preferences in ``<library>/ai_config.json``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

AI_CONFIG_FILE = "ai_config.json"

DEFAULT_MLX_PORT = 8080

DEFAULT_LOCAL_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("http://127.0.0.1:8080", "mlx-vlm"),
    ("http://127.0.0.1:8001", "vllm"),
    ("http://127.0.0.1:11434", "ollama"),
    ("http://127.0.0.1:1234", "lmstudio"),
)

_PORT_KINDS: dict[int, str] = {
    8080: "mlx-vlm",
    8001: "vllm",
    11434: "ollama",
    1234: "lmstudio",
}

CLOUD_PROVIDER_ENV_VARS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

MLX_MODEL_3B = "mlx-community/Qwen2.5-VL-3B-Instruct-4bit"
MLX_MODEL_7B = "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"
MLX_MODEL_8B = "mlx-community/Qwen3-VL-8B-Instruct-4bit"
MLX_MODEL_32B = "mlx-community/Qwen2.5-VL-32B-Instruct-4bit"

TRACKED_ML_PACKAGES: tuple[str, ...] = (
    "mlx",
    "mlx_vlm",
    "torch",
    "open_clip",
    "onnxruntime",
)

VALID_EMBEDDING_BACKENDS: tuple[str, ...] = ("auto", "descriptor", "open_clip", "onnxruntime")
VALID_PROVIDERS: tuple[str, ...] = (
    "auto",
    "mlx-vlm",
    "vllm",
    "ollama",
    "lmstudio",
    "openai",
    "anthropic",
    "gemini",
    "custom",
)

DEFAULT_AI_CONFIG: dict[str, Any] = {
    "provider": "auto",
    "url": f"http://127.0.0.1:{DEFAULT_MLX_PORT}",
    "model": "",
    "inspect_model": "",
    "auto_inspect_min_score": 0.0,
    "embedding_backend": "auto",
    "api_key_env": "",
}

_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_SECRET_VALUE_PREFIXES = ("sk-", "sk_live_", "sk_test_", "aiza", "ghp_", "xoxb-", "bearer ")


class LocalAIError(Exception):
    """Invalid AI configuration or runtime query error."""


def _normalize_arch(machine: str) -> str:
    raw = (machine or "").strip().lower()
    if raw in ("arm64", "aarch64"):
        return "arm64"
    if raw in ("x86_64", "amd64", "x64"):
        return "x86_64"
    return raw or "unknown"


def _sysctl_value(key: str) -> str:
    try:
        result = subprocess.run(
            ["sysctl", "-n", key],
            capture_output=True,
            text=True,
            check=False,
            timeout=1.5,
        )
        if result.returncode == 0:
            return (result.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _detect_cpu_brand(system: str) -> str:
    if system == "Darwin":
        brand = _sysctl_value("machdep.cpu.brand_string")
        if brand:
            return brand
    elif system == "Linux":
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.lower().startswith("model name") and ":" in line:
                        value = line.split(":", 1)[1].strip()
                        if value:
                            return value
        except OSError:
            pass
    return (platform.processor() or platform.machine() or "unknown").strip()


def _detect_ram_gb(system: str) -> float:
    if system == "Darwin":
        raw = _sysctl_value("hw.memsize")
        if raw.isdigit():
            return round(int(raw) / (1024 ** 3), 1)
    if system == "Linux":
        try:
            with open("/proc/meminfo", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            return round(int(parts[1]) / (1024 ** 2), 1)
        except OSError:
            pass
    try:
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
                return round((pages * page_size) / (1024 ** 3), 1)
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def _installed_ml_packages() -> dict[str, bool]:
    return {pkg: importlib.util.find_spec(pkg) is not None for pkg in TRACKED_ML_PACKAGES}


def mlx_setup_command(model: str, port: int = DEFAULT_MLX_PORT) -> str:
    """One-line shell command to install and launch an ``mlx-vlm`` server for ``model``."""
    return f"pip install mlx-vlm && python -m mlx_vlm.server --model {model} --port {int(port)}"


def recommend_mlx_model(ram_gb: float, *, is_apple_silicon: bool = True) -> dict[str, Any]:
    """Recommend the best quantized Apple Silicon MLX VLM model for ``ram_gb``."""
    ram = max(0.0, float(ram_gb or 0.0))
    if ram >= 32.0:
        model = MLX_MODEL_32B
        alternatives = [MLX_MODEL_8B, MLX_MODEL_7B]
        tier = "high_memory"
        reason = f"{ram:.0f} GB unified memory comfortably runs 32B 4-bit vision-language models."
    elif ram >= 12.0:
        model = MLX_MODEL_7B
        alternatives = [MLX_MODEL_8B, MLX_MODEL_3B]
        tier = "standard_memory"
        reason = (
            f"{ram:.0f} GB unified memory fits 7B–8B 4-bit vision-language models "
            f"({MLX_MODEL_7B} or {MLX_MODEL_8B}) smoothly."
        )
    else:
        model = MLX_MODEL_3B
        alternatives = [MLX_MODEL_7B]
        tier = "compact_memory"
        if ram > 0:
            reason = f"{ram:.0f} GB RAM is best paired with a compact 3B 4-bit vision-language model."
        else:
            reason = "RAM could not be determined; recommending compact 3B 4-bit model as a safe default."

    return {
        "model": model,
        "alternatives": alternatives,
        "tier": tier,
        "supported": bool(is_apple_silicon),
        "reason": reason if is_apple_silicon else f"Apple Silicon is required for native MLX ({reason})",
        "setup_command": mlx_setup_command(model),
    }


def detect_hardware() -> dict[str, Any]:
    """Detect host OS, CPU architecture/brand, RAM GB, installed ML packages, and MLX recommendation."""
    system = platform.system() or "unknown"
    arch = _normalize_arch(platform.machine())
    is_apple_silicon = system == "Darwin" and arch == "arm64"
    cpu_brand = _detect_cpu_brand(system)
    ram_gb = _detect_ram_gb(system)
    packages = _installed_ml_packages()
    recommendation = recommend_mlx_model(ram_gb, is_apple_silicon=is_apple_silicon)
    return {
        "os": system,
        "os_version": platform.release(),
        "arch": arch,
        "is_apple_silicon": is_apple_silicon,
        "cpu_brand": cpu_brand,
        "cpu_cores": os.cpu_count() or 0,
        "ram_gb": ram_gb,
        "packages": packages,
        "recommended_mlx_model": recommendation["model"],
        "recommended_mlx_alternatives": recommendation["alternatives"],
        "mlx_recommendation": recommendation,
    }


def detect_cloud_providers() -> dict[str, bool]:
    """Detect configured cloud AI provider API keys as boolean flags ONLY (never exposes values)."""
    return {
        provider: bool(os.environ.get(env_var, "").strip())
        for provider, env_var in CLOUD_PROVIDER_ENV_VARS.items()
    }


def _sanitize_url(url: str) -> str:
    """Normalize an HTTP(S) base URL and strip any embedded userinfo credentials."""
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme, netloc, path, "", ""))


def _infer_endpoint_kind(url: str, default_kind: str = "openai-compatible") -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.port in _PORT_KINDS:
        return _PORT_KINDS[parsed.port]
    return default_kind


def _extract_model_ids(payload: Any, *, ollama: bool = False) -> list[str]:
    if not isinstance(payload, dict):
        return []
    models: list[str] = []
    if ollama and isinstance(payload.get("models"), list):
        for item in payload["models"]:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("model") or "").strip()
                if name:
                    models.append(name)
            elif isinstance(item, str) and item.strip():
                models.append(item.strip())
    if isinstance(payload.get("data"), list):
        for item in payload["data"]:
            if isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
                if mid:
                    models.append(mid)
            elif isinstance(item, str) and item.strip():
                models.append(item.strip())
    if not models and isinstance(payload.get("models"), list):
        for item in payload["models"]:
            if isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
                if mid:
                    models.append(mid)
            elif isinstance(item, str) and item.strip():
                models.append(item.strip())
    return list(dict.fromkeys(models))


def _probe_json(endpoint_url: str, timeout: float) -> tuple[bool, Any]:
    request = urllib.request.Request(endpoint_url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if not (200 <= int(status) < 300):
                return False, None
            body = response.read(512_000)
            if not body:
                return True, {}
            return True, json.loads(body.decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return False, None


def _probe_single_endpoint(url: str, kind: str, timeout: float) -> dict[str, Any]:
    t0 = time.perf_counter()
    clean = _sanitize_url(url)
    if not clean:
        return {
            "url": (url or "").strip(),
            "kind": kind,
            "reachable": False,
            "models": [],
            "latency_ms": 0.0,
        }

    base = clean[:-3] if clean.endswith("/v1") else clean
    paths = [("/api/tags", True), ("/v1/models", False)] if kind == "ollama" else [("/v1/models", False)]
    reachable = False
    models: list[str] = []

    for suffix, is_ollama in paths:
        ok, payload = _probe_json(base + suffix, timeout=timeout)
        if ok:
            reachable = True
            models = _extract_model_ids(payload, ollama=is_ollama)
            break

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "url": clean,
        "kind": kind,
        "reachable": reachable,
        "models": models,
        "latency_ms": latency_ms,
    }


def discover_ai_endpoints(
    configured_urls: list[str] | None = None,
    timeout: float = 0.8,
) -> list[dict[str, Any]]:
    """Probe configured URLs and standard local AI servers in parallel with short timeouts.

    Never raises on unreachable servers. Returns a list of dicts:
    ``{url, kind, reachable, models, latency_ms}``.
    """
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    default_kinds = {
        clean.lower(): kind
        for raw_url, kind in DEFAULT_LOCAL_ENDPOINTS
        if (clean := _sanitize_url(raw_url))
    }

    def add_candidate(raw_url: str, kind: str | None = None) -> None:
        clean = _sanitize_url(raw_url)
        if not clean:
            return
        dedupe_key = clean.lower()
        if dedupe_key in seen:
            return
        seen.add(dedupe_key)
        resolved_kind = kind or default_kinds.get(dedupe_key) or _infer_endpoint_kind(clean)
        candidates.append((clean, resolved_kind))

    if configured_urls:
        for entry in configured_urls:
            for part in str(entry or "").split(","):
                add_candidate(part)

    for url, kind in DEFAULT_LOCAL_ENDPOINTS:
        add_candidate(url, kind)

    if not candidates:
        return []

    effective_timeout = max(0.05, min(float(timeout), 10.0))
    workers = min(8, len(candidates))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_probe_single_endpoint, url, kind, effective_timeout) for url, kind in candidates]
        return [future.result() for future in futures]


def _looks_like_secret_value(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    lower = stripped.lower()
    if any(lower.startswith(prefix) for prefix in _SECRET_VALUE_PREFIXES):
        return True
    # Long opaque token with mixed case/digits/punctuation that is not an env var name
    if len(stripped) >= 24 and not _ENV_VAR_RE.match(stripped) and " " not in stripped and "/" not in stripped:
        return True
    return False


def _clean_api_key_env(value: Any, provider: str) -> str:
    text = str(value or "").strip()
    if text and not _looks_like_secret_value(text) and _ENV_VAR_RE.match(text):
        return text
    if not text and provider in CLOUD_PROVIDER_ENV_VARS:
        return CLOUD_PROVIDER_ENV_VARS[provider]
    return ""


def _sanitize_url_list(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned_parts = [part for item in raw.split(",") if (part := _sanitize_url(item))]
    return ",".join(dict.fromkeys(cleaned_parts))


def _sanitize_config(raw: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and merge AI config fields, strictly stripping any raw secret values."""
    merged = dict(DEFAULT_AI_CONFIG if base is None else base)

    if "provider" in raw and isinstance(raw["provider"], str):
        prov = raw["provider"].strip().lower()
        if prov in VALID_PROVIDERS:
            merged["provider"] = prov

    if "url" in raw and isinstance(raw["url"], str):
        url_text = raw["url"].strip()
        merged["url"] = _sanitize_url_list(url_text) if url_text else ""

    for key in ("model", "inspect_model"):
        if key in raw and isinstance(raw[key], str):
            val = raw[key].strip()
            if not _looks_like_secret_value(val):
                merged[key] = val[:200]

    if "auto_inspect_min_score" in raw:
        val = raw["auto_inspect_min_score"]
        if not isinstance(val, bool) and isinstance(val, (int, float)):
            merged["auto_inspect_min_score"] = round(max(0.0, min(100.0, float(val))), 2)

    if "embedding_backend" in raw and isinstance(raw["embedding_backend"], str):
        backend = raw["embedding_backend"].strip().lower()
        if backend in VALID_EMBEDDING_BACKENDS:
            merged["embedding_backend"] = backend

    if "api_key_env" in raw:
        merged["api_key_env"] = _clean_api_key_env(raw.get("api_key_env"), merged["provider"])
    else:
        merged["api_key_env"] = _clean_api_key_env(merged.get("api_key_env"), merged["provider"])

    # Guarantee only whitelisted non-secret keys are present
    return {k: merged[k] for k in DEFAULT_AI_CONFIG}


def read_ai_config(library: Path) -> dict[str, Any]:
    """Read library AI preferences from ``<library>/ai_config.json`` with safe defaults.

    Never returns raw API keys even if an older or hand-edited file contains one.
    """
    path = Path(library) / AI_CONFIG_FILE
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        return dict(DEFAULT_AI_CONFIG)
    return _sanitize_config(stored)


def write_ai_config(library: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    """Persist library AI preferences to ``<library>/ai_config.json`` atomically.

    Raw secret fields (such as ``api_key``, ``token``, or raw key strings) are
    never written to disk; environment variable reference names are stored in
    ``api_key_env`` instead.
    """
    if not isinstance(cfg, dict):
        raise LocalAIError("AI configuration must be a JSON object")
    lib = Path(library)
    lib.mkdir(parents=True, exist_ok=True)
    current = read_ai_config(lib)
    updated = _sanitize_config(cfg, base=current)
    target = lib / AI_CONFIG_FILE
    temporary = lib / (AI_CONFIG_FILE + ".tmp")
    temporary.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return updated


def ai_status_report(
    library: Path,
    configured_urls: list[str] | None = None,
    *,
    timeout: float = 0.8,
) -> dict[str, Any]:
    """Unified AI status payload for ``GET /api/ai/status``."""
    lib = Path(library)
    hardware = detect_hardware()
    config = read_ai_config(lib)
    cloud_providers = detect_cloud_providers()

    probe_urls: list[str] = []
    if configured_urls:
        probe_urls.extend(configured_urls)
    if config.get("url"):
        probe_urls.append(str(config["url"]))

    endpoints = discover_ai_endpoints(probe_urls, timeout=timeout)
    reachable = [ep for ep in endpoints if ep["reachable"]]

    recommended_model = hardware["recommended_mlx_model"]
    setup_command = hardware["mlx_recommendation"]["setup_command"]

    # Resolve effective active provider / URL / model
    preferred = config["provider"]
    active_provider = preferred
    active_url = config["url"]
    active_model = config["model"]

    if preferred == "auto":
        if reachable:
            first = reachable[0]
            active_provider = first["kind"]
            active_url = first["url"]
            if not active_model and first["models"]:
                active_model = first["models"][0]
        else:
            cloud_active = next((name for name, present in cloud_providers.items() if present), None)
            active_provider = cloud_active or "none"
    elif preferred in CLOUD_PROVIDER_ENV_VARS:
        active_url = ""
    elif not active_model:
        match = next((ep for ep in reachable if ep["kind"] == preferred or ep["url"] == active_url), None)
        if match and match["models"]:
            active_model = match["models"][0]

    return {
        "hardware": hardware,
        "recommended_mlx_model": recommended_model,
        "recommended_mlx_alternatives": hardware["recommended_mlx_alternatives"],
        "mlx_recommendation": hardware["mlx_recommendation"],
        "setup_command": setup_command,
        "mlx_vlm_installed": bool(hardware["packages"].get("mlx_vlm")),
        "endpoints": endpoints,
        "reachable_endpoints": reachable,
        "cloud_providers": cloud_providers,
        "config": config,
        "active_provider": active_provider,
        "active_url": active_url,
        "active_model": active_model,
    }
