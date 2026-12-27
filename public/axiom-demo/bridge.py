"""Bridge between the site's live demo and Axiom, run by Pyodide in a Web Worker.

Calls the same model-free functions the MCP server offers. Nothing here leaves
the visitor's browser.
"""

import json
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
        return json.dumps({"ok": True, "result": result}, default=repr)
    except Exception as error:  # every failure is shown to the visitor
        return json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"})
