"""A Model Context Protocol server over stdio.

Speaks JSON-RPC 2.0, one message per line, as the MCP stdio transport defines.
Only the tools capability is offered.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import IO, Any, TextIO

import structlog

from axiom import __version__
from axiom.errors import AxiomError
from axiom.mcp.tools import TOOLS

logger = structlog.get_logger()

# Newest first. A client asking for one of these gets it; any other gets the newest.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    """Build a JSON-RPC error response.

    Args:
        request_id: The id of the request that failed, or None if it is unknown.
        code: The JSON-RPC error code.
        message: What went wrong.

    Returns:
        The response message.
    """
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _call_tool(root: Path, params: dict[str, Any]) -> dict[str, Any]:
    """Run a tool and wrap what it returns, or why it failed, as a tool result.

    Args:
        root: The project directory.
        params: The tools/call parameters.

    Returns:
        A tool result. A failure inside the tool is a result with isError set,
        so the agent can read it and correct its call.

    Raises:
        KeyError: If the tool does not exist.
    """
    _, _, handler = TOOLS[params["name"]]
    arguments = params.get("arguments") or {}
    try:
        if not isinstance(arguments, dict):
            raise AxiomError("Tool arguments must be an object.")
        payload = handler(root, arguments)
    except (AxiomError, OSError, ValueError) as e:
        logger.warning("Tool call failed", tool=params["name"], error=str(e))
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except Exception as e:
        # One bad call must not end the session for every later one.
        logger.error("Tool call crashed", tool=params["name"], error=repr(e))
        text = f"The tool failed unexpectedly ({type(e).__name__}: {e}). Check its arguments."
        return {"content": [{"type": "text", "text": text}], "isError": True}
    text = json.dumps(payload, indent=2, default=repr)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle_message(root: Path, message: Any) -> dict[str, Any] | None:
    """Answer one JSON-RPC message.

    Args:
        root: The project directory tools may read from.
        message: The decoded message.

    Returns:
        The response, or None for a notification, which gets no response.
    """
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        request_id = message.get("id") if isinstance(message, dict) else None
        return _error(request_id, INVALID_REQUEST, "Not a JSON-RPC request.")
    if "id" not in message:
        return None

    request_id = message["id"]
    method = message["method"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(request_id, INVALID_PARAMS, "params must be an object.")

    result: dict[str, Any]
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "axiom", "version": __version__},
            "instructions": (
                "Axiom checks code against .axiom specs. After writing or changing a "
                "function that has a spec, call axiom_verify_function. Report NOT VERIFIED "
                "and the not_assessed list as they are; neither means the code passed."
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {"name": name, "description": description, "inputSchema": schema}
                for name, (description, schema, _) in TOOLS.items()
            ]
        }
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return _error(request_id, INVALID_PARAMS, f"Unknown tool: {name!r}")
        result = _call_tool(root, params)
    else:
        return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(root: Path, reader: IO[str], writer: IO[str]) -> None:
    """Answer messages from a stream until it closes.

    Args:
        root: The project directory tools may read from.
        reader: Where messages arrive, one JSON document per line.
        writer: Where responses go, one JSON document per line.
    """
    root = root.resolve()
    logger.info("MCP server started", root=str(root), tools=len(TOOLS))
    for line in reader:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: dict[str, Any] | None = _error(None, PARSE_ERROR, "Message is not JSON.")
        else:
            response = handle_message(root, message)
        if response is not None:
            writer.write(json.dumps(response, separators=(",", ":")) + "\n")
            writer.flush()


def reserve_stdout() -> TextIO:
    """Keep standard output for this program's own messages.

    Anything the checked code, its worker processes or the logger would print
    to standard output goes to standard error from here on.

    Returns:
        A stream that still writes to the original standard output.
    """
    reserved = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    return reserved


def serve_stdio(root: Path) -> None:
    """Serve on this process's standard input and output.

    Standard output carries the protocol and nothing else. Anything the checked
    code, its worker processes or the logger would print there is sent to
    standard error instead, so it cannot corrupt a message.

    Args:
        root: The project directory tools may read from.
    """
    protocol_out = reserve_stdout()
    # The project's constitution, decisions and cache are found from the working directory.
    os.chdir(root)
    serve(Path.cwd(), sys.stdin, protocol_out)
