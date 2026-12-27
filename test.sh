#!/bin/sh
# Tests the Home Assistant integration against the real Home Assistant package.
#
#   ./test.sh              all tests
#   ./test.sh -k restart   some of them
#
# The first run downloads Python and Home Assistant into this folder (about 700 MB,
# ignored by git). Needs uv. Nothing is installed anywhere else.
set -eu
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "uv is missing: brew install uv" >&2; exit 1; }
export UV_PYTHON_INSTALL_DIR="$PWD/.python" UV_PYTHON_INSTALL_BIN=0
[ -x .venv/bin/python ] || uv venv --quiet --python 3.14 --managed-python .venv
uv pip install --quiet --python .venv/bin/python -r requirements-test.txt
exec .venv/bin/python -m pytest -q -n 4 "$@"
