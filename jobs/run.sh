#!/usr/bin/env bash
# Summary job driver. Usage:
#   bash jobs/run.sh --scope <slug>|--list <name> [--engine agy|cursor|fake] [--limit N] [--offset K] [--fresh] [--parallel N]
# JOBS_ENGINE sets the default engine (agy). The work is in jobs/runner.py; this wrapper only fixes the directory.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run python -m jobs.runner "$@"
