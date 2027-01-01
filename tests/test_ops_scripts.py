"""The scripts that install and look at the app on other machines, with stand-ins for those machines."""

import io
import json
import os
import re
import runpy
import shutil
import socket
import subprocess
import sys
import urllib.request
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from card_grading import app

ROOT = Path(__file__).resolve().parents[1]

# the NAS: a container that is busy with $JOBS, or none when that says "gone". Once the library was sent, with $LATER.
# $BROKEN is what it is asked without an answer
NAS = '''echo "$*" >> "$CALLS"
grep -q ^rsync "$CALLS" && JOBS="$LATER"
[ -n "$BROKEN" ] && [[ "$*" == *"$BROKEN"* ]] && exit 255
case "$*" in
  *"docker ps"*) [ "$JOBS" = gone ] || echo 0123456789ab ;;
  *"docker exec"*) echo "$JOBS" ;;
  *"mktemp -d"*) echo /data/apps/card-grading/.library.Ab12 ;;
  *"ip -4"*) echo 10.0.0.7 ;;
esac'''
# a Spark: runs what it is told, and answers for its services as systemctl(1) says: `enable` fails when one of
# them does not start, `is-active` is content with one that runs. $BROKEN does not start
SPARK = '''while [ "$1" = -o ]; do shift 2; done
export HOST="$1" USER=spark; shift; echo "$HOST $*" >> "$CALLS"; exec bash -c "$*"'''
SYSTEMCTL = '''shift; verb="$1"; shift; up=3 down=0
for unit in "${@#--now}"; do
  [ -n "$unit" ] && if [ "$HOST/$unit" = "$BROKEN" ]; then down=1; else up=0; fi
done
case "$verb" in enable) exit $down ;; is-active) exit $up ;; esac'''


def run(script, folder, stand_ins, *arguments, **variables):
    """What a script does on a computer where ``stand_ins`` take the place of the programs of those names."""
    folder.mkdir(exist_ok=True)
    for name, text in stand_ins.items():
        (folder / name).write_text(f"#!/bin/bash\n{text}\n")
        (folder / name).chmod(0o755)
    calls = folder / "calls.txt"
    calls.write_text("")
    path = f"{folder}{os.pathsep}{os.environ['PATH']}"
    result = subprocess.run(["bash", str(ROOT / script), *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=60, env={**os.environ, "PATH": path, "CALLS": str(calls), **variables})
    return result, calls.read_text()


@pytest.mark.parametrize(("jobs", "force", "started"), [
    ("Scan batch 4", "", False), ("Scan batch 4", "1", True), ("", "", True), ("gone", "", True)])
def test_a_new_version_does_not_end_what_the_app_is_doing(tmp_path, jobs, force, started):
    result, calls = run("scripts/deploy_nas.sh", tmp_path / "bin", {"ssh": NAS, "curl": "", "sleep": ""},
                        JOBS=jobs, FORCE=force)
    assert calls.count("docker compose build") == 1 and "--build" not in calls   # that much can be done meanwhile
    assert ("docker compose up" in calls) == started == (result.returncode == 0), result.stderr
    assert started or "The app is busy (Scan batch 4)" in result.stderr


@pytest.mark.parametrize("question", ["docker ps", "docker exec"])
def test_a_question_that_does_not_get_through_is_no_sign_that_the_app_is_idle(tmp_path, question):
    result, calls = run("scripts/deploy_nas.sh", tmp_path / "bin", {"ssh": NAS, "curl": "", "sleep": ""},
                        JOBS="Scan batch 4", BROKEN=question)
    assert result.returncode == 1 and "docker compose up" not in calls
    assert "The app is busy (" in result.stderr and "FORCE=1" in result.stderr


@pytest.mark.parametrize(("before", "after"), [("Scan batch 4", ""), ("", "Scan batch 4"), ("", "")])
def test_the_library_is_not_sent_to_a_busy_app_and_no_copy_of_it_is_left_behind(tmp_path, before, after):
    checkout = tmp_path / "checkout"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / ".venv/bin").mkdir(parents=True)
    for name in ("Dockerfile", ".dockerignore", "docker-compose.yml", "pyproject.toml", "README.md", "LICENSE", "src",
                 "scripts/library_snapshot.py"):
        (checkout / name).symlink_to(ROOT / name)
    shutil.copy(ROOT / "scripts/deploy_nas.sh", checkout / "scripts")
    python = checkout / ".venv/bin/python"   # (library_snapshot.py prepare LIBRARY FOLDER has tests of its own)
    python.write_text('#!/bin/bash\nmkdir "$4/my_cards"\n')
    python.chmod(0o755)
    stand_ins = {"ssh": NAS, "rsync": 'echo "rsync $*" >> "$CALLS"', "curl": "", "sleep": ""}
    result, calls = run(checkout / "scripts/deploy_nas.sh", tmp_path / "bin", stand_ins, "--sync-library",
                        JOBS=before, LATER=after)
    copy = "/data/apps/card-grading/.library.Ab12"
    assert (f"/my_cards/ nas:{copy}/" in calls) == (not before)
    assert (f"sudo rm -rf '{copy}'" in calls) == bool(after)
    assert (f"activate '{copy}'" in calls) == (result.returncode == 0) == (not before and not after)
    assert result.returncode == 0 or "The app is busy (Scan batch 4)" in result.stderr


