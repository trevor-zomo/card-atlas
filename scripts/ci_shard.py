"""Opt-in pytest plugin for GitHub Actions. Keep each test file on one runner."""

import json
import os
import zlib
from pathlib import Path

import pytest


def assignments(total: int) -> dict[str, int]:
    # Approximate seconds from Linux run 52958136176 for files taking at least 5s.
    # Timing data only affects placement. The test inventory always comes from pytest.
    seconds = json.loads(Path(__file__).with_name("ci_timings.json").read_text(encoding="utf-8"))
    loads = [0] * total
    owners = {}
    for path in sorted(seconds, key=lambda name: (-seconds[name], name)):
        index = min(range(total), key=loads.__getitem__)
        owners[path] = index
        loads[index] += seconds[path]
    return owners


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    index = int(os.environ["CI_SHARD_INDEX"])
    total = int(os.environ["CI_SHARD_TOTAL"])
    if not 0 <= index < total:
        raise pytest.UsageError("Invalid CI shard index or count")
    owners = assignments(total)
    selected, others = [], []
    for item in items:
        path = item.nodeid.partition("::")[0]
        # New and short files get a stable assignment even if the workers have
        # different optional packages or collect different sets of tests.
        if path not in owners:
            owners[path] = zlib.crc32(path.encode()) % total
        (selected if owners[path] == index else others).append(item)
    config.hook.pytest_deselected(items=others)
    items[:] = selected
