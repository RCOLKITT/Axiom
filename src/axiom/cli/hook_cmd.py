"""Agent write hook commands for Axiom."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import click
import structlog

from axiom.errors import AxiomError

logger = structlog.get_logger()

_ROOT_OPTION = click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Project directory (default: $CLAUDE_PROJECT_DIR, else the current directory)",
)


def _project_root(root: Path | None) -> Path:
    """Choose the project directory.

    Args:
        root: The --root option, if given.

    Returns:
        The option, else the directory the agent host names, else the current one.
    """
    if root is not None:
        return root.resolve()
    named = os.environ.get("CLAUDE_PROJECT_DIR")
    return Path(named).resolve() if named and Path(named).is_dir() else Path.cwd()


@click.group()
def hook() -> None:
    """Check a coding agent's file writes against specs and the constitution."""


@hook.command()
@_ROOT_OPTION
def run(root: Path | None) -> None:
    """Answer one hook event read from standard input.

    Called by the agent host, not by a person. Before a write it refuses
    banned calls, imports and patterns, and edits to the ledger or decisions
    file. After a write it verifies the specs the file belongs to and hands
    any failure back to the agent. No model is called and nothing is recorded.
    """
    from axiom.hook import ANSWER_DEADLINE_SECONDS, handle_event_within
    from axiom.mcp.server import reserve_stdout
    from axiom.verify.isolation import stop_all_workers

    answer = reserve_stdout()
    # On a failure the agent reads standard error. What the checked code prints
    # and routine log lines are kept out of it; warnings and the report are not.
    report = os.fdopen(os.dup(2), "w", encoding="utf-8")
    silence = os.open(os.devnull, os.O_WRONLY)
    os.dup2(silence, 1)
    os.dup2(silence, 2)
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING),
        logger_factory=structlog.PrintLoggerFactory(file=report),
    )
    project = _project_root(root)
    try:
        # The constitution, decisions and cache are found from the working directory.
        os.chdir(project)
        response = handle_event_within(project, sys.stdin.read(), ANSWER_DEADLINE_SECONDS)
    except AxiomError as error:
        # Exit code 1 shows the message to the user and lets the agent carry on.
        click.echo(f"Axiom hook could not check this write: {error}", file=report)
        sys.exit(1)
    except Exception as error:  # A fault in the hook must not stop the agent's work.
        logger.error("Agent write hook failed", error=repr(error))
        click.echo(
            f"Axiom hook failed unexpectedly ({type(error).__name__}: {error}).", file=report
        )
        sys.exit(1)
    if response.stdout:
        answer.write(response.stdout + "\n")
        answer.flush()
    if response.stderr:
        click.echo(response.stderr, file=report)
    stop_all_workers()
    sys.exit(response.exit_code)


@hook.command()
@_ROOT_OPTION
@click.option(
    "--command",
    default=None,
    help="Command the agent host runs (default: 'axiom hook run'), e.g. 'uv run axiom hook run'",
)
def install(root: Path | None, command: str | None) -> None:
    """Register the hook in .claude/settings.json for Claude Code.

    Keeps the file's other settings and hooks. Running it again replaces the
    entries it added before.
    """
    from axiom.hook import DEFAULT_COMMAND
    from axiom.hook import install as install_hook

    try:
        path = install_hook(_project_root(root), command or DEFAULT_COMMAND)
    except AxiomError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Installed the Axiom hook in {path}.")
    click.echo("It runs before and after every Write, Edit and MultiEdit call.")
    click.echo("If Claude Code is already running, start a new session so it loads the hook.")
