"""The 'axiom verify' command."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import click
import structlog

from axiom._generated import pluralize
from axiom.approval import ApprovalState, approvals_path, describe, state_for
from axiom.config import load_settings
from axiom.decisions import clear_pending, format_pending, remember_pending
from axiom.errors import AxiomError
from axiom.escape.verifier import HandWrittenVerificationResult, verify_hand_written_interface
from axiom.sandbox.config import SandboxConfig
from axiom.sandbox.docker import DockerSandbox, create_sandbox
from axiom.spec import parse_spec_file
from axiom.spec.models import Spec
from axiom.spec.resolver import CycleError, get_build_order
from axiom.verify.adversarial import (
    AdversarialResult,
    failure_summary,
    format_adversarial_result,
    run_adversarial_review,
)
from axiom.verify.coverage import OUTCOME_ICON, Outcome, outcome_of
from axiom.verify.cross_vendor import (
    CrossVendorResult,
    format_cross_vendor_result,
    run_cross_vendor_verification,
)
from axiom.verify.cross_vendor import failure_summary as cross_vendor_failure_summary
from axiom.verify.harness import constitution_violations, final_gate, verify_spec
from axiom.verify.interactive import (
    analyze_failure,
    format_failure_summary,
    format_interactive_failure,
)
from axiom.verify.ledger import record_verification
from axiom.verify.reporter import format_result, format_summary

if TYPE_CHECKING:
    from axiom.config.settings import Settings
    from axiom.verify.models import VerificationResult

logger = structlog.get_logger()


@click.command()
@click.argument("spec_path", type=click.Path(exists=True))
@click.option(
    "--code",
    "-c",
    type=click.Path(exists=True),
    help="Path to code file (default: generated/<name>.py)",
)
@click.option("--examples/--no-examples", default=True, help="Run example tests")
@click.option("--invariants/--no-invariants", default=True, help="Run invariant tests")
@click.option("--max-examples", "-n", type=int, help="Max Hypothesis examples per invariant")
@click.option(
    "--include-escape-hatches/--no-escape-hatches",
    default=False,
    help="Also verify hand-written module interfaces",
)
@click.option(
    "--sandboxed/--no-sandboxed",
    default=False,
    help="Run verification in an isolated sandbox (Docker if available)",
)
@click.option(
    "--interactive/--no-interactive",
    default=True,
    help="Show interactive failure analysis with suggestions",
)
@click.option(
    "--adversarial",
    is_flag=True,
    help="Have a model propose inputs that break the code, then run each one (single spec)",
)
@click.option("--adversarial-model", help="Model that proposes the adversarial inputs")
@click.option(
    "--cross-vendor",
    is_flag=True,
    help="Have a model from another vendor write tests from the spec alone, then run them (single spec)",
)
@click.option(
    "--cross-vendor-model",
    help="Model from another vendor that writes the tests, as provider/model-name",
)
@click.pass_context
def verify(
    ctx: click.Context,
    spec_path: str,
    code: str | None,
    examples: bool,
    invariants: bool,
    max_examples: int | None,
    include_escape_hatches: bool,
    sandboxed: bool,
    interactive: bool,
    adversarial: bool,
    adversarial_model: str | None,
    cross_vendor: bool,
    cross_vendor_model: str | None,
) -> None:
    """Verify generated code against a spec file or directory.

    When given a directory, verifies all specs in dependency order.

    Runs example-based tests and property-based invariant checks
    to ensure the generated code satisfies the specification.

    With --include-escape-hatches, also verifies that hand-written modules
    export the interfaces declared in spec dependencies.

    With --sandboxed, runs verification in an isolated environment (Docker
    if available, otherwise subprocess with resource limits).

    With --interactive (default), shows detailed failure analysis with
    actionable suggestions for fixing issues.

    With --adversarial, a model reads the spec and the code and proposes
    inputs it expects to break the code. Each input is executed, and only
    one whose output violates an invariant check fails verification.

    With --cross-vendor, a model from a different vendor than the one that
    wrote the code reads only the spec and writes test cases. Each is run
    against the code, and a test the code does not pass fails verification.

    \b
    Examples:
      axiom verify specs/validate_email.axiom
      axiom verify specs/user_crud/              # Verify all specs in directory
      axiom verify specs/my_spec.axiom --code src/my_module.py
      axiom verify specs/my_spec.axiom --no-invariants
      axiom verify specs/my_spec.axiom --max-examples 50
      axiom verify specs/my_spec.axiom --include-escape-hatches
      axiom verify specs/my_spec.axiom --sandboxed
      axiom verify specs/my_spec.axiom --no-interactive  # Simple output
      axiom verify specs/my_spec.axiom --adversarial
      axiom verify specs/my_spec.axiom --cross-vendor --cross-vendor-model openai/<model>
    """
    path = Path(spec_path)
    verbose = ctx.obj.get("verbose", False)

    if sandboxed:
        if adversarial or load_settings().verification.adversarial:
            raise click.UsageError(
                "Adversarial review cannot run with --sandboxed yet. "
                "Drop one of them, or turn off 'adversarial' in axiom.toml for this run."
            )
        if cross_vendor or load_settings().verification.cross_vendor:
            raise click.UsageError(
                "Cross-vendor verification cannot run with --sandboxed yet. "
                "Drop one of them, or turn off 'cross_vendor' in axiom.toml for this run."
            )
        click.echo("Running verification in sandbox mode...")
        _verify_sandboxed(path, code, verbose)
        return

    try:
        # Load settings
        settings = load_settings()

        # Override settings based on flags
        settings.verification.run_examples = examples
        settings.verification.run_invariants = invariants
        if max_examples is not None:
            settings.verification.hypothesis_max_examples = max_examples
        if adversarial:
            settings.verification.adversarial = True
        if adversarial_model:
            settings.verification.adversarial_model = adversarial_model
        if cross_vendor:
            settings.verification.cross_vendor = True
        if cross_vendor_model:
            settings.verification.cross_vendor_model = cross_vendor_model

        if path.is_dir():
            if settings.verification.cross_vendor:
                raise click.ClickException(
                    "--cross-vendor verifies one spec at a time. Pass a spec file, not a directory."
                )
            if settings.verification.adversarial:
                raise click.ClickException(
                    "--adversarial verifies one spec at a time. Pass a spec file, not a directory."
                )
            # Verify all specs in directory
            _verify_directory(ctx, path, settings, verbose, include_escape_hatches, interactive)
        else:
            # Verify single spec
            _verify_single_spec(
                ctx, path, code, settings, verbose, include_escape_hatches, interactive
            )

    except CycleError as e:
        raise click.ClickException(str(e)) from None
    except AxiomError as e:
        raise click.ClickException(str(e)) from None
    except click.ClickException:
        raise
    except Exception as e:
        logger.exception("Unexpected error during verification")
        raise click.ClickException(f"Verification failed: {e}") from None


def _record(
    spec: Spec,
    code: str,
    result: VerificationResult,
    settings: Settings,
    adversarial: AdversarialResult | None = None,
    adversarial_error: str | None = None,
    cross_vendor: CrossVendorResult | None = None,
    cross_vendor_error: str | None = None,
) -> ApprovalState | None:
    """Append a verification result to the ledger when the ledger is enabled.

    Args:
        spec: The spec that was verified.
        code: The code that was verified.
        result: The verification outcome.
        settings: Axiom settings.
        adversarial: The adversarial review outcome, if one ran.
        adversarial_error: Why a requested review did not run, if it did not.
        cross_vendor: The cross-vendor verification outcome, if one ran.
        cross_vendor_error: Why a requested cross-vendor verification did not run.

    Returns:
        The spec's approval state, or None when the project does not require approval.

    Raises:
        ConfigError: If approval is required and the approvals file is not valid.
    """
    approval = state_for(spec, approvals_path(settings)) if settings.approval.required else None
    if settings.verification.enable_ledger:
        record_verification(
            settings.get_ledger_path(),
            spec,
            code,
            result,
            adversarial,
            adversarial_error,
            cross_vendor,
            cross_vendor_error,
            approval.approved if approval else None,
        )
    return approval


def _verify_directory(
    ctx: click.Context,
    directory: Path,
    settings: Settings,
    verbose: bool,
    include_escape_hatches: bool,
    interactive: bool,
) -> None:
    """Verify all specs in a directory in dependency order.

    Args:
        ctx: Click context.
        directory: Path to the directory.
        settings: Axiom settings.
        verbose: Whether to show verbose output.
        include_escape_hatches: Whether to verify hand-written interfaces.
        interactive: Whether to show interactive failure analysis.
    """
    click.echo(f"Verifying specs in: {directory}")
    if include_escape_hatches:
        click.echo("(including escape hatch verification)")
    click.echo("")

    results = []
    escape_hatch_results: list[HandWrittenVerificationResult] = []
    total = 0
    success = 0
    no_code = 0
    errored = 0
    not_approved = 0
    unapproved_passes = 0

    for name, spec, _spec_path in get_build_order(directory):
        total += 1

        # Find corresponding code
        code_path = settings.get_generated_dir() / f"{spec.metadata.name}.py"
        if not code_path.exists():
            click.echo(f"    ⊘ {name} — not verified (code not found: {code_path})")
            no_code += 1
            continue

        try:
            code_content = code_path.read_text(encoding="utf-8")
            result = verify_spec(spec, code_content, settings)
            approval = _record(spec, code_content, result, settings)
            results.append(result)
            unapproved = approval is not None and not approval.approved
            not_approved += unapproved

            # Brief output. A spec with no failures and no check that ran is not a pass.
            outcome = outcome_of(result)
            click.echo(
                f"    {OUTCOME_ICON[outcome]} {name} — "
                f"{result.examples_passed}/{result.examples_total} examples, "
                f"{result.invariants_passed}/{result.invariants_total} invariants"
                + (f", {len(result.not_assessed)} not assessed" if result.not_assessed else "")
                + (" — not verified: no check ran" if outcome is Outcome.NOT_VERIFIED else "")
                + (" — spec not approved" if unapproved else "")
            )

            if approval is not None and unapproved:
                click.echo(f"        {approval.reason}")
                for line in approval.loosened:
                    click.echo(f"        loosened: {line}")
                unapproved_passes += outcome is Outcome.PASSED

            # A pass against a spec nobody approved is not counted as one.
            if outcome is Outcome.PASSED and not unapproved:
                success += 1

            # Verify escape hatches if requested
            if include_escape_hatches:
                escape_results = _verify_escape_hatches(spec, directory.parent, verbose)
                escape_hatch_results.extend(escape_results)

        except Exception as e:
            click.echo(f"    ✗ {name}: {e}")
            logger.debug("Verification failed", spec=name, error=str(e))
            errored += 1

    # Summary
    click.echo("")
    click.echo(f"Verify complete: {success}/{total} specs passed")
    if not_approved:
        click.echo(
            f"Not approved: {pluralize(not_approved, 'spec')}. A pass against a spec no person "
            "has approved is not counted. Run 'axiom approve --status'."
        )
    if no_code:
        click.echo(f"Not verified: {pluralize(no_code, 'spec')} with no generated code")
    if errored:
        click.echo(f"Could not be verified: {pluralize(errored, 'spec')} (see errors above)")

    if results:
        click.echo(format_summary(results, unapproved_passes))

    # Show escape hatch results
    if escape_hatch_results:
        click.echo("")
        click.echo("Escape Hatch Verification:")
        for eh_result in escape_hatch_results:
            status = "✓" if eh_result.interface_matches else "✗"
            click.echo(f"    {status} {eh_result.module_name}")
            if not eh_result.interface_matches:
                if eh_result.missing_exports:
                    click.echo(f"        Missing: {', '.join(eh_result.missing_exports)}")
                if eh_result.type_mismatches:
                    for mismatch in eh_result.type_mismatches:
                        click.echo(f"        Mismatch: {mismatch}")
                if eh_result.error_message:
                    click.echo(f"        Error: {eh_result.error_message}")

    # A spec that could not be verified is a failure, not a gap in the list.
    failed = sum(1 for r in results if not r.success) + errored
    escape_failed = len([r for r in escape_hatch_results if not r.interface_matches])

    if failed > 0 or escape_failed > 0:
        msg_parts = []
        if failed > 0:
            msg_parts.append(pluralize(failed, "spec"))
        if escape_failed > 0:
            msg_parts.append(pluralize(escape_failed, "escape hatch", "escape hatches"))
        raise click.ClickException(f"{' and '.join(msg_parts)} failed verification")
    if not_approved:
        raise click.ClickException(
            f"{pluralize(not_approved, 'spec')} passed against a version no person has approved"
        )


def _verify_single_spec(
    ctx: click.Context,
    spec_file: Path,
    code: str | None,
    settings: Settings,
    verbose: bool,
    include_escape_hatches: bool,
    interactive: bool,
) -> None:
    """Verify a single spec file.

    Args:
        ctx: Click context.
        spec_file: Path to the spec file.
        code: Optional path to code file.
        settings: Axiom settings.
        verbose: Whether to show verbose output.
        include_escape_hatches: Whether to verify hand-written interfaces.
        interactive: Whether to show interactive failure analysis.
    """
    # Parse spec
    click.echo(f"Loading spec: {spec_file.name}")
    spec = parse_spec_file(spec_file)

    # Determine code path
    if code:
        code_path = Path(code)
    else:
        generated_dir = settings.get_generated_dir()
        code_path = generated_dir / f"{spec.metadata.name}.py"

    # Check code exists
    if not code_path.exists():
        raise click.ClickException(
            f"Code file not found: {code_path}\n"
            f"Run 'axiom build {spec_file}' first to generate the code."
        )

    # Read code
    code_content = code_path.read_text(encoding="utf-8")

    # Run verification
    click.echo(f"Verifying: {spec.spec_name}")
    click.echo(f"Code: {code_path}")
    click.echo("")

    result = verify_spec(spec, code_content, settings)

    # The model-backed passes only run against code that already passes the spec's own
    # checks. Both are attempted, so one that cannot run does not hide the other's result.
    adversarial: AdversarialResult | None = None
    cross: CrossVendorResult | None = None
    did_not_run: list[AxiomError] = []
    adversarial_error: str | None = None
    cross_vendor_error: str | None = None
    if settings.verification.adversarial and result.success:
        try:
            adversarial = run_adversarial_review(spec, code_content, settings)
        except AxiomError as e:
            adversarial_error = str(e)
            did_not_run.append(e)
    if settings.verification.cross_vendor and result.success:
        try:
            cross = run_cross_vendor_verification(spec, code_content, settings)
        except AxiomError as e:
            cross_vendor_error = str(e)
            did_not_run.append(e)
    decision = final_gate(result, adversarial, cross)
    approval = _record(
        spec,
        code_content,
        result,
        settings,
        adversarial,
        adversarial_error,
        cross,
        cross_vendor_error,
    )

    # Display results
    output = format_result(result, verbose=verbose)
    click.echo(output)
    if adversarial:
        click.echo("")
        click.echo(format_adversarial_result(adversarial))
    if cross:
        click.echo("")
        click.echo(format_cross_vendor_result(cross))
    unapproved = describe(approval, str(spec_file)) if approval else []
    if unapproved:
        click.echo("")
        for line in unapproved:
            click.echo(line)
    pending = remember_pending(settings.get_cache_dir(), spec.spec_name, decision)
    if pending:
        click.echo("")
        for line in format_pending(pending):
            click.echo(line)

    # Show interactive failure analysis if verification failed
    if not result.success and interactive:
        click.echo("")
        failures = analyze_failure(result, spec, code_content)
        for failure in failures:
            click.echo(format_interactive_failure(failure, verbose=verbose))
            click.echo("")
        click.echo(format_failure_summary(failures, spec.spec_name))

    # Verify escape hatches if requested
    escape_failed = False
    if include_escape_hatches:
        project_root = spec_file.parent.parent  # Assume specs/ is one level down
        escape_results: list[HandWrittenVerificationResult] = _verify_escape_hatches(
            spec, project_root, verbose
        )

        if escape_results:
            click.echo("")
            click.echo("Escape Hatch Verification:")
            for eh_result in escape_results:
                status = "✓" if eh_result.interface_matches else "✗"
                click.echo(f"    {status} {eh_result.module_name}")
                if not eh_result.interface_matches:
                    escape_failed = True
                    if eh_result.missing_exports:
                        click.echo(f"        Missing: {', '.join(eh_result.missing_exports)}")
                    if eh_result.type_mismatches:
                        for mismatch in eh_result.type_mismatches:
                            click.echo(f"        Mismatch: {mismatch}")
                    if eh_result.error_message:
                        click.echo(f"        Error: {eh_result.error_message}")

    if did_not_run:
        raise did_not_run[0]
    review_failure = failure_summary(adversarial) if adversarial else None
    cross_failure = cross_vendor_failure_summary(cross) if cross else None
    if (review_failure or cross_failure) and not decision.passed:
        raise click.ClickException("\n".join(m for m in (review_failure, cross_failure) if m))
    if not result.success or escape_failed:
        raise click.ClickException("Verification failed")
    if unapproved:
        raise click.ClickException(
            "The checks passed, but against a spec no person has approved, so this is not "
            "a verified result."
        )


def _verify_escape_hatches(
    spec: Spec,
    project_root: Path,
    verbose: bool,
) -> list[HandWrittenVerificationResult]:
    """Verify hand-written module interfaces for a spec.

    Args:
        spec: The parsed spec.
        project_root: Project root for resolving paths.
        verbose: Whether to show verbose output.

    Returns:
        List of HandWrittenVerificationResult objects.
    """
    results: list[HandWrittenVerificationResult] = []

    # Get hand-written dependencies with structured interfaces
    for dep in spec.get_hand_written_dependencies():
        interface = dep.get_hand_written_interface()
        if interface is None:
            # Dictionary interface - can't verify structurally
            if verbose:
                logger.debug(
                    "Skipping unstructured interface",
                    dependency=dep.name,
                )
            continue

        # Verify the interface
        module_path = Path(interface.module_path)
        result = verify_hand_written_interface(
            module_path=module_path,
            interface=interface,
            project_root=project_root,
        )
        results.append(result)

        if verbose:
            logger.debug(
                "Verified escape hatch",
                module=interface.module_path,
                passed=result.interface_matches,
            )

    return results


def _verify_sandboxed(
    path: Path,
    code: str | None,
    verbose: bool,
) -> None:
    """Run verification in a sandboxed environment.

    Uses Docker if available, otherwise falls back to subprocess with resource limits.

    Args:
        path: Path to spec file or directory.
        code: Optional path to code file.
        verbose: Whether to show verbose output.
    """
    # Load settings
    settings = load_settings()

    # Handle directory or single file
    if path.is_dir():
        spec_files = list(path.glob("*.axiom"))
        if not spec_files:
            raise click.ClickException(f"No .axiom files found in {path}")
    else:
        spec_files = [path]

    # Create sandbox
    config = SandboxConfig.default()
    sandbox = create_sandbox(config)

    sandbox_type = "Docker" if isinstance(sandbox, DockerSandbox) else "subprocess"
    click.echo(f"Using {sandbox_type} sandbox")
    click.echo("")

    # Track results
    total = 0
    passed = 0
    failed_specs: list[str] = []

    for spec_file in spec_files:
        total += 1

        # Parse spec
        spec = parse_spec_file(spec_file)
        spec_name = spec.metadata.name
        clear_pending(settings.get_cache_dir(), spec.spec_name)

        # Find code path
        code_path = Path(code) if code else settings.get_generated_dir() / f"{spec_name}.py"

        if not code_path.exists():
            click.echo(f"    ⊘ {spec_name} (code not found: {code_path})")
            continue

        # Read generated code
        code_content = code_path.read_text(encoding="utf-8")

        # Get examples from spec
        examples = []
        for ex in spec.examples:
            examples.append(
                {
                    "name": ex.name,
                    "input": ex.input or {},
                    "expected_output": ex.expected_output,
                }
            )

        # The sandbox limits what code can reach, not what it is allowed to contain,
        # so the constitution is checked first and violating code is not executed.
        click.echo(f"Verifying: {spec_name}")
        violations = constitution_violations(spec, code_content, settings)
        if violations:
            click.echo(f"    ✗ {spec_name} — breaks the constitution; the code was not run")
            for violation in violations:
                click.echo(f"        {violation}")
            failed_specs.append(spec_name)
            continue

        result = sandbox.execute_verification(
            generated_code=code_content,
            spec_name=spec.interface.function_name,
            examples=examples,
        )

        # The sandbox runs examples only; say so when the spec asks for more.
        unchecked = (
            f"; {len(spec.invariants)} invariants not assessed (sandboxed mode runs examples only)"
            if spec.invariants
            else ""
        )
        if result.success and not examples:
            click.echo(f"    ⊘ {spec_name} — not verified: the spec has no examples{unchecked}")
        elif result.success:
            click.echo(f"    ✓ {spec_name} — {len(examples)} examples passed{unchecked}")
            passed += 1
        else:
            click.echo(f"    ✗ {spec_name}")
            failed_specs.append(spec_name)

            if result.stdout:
                for line in result.stdout.strip().split("\n"):
                    click.echo(f"        {line}")
            if result.stderr:
                for line in result.stderr.strip().split("\n"):
                    click.echo(f"        {line}")
            if result.timed_out:
                click.echo(f"        Timed out after {config.timeout_seconds}s")
            if result.error:
                click.echo(f"        Error: {result.error}")

        if verbose:
            click.echo(f"        Duration: {result.duration_ms}ms")
            if result.memory_used_mb:
                click.echo(f"        Memory: {result.memory_used_mb:.1f}MB")

    # Summary
    click.echo("")
    click.echo(f"Sandboxed verification complete: {passed}/{total} specs passed")

    if failed_specs:
        raise click.ClickException(
            f"{pluralize(len(failed_specs), 'spec')} failed verification: {', '.join(failed_specs)}"
        )


@click.command(name="verify-all")
@click.argument("spec_dir", type=click.Path(exists=True), default="specs")
@click.option("--examples/--no-examples", default=True, help="Run example tests")
@click.option("--invariants/--no-invariants", default=True, help="Run invariant tests")
@click.pass_context
def verify_all(
    ctx: click.Context,
    spec_dir: str,
    examples: bool,
    invariants: bool,
) -> None:
    """Verify all specs in a directory.

    Recursively finds all .axiom files and runs verification on each.

    \b
    Examples:
      axiom verify-all specs/
      axiom verify-all specs/examples --no-invariants
    """
    spec_dir_path = Path(spec_dir)
    ctx.obj.get("verbose", False)

    try:
        # Load settings
        settings = load_settings()
        settings.verification.run_examples = examples
        settings.verification.run_invariants = invariants

        # Find all .axiom files
        spec_files = list(spec_dir_path.rglob("*.axiom"))

        if not spec_files:
            click.echo(f"No .axiom files found in {spec_dir}")
            return

        click.echo(f"Found {len(spec_files)} spec files")
        click.echo("")

        results = []
        no_code = 0
        errored = 0
        for spec_file in sorted(spec_files):
            try:
                spec = parse_spec_file(spec_file)

                # Find corresponding code
                code_path = settings.get_generated_dir() / f"{spec.metadata.name}.py"
                if not code_path.exists():
                    click.echo(f"⊘ {spec.spec_name} — not verified: code not found")
                    no_code += 1
                    continue

                code_content = code_path.read_text(encoding="utf-8")
                result = verify_spec(spec, code_content, settings)
                _record(spec, code_content, result, settings)
                results.append(result)

                # Brief output. A spec with no failures and no check that ran is not a pass.
                outcome = outcome_of(result)
                click.echo(
                    f"{OUTCOME_ICON[outcome]} {spec.spec_name} — "
                    f"{result.examples_passed}/{result.examples_total} examples, "
                    f"{result.invariants_passed}/{result.invariants_total} invariants"
                    + (f", {len(result.not_assessed)} not assessed" if result.not_assessed else "")
                    + (" — not verified: no check ran" if outcome is Outcome.NOT_VERIFIED else "")
                )

            except Exception as e:
                click.echo(f"✗ {spec_file.name} — error: {e}")
                errored += 1

        # Summary
        if results:
            click.echo("")
            click.echo(format_summary(results))
        if no_code:
            click.echo(f"Not verified: {pluralize(no_code, 'spec')} with no generated code")
        if errored:
            click.echo(f"Could not be verified: {pluralize(errored, 'spec')} (see errors above)")

        # A spec that could not be verified is a failure, not a gap in the list.
        failed = sum(1 for r in results if not r.success) + errored
        if failed > 0:
            raise click.ClickException(f"{pluralize(failed, 'spec')} failed verification")

    except click.ClickException:
        raise
    except Exception as e:
        logger.exception("Unexpected error")
        raise click.ClickException(f"Verification failed: {e}") from None
