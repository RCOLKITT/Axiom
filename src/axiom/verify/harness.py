"""Verification harness orchestrating all verification layers."""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from axiom.constitution import (
    Constitution,
    check_code,
    load_constitution,
    load_constitution_snapshot,
    spec_findings,
)
from axiom.decisions import clear_pending, load_accepted, remember_pending
from axiom.errors import ConstitutionError
from axiom.gate import (
    SAFETY_RULES,
    Finding,
    GateDecision,
    GateRules,
    check_findings,
    evaluate,
    final_decision,
)
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec_file
from axiom.verify.coverage import code_not_run_gap, gaps_after_running, gaps_before_running
from axiom.verify.example_runner import run_examples
from axiom.verify.http_runner import run_http_examples
from axiom.verify.models import VerificationResult
from axiom.verify.performance_runner import run_performance_tests
from axiom.verify.property_runner import run_invariants
from axiom.verify.typescript_property import run_typescript_invariants
from axiom.verify.typescript_runner import run_typescript_examples

if TYPE_CHECKING:
    from axiom.config.settings import Settings
    from axiom.verify.adversarial import AdversarialResult
    from axiom.verify.cross_vendor import CrossVendorResult

logger = structlog.get_logger()


def _today() -> date:
    """Return the date exemptions are judged against."""
    return date.today()


def _constitution_findings(
    spec: Spec, code: str | None, settings: Settings
) -> tuple[list[Finding], Constitution | None, str | None, list[str]]:
    """Check a spec and optionally its code against the constitution.

    Args:
        spec: The parsed spec.
        code: The generated code, or None to check the spec's own rules only.
        settings: Axiom settings.

    Returns:
        The rules broken, the constitution that was read, the SHA-256 of its
        file, and the rules in force that could not be checked for the spec's
        target. The constitution and hash are None when there is no constitution.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    constitution, digest = load_constitution_snapshot(settings.get_constitution_path())
    if constitution is None:
        return [], None, None, []
    findings = spec_findings(constitution, spec)
    unassessed: list[str] = []
    if code is not None:
        report = check_code(constitution, code, spec.metadata.target or "python:function")
        findings += report.findings
        unassessed = report.not_assessed
        if report.not_assessed:
            logger.warning(
                "Constitution rules not assessed for this target",
                spec=spec.spec_name,
                target=spec.metadata.target,
                rules=report.not_assessed,
            )
    return findings, constitution, digest, unassessed


def _gate(spec: Spec, findings: list[Finding], constitution: Constitution | None) -> GateDecision:
    """Run findings through the quality gate.

    Args:
        spec: The parsed spec.
        findings: What was found.
        constitution: The constitution in force, or None for the strict defaults.

    Returns:
        The gate's decision.
    """
    rules = constitution.gate if constitution else GateRules()
    exemptions = constitution.exemptions if constitution else []
    return evaluate(findings, spec.spec_name, rules, exemptions, _today())


def constitution_decision(spec: Spec, code: str | None, settings: Settings) -> GateDecision:
    """Judge a spec, and optionally its code, against the constitution alone.

    Args:
        spec: The parsed spec.
        code: The generated code, or None to check the spec's own rules only.
        settings: Axiom settings.

    Returns:
        The quality gate's decision over the constitution rules broken.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    findings, constitution, _, _ = _constitution_findings(spec, code, settings)
    return _gate(spec, findings, constitution)


def constitution_violations(spec: Spec, code: str | None, settings: Settings) -> list[str]:
    """List the constitution rules a spec, and optionally its code, may not break.

    Rules the spec is exempt from, and ones the quality gate tolerates, are left out.

    Args:
        spec: The parsed spec.
        code: The generated code, or None to check the spec's own rules only.
        settings: Axiom settings.

    Returns:
        One message per rule broken. Empty when there is no constitution.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    return [finding.message for finding in constitution_decision(spec, code, settings).blocking]


def cached_code_allowed(spec: Spec, code: str, settings: Settings) -> bool:
    """Decide whether cached code may be reused under the current constitution.

    Build commands treat cached code that breaks a rule as a cache miss, so a
    rule added after the code was cached leads to regeneration.

    Args:
        spec: The parsed spec.
        code: The cached code.
        settings: Axiom settings.

    Returns:
        False if the cached code breaks a code rule it is not exempt from.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    constitution = load_constitution(settings.get_constitution_path())
    if constitution is None:
        return True
    report = check_code(constitution, code, spec.metadata.target or "python:function")
    blocking = _gate(spec, report.findings, constitution).blocking
    if blocking:
        logger.info(
            "Cached code breaks the constitution; not reusing it",
            spec=spec.spec_name,
            violations=[finding.message for finding in blocking],
        )
    return not blocking


