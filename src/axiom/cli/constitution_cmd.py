"""The 'axiom constitution' command group."""

from __future__ import annotations

from pathlib import Path

import click

from axiom._generated import pluralize
from axiom.config import load_settings
from axiom.constitution import (
    CONSTITUTION_TEMPLATE,
    check_code,
    check_spec,
    load_constitution,
)
from axiom.errors import AxiomError
from axiom.spec import parse_spec_file


@click.group()
def constitution() -> None:
    """Manage the project constitution: rules every build must obey."""


@constitution.command(name="init")
@click.option("--force", is_flag=True, help="Replace an existing constitution")
def init(force: bool) -> None:
    """Write a starter constitution to .axiom/constitution.yaml."""
    path = load_settings().get_constitution_path()
    if path.exists() and not force:
        raise click.ClickException(
            f"{path} already exists. Edit it, or pass --force to replace it with the template."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CONSTITUTION_TEMPLATE, encoding="utf-8")
    click.echo(f"✓ Wrote {path}")
    click.echo("  Edit the rules, then run 'axiom constitution check' to see what breaks them.")


@constitution.command(name="check")
@click.argument("spec_path", type=click.Path(exists=True), required=False)
def check(spec_path: str | None) -> None:
    """Check specs, and their generated code where it exists, against the constitution.

    SPEC_PATH is a spec file or a directory of specs. It defaults to the
    project's spec directory. Nothing is built and no code is run.
    """
    try:
        settings = load_settings()
        rules = load_constitution(settings.get_constitution_path())
        if rules is None:
            raise click.ClickException(
                f"No constitution found at {settings.get_constitution_path()}. "
                "Run 'axiom constitution init' to create one."
            )

        root = Path(spec_path) if spec_path else settings.get_spec_dir()
        spec_files = sorted(root.rglob("*.axiom")) if root.is_dir() else [root]
        if not spec_files:
            raise click.ClickException(f"No .axiom files found in {root}.")

        broken = 0
        for spec_file in spec_files:
            spec = parse_spec_file(spec_file)
            violations = check_spec(rules, spec)
            notes: list[str] = []
            code_path = settings.get_generated_dir() / f"{spec.metadata.name}.py"
            if code_path.exists():
                report = check_code(
                    rules,
                    code_path.read_text(encoding="utf-8"),
                    spec.metadata.target or "python:function",
                )
                violations += report.violations
                if report.not_assessed:
                    notes.append(
                        f"not assessed for {spec.metadata.target}: {', '.join(report.not_assessed)}"
                    )
            else:
                notes.append("no generated code yet; only the spec's rules were checked")

            click.echo(f"{'✗' if violations else '✓'} {spec.spec_name}")
            for violation in violations:
                click.echo(f"    {violation}")
            for note in notes:
                click.echo(f"    ({note})")
            broken += bool(violations)
    except AxiomError as e:
        raise click.ClickException(str(e)) from e

    if broken:
        raise click.ClickException(
            f"{pluralize(broken, 'spec')} of {len(spec_files)} break the constitution"
        )
    click.echo(f"✓ {pluralize(len(spec_files), 'spec')} checked; none break the constitution")
