"""The 'axiom constitution' command group."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import click

from axiom._generated import pluralize
from axiom.config import load_settings
from axiom.constitution import (
    CONSTITUTION_TEMPLATE,
    check_code,
    load_constitution,
    spec_findings,
)
from axiom.errors import AxiomError
from axiom.gate import Finding, evaluate, format_decision
from axiom.spec import parse_spec_file
from axiom.spec.models import Spec


def _generated_artifacts(
    spec_file: Path, spec: Spec, generated_dir: Path
) -> list[tuple[Path, str]]:
    """Find every generated file for a spec, with the target it was built for.

    'axiom build' writes generated/<name>.py. 'axiom build-all' writes one file
    per target under generated/<language>/, named after the spec file.

    Args:
        spec_file: Path to the spec file.
        spec: The parsed spec.
        generated_dir: The project's generated code directory.

    Returns:
        (path, target) for each generated file that exists.
    """
    artifacts: list[tuple[Path, str]] = []
    direct = generated_dir / f"{spec.metadata.name}.py"
    if direct.is_file():
        artifacts.append((direct, spec.metadata.target or "python:function"))
    if generated_dir.is_dir():
        # __pycache__ and hidden directories hold compiled or tool files, not targets.
        language_dirs = sorted(
            path
            for path in generated_dir.iterdir()
            if path.is_dir() and not path.name.startswith(("_", "."))
        )
        for language_dir in language_dirs:
            for candidate in sorted(language_dir.glob(f"{spec_file.stem}.*")):
                if candidate.is_file():
                    artifacts.append((candidate, f"{language_dir.name}:function"))
    return artifacts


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
            findings = spec_findings(rules, spec)
            notes: list[str] = []
            artifacts = _generated_artifacts(spec_file, spec, settings.get_generated_dir())
            for code_path, target in artifacts:
                report = check_code(rules, code_path.read_text(encoding="utf-8"), target)
                shown = code_path.relative_to(settings.get_generated_dir())
                findings += [
                    Finding(rule=finding.rule, message=f"{shown}: {finding.message}")
                    for finding in report.findings
                ]
                if report.not_assessed:
                    notes.append(f"{shown}: not assessed: {', '.join(report.not_assessed)}")
            if not artifacts:
                notes.append("no generated code yet; only the spec's rules were checked")

            decision = evaluate(
                findings, spec.spec_name, rules.gate, rules.exemptions, date.today()
            )
            violations = [finding.message for finding in decision.blocking]
            click.echo(f"{'✗' if violations else '✓'} {spec.spec_name}")
            for violation in violations:
                click.echo(f"    {violation}")
            for line in format_decision(decision):
                click.echo(f"    {line}")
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