def enforce_constitution(spec: Spec, settings: Settings, code: str | None = None) -> None:
    """Refuse a spec, or the code about to be written for it, that breaks the constitution.

    Build commands call this before writing output whether or not verification
    is on, so skipping verification cannot write code the constitution forbids.

    Args:
        spec: The parsed spec.
        settings: Axiom settings.
        code: The code about to be written, or None to check the spec's own rules only.

    Raises:
        ConstitutionError: If a rule is broken that the spec is not exempt from
            and the quality gate does not tolerate.
        ConfigError: If the constitution file is not valid.
    """
    violations = constitution_violations(spec, code, settings)
    if violations:
        raise ConstitutionError(spec.spec_name, violations)


def verify_spec(
    spec: Spec,
    code: str,
    settings: Settings,
    keep_pending: bool = False,
) -> VerificationResult:
    """Verify generated code against a spec.

    Runs all verification layers:
    1. Example-based tests
    2. Property-based invariant tests

    Supports Python and TypeScript targets.

    Args:
        spec: The parsed spec.
        code: The generated code.
        settings: Axiom settings.
        keep_pending: Leave the findings offered for a decision as they are. For
            a check of draft code, which must not withdraw what an earlier
            verification offered a person.

    Returns:
        VerificationResult with all check results.
    """
    start_time = time.time()

    # Detect target language
    target = spec.metadata.target
    language = target.split(":")[0].lower() if target else "python"

    logger.info("Starting verification", spec=spec.spec_name, language=language)

    # Findings offered for a decision belong to the previous run of this spec.
    if not keep_pending:
        clear_pending(settings.get_cache_dir(), spec.spec_name)

    # Code that breaks a banned-call, banned-import or banned-text rule is not run:
    # the rule may be there to keep exactly that code from executing. Other rules
    # are safe to run past, so the gate can judge everything together.
    findings, constitution, rules_hash, unassessed = _constitution_findings(spec, code, settings)
    not_assessed = gaps_before_running(spec, settings, unassessed)
    early = _gate(spec, findings, constitution)
    constitution_rules = {finding.rule for finding in findings}
    not_exempt = [
        finding.message
        for finding in early.blocking + early.tolerated
        if finding.rule in constitution_rules
    ]
    gate_rules = constitution.gate if constitution else GateRules()
    exemptions = constitution.exemptions if constitution else []
    decisions = load_accepted(settings.get_decisions_path())
    if any(finding.rule in SAFETY_RULES for finding in early.blocking):
        logger.info(
            "Constitution violated; code not run", spec=spec.spec_name, violations=len(not_exempt)
        )
        return VerificationResult(
            spec_name=spec.spec_name,
            success=False,
            duration_ms=int((time.time() - start_time) * 1000),
            constitution_violations=not_exempt,
            constitution_hash=rules_hash,
            code_was_run=False,
            not_assessed=not_assessed + code_not_run_gap(spec),
            findings=findings,
            gate=early,
            gate_rules=gate_rules,
            exemptions=exemptions,
            decisions=decisions,
        )

    example_results = []
    invariant_results = []
    performance_results = []

    # Run examples
    if settings.verification.run_examples:
        if language == "typescript":
            logger.debug("Running TypeScript examples")
            example_results = run_typescript_examples(code, spec)
        elif spec.is_fastapi:
            logger.debug("Running HTTP examples")
            example_results = run_http_examples(spec, code)
        else:
            logger.debug("Running Python examples")
            generated_dir = settings.get_generated_dir()
            example_results = run_examples(
                spec, code, generated_dir, timeout=settings.verification.call_timeout_seconds
            )
    else:
        logger.debug("Examples disabled")

    # Run invariants
    if settings.verification.run_invariants and not spec.is_fastapi:
        if language == "typescript":
            logger.debug("Running TypeScript invariants")
            invariant_results = run_typescript_invariants(
                code,
                spec,
                test_count=settings.verification.hypothesis_max_examples,
            )
        else:
            logger.debug("Running Python invariants")
            invariant_results = run_invariants(
                spec,
                code,
                max_examples=settings.verification.hypothesis_max_examples,
                timeout=settings.verification.call_timeout_seconds,
            )
    else:
        logger.debug("Invariants disabled or not applicable")

    # Run performance tests if constraints are defined
    if spec.constraints.performance.max_response_time_ms is not None:
        logger.debug("Running performance tests")
        performance_results = run_performance_tests(spec, code)

    duration_ms = int((time.time() - start_time) * 1000)

    result = VerificationResult(
        spec_name=spec.spec_name,
        success=False,
        example_results=example_results,
        invariant_results=invariant_results,
        performance_results=performance_results,
        duration_ms=duration_ms,
        constitution_violations=not_exempt,
        constitution_hash=rules_hash,
        gate_rules=gate_rules,
        exemptions=exemptions,
        decisions=decisions,
    )
    result.not_assessed = not_assessed + gaps_after_running(result, spec)
    # The quality gate decides: with no allowances or exemptions, any finding fails.
    result.findings = findings + check_findings(result)
    result.gate = _gate(spec, result.findings, constitution)
    result.success = success = result.gate.passed

    logger.info(
        "Verification complete",
        spec=spec.spec_name,
        success=success,
        examples=f"{result.examples_passed}/{result.examples_total}",
        invariants=f"{result.invariants_passed}/{result.invariants_total}",
        duration_ms=duration_ms,
    )

    return result


