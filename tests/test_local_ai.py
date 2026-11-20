from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from card_grading import local_ai


class _MockModelHandler(BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, dict]] = {}

    def do_GET(self):  # noqa: N802
        status, payload = self.routes.get(self.path, (404, {"error": "not found"}))
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


def _start_mock_server(routes: dict[str, tuple[int, dict]]) -> tuple[HTTPServer, str]:
    handler_cls = type("BoundMockHandler", (_MockModelHandler,), {"routes": routes})
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_detect_hardware_structure_and_packages():
    hw = local_ai.detect_hardware()
    assert isinstance(hw["os"], str) and hw["os"]
    assert isinstance(hw["arch"], str) and hw["arch"]
    assert isinstance(hw["is_apple_silicon"], bool)
    assert isinstance(hw["cpu_brand"], str)
    assert isinstance(hw["ram_gb"], float) and hw["ram_gb"] >= 0.0
    for pkg in local_ai.TRACKED_ML_PACKAGES:
        assert isinstance(hw["packages"][pkg], bool)
    assert hw["recommended_mlx_model"].startswith("mlx-community/")
    assert "mlx_vlm.server" in hw["mlx_recommendation"]["setup_command"]


def test_detect_hardware_apple_silicon_mocked(monkeypatch):
    monkeypatch.setattr(local_ai.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(local_ai.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(
        local_ai,
        "_sysctl_value",
        lambda key: "Apple M3" if key == "machdep.cpu.brand_string" else str(16 * 1024**3),
    )
    hw = local_ai.detect_hardware()
    assert hw["is_apple_silicon"] is True
    assert hw["cpu_brand"] == "Apple M3"
    assert hw["ram_gb"] == 16.0
    assert hw["recommended_mlx_model"] == local_ai.MLX_MODEL_7B
    assert local_ai.MLX_MODEL_8B in hw["recommended_mlx_alternatives"]


@pytest.mark.parametrize(
    ("ram_gb", "expected_model"),
    [
        (0.0, local_ai.MLX_MODEL_3B),
        (8.0, local_ai.MLX_MODEL_3B),
        (16.0, local_ai.MLX_MODEL_7B),
        (24.0, local_ai.MLX_MODEL_7B),
        (32.0, local_ai.MLX_MODEL_32B),
        (64.0, local_ai.MLX_MODEL_32B),
    ],
)
def test_recommend_mlx_model_by_ram(ram_gb: float, expected_model: str):
    rec = local_ai.recommend_mlx_model(ram_gb, is_apple_silicon=True)
    assert rec["model"] == expected_model
    assert rec["supported"] is True
    assert f"--model {expected_model} --port 8080" in rec["setup_command"]
    assert rec["setup_command"].startswith("pip install mlx-vlm && python -m mlx_vlm.server")

    rec_x86 = local_ai.recommend_mlx_model(ram_gb, is_apple_silicon=False)
    assert rec_x86["supported"] is False


def test_discover_ai_endpoints_reachable_and_unreachable(monkeypatch):
    openai_srv, openai_url = _start_mock_server({
        "/v1/models": (200, {"data": [{"id": "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"}]}),
    })
    ollama_srv, ollama_url = _start_mock_server({
        "/api/tags": (200, {"models": [{"name": "qwen2.5vl:7b"}, {"name": "llava:latest"}]}),
    })
    # Pick a closed ephemeral port for a deterministic unreachable endpoint
    closed_srv = HTTPServer(("127.0.0.1", 0), _MockModelHandler)
    closed_port = closed_srv.server_address[1]
    closed_srv.server_close()
    unreachable_url = f"http://127.0.0.1:{closed_port}"

    try:
        # Restrict defaults to our test servers so tests stay isolated from any host servers
        monkeypatch.setattr(
            local_ai,
            "DEFAULT_LOCAL_ENDPOINTS",
            (
                (openai_url, "mlx-vlm"),
                (ollama_url, "ollama"),
                (unreachable_url, "vllm"),
            ),
        )
        results = local_ai.discover_ai_endpoints(
            configured_urls=[f"{openai_url}/", "file:///etc/passwd"],
            timeout=0.6,
        )
        by_url = {ep["url"]: ep for ep in results}
        assert len(results) == 3  # deduplicated openai_url and skipped invalid file:// scheme

        ep_mlx = by_url[openai_url]
        assert ep_mlx["reachable"] is True
        assert ep_mlx["models"] == ["mlx-community/Qwen2.5-VL-7B-Instruct-4bit"]
        assert ep_mlx["latency_ms"] >= 0.0

        ep_ollama = by_url[ollama_url]
        assert ep_ollama["kind"] == "ollama"
        assert ep_ollama["reachable"] is True
        assert ep_ollama["models"] == ["qwen2.5vl:7b", "llava:latest"]

        ep_dead = by_url[unreachable_url]
        assert ep_dead["kind"] == "vllm"
        assert ep_dead["reachable"] is False
        assert ep_dead["models"] == []
    finally:
        openai_srv.shutdown()
        openai_srv.server_close()
        ollama_srv.shutdown()
        ollama_srv.server_close()


def test_detect_cloud_providers_flags_only_no_secrets(monkeypatch):
    secret_openai = "sk-proj-supersecret-openai-value-999999"
    secret_gemini = "AIzaSySuperSecretGeminiKey123456789"
    monkeypatch.setenv("OPENAI_API_KEY", secret_openai)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", secret_gemini)

    flags = local_ai.detect_cloud_providers()
    assert flags == {"openai": True, "anthropic": False, "gemini": True}
    serialized = json.dumps(flags)
    assert secret_openai not in serialized
    assert secret_gemini not in serialized


def test_ai_config_persistence_and_secret_scrubbing(tmp_path: Path):
    library = tmp_path / "cards_lib"

    # Missing config file yields clean defaults
    initial = local_ai.read_ai_config(library)
    assert initial == local_ai.DEFAULT_AI_CONFIG

    # Attempt to save valid settings alongside raw secrets — secrets must never touch disk
    leaked_secret = "sk-proj-DO-NOT-WRITE-TO-DISK-1234567890"
    saved = local_ai.write_ai_config(
        library,
        {
            "provider": "openai",
            "url": "http://user:hunter2@127.0.0.1:8080/",
            "model": "gpt-4o",
            "inspect_model": "gpt-4o-mini",
            "auto_inspect_min_score": 72.5,
            "embedding_backend": "descriptor",
            "api_key": leaked_secret,
            "OPENAI_API_KEY": leaked_secret,
            "api_key_env": leaked_secret,  # invalid env var name / looks like secret -> scrubbed
        },
    )
    assert saved["provider"] == "openai"
    assert saved["url"] == "http://127.0.0.1:8080"  # embedded credentials stripped
    assert saved["model"] == "gpt-4o"
    assert saved["inspect_model"] == "gpt-4o-mini"
    assert saved["auto_inspect_min_score"] == 72.5
    assert saved["embedding_backend"] == "descriptor"
    assert saved["api_key_env"] == ""  # scrubbed secret value
    assert "api_key" not in saved

    raw_disk = (library / local_ai.AI_CONFIG_FILE).read_text(encoding="utf-8")
    assert leaked_secret not in raw_disk
    assert "hunter2" not in raw_disk

    # Valid env var reference name IS preserved
    updated = local_ai.write_ai_config(library, {"api_key_env": "OPENAI_API_KEY"})
    assert updated["api_key_env"] == "OPENAI_API_KEY"
    assert local_ai.read_ai_config(library) == updated

    # Even if a file on disk is hand-edited with an api_key, read_ai_config strips it
    (library / local_ai.AI_CONFIG_FILE).write_text(
        json.dumps({"provider": "mlx-vlm", "api_key": leaked_secret, "model": "qwen2.5-vl"}),
        encoding="utf-8",
    )
    loaded = local_ai.read_ai_config(library)
    assert loaded["provider"] == "mlx-vlm"
    assert loaded["model"] == "qwen2.5-vl"
    assert "api_key" not in loaded
    assert leaked_secret not in json.dumps(loaded)

    # Corrupt JSON falls back safely to defaults
    (library / local_ai.AI_CONFIG_FILE).write_text("{not valid json", encoding="utf-8")
    assert local_ai.read_ai_config(library) == local_ai.DEFAULT_AI_CONFIG


def test_ai_status_report_unified_payload(tmp_path: Path, monkeypatch):
    srv, url = _start_mock_server({
        "/v1/models": (200, {"data": [{"id": "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"}]}),
    })
    secret_val = "sk-ant-secret-must-not-appear-anywhere"
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret_val)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(local_ai, "DEFAULT_LOCAL_ENDPOINTS", ((url, "mlx-vlm"),))

    try:
        report = local_ai.ai_status_report(tmp_path, configured_urls=[url], timeout=0.6)
        assert report["recommended_mlx_model"].startswith("mlx-community/")
        assert "mlx_vlm.server" in report["setup_command"]
        assert isinstance(report["mlx_vlm_installed"], bool)
        assert report["cloud_providers"] == {"openai": False, "anthropic": True, "gemini": False}
        assert len(report["reachable_endpoints"]) == 1
        assert report["active_provider"] == "mlx-vlm"
        assert report["active_url"] == url
        assert report["active_model"] == "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"
        assert secret_val not in json.dumps(report)
    finally:
        srv.shutdown()
        srv.server_close()
