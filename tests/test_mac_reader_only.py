"""Explicit offline reading must stay local through health checks, retries, and old clients."""

import json
import shutil
import socket
import subprocess
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from card_grading import app, app_http, grader, identify, pricedb, reader_pipe
from test_device_review import request
from test_local_reader import answer, plan, post, rows, wait
from test_local_reader import enabled as enabled
from test_local_reader import service as service

REMOTE = {"auto": True, "reader_url": "http://reader.invalid", "reader_model": "usual",
          "grader_url": "http://grader.invalid"}
MASKED = {"auto": False, "reader_url": "", "reader_model": "", "grader_url": ""}


@pytest.mark.skipif(not Path("/bin/zsh").is_file(), reason="The Finder launcher uses macOS zsh")
def test_calibration_launcher_remembers_local_reader_only_for_opted_in_session(tmp_path):
    # Exercise the real Finder entry point without starting a server or touching a device.
    launcher = Path("scripts/Calibrate Scanner.command")
    (tmp_path / launcher.parent).mkdir()
    shutil.copy2(Path(__file__).resolve().parents[1] / launcher, tmp_path / launcher)
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    python.chmod(0o700)
    library = tmp_path / "Pictures/Card Grading Tests"
    library.mkdir(parents=True)

    def launch(*args):
        return subprocess.check_output([tmp_path / launcher, *args], env={"HOME": str(tmp_path)},
                                       text=True).splitlines()

    original = ["-m", "card_grading.app", "--library", str(library), "--port", "0", "--open-calibration"]
    assert launch() == original
    (library / ".mac-reader-only").touch()
    assert launch() == [*original, "--mac-reader-only"]
    assert launch("--port", "50576", "--url", "") == [*original, "--mac-reader-only", "--port", "50576", "--url", ""]


def test_mac_only_per_session_no_probes_and_no_library_reconfiguration(tmp_path, monkeypatch, serve_library):
    def never(*args, **kwargs):
        pytest.fail("An external service was reached")

    monkeypatch.setattr(reader_pipe, "installed", lambda: tmp_path / "fixture")
    monkeypatch.setattr(app._EndpointMonitor, "snapshot", never)
    monkeypatch.setattr(identify, "check_reader", never)
    monkeypatch.setattr(grader, "fetch_health", never)
    app.save_settings(tmp_path, REMOTE)
    path = tmp_path / "settings.json"
    before = path.read_bytes()
    with serve_library(tmp_path, mac_reader_only=True, url="http://ignore.invalid",
                       grader_url="http://ignore.invalid") as (api, address):
        assert address.startswith("http://127.0.0.1:") and api.mac_reader == tmp_path / "fixture"
        assert request(api, "/api/ping")[1]["mac_reader_only"] is True
        for view in ("reader", "grader"):
            for suffix in ("", "?refresh=1"):
                status, result = request(api, f"/api/{view}{suffix}")
                assert status == 200 and result["reachable"] is False and result["url"] == ""
        state = api.state()
        assert state["mac_reader_only"] is True
        assert state["identity_queue"]["local_reader"] is True
        assert state["identity_queue"]["external_reader"] is False
        assert state["identity_queue"]["mac_reader_only"] is True
        assert not state["defaults"]["url"] and not state["defaults"]["grader_url"]
        assert MASKED.items() <= state["settings"].items()
        for key, value in REMOTE.items():
            assert request(api, "/api/settings", {key: value, "fee": 100})[0] == 409
        assert request(api, "/api/settings", MASKED)[0] == 200
        assert path.read_bytes() == before
        assert not api.running("work")
        # The collector can still change fees. Round-tripping the displayed
        # blanks must not overwrite the usual library endpoints or auto switch.
        status, settings = request(api, "/api/settings", MASKED | {"fee": 31})
        assert status == 200 and settings["fee"] == 31 and MASKED.items() <= settings.items()
        assert REMOTE.items() <= json.loads(path.read_bytes()).items()
        app.save_settings(tmp_path, {"reader_url": "http://edit.invalid"})
        assert MASKED.items() <= api.settings().items()
    with serve_library(tmp_path, mac_reader=True) as (api, _):
        assert not api.mac_reader_only and api.mac_reader
        assert api.settings()["reader_url"] == "http://edit.invalid"
        assert api.settings()["auto"] is True and api.settings()["fee"] == 31


@pytest.mark.parametrize("path", ["process", "identify", "identities/read", "card/A/ai_grade", "ai_grade",
                                  "prices/api"])
