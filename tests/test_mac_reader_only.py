"""Explicit offline reading must stay local through health checks, retries, and old clients."""

import json

import pytest

from card_grading import app, app_http, grader, identify, pricedb, reader_pipe
from test_device_review import request
from test_local_reader import answer, plan, post, rows, wait
from test_local_reader import enabled as enabled
from test_local_reader import service as service

REMOTE = {"auto": True, "reader_url": "http://reader.invalid", "reader_model": "usual",
          "grader_url": "http://grader.invalid"}
MASKED = {"auto": False, "reader_url": "", "reader_model": "", "grader_url": ""}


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
