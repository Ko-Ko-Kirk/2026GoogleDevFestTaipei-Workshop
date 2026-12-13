#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/cloud"
mkdir -p .state
exec uv run --no-project --python 3.12 --with-requirements requirements-runtime.txt python -u stage.py "$@"