def final_gate(
    result: VerificationResult,
    adversarial: AdversarialResult | None = None,
    cross_vendor: CrossVendorResult | None = None,
) -> GateDecision:
    """Re-run the quality gate with the model-backed passes included.

    The decision replaces the one on the result, so a report of the result shows
    what was tolerated or exempted across every check that ran.

    Args:
        result: The verification outcome.
        adversarial: The adversarial review outcome, if one ran.
        cross_vendor: The cross-vendor verification outcome, if one ran.

    Returns:
        The decision over all findings.
    """
    result.gate = final_decision(result, _today(), adversarial, cross_vendor)
    return result.gate


def verify_from_file(
    spec_path: Path | str,
    code_path: Path | str,
    settings: Settings,
) -> VerificationResult:
    """Verify code from files.

    Args:
        spec_path: Path to the .axiom spec file.
        code_path: Path to the generated Python file.
        settings: Axiom settings.

    Returns:
        VerificationResult.
    """
    spec_path = Path(spec_path)
    code_path = Path(code_path)

    # Parse spec
    spec = parse_spec_file(spec_path)

    # Read code
    if not code_path.exists():
        return VerificationResult(
            spec_name=spec.spec_name,
            success=False,
            error=f"Code file not found: {code_path}. Run 'axiom build' first.",
        )

    code = code_path.read_text(encoding="utf-8")

    return verify_spec(spec, code, settings)


def verify_code_string(
    spec: Spec,
    code: str,
    settings: Settings,
) -> tuple[bool, list[str]]:
    """Verify code string and return simple pass/fail with failures.

    This is the interface used by the generator for retry loops.

    Args:
        spec: The parsed spec.
        code: The generated code.
        settings: Axiom settings.

    Returns:
        Tuple of (success, list of failure messages).
    """
    result = verify_spec(spec, code, settings)
    if not (result.success and settings.verification.adversarial):
        return result.success, result.get_failure_messages()

    from axiom.verify.adversarial import run_adversarial_review, unreviewable_reason

    reason = unreviewable_reason(spec)
    if reason:
        logger.warning("Skipping adversarial review", spec=spec.spec_name, reason=reason)
        return True, []

    decision = final_decision(
        result, _today(), adversarial=run_adversarial_review(spec, code, settings)
    )
    # A build that runs out of retries never reaches its final verification, so
    # what a person could accept is saved here, attempt by attempt.
    remember_pending(settings.get_cache_dir(), spec.spec_name, decision)
    return decision.passed, [finding.message for finding in decision.blocking]
