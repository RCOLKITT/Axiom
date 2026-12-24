"""The 'axiom approve' command."""

from __future__ import annotations

import getpass
from pathlib import Path

import click

from axiom.approval import agent_marker, approvals_path, latest_approvals, record_approval, state_of
from axiom.config import load_settings
from axiom.errors import AxiomError
from axiom.spec import parse_spec_file


def _default_name() -> str:
    """Return the name to record an approval under when none is given.

    Returns:
        The login name, or an empty string if it cannot be read.
    """
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return ""


def _status(spec_files: list[Path]) -> None:
    """Print whether each spec, as it is now, has been approved.

    Args:
        spec_files: The spec files to report on.

    Raises:
        AxiomError: If a spec or the approvals file cannot be read.
    """
    settings = load_settings()
    latest = latest_approvals(approvals_path(settings))
    if not settings.approval.required:
        click.echo(
            "Approval is not required in this project, so 'axiom verify' and 'axiom drift' "
            "ignore it. Set 'required = true' under [approval] in axiom.toml to enforce it."
        )
    if not spec_files:
        click.echo("No specs found.")
    for spec_file in spec_files:
        state = state_of(parse_spec_file(spec_file), latest)
        mark = click.style("✓", fg="green") if state.approved else click.style("✗", fg="red")
        shown = (
            spec_file.relative_to(Path.cwd()) if spec_file.is_relative_to(Path.cwd()) else spec_file
        )
        click.echo(f"  {mark} {shown}: {state.reason}")
        for line in state.loosened:
            click.echo(f"      loosened: {line}")


@click.command()
@click.argument("spec_file", required=False, type=click.Path(exists=True, dir_okay=False))
@click.option("--reason", default=None, help="Why this version of the spec is right")
@click.option("--by", "approved_by", default=None, help="Who is approving (default: your login)")
@click.option("--status", "show_status", is_flag=True, help="Show which specs are approved")
@click.option("--yes", is_flag=True, help="Do not ask for confirmation")
def approve(
    spec_file: str | None,
    reason: str | None,
    approved_by: str | None,
    show_status: bool,
    yes: bool,
) -> None:
    """Approve a spec as it is now, so code verified against it counts.

    A spec that changes after approval is unapproved again. Before recording,
    this lists every example and invariant the change removed or altered, since
    that is how failing code is made to pass.

    Approvals are kept in .axiom/approvals.jsonl; commit that file.

    Examples:

        axiom approve specs/clamp.axiom --reason "Agreed with the pricing team"

        axiom approve --status
    """
    try:
        if show_status:
            settings = load_settings()
            files = (
                [Path(spec_file)] if spec_file else sorted(settings.get_spec_dir().rglob("*.axiom"))
            )
            _status(files)
            return
        if not spec_file:
            raise click.UsageError("Name the spec file to approve, or pass --status.")
        marker = agent_marker()
        if marker:
            raise click.ClickException(
                f"'axiom approve' was started by a coding agent ({marker} is set). Approval is "
                "a person's decision: ask the user to review the spec and run this command "
                "in their own terminal."
            )
        if not reason:
            raise click.UsageError("An approval needs a reason. Pass one with --reason.")
        settings = load_settings()
        spec = parse_spec_file(Path(spec_file))
        path = approvals_path(settings)
        state = state_of(spec, latest_approvals(path))
        if state.approved:
            click.echo(f"{spec.spec_name} is already approved: {state.reason}.")
            return
        click.echo(
            f"{spec.spec_name}: {len(spec.examples)} example(s), "
            f"{len(spec.invariants)} invariant(s). {state.reason[0].upper()}{state.reason[1:]}."
        )
        if state.loosened:
            click.echo("This version loosens the one approved before it:")
            for line in state.loosened:
                click.echo(f"  - {line}")
        if not yes and not click.confirm("Approve this version?", default=False):
            click.echo("Not approved.")
            return
        approval = record_approval(path, spec, reason, approved_by or _default_name())
    except AxiomError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Approved {approval.spec} ({approval.spec_hash[:12]}) as {approval.approved_by}.")
    if not settings.approval.required:
        click.echo(
            "Note: approval is not required in this project yet. Set 'required = true' under "
            "[approval] in axiom.toml so 'axiom verify' and 'axiom drift' enforce it."
        )