def test_mac_only_refuses_model_and_online_jobs_before_dispatch(enabled, path):
    enabled.mac_reader_only = True
    old = rows(enabled)
    status, response = request(enabled, "/api/" + path, {})
    assert status == 409 and "Mac reader only" in response["error"]
    assert not any(enabled.jobs.values()) and rows(enabled) == old


def test_mac_only_saves_local_result_without_a_timer_releasing_another_job(enabled, monkeypatch):
    enabled.mac_reader_only = True
    app.save_settings(enabled.library, REMOTE)
    enabled._try_again_in(0)
    answer(monkeypatch)
    assert post(enabled, body=plan(enabled, "A"))[0] == 200
    job = wait(enabled)
    assert job.state == "done" and job.card_ids == ["A"]
    assert rows(enabled)[0]["price_ungraded"] == "2.50"
    enabled._go_on()
    assert enabled.jobs["work"] is job and enabled._retry_at is None
    enabled._new_cards = {"B": "B"}
    measured = []
    monkeypatch.setattr(enabled, "_measure_waiting", lambda *a, **kw: measured.append("measure") or 0)
    monkeypatch.setattr(enabled, "_process", lambda *a, **kw: pytest.fail("unscoped reader"))
    monkeypatch.setattr(enabled, "_grade_waiting", lambda *a, **kw: pytest.fail("unscoped grader"))
    enabled._go_on()
    job = wait(enabled)
    assert job.state == "done" and measured == ["measure"]
    assert rows(enabled)[1].get("read_by") != "Mac"


def test_mac_only_requires_a_local_listener_and_installed_helper_before_opening(tmp_path, monkeypatch):
    root = tmp_path / "unopened"
    monkeypatch.setattr(app_http.ThreadingHTTPServer, "server_bind", lambda *a: pytest.fail("unexpected listener"))
    monkeypatch.setattr(reader_pipe.sys, "platform", "fixture")
    for options in (["--lan"], ["--host", "192.0.2.1"]):
        with pytest.raises(SystemExit, match="127.0.0.1"):
            app_http.main(["--mac-reader-only", "--library", str(root), *options, "--no_browser"])
    assert not root.exists()
    with pytest.raises(SystemExit, match="CardAtlasReader"):
        app_http.main(["--mac-reader-only", "--library", str(root), "--no_browser"])
    assert not root.exists()


@pytest.mark.parametrize("reader_only", [False, True])
def test_occupied_port_cannot_open_or_create_library(tmp_path, monkeypatch, reader_only):
    monkeypatch.setattr(reader_pipe, "installed", lambda: tmp_path / "fixture")
    monkeypatch.setattr(app, "CardApp", lambda *a, **kw: pytest.fail("opened a library before binding"))
    root = tmp_path / "unopened"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(OSError):
            app.make_server(root, port=listener.getsockname()[1], mac_reader_only=reader_only)
        assert not root.exists()


def test_library_initialization_failure_releases_reserved_port(tmp_path, monkeypatch):
    reserved = []
    original = app_http.ThreadingHTTPServer.server_activate

    def activate(server):
        original(server)
        reserved.append(server.server_address)

    def fail(*args, **kwargs):
        assert len(reserved) == 1
        raise ValueError("Library unavailable")

    monkeypatch.setattr(app_http.ThreadingHTTPServer, "server_activate", activate)
    monkeypatch.setattr(app, "CardApp", fail)
    with pytest.raises(ValueError, match="Library unavailable"):
        app.make_server(tmp_path, port=0)
    with socket.socket() as replacement:
        replacement.bind(reserved[0])


