"""The 'axiom speckit' commands."""

from __future__ import annotations

import json
import shlex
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
    "invalid": ("✗", "red"),
    "unapproved": ("✗", "red"),
}


@click.group()
def speckit() -> None:
    """Bring a GitHub Spec Kit project under Axiom's checks.

    Spec Kit records what to build as prose. These commands draft Axiom
    specs for the code a feature produced and report which features have
    verified specs. No model is called.
    """


@speckit.command(name="import")
@click.argument("directory", required=False, type=click.Path(exists=True, file_okay=False))
@click.option("--feature", help="Import one feature, by its directory name under specs/")
@click.option("--dry-run", is_flag=True, help="Show what would be written, write nothing")
@click.option("--json", "as_json", is_flag=True, help="Print the plan as JSON")
def import_command(
    directory: str | None, feature: str | None, dry_run: bool, as_json: bool
) -> None:
    """Draft Axiom specs for the code each Spec Kit feature wrote.

    Reads specs/<feature>/spec.md and tasks.md. For every Python file a task
    names, each public function gets a draft at specs/<feature>/axiom/, built
    from its signature, annotations and doctests, and the file is mapped to
    its specs under [hook.code] in axiom.toml. Existing specs are not
    overwritten.

    Scenarios, requirements and constitution principles are prose, so they
    are listed as not converted. Nothing is guessed.

    \b
    Examples:
      axiom speckit import
      axiom speckit import --dry-run
      axiom speckit import --feature 001-user-accounts
    """
    from axiom.speckit import apply_import, plan_import, read_project

    if as_json:
        structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    root = Path(directory or ".").resolve()
    try:
        settings = load_settings(root / "axiom.toml", search_parents=False)
        plan = plan_import(root, settings, read_project(root), feature)
        written = [] if dry_run else apply_import(root, settings, plan)
    except AxiomError as error:
        raise click.ClickException(str(error)) from error

    if as_json:
        report = plan.model_dump()
        report["written"] = written
        click.echo(json.dumps(report, indent=2))
        return

    verb = "Would draft" if dry_run else "Drafted"
    for draft in plan.drafts:
        stories = f", {', '.join(draft.stories)}" if draft.stories else ""
        click.echo(
            f"  {click.style('+', fg='green')} {draft.spec_path}  "
            f"({draft.code_path}{stories}; {draft.examples} example(s), "
            f"{draft.invariants} invariant(s))"
        )
    for path in plan.existing:
        click.echo(f"  = {path}  (already there, left alone)")
    if plan.not_converted:
        click.echo("\nNot converted:")
        for line in plan.not_converted:
            click.echo(f"  - {line}")
    if any("prose" in line for line in plan.not_converted):
        click.echo(
            "  Axiom checks an input against an expected output, or a checkable expression. "
            "A person turns prose into those, as examples and invariants in a draft."
        )
    mapped = "would map" if dry_run else "mapped"
    click.echo(
        f"\n{verb} {len(plan.drafts)} spec(s); {mapped} {len(plan.mappings)} code file(s) "
        "in axiom.toml."
        if plan.drafts or plan.mappings
        else "\nNothing to draft."
    )
    if plan.drafts and not dry_run:
        first = plan.drafts[0]
        # The paths are relative to the project, and verify reads its settings there.
        there = "" if root == Path.cwd().resolve() else f"  cd {shlex.quote(str(root))}\n"
        click.echo(
            "A draft holds only what the code states. Add examples from the feature's "
            "scenarios, then verify:\n"
            f"{there}"
            f"  axiom verify {first.spec_path} --code {first.code_path}\n"
            "  axiom speckit status"
        )


@speckit.command()
@click.argument("directory", required=False, type=click.Path(exists=True, file_okay=False))
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON")
def status(directory: str | None, as_json: bool) -> None:
    """Show which Spec Kit features have verified Axiom specs.

    Judges each feature's Axiom specs against the verification ledger, as
    'axiom drift' does. Nothing is run. Exits 1 unless every feature has
    specs and all of them are verified, and 2 if the ledger fails its
    integrity check.

    \b
    Examples:
      axiom speckit status
      axiom speckit status --json
    """
    from axiom.drift import DriftError
    from axiom.speckit import project_status, read_project

    if as_json:
        structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    root = Path(directory or ".").resolve()
    try:
        settings = load_settings(root / "axiom.toml", search_parents=False)
        features = project_status(root, settings, read_project(root))
    except DriftError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(2)
    except AxiomError as error:
        raise click.ClickException(str(error)) from error

    failed = not all(feature.verified for feature in features)
    if as_json:
        click.echo(json.dumps([feature.model_dump() for feature in features], indent=2))
        sys.exit(1 if failed else 0)

    for feature in features:
        mark = click.style("✓", fg="green") if feature.verified else click.style("✗", fg="red")
        title = f" — {feature.title}" if feature.title else ""
        click.echo(f"{mark} {feature.name}{title}")
        unclear = f" ({feature.unclear} need clarification)" if feature.unclear else ""
        click.echo(
            f"    {feature.stories} user stories, {feature.scenarios} scenarios, "
            f"{feature.requirements} requirements{unclear}, "
            f"{feature.tasks_done}/{feature.tasks} tasks done"
        )
        if not feature.specs:
            click.echo("    no Axiom spec. Run 'axiom speckit import'.")
        for spec in feature.specs:
            symbol, colour = _MARKS.get(spec.status, ("?", "yellow"))
            stories = f" [{', '.join(spec.stories)}]" if spec.stories else ""
            code = f" ({spec.code_path})" if spec.code_path else ""
            click.echo(
                f"    {click.style(symbol, fg=colour)} {spec.status:<13} "
                f"{spec.spec_path}{code}{stories}: {spec.reason}"
            )
            weak = "" if spec.examples else " No example yet, so no scenario is checked."
            click.echo(
                f"        checks {spec.examples} example(s), {spec.checks} invariant(s).{weak}"
            )
        if feature.specs and feature.stories_without_spec:
            click.echo(
                f"    no Axiom spec is tagged with: {', '.join(feature.stories_without_spec)}"
            )
    done = sum(feature.verified for feature in features)
    click.echo(f"\n{done} of {len(features)} feature(s) verified. Nothing was run.")
    sys.exit(1 if failed else 0)
