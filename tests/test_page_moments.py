"""What the web page does when more than one thing happens on it at once: the scenes of page_moments.js."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """The state of the sample library, as its server gives it to the page."""
    state = tmp_path_factory.mktemp("page") / "state.json"
    subprocess.run([sys.executable, ROOT / "scripts/pretend_server.py", "--demo", "--state-out", state], check=True)
    return state


@pytest.mark.skipif(NODE is None, reason="node is not installed: the page's scripts cannot be run")
@pytest.mark.parametrize("moment", [
    "delete", "typing", "queued", "undo", "leaving", "gone", "keys", "twice", "stepping", "pressing", "answered",
    "broken", "opening", "refused", "telling", "copying", "learning"])
def test_the_page_when_two_things_happen_at_once(sample, moment):
    done = subprocess.run(
        [NODE, ROOT / "tests/page_harness.js", ROOT / "src/card_grading/app_static", sample, "--moment", moment],
        capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr or done.stdout
    report = json.loads(done.stdout)
    assert report["errors"] == [], "\n".join(report["errors"])
    assert report["wrong"] == []


@pytest.mark.skipif(NODE is None, reason="node is not installed: the scripts cannot be read")
@pytest.mark.parametrize("script", ["browser_changes.js", "browser_desk.js"])
def test_the_scripts_of_the_browser_check_can_be_read(script):
    """Only the check with Chrome runs them. A name that two branches gave to something merges without a conflict."""
    done = subprocess.run([NODE, "--check", ROOT / "tests" / script],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