def test_the_deploy_script_asks_the_app_for_the_jobs_that_somebody_started(serve_library, tmp_path):
    question = re.search(r"<<'PY'[^\n]*\n(.*?)\nPY\n", (ROOT / "scripts/deploy_nas.sh").read_text(), re.S)[1]
    with serve_library(tmp_path / "box", token="secret") as (api, address):
        question = question.replace("http://127.0.0.1:8765", address)

        def answer(token="secret"):
            return subprocess.run([sys.executable, "-c", question], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "CARD_GRADING_APP_TOKEN": token})

        assert answer().stdout.strip() == ""
        api.jobs["work"] = app.Job("Label and score", False, kind="pipeline", automatic=True)
        assert answer().stdout.strip() == ""   # the app takes that up again by itself
        api.jobs["scan"] = app.Job("Scan batch 4", True, lane="scan", kind="scan")
        assert answer().stdout.strip() == "Scan batch 4"
        api.jobs["work"].automatic = False   # Run all steps
        assert answer().stdout.strip() == "Scan batch 4, Label and score"
        api.jobs["scan"].state = api.jobs["work"].state = "done"
        assert answer().stdout.strip() == ""
        assert answer("wrong").stdout.startswith("it does not say: ")   # that is no reason to go on
    assert answer().stdout.strip() == ""   # nobody listens there any more


@pytest.mark.parametrize("name", ["CARD_READER_URL", "CARD_GRADER_URL"])
def test_an_address_set_to_nothing_means_that_there_is_no_such_server(name):
    value = re.search(rf"^\s+{name}: (\".*\")$", (ROOT / "docker-compose.yml").read_text(), re.M)[1]

    def container_gets(**variables):   # (Compose takes the dash and the colon as the shell does)
        return subprocess.run(["sh", "-c", f"printf %s {value}"], capture_output=True, text=True, check=True,
                              env={"PATH": os.environ["PATH"], **variables}).stdout

    assert container_gets().startswith("http://192.168.4.")
    assert container_gets(**{name: ""}) == ""
    assert container_gets(**{name: "http://reader:1"}) == "http://reader:1"


@pytest.mark.parametrize("broken", ["", "one/spark-exporter.service", "one/spark-monitor.service",
                                    "two/spark-exporter.service"])
def test_the_spark_installer_says_when_a_service_does_not_start(tmp_path, broken):
    stand_ins = {"ssh": SPARK, "systemctl": SYSTEMCTL, "loginctl": "echo yes", "scp": "", "tmux": "", "mkdir": ""}
    result, calls = run("ops/install_spark_services.sh", tmp_path / "bin", stand_ins,
                        SPARK1_HOST="one", SPARK2_HOST="two", BROKEN=broken)
    assert "systemctl --user enable --now spark-exporter.service" in calls
    assert ("Done!" in result.stdout) == (not broken) == (result.returncode == 0), result.stderr


@pytest.mark.skipif(not (os.getenv("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
                         or shutil.which("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
                    reason="requires Chrome")
def test_no_picture_is_taken_of_a_page_that_did_not_load(serve_library, tmp_path):
    pytest.importorskip("websockets")

    def shot(name, url):
        return subprocess.Popen([sys.executable, str(ROOT / "scripts/page_shot.py"), url, str(tmp_path / name),
                                 "--wait", "0.5"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    with socket.socket() as unused, serve_library(tmp_path / "box") as (_, address):
        unused.bind(("127.0.0.1", 0))   # nobody listens there
        shots = [shot("closed.png", f"http://127.0.0.1:{unused.getsockname()[1]}/"),
                 shot("missing.png", f"{address}/no-such-page"), shot("page.png", address)]
        said = [process.communicate(timeout=60)[1] for process in shots]
    if any("Chrome did not start" in text for text in said):
        pytest.skip("Chrome does not start on this computer")
    assert "did not load" in said[0] and "HTTP 404" in said[1]
    assert [bool(process.returncode) for process in shots] == [True, True, False], said
    assert [path.name for path in tmp_path.glob("*.png")] == ["page.png"]


def test_stalled_page_navigation_closes_its_disposable_browser(tmp_path, monkeypatch):
    client = pytest.importorskip("websockets.sync.client")
    out = tmp_path / "unavailable.png"
    process, connection = Mock(), Mock()
    process.poll.return_value = None
    launch = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setenv("CHROME", sys.executable)
    monkeypatch.setattr(sys, "argv", ["page_shot.py", "http://127.0.0.1:9", str(out), "--port", "1"])
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs:
                        io.BytesIO(b'[{"type":"page","webSocketDebuggerUrl":"ws://localhost"}]'))
    monkeypatch.setattr(client, "connect", lambda *args, **kwargs: nullcontext(connection))

    def receive(*, timeout):
        sent = json.loads(connection.send.call_args.args[0])
        if sent["method"] == "Page.navigate":
            assert 0 < timeout <= 40
            raise TimeoutError
        return json.dumps({"id": sent["id"]})

    connection.recv.side_effect = receive
    with pytest.raises(SystemExit, match="did not finish Page.navigate"):
        runpy.run_path(str(ROOT / "scripts/page_shot.py"))
    args = launch.call_args.args[0]
    assert ("--use-mock-keychain" in args) == (sys.platform == "darwin")
    profile, = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
    process.terminate.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=5)
    assert not out.exists() and not profile.exists()
