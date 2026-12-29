#!/bin/zsh
# Run backend tests that do not need real hardware or Splash.
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec .venv/bin/python -m pytest -q tests/ --ignore=tests/test_api.py "$@"
