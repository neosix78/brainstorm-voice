#!/usr/bin/env bash
# Test offline brainstorm-readonly: fixture sintetiche + unit test. Zero agy, zero dati reali.
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"  # usa un python con fastmcp: PYTHON=/venv/bin/python ./run_all.sh
"$PY" fixtures/build_synth.py
echo "---"
"$PY" -m unittest -v test_offline 2>&1