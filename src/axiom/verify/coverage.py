"""Coverage honesty: say what was verified, what failed, and what was never checked.

A verification with no failures is not the same as a verification that checked
something. This module keeps three things apart in every report:

- verified passing: checks that ran and passed
- verified failing: checks that ran and failed or could not complete
- not assessed: things the spec or the project asks for that were never checked

A result with no failures and no check that ran is reported as "not verified",
never as passed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from axiom.config.settings import Settings
    from axiom.spec.models import Spec
    from axiom.verify.adversarial import AdversarialResult
    from axiom.verify.cross_vendor import CrossVendorResult
    from axiom.verify.models import VerificationResult


class Outcome(StrEnum):
    """The three things a verification can honestly report."""

    PASSED = "passed"
    FAILED = "failed"
    NOT_VERIFIED = "not verified"


@dataclass
class NotAssessed:
    """Something that should have been checked and was not.

    Attributes:
        what: The check or rule that did not run.
        reason: Why it did not run.
    """

    what: str
    reason: str


OUTCOME_ICON = {Outcome.PASSED: "✓", Outcome.FAILED: "✗", Outcome.NOT_VERIFIED: "⊘"}
OUTCOME_WORD = {
    Outcome.PASSED: "PASSED",
    Outcome.FAILED: "FAILED",
    Outcome.NOT_VERIFIED: "NOT VERIFIED",
}


def checks_run(result: VerificationResult) -> int:
    """Count the checks that ran to a verdict.

    Args:
        result: The verification outcome.

    Returns:
        How many examples, invariants and performance tests passed, failed or
        errored. Skipped checks are not counted.
    """
    from axiom.verify.models import CheckStatus

    statuses = [
        check.status
        for group in (result.example_results, result.invariant_results, result.performance_results)
        for check in group
    ]
    return sum(1 for status in statuses if status != CheckStatus.SKIPPED)


def review_checks_run(
    adversarial: AdversarialResult | None, cross_vendor: CrossVendorResult | None
) -> int:
    """Count the review inputs and tests that actually ran against the code.

    A review that proposed nothing, or whose proposals were all thrown out
    before running, checked nothing.

    Args:
        adversarial: The adversarial review outcome, if one ran.
        cross_vendor: The cross-vendor outcome, if one ran.

    Returns:
        How many adversarial inputs and cross-vendor tests were executed.
    """
    ran = 0
    if adversarial is not None:
        ran += (
            len(adversarial.confirmed)
            + len(adversarial.raised)
            + len(adversarial.incomplete)
            + adversarial.rejected
        )
    if cross_vendor is not None:
        ran += cross_vendor.agreed + len(cross_vendor.disputed) + len(cross_vendor.incomplete)
    return ran


def _has_performance_limit(spec: Spec) -> bool:
    return spec.constraints.performance.max_response_time_ms is not None


def outcome_of(result: VerificationResult) -> Outcome:
    """Decide what a verification may honestly be called.

    Args:
        result: The verification outcome.

    Returns:
        FAILED if it did not succeed, NOT_VERIFIED if it succeeded only because
        no check ran, otherwise PASSED.
    """
    if not result.success:
        return Outcome.FAILED
    return Outcome.PASSED if checks_run(result) else Outcome.NOT_VERIFIED


def gaps_before_running(
    spec: Spec, settings: Settings, unassessed_rules: list[str]
) -> list[NotAssessed]:
    """List what verification will not check, known before any code runs.

    Args:
        spec: The parsed spec.
        settings: Axiom settings.
        unassessed_rules: Constitution rules that cannot be checked for the spec's target.

    Returns:
        One entry per gap.
    """
    gaps: list[NotAssessed] = []
    if unassessed_rules:
        gaps.append(
            NotAssessed(
                what=f"constitution rules: {', '.join(unassessed_rules)}",
                reason=f"they cannot be checked for the target '{spec.metadata.target}'",
            )
        )
    examples = len(spec.examples)
    if not examples:
        gaps.append(NotAssessed(what="examples", reason="the spec defines none"))
    elif not settings.verification.run_examples:
        gaps.append(
            NotAssessed(
                what=_count(examples, "example"),
                reason="examples are turned off ([verification] run_examples)",
            )
        )
    invariants = len(spec.invariants)
    if invariants and not settings.verification.run_invariants:
        gaps.append(
            NotAssessed(
                what=_count(invariants, "invariant"),
                reason="invariants are turned off ([verification] run_invariants)",
            )
        )
    elif invariants and spec.is_fastapi:
        gaps.append(
            NotAssessed(
                what=_count(invariants, "invariant"),
                reason="invariants are not run for HTTP specs",
            )
        )
    if _has_performance_limit(spec) and not examples:
        gaps.append(
            NotAssessed(
                what="performance limit",
                reason="it is measured on the examples, and the spec defines none",
            )
        )
    return gaps


def gaps_after_running(result: VerificationResult, spec: Spec) -> list[NotAssessed]:
    """List the checks that were defined but skipped when the code ran.

    Args:
        result: The verification outcome.
        spec: The parsed spec, which says which invariants have no check expression.

    Returns:
        One entry per skipped example, invariant and performance test.
    """
    from axiom.verify.models import CheckStatus

    # Descriptions need not be unique. Only say "no check" when no invariant with
    # that description has one; otherwise keep the runner's own reason.
    with_check = {inv.description for inv in spec.invariants if inv.check}
    without_check = {inv.description for inv in spec.invariants} - with_check
    gaps: list[NotAssessed] = []
    for example in result.example_results:
        if example.status == CheckStatus.SKIPPED:
            gaps.append(
                NotAssessed(
                    what=f"example '{example.name}'",
                    reason=example.error_message or "it did not run",
                )
            )
    for invariant in result.invariant_results:
        if invariant.status == CheckStatus.SKIPPED:
            reason = (
                "it has no 'check' expression, so nothing can test it"
                if invariant.description in without_check
                else invariant.error_message
            )
            gaps.append(
                NotAssessed(
                    what=f"invariant '{invariant.description}'",
                    reason=reason or "it did not run",
                )
            )
    for performance in result.performance_results:
        if performance.status == CheckStatus.SKIPPED:
            gaps.append(
                NotAssessed(
                    what=f"performance '{performance.name}'",
                    reason=performance.error_message or "it did not run",
                )
            )
    return gaps


def code_not_run_gap(spec: Spec) -> list[NotAssessed]:
    """Describe what went unchecked because a constitution rule kept the code from running.

    Args:
        spec: The parsed spec.

    Returns:
        One entry covering the spec's examples, invariants and performance limit,
        or none if it has none of them.
    """
    parts = [
        _count(len(items), name)
        for items, name in ((spec.examples, "example"), (spec.invariants, "invariant"))
        if items
    ]
    if _has_performance_limit(spec):
        parts.append("the performance limit")
    if not parts:
        return []
    return [
        NotAssessed(
            what=" and ".join(parts),
            reason="the code breaks a constitution rule and was not run",
        )
    ]


def format_coverage(result: VerificationResult) -> list[str]:
    """Describe a verification's coverage for a report.

    Args:
        result: The verification outcome.

    Returns:
        Lines naming everything that was not assessed, and a warning when no
        check ran at all. Empty when every defined check ran.
    """
    lines: list[str] = []
    if outcome_of(result) is Outcome.NOT_VERIFIED:
        lines.append("No check ran, so nothing about this code has been verified.")
    if result.not_assessed:
        lines.append(f"Not assessed ({len(result.not_assessed)}):")
        lines.extend(f"  - {gap.what}: {gap.reason}" for gap in result.not_assessed)
    return lines


def _count(number: int, noun: str) -> str:
    """Render a count with its noun, such as "2 examples".

    Args:
        number: How many.
        noun: The singular noun.

    Returns:
        The count and the noun, pluralised with "s" when needed.
    """
    return f"{number} {noun}{'' if number == 1 else 's'}"
