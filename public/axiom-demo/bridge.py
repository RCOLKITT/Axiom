"""Bridge between the site's live demo and Axiom, run by Pyodide in a Web Worker.

Calls the same model-free functions the MCP server offers. Nothing here leaves
the visitor's browser.
"""

import json
import math
import os
from pathlib import Path

import axiom
from axiom.mcp import tools

ROOT = Path("/project")
ROOT.mkdir(exist_ok=True)
os.chdir(ROOT)

OPERATIONS = {
    "verify": tools.verify_function,
    "draft": tools.suggest_spec,
    "score": tools.score,
}


SAFE_INTEGER = 2**53 - 1
NUMBER_TAG = "$number"


def _for_javascript(value: object) -> object:
    """Replace numbers JavaScript would change or reject with their text.

    Args:
        value: A result, possibly nested.

    Returns:
        The same structure, with each integer beyond the range JavaScript holds
        exactly, and each float that is not finite, as {"$number": its text}.
        Strings are left alone, so the page can tell the two apart.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and abs(value) > SAFE_INTEGER:
        return {NUMBER_TAG: str(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return {NUMBER_TAG: str(value)}
    if isinstance(value, dict):
        return {str(key): _for_javascript(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_for_javascript(item) for item in value]
    return value


def version() -> str:
    """Return the version of Axiom that is loaded."""
    return axiom.__version__


def run(operation: str, payload: str) -> str:
    """Run one operation and return its result as JSON text.

    Args:
        operation: One of the names in OPERATIONS.
        payload: The operation's arguments, as JSON text.

    Returns:
        JSON text: ok and result, or ok false and an error message.
    """
    try:
        result = OPERATIONS[operation](ROOT, json.loads(payload))
        return json.dumps({"ok": True, "result": _for_javascript(result)}, default=repr)
    except Exception as error:  # every failure is shown to the visitor
        return json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"})
