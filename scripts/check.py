"""Run lint, the browser script harness and a small set of CardAtlas regression tests."""

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUICK_TESTS = [
    "tests/test_app.py::test_state_and_page",
    "tests/test_app.py::test_first_card_can_be_paired_and_retried_without_a_scanner",
    "tests/test_app.py::test_card_edits_keep_the_latest_input_and_the_failed_draft",
    "tests/test_app.py::test_idle_edits_and_acknowledged_triage_recover_after_failed_refresh",
    "tests/test_app.py::test_bulk_delete_freezes_selection_and_refreshes_after_conflict",
    "tests/test_quick_review.py",
    "tests/test_repairs.py::test_exchanging_backs_reads_both_and_restores_drafts_and_original_bytes",
    "tests/test_grading_center.py::test_budget_proposal_queue_and_undo_include_exact_postage_and_preserve_previous_queue",
    "tests/test_grading_center.py::test_stale_price_missing_card_and_conflicting_draft_cannot_move_cards",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "tests",
        nargs="*",
        default=QUICK_TESTS,
        metavar="TEST",
        help="Replace the quick selection with pytest files or node IDs relative to the repository root.",
    )
    args = parser.parse_args()
    if not shutil.which("node"):
        parser.error("Install Node.js to run the browser script harness.")

    # The harness uses Python to generate a disposable sample library.
    env = dict(os.environ, PYTHON=sys.executable)
    for command in (
        [sys.executable, "-m", "ruff", "check", "."],
        ["node", "tests/page_harness.js"],
        [sys.executable, "-m", "pytest", "-q", "--", *args.tests],
    ):
        print("\n+", shlex.join(command), flush=True)
        result = subprocess.run(command, cwd=ROOT, env=env)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
