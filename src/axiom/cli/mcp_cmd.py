"""MCP server command for Axiom."""

from __future__ import annotations

from pathlib import Path

import click


@click.command(name="mcp-server")
@click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
    help="Project directory the tools may read from (default: current directory)",
)
def mcp_server(root: Path) -> None:
    """Start the Axiom MCP server on stdio.

    Lets a coding agent verify code against a spec, test an invariant, score a
    spec and draft a spec from code. The tools call no model and write nothing
    to the ledger; verification does run the code being checked.

    \b
    Add it to Claude Code with:
        claude mcp add axiom -- axiom mcp-server
    """
    from axiom.mcp.server import serve_stdio

    serve_stdio(root)
