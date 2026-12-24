"""The 'axiom drift' command."""

from __future__ import annotations

import sys
from pathlib import Path

import click
import structlog

from axiom.config import load_settings
from axiom.errors import AxiomError

_MARKS = {
    "verified": ("✓", "green"),
    "drift": ("✗", "red"),
    "unverified": ("?", "yellow"),
    "unimplemented": ("○", "yellow"),
    "undocumented": ("○", "yellow"),
    "invalid": ("✗", "red"),
    "unapproved": ("✗", "red"),
}


@click.command()
@click.argument("spec_dir", required=False, type=click.Path(exists=True, file_okay=False))
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON")
@click.option(
    "--strict",
    is_flag=True,
    help="Also fail on specs with no code and code with no spec",
)
def drift(spec_dir: str | None, as_json: bool, strict: bool) -> None:
    """Show which specs and code no longer match what was last verified.

    Compares each spec and its code with the verification ledger. Nothing is
    run and no model is called, so it is quick enough for every CI run.

    \b
      verified       matches its last verification, which passed
      drift          spec, code or constitution changed since it last passed
      unverified     never verified, or its last verification did not pass
      unimplemented  a spec with no code
      undocumented   generated code with no spec

    Exits 1 if anything has drifted, is unverified or cannot be read. With
    --strict, also if anything is unimplemented or undocumented. Exits 2 if
    the ledger fails its integrity check.

    \b
    Examples:
      axiom drift
      axiom drift specs/ --json
      axiom drift --strict
    """
    from axiom.drift import DriftError, Status, check_drift

    if as_json:
        # Keep stdout for the report alone, whatever the log level.
        structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    root = Path.cwd()
    try:
        settings = load_settings(root / "axiom.toml", search_parents=False)
        report = check_drift(root, settings, Path(spec_dir) if spec_dir else None)
    except DriftError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(2)
    except AxiomError as error:
        raise click.ClickException(str(error)) from error

    failing = {Status.DRIFT, Status.UNVERIFIED, Status.INVALID, Status.UNAPPROVED}
    if strict:
        failing |= {Status.UNIMPLEMENTED, Status.UNDOCUMENTED}
    failed = any(item.status in failing for item in report.items)

    if as_json:
        click.echo(report.model_dump_json(indent=2, exclude_none=True))
        sys.exit(1 if failed else 0)

    for item in report.items:
        mark, colour = _MARKS[item.status.value]
        name = item.code_path or item.spec_path or ""
        if item.spec and item.code_path:
            name = f"{item.spec} ({item.code_path})"
        elif item.spec:
            name = f"{item.spec} ({item.spec_path})"
        click.echo(
            f"  {click.style(mark, fg=colour)} {item.status.value:<13} {name}: {item.reason}"
        )
        for line in item.loosened:
            click.echo(f"      loosened: {line}")
        if item.action:
            click.echo(f"      {item.action}")
    for line in report.not_tracked:
        click.echo(f"  - not tracked   {line}")
    if not report.items and not report.not_tracked:
        click.echo("No specs or generated code found.")
        return

    counts = ", ".join(
        f"{report.count(status)} {status.value}" for status in Status if report.count(status)
    )
    noun = "entry" if report.ledger_entries == 1 else "entries"
    click.echo(f"\n{counts}. Judged from {report.ledger_entries} ledger {noun}; nothing was run.")
    sys.exit(1 if failed else 0)
