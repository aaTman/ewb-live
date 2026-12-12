"""EventViz.load, the dashboard's per-event map loader, run through node.

serve.py answers 204 No Content (not 404) when an event's viz.json is not
built yet. load() must read that as "not built" (null), so the detail view
says the map has not been built. Before 2026-12-12 it tried to parse the
empty body, threw, and the view said the asset "appears incomplete".
Offline: no DOM, no network.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

EVENTVIZ = Path(__file__).resolve().parent.parent / "dashboard" / "eventviz.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not available"
)

# Loads eventviz.js in a bare context with one fake fetch response, then
# prints what EventViz.load resolved to ({value}) or the error name ({threw}).
HARNESS = """
const vm = require('vm');
const fs = require('fs');
const [path, status, body] = JSON.parse(process.argv[1]);
const ctx = { location: { search: '' }, URLSearchParams, console,
  fetch: async () => ({ ok: status >= 200 && status < 300, status,
                        json: async () => JSON.parse(body) }) };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path, 'utf8'), ctx);
ctx.EventViz.load('abc').then(
  (v) => console.log(JSON.stringify({ value: v === undefined ? null : v })),
  (e) => console.log(JSON.stringify({ threw: e.name })));
"""


def load(status: int, body: str) -> dict:
    """Run EventViz.load against one fake HTTP response.

    Args:
        status: HTTP status code of the fake response.
        body: Response body text.

    Returns:
        ``{"value": ...}`` with what load() resolved to, or ``{"threw": name}``.
    """
    r = subprocess.run(
        ["node", "-e", HARNESS, json.dumps([str(EVENTVIZ), status, body])],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, f"node failed: {r.stderr[-2000:]}"
    return json.loads(r.stdout)


def test_no_content_means_not_built() -> None:
    assert load(204, "") == {"value": None}


def test_not_found_means_not_built() -> None:
    assert load(404, "") == {"value": None}


def test_malformed_asset_still_fails() -> None:
    assert load(200, "{ not json") == {"threw": "SyntaxError"}


def test_unknown_schema_is_flagged() -> None:
    assert load(200, json.dumps({"schema": 99})) == {
        "value": {"__vizError": "unrecognized viz format"}
    }
