#!/usr/bin/env bash
# Rebuild the Python packages the site's live demo loads in the browser.
#
# The demo runs Axiom itself under Pyodide. It needs Axiom's wheel and the pure
# Python packages its model-free checks import; pydantic and pyyaml come from
# the Pyodide distribution. Run this from the repository root after a change to
# src/axiom/ that the demo should pick up, and commit the result.
set -euo pipefail

out="public/axiom-demo/pkg"
rm -f "$out"/*.whl
uv build --wheel --out-dir "$out"
uv run --with pip python -m pip download --quiet --no-deps --only-binary=:all: \
    --python-version 3.13 --implementation py --abi none --platform any --dest "$out" \
    click structlog tomli python-dotenv hypothesis sortedcontainers
rm -f "$out"/.gitignore
(cd "$out" && ls *.whl | python3 -c 'import json,sys; print(json.dumps(sorted(sys.stdin.read().split()), indent=2))' > manifest.json)
ls -la "$out"
