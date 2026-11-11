#!/bin/sh
# Everything a change should pass before it is committed (and what CI will run once the repo has a remote):
# lint (real mistakes only, pyproject.toml's [tool.ruff]), the Python tests, the front-end tests.
set -e
cd "$(dirname "$0")/.."
uv run ruff check src tests scripts
uv run python -m unittest discover -s tests
node --test tests/frontend/*.test.cjs
