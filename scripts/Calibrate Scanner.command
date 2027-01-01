#!/bin/zsh
# Double-click in Finder to run a local calibration session without opening the collection.
set -eu
cd "${0:A:h}/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
if [[ ! -x .venv/bin/python ]]; then
  print -u2 'Install the project in .venv first. See Setup in README.md.'
  exit 1
fi
library="$HOME/Pictures/Card Grading Tests"
# Keep an opted-in session local even if the reader needs to be rebuilt.
if [[ -f "$library/.mac-reader-only" ]]; then
  set -- --mac-reader-only "$@"
fi
exec .venv/bin/python -m card_grading.app --library "$library" --port 0 --open-calibration "$@"
