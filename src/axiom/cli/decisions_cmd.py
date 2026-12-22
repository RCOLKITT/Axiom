"""The 'axiom decisions' command group."""

from __future__ import annotations

import getpass

import click

from axiom.config import load_settings
from axiom.decisions import (
    PendingFinding,
    load_accepted,
    match_id,
    read_pending,
    record_decision,
    short_id,
)
from axiom.errors import AxiomError


def _default_name() -> str:
    """Return the name to record a decision under when none is given.

    Returns:
        The login name, or an empty string if it cannot be read.
    """
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return ""


@click.group()
def decisions() -> None:
    """Accept findings that are false positives, and see what was accepted.

    A finding from the adversarial review or the cross-vendor tests can be
    wrong. Accept it once, with a reason, and it stops failing the spec.
    Decisions are kept in .axiom/decisions.jsonl; commit that file.
    """


@decisions.command(name="pending")
def pending_command() -> None:
    """List the findings from the latest verifications that can be accepted."""
    settings = load_settings()
    pending = read_pending(settings.get_cache_dir())
    if not pending:
        click.echo("No findings waiting for a decision.")
        return
    for item in pending:
        click.echo(f"{short_id(item.id)}  {item.spec} [{item.rule}]")
        click.echo(f"    {item.message}")


@decisions.command(name="list")
def list_command() -> None:
    """List the findings that have been accepted and are still in force."""
    settings = load_settings()
    try:
        accepted = load_accepted(settings.get_decisions_path())
    except AxiomError as e:
        raise click.ClickException(str(e)) from e
    if not accepted:
        click.echo("No findings have been accepted.")
        return
    for decision in sorted(accepted.values(), key=lambda d: (d.spec, d.decided_at)):
        click.echo(f"{short_id(decision.id)}  {decision.spec} [{decision.rule}]")
        click.echo(f"    {decision.finding}")
        click.echo(
            f"    accepted by {decision.decided_by} on "
            f"{decision.decided_at.date().isoformat()}: {decision.reason}"
        )


@decisions.command(name="accept")
@click.argument("finding_id")
@click.option("--reason", required=True, help="Why the finding is acceptable")
@click.option("--by", "decided_by", default=None, help="Who is deciding (default: your login)")
def accept_command(finding_id: str, reason: str, decided_by: str | None) -> None:
    """Accept a finding as a false positive so it stops failing its spec.

    FINDING_ID is the id printed beside the finding, or its first characters.
    """
    settings = load_settings()
    try:
        finding = match_id(finding_id, read_pending(settings.get_cache_dir()))
        decision = record_decision(
            settings.get_decisions_path(),
            "accept",
            finding,
            reason,
            decided_by if decided_by is not None else _default_name(),
        )
    except AxiomError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"Accepted {short_id(decision.id)} for {decision.spec}: {decision.finding}")
    click.echo("It no longer fails the spec. Undo with 'axiom decisions revoke'.")


@decisions.command(name="revoke")
@click.argument("finding_id")
@click.option("--reason", required=True, help="Why the decision is being undone")
@click.option("--by", "decided_by", default=None, help="Who is deciding (default: your login)")
def revoke_command(finding_id: str, reason: str, decided_by: str | None) -> None:
    """Undo an accepted finding so it fails its spec again.

    FINDING_ID is the id shown by 'axiom decisions list', or its first characters.
    """
    settings = load_settings()
    try:
        accepted = match_id(finding_id, list(load_accepted(settings.get_decisions_path()).values()))
        decision = record_decision(
            settings.get_decisions_path(),
            "revoke",
            PendingFinding(
                id=accepted.id, spec=accepted.spec, rule=accepted.rule, message=accepted.finding
            ),
            reason,
            decided_by if decided_by is not None else _default_name(),
        )
    except AxiomError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"Revoked {short_id(decision.id)} for {decision.spec}: {decision.finding}")
    click.echo("It will fail the spec again the next time it is found.")
