"""The 'axiom ledger' command group."""

from __future__ import annotations

import click

from axiom._generated import pluralize
from axiom.config import load_settings
from axiom.errors import AxiomError
from axiom.verify.ledger import CheckCounts, read_entries, verify_chain


def _format_counts(counts: CheckCounts) -> str:
    """Format check counts, naming every check that did not pass.

    Args:
        counts: Outcome counts for one kind of check.

    Returns:
        Text such as "5 passed, 1 skipped".
    """
    parts = [f"{counts.passed} passed"]
    for label, value in (
        ("failed", counts.failed),
        ("errored", counts.errored),
        ("skipped", counts.skipped),
    ):
        if value:
            parts.append(f"{value} {label}")
    return ", ".join(parts)


@click.group()
def ledger() -> None:
    """Inspect the verification ledger."""


@ledger.command(name="show")
@click.option("--spec", "spec_name", help="Only show entries for this spec")
@click.option("--limit", "-n", default=20, show_default=True, help="Maximum entries to show")
def show(spec_name: str | None, limit: int) -> None:
    """Show recorded verifications, most recent first.

    \b
    Examples:
      axiom ledger show
      axiom ledger show --spec validate_email -n 5
    """
    path = load_settings().get_ledger_path()
    try:
        entries = read_entries(path)
    except AxiomError as e:
        raise click.ClickException(str(e)) from e

    if spec_name:
        entries = [e for e in entries if e.spec_name == spec_name]
    if not entries:
        click.echo("No verifications recorded.")
        return

    for entry in reversed(entries[-limit:]):
        status = "✓" if entry.success else "✗"
        if entry.nothing_verified:
            status = "⊘"
        if entry.success and entry.spec_approved is False:
            # The checks passed, but not against a spec a person had agreed to.
            status = "⊘"
        click.echo(f"{status} #{entry.index} {entry.spec_name}  {entry.timestamp}")
        if entry.spec_approved is False:
            click.echo("    spec:       not approved when this was recorded; not a verified result")
        click.echo(f"    examples:   {_format_counts(entry.examples)}")
        click.echo(f"    invariants: {_format_counts(entry.invariants)}")
        if entry.adversarial_error:
            click.echo(f"    adversarial: requested but did not run ({entry.adversarial_error})")
        if entry.adversarial:
            adv = entry.adversarial
            click.echo(
                f"    adversarial: {adv.proposed} proposed, {adv.confirmed} broke an invariant, "
                f"{adv.rejected} held, {adv.raised} raised, {adv.invalid} unusable"
                + (f", {adv.incomplete} did not complete" if adv.incomplete else "")
                + f" ({adv.model})"
            )
        if entry.cross_vendor_error:
            click.echo(f"    cross-vendor: requested but did not run ({entry.cross_vendor_error})")
        if entry.cross_vendor:
            cv = entry.cross_vendor
            click.echo(
                f"    cross-vendor: {cv.proposed} tests, {cv.agreed} agreed, "
                f"{cv.disputed} disagreed, {cv.unsound} contradicted the spec, "
                f"{cv.invalid} unusable"
                + (f", {cv.incomplete} did not complete" if cv.incomplete else "")
                + f" ({cv.model}, {cv.provider})"
            )
        if entry.constitution_violations:
            click.echo(
                f"    constitution: {pluralize(entry.constitution_violations, 'rule')} broken"
                + ("; the code was not run" if entry.code_not_run else "")
            )
        if entry.nothing_verified:
            click.echo("    not verified: no check ran")
        if entry.not_assessed:
            click.echo(f"    not assessed: {entry.not_assessed} asked for but never checked")
        if entry.gate:
            click.echo(
                f"    quality gate: {entry.gate.tolerated} tolerated, "
                f"{entry.gate.exempted} exempted"
                + (
                    f", {entry.gate.accepted} accepted as false positive"
                    if entry.gate.accepted
                    else ""
                )
            )
        hashes = f"    spec {entry.spec_hash[:12]}  code {entry.code_hash[:12]}"
        if entry.constitution_hash:
            hashes += f"  constitution {entry.constitution_hash[:12]}"
        click.echo(hashes)


@ledger.command(name="verify")
def verify() -> None:
    """Check that the ledger has not been edited.

    Exits with an error if any entry was changed, removed or reordered.
    Prints the head hash, which can be recorded elsewhere to detect
    truncation or a full rewrite.
    """
    path = load_settings().get_ledger_path()
    status = verify_chain(path)

    if not status.valid:
        raise click.ClickException(
            f"Ledger chain is broken at line {(status.broken_at or 0) + 1}: {status.reason}. "
            f"{pluralize(status.entries, 'earlier entry', 'earlier entries')} intact."
        )

    click.echo(f"✓ Ledger intact: {pluralize(status.entries, 'entry', 'entries')}")
    click.echo(f"  Head: {status.head_hash}")