def test_mac_assets_stay_with_the_selected_reader_and_library(tmp_path, monkeypatch, serve_library):
    """Image, download and report links cannot attach request headers of their own."""
    monkeypatch.setattr(reader_pipe, "installed", lambda: tmp_path / "fixture")
    calls = []

    def asset(address, resource, query="", extra=None):
        url = urlsplit(address)
        conn = HTTPConnection(url.hostname, url.port, timeout=5)
        try:
            args = ("&" if "?" in resource else "?") + query if query else ""
            conn.request("GET", resource + args, headers=extra or {})
            reply = conn.getresponse()
            return reply.status, reply.read()
        finally:
            conn.close()

    def content(*args, **kwargs):
        calls.append((args, kwargs))
        return b"selected file"

    def fixtures(api):
        monkeypatch.setattr(api, "image", lambda path, width: (content(path, width), "tag"))
        monkeypatch.setattr(api, "corner_image", lambda *args: (content(*args), "tag"))
        monkeypatch.setattr(api, "original_image", content)
        monkeypatch.setattr(api, "submission_csv", content)
        monkeypatch.setattr(app_http.calibration, "source_view", content)

    links = ["/image/Box/front.jpg?w=100&v=1", "/image/corner/box/front/tl",
             "/image/original/box/front", "/api/submission.csv", "/api/calibration/box/run/source_1.png"]
    with serve_library(tmp_path / "original", mac_reader_only=True) as (api, address):
        fixtures(api)
        key = request(api, "/api/ping")[1]["library_key"]
        query = "mac_reader_only=1&library_key=" + key
        for link in links:
            assert asset(address, link, query) == (200, b"selected file")
        assert calls[0] == (("Box/front.jpg", 100), {})
        assert len(calls) == len(links)
        calls.clear()
        for bad in ["mac_reader_only=1", "library_key=" + key, "mac_reader_only=0&library_key=" + key,
                    query + "&library_key=", query + "&mac_reader_only=1", query + "other"]:
            code, body = asset(address, links[0], bad, {"If-None-Match": "tag"})
            assert code == 409 and json.loads(body)["library_changed"]
        for headers in [{"X-Card-Library": "other"}, {"X-Card-Mac-Reader-Only": "0"}]:
            assert asset(address, links[-1], query, headers)[0] == 409
        assert not calls
    for folder, reader in [("original", False), ("elsewhere", True)]:
        with serve_library(tmp_path / folder, mac_reader_only=reader) as (api, address):
            fixtures(api)
            for link in links:
                code, body = asset(address, link, query)
                assert code == 409 and json.loads(body)["library_changed"]
            assert not calls
            assert asset(address, links[0]) == (200, b"selected file")
            calls.clear()


def test_displaced_reader_clients_cannot_touch_regular_state_or_launch_work(tmp_path, monkeypatch, serve_library):
    def blocked(*args, **kwargs):
        pytest.fail("a request reached the replacement library")

    def query(address, path, key, *, body=None, flag="1"):
        url = urlsplit(address)
        headers = {"X-Card-Mac-Reader-Only": flag, "Content-Type": "application/json"}
        if key is not None:
            headers["X-Card-Library"] = key
        conn = HTTPConnection(url.hostname, url.port, timeout=5)
        try:
            conn.request("GET" if body is None else "POST", path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    monkeypatch.setattr(reader_pipe, "installed", lambda: tmp_path / "fixture")
    with serve_library(tmp_path, mac_reader_only=True) as (api, address):
        info = request(api, "/api/ping")[1]
        key = info["library_key"]
        for path in ("/api/ping", "/api/jobs"):
            status, result = query(address, path, key)
            assert status == 200
            assert result["mac_reader_only"] is True and result["library"] == str(tmp_path.resolve())
            assert result["library_key"] == key
        status, result = query(address, "/api/state", key)
        assert status == 200 and result["identity_queue"]["mac_reader_only"] is True
        for bad, flag in [(None, "1"), ("", "1"), ("different", "1"), (key, "true"), (key, "0")]:
            status, result = query(address, "/api/jobs", bad, flag=flag)
            assert status == 409 and result["library_changed"] is True
    with serve_library(tmp_path) as (regular, address):
        assert request(regular, "/api/ping")[1]["library_key"] == key
        for attr in ("state", "jobs_view", "reader_state", "grader_state", "start", "list_scanners"):
            monkeypatch.setattr(regular, attr, blocked)
        for path in ["/api/jobs", "/api/state", "/api/reader", "/api/grader", "/api/ping"]:
            status, result = query(address, path, key)
            assert status == 409 and result["library_changed"] is True and result["error"]
        for path in ["/api/settings", "/api/identities/local/v1", "/api/cancel"]:
            status, result = query(address, path, key, body="{}")
            assert status == 409 and result["library_changed"] is True
        assert not any(regular.jobs.values())


def test_mac_only_keeps_local_price_files_but_declines_downloads(tmp_path, monkeypatch, serve_library):
    monkeypatch.setattr(reader_pipe, "installed", lambda: tmp_path / "fixture")
    with serve_library(tmp_path / "library", mac_reader_only=True) as (api, _):
        for source in ["https://guide.invalid/a.csv", " HTTP://guide.invalid/b.csv  ", "//guide.invalid/c.csv", ""]:
            status, result = request(api, "/api/prices/import", {"source": source})
            assert status == 409 and "local CSV file" in result["error"] and not any(api.jobs.values())
        source = tmp_path / "My guide.csv"
        source.write_text("product-name,loose-price\nTest Player #10,4.25\n")
        assert request(api, "/api/prices/import", {"source": str(source), "year": "1971", "brand": "Topps"})[0] == 200
        assert wait(api).state == "done"
        row, = pricedb.all_lines(api.library)[1]
        assert row["price_ungraded"] == "4.25"
