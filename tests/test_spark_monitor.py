"""Regression tests for read-only monitoring of the dual-Spark v7 queue."""
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import spark_monitor_app as monitor  # noqa: E402

RUN = "v7-20261212-2228"
ACTIVE = f"{RUN}/convnext"
RUNNING = {"name": f"card-{RUN}-convnext", "state": "running", "status": "Up 2 minutes"}


def test_downsample_preserves_tiny_rates_and_recent_events():
    raw = [[i, i * 25, 2.48861e-8] for i in range(301)]
    raw.extend([None, [1, 2], [4, 3, float("nan")], [float("inf"), 4, 42], ["invalid", 1, 2]])
    points = monitor._downsample_points(raw)
    assert len(points) == 120
    assert points[0]["step"] == 0
    assert points[-1]["val"] == pytest.approx(2.48861e-8)
    assert [p["step"] for p in points[-6:]] == [i * 25 for i in range(295, 301)]
    assert all(a["step"] < b["step"] for a, b in zip(points, points[1:], strict=False))


def test_progress_uses_global_updates_and_resets_rate_after_validation():
    loss = monitor._downsample_points([[1, 1, 2.1], [73, 25, 1.8], [148, 50, 1.6]])
    series = {"train/loss": loss}
    trial = monitor._v7_progress(series, RUNNING, 160)
    assert (trial["status"], trial["step"], trial["epoch"]) == ("Training", 50, 1)
    assert trial["cards_per_second"] == pytest.approx(5.333)
    assert trial["next_validation"] == 148 + (3768 - 50) * 3
    loss.append({"wall": 11248, "step": 3750, "val": 1.2})
    assert monitor._v7_progress(series, RUNNING, 11500)["status"] == "Awaiting validation"
    assert monitor._v7_progress(series, RUNNING, 13500)["status"] == "No recent metrics"
    series["val/mae"] = [{"wall": 11880, "step": 1, "val": 0.75}]
    trial = monitor._v7_progress(series, RUNNING, 11883)
    assert (trial["epoch"], trial["step"], trial["next_validation"]) == (2, 3768, None)
    loss.extend(monitor._downsample_points([[11901, 3775, 1.11], [11976, 3800, 1.14]]))
    trial = monitor._v7_progress(series, RUNNING, 11980)
    assert (trial["epoch"], trial["step"], trial["cards_per_second"]) == (2, 3800, 5.333)
    assert trial["next_validation"] == 11976 + (7536 - 3800) * 3


def test_missing_and_delayed_metrics_do_not_get_live_estimates():
    assert monitor._v7_progress({}, RUNNING, 100)["status"] == "Starting"
    series = {"train/loss": monitor._downsample_points([[10, 25, 1.9], [85, 50, 1.8]])}
    for container, status in [(RUNNING, "No recent metrics"), ({"state": "stopped"}, "Stopped"), ({}, "History")]:
        trial = monitor._v7_progress(series, container, 500)
        assert trial["status"] == status
        assert trial["cards_per_second"] is None and trial["next_validation"] is None
    series["train/loss"].append({"wall": 550, "step": 75, "val": 1.75})
    assert monitor._v7_progress(series, RUNNING, 554)["cards_per_second"] is None


def test_queue_follows_live_container_even_without_tensorboard(tmp_path):
    prior = "v7-20261212-2058"
    other = f"{prior}/convnext"
    runs = {other: {"train/loss": monitor._downsample_points([[1000, 1100, 1.2]])}}
    stopped = {"name": f"card-{prior}-convnext", "state": "stopped", "status": "Exited (143)"}
    view = monitor._v7_snapshot(tmp_path, runs, [stopped, RUNNING], [RUN, "other"], 1234)
    assert view["focus"] == ACTIVE
    assert view["trials"][ACTIVE]["status"] == "Starting"
    assert view["trials"][other]["status"] == "Stopped"
    assert view["trials"][f"{RUN}/dino_control"]["status"] == "Queued"
    assert view["trials"][f"{prior}/dino_control"]["status"] == "Not started"
    assert view["queues"][RUN]["evaluation"] == "Queued"
    assert set(view["queues"]) == {RUN, prior}
    assert monitor._v7_snapshot(tmp_path, runs, [stopped], [], 1300)["focus"] is None


def test_queue_follows_stage_transitions_and_final_evaluation(tmp_path):
    log = tmp_path / "runs" / RUN / "queue.log"
    log.parent.mkdir(parents=True)
    log.write_text("[22:01] Finished convnext\n")
    view = monitor._v7_snapshot(tmp_path, {}, [], [RUN], 200)
    assert view["focus"] == f"{RUN}/dino_control"
    assert view["trials"][ACTIVE]["status"] == "Complete"
    assert view["trials"][ACTIVE]["step"] == 30144
    log.write_text(log.read_text() + "Finished dino_control\nFinished dino_pairs\n")
    view = monitor._v7_snapshot(tmp_path, {}, [], [RUN], 300)
    assert view["queues"][RUN]["evaluation"] == "Running"
    log.write_text(log.read_text() + "V7 runs and evaluation complete\n")
    view = monitor._v7_snapshot(tmp_path, {ACTIVE: {}}, [], [], 400)
    assert view["focus"] is None and view["queues"][RUN]["evaluation"] == "Complete"


def test_unavailable_tensorboard_tag_does_not_discard_other_metrics(monkeypatch):
    def fetch(url, timeout):
        if url.endswith("/tags"):
            return {ACTIVE: {"train/loss": {}, "train/lr_head": {}}}
        if parse_qs(urlsplit(url).query)["tag"] == ["train/lr_head"]:
            raise TimeoutError
        return [[103.25, 200, 1.17]]

    monkeypatch.setattr(monitor, "_fetch_json", fetch)
    state = monitor.fetch_tensorboard_state(["http://example.invalid"], "")
    assert state["runs"][ACTIVE]["train/loss"][0]["step"] == 200
    assert state["runs"][ACTIVE]["train/lr_head"] == []
    assert state["warnings"] == [f"Unavailable metric: {ACTIVE}/train/lr_head"]
