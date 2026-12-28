"""Every part of the package can be the first one that is started: each command line tool starts at its own module."""

import json
import subprocess
import sys

CHECK = r"""
import importlib, json, pkgutil, sys, traceback
import card_grading
names = [m.name for m in pkgutil.walk_packages(card_grading.__path__, "card_grading.")]
failed = {}
for name in names:
    for loaded in [m for m in sys.modules if m.split(".")[0] == "card_grading"]:
        del sys.modules[loaded]
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as e:   # an optional library that is not installed here
        if (e.name or "").split(".")[0] == "card_grading":
            failed[name] = traceback.format_exc(limit=-1)
    except Exception:
        failed[name] = traceback.format_exc(limit=-1)
print(json.dumps({"names": names, "failed": failed}))
"""


def test_each_module_can_be_imported_first():
    """Importing two modules that need each other works or fails by which of them comes first. The app imports
    them in one order; ``card-grading-identify`` and the other tools each start somewhere else."""
    done = subprocess.run([sys.executable, "-c", CHECK], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout.splitlines()[-1])
    assert "card_grading.app_cards" in answer["names"] and "card_grading.storage" in answer["names"]
    assert answer["failed"] == {}
