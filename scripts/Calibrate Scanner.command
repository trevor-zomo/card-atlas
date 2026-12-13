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
exec .venv/bin/python -m card_grading.app --library "$HOME/Pictures/Card Grading Tests" --port 0 --open-calibration "$@"
