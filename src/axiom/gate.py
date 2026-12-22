"""The quality gate: decides whether a set of findings fails a spec.

Every problem verification can report is a finding with a severity:

- critical: an example fails, verification cannot complete, the code is not
  valid, or the code breaks a banned-call, banned-import or banned-text rule
- high: an invariant fails, or the adversarial review breaks one
- medium: an independent test disagrees, a performance limit is missed, a type
  hint is missing, or the spec falls short of a spec rule
- low: a docstring is missing or a function is too long

With no configuration every finding fails the spec. The constitution can allow
a number of high, medium and low findings, and can exempt one rule for one spec
until a stated date. Critical findings can be exempted but never allowed by
count.

A finding from the adversarial review or the cross-vendor tests can also be
accepted by a person as a false positive (see axiom.decisions). An accepted
finding does not fail the spec and does not use up an allowance.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from axiom.decisions import Decision
    from axiom.verify.adversarial import AdversarialResult
    from axiom.verify.cross_vendor import CrossVendorResult
    from axiom.verify.models import VerificationResult


class Severity(StrEnum):
    """How serious a finding is, most serious first."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# Rules whose findings mean the code must not be executed at all.
SAFETY_RULES = frozenset({"banned_calls", "banned_imports", "banned_patterns", "syntax"})

RULE_SEVERITY: dict[str, Severity] = {
    "examples": Severity.CRITICAL,
    "error": Severity.CRITICAL,
    "syntax": Severity.CRITICAL,
    "banned_calls": Severity.CRITICAL,
    "banned_imports": Severity.CRITICAL,
    "banned_patterns": Severity.CRITICAL,
    "invariants": Severity.HIGH,
    "adversarial": Severity.HIGH,
    "cross_vendor": Severity.MEDIUM,
    "performance": Severity.MEDIUM,
    "require_type_hints": Severity.MEDIUM,
    "min_examples": Severity.MEDIUM,
    "require_invariants": Severity.MEDIUM,
    "min_completeness_score": Severity.MEDIUM,
    "require_docstrings": Severity.LOW,
    "max_function_length": Severity.LOW,
}

# "error" and "syntax" are left out: there is nothing to exempt when the code
# cannot be read or verification cannot finish.
ExemptableRule = Literal[
    "examples",
    "invariants",
    "adversarial",
    "cross_vendor",
    "performance",
    "banned_calls",
    "banned_imports",
    "banned_patterns",
    "require_type_hints",
    "require_docstrings",
    "max_function_length",
    "min_examples",
    "require_invariants",
    "min_completeness_score",
]


class Finding(BaseModel):
    """One problem found with a spec or its code.

    Attributes:
        rule: The check or constitution rule that produced it, a key of RULE_SEVERITY.
        message: What is wrong, for a person to read.
        fingerprint: The finding's identity, for findings a person can accept as
            a false positive; None for every other finding.
    """

    rule: str
    message: str
    fingerprint: str | None = None

    @property
    def severity(self) -> Severity:
        """How serious the finding is."""
        return RULE_SEVERITY[self.rule]


class GateRules(BaseModel):
    """How many findings of each severity a spec may have and still pass.

    There is no setting for critical findings: they always fail.

    Attributes:
        max_high: High findings allowed.
        max_medium: Medium findings allowed.
        max_low: Low findings allowed.
    """

    model_config = ConfigDict(extra="forbid")

    max_high: int = Field(default=0, ge=0)
    max_medium: int = Field(default=0, ge=0)
    max_low: int = Field(default=0, ge=0)

    def allowed(self, severity: Severity) -> int:
        """Return how many findings of a severity may be tolerated.

        Args:
            severity: The severity asked about.

        Returns:
            The allowance; always 0 for critical.
        """
        return {
            Severity.CRITICAL: 0,
            Severity.HIGH: self.max_high,
            Severity.MEDIUM: self.max_medium,
            Severity.LOW: self.max_low,
        }[severity]


class Exemption(BaseModel):
    """Permission for one spec to break one rule until a date.

    Attributes:
        spec: Name of the spec the exemption is for.
        rule: The rule or check being exempted.
        reason: Why the exemption exists.
        expires: The last day the exemption applies.
    """

    model_config = ConfigDict(extra="forbid")

    spec: Annotated[str, Field(min_length=1)]
    rule: ExemptableRule
    reason: Annotated[str, Field(min_length=1)]
    expires: date


class ExemptedFinding(BaseModel):
    """A finding that an exemption covers.

    Attributes:
        finding: The finding.
        reason: The exemption's stated reason.
        expires: The last day the exemption applies.
    """

    finding: Finding
    reason: str
    expires: date


class AcceptedFinding(BaseModel):
    """A finding a person has accepted as a false positive.

    Attributes:
        finding: The finding.
        reason: Why it was accepted.
        decided_by: Who accepted it.
        decided_on: The day it was accepted.
    """

    finding: Finding
    reason: str
    decided_by: str
    decided_on: date


class GateDecision(BaseModel):
    """What the gate decided about a set of findings.

    Attributes:
        blocking: Findings that fail the spec.
        tolerated: Findings within the allowance for their severity.
        exempted: Findings covered by an exemption that has not expired.
        accepted: Findings a person has accepted as false positives.
    """

    blocking: list[Finding] = Field(default_factory=list)
    tolerated: list[Finding] = Field(default_factory=list)
    exempted: list[ExemptedFinding] = Field(default_factory=list)
    accepted: list[AcceptedFinding] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Whether the spec passes: no finding blocks."""
        return not self.blocking


def evaluate(
    findings: list[Finding],
    spec_name: str,
    rules: GateRules,
    exemptions: list[Exemption],
    today: date,
    accepted: Mapping[str, Decision] | None = None,
) -> GateDecision:
    """Sort findings into blocking, tolerated, exempted and accepted.

    A severity's findings are tolerated only if all of them fit its allowance;
    one over, and every finding of that severity blocks. A finding whose
    exemption has expired is treated as not exempt and says so. A finding a
    person has accepted is set aside before either rule applies.

    Args:
        findings: Everything found for the spec.
        spec_name: Name of the spec, matched against exemptions.
        rules: The allowances per severity.
        exemptions: The project's exemptions.
        today: The date to judge expiry against.
        accepted: Decisions in force, keyed by the finding's identity.

    Returns:
        The decision.
    """
    decision = GateDecision()
    counted: list[Finding] = []
    for finding in findings:
        known = accepted.get(finding.fingerprint) if accepted and finding.fingerprint else None
        if known is not None:
            decision.accepted.append(
                AcceptedFinding(
                    finding=finding,
                    reason=known.reason,
                    decided_by=known.decided_by,
                    decided_on=known.decided_at.date(),
                )
            )
            continue
        matching = [e for e in exemptions if e.spec == spec_name and e.rule == finding.rule]
        live = [e for e in matching if e.expires >= today]
        if live:
            latest = max(live, key=lambda e: e.expires)
            decision.exempted.append(
                ExemptedFinding(finding=finding, reason=latest.reason, expires=latest.expires)
            )
        elif matching:
            lapsed = max(e.expires for e in matching)
            counted.append(
                Finding(
                    rule=finding.rule,
                    message=f"{finding.message} (its exemption expired on {lapsed.isoformat()})",
                )
            )
        else:
            counted.append(finding)

    for severity in Severity:
        group = [finding for finding in counted if finding.severity == severity]
        if len(group) > rules.allowed(severity):
            decision.blocking += group
        else:
            decision.tolerated += group
    return decision


def check_findings(result: VerificationResult) -> list[Finding]:
    """List the findings from the checks a verification ran.

    Args:
        result: The verification outcome.

    Returns:
        One finding per example, invariant or performance check that failed or
        could not complete, and one if verification itself could not finish.
    """
    from axiom.verify.models import CheckStatus

    bad = (CheckStatus.FAILED, CheckStatus.ERROR)
    findings: list[Finding] = []
    for example in result.example_results:
        # An example that did not run counts against the spec like one that failed.
        if example.status == CheckStatus.SKIPPED:
            findings.append(
                Finding(rule="examples", message=f"example '{example.name}': did not run")
            )
        elif example.status in bad:
            detail = example.error_message or (f"expected {example.expected}, got {example.actual}")
            findings.append(Finding(rule="examples", message=f"example '{example.name}': {detail}"))
    for invariant in result.invariant_results:
        if invariant.status in bad:
            detail = (
                f"failed for input {invariant.counterexample}"
                if invariant.counterexample
                else invariant.error_message or "failed"
            )
            findings.append(
                Finding(rule="invariants", message=f"invariant '{invariant.description}': {detail}")
            )
    for performance in result.performance_results:
        if performance.status in bad:
            detail = performance.error_message or "limit missed"
            findings.append(
                Finding(rule="performance", message=f"performance '{performance.name}': {detail}")
            )
    if result.error:
        findings.append(Finding(rule="error", message=f"verification error: {result.error}"))
    return findings


def final_decision(
    result: VerificationResult,
    today: date,
    adversarial: AdversarialResult | None = None,
    cross_vendor: CrossVendorResult | None = None,
) -> GateDecision:
    """Decide a verification's outcome once the model-backed passes are in.

    The allowances apply to a spec's findings taken together, so the review
    findings are judged alongside the ones verification already recorded.

    Args:
        result: The verification outcome, carrying its findings and the rules applied.
        today: The date to judge exemption expiry against.
        adversarial: The adversarial review outcome, if one ran.
        cross_vendor: The cross-vendor verification outcome, if one ran.

    Returns:
        The decision over all findings.
    """
    from axiom.decisions import counterexample_id, dispute_id
    from axiom.verify.adversarial import failure_messages as adversarial_messages
    from axiom.verify.cross_vendor import failure_messages as cross_vendor_messages

    # Only an input that ran and gave a wrong answer can be a false positive, so
    # only those carry an identity. An input the code never returned from cannot.
    name = result.spec_name
    findings = list(result.findings)
    if adversarial is not None:
        ids: list[str | None] = [counterexample_id(name, c) for c in adversarial.confirmed]
        ids += [None] * len(adversarial.incomplete)
        findings += [
            Finding(rule="adversarial", message=message, fingerprint=finding_id)
            for message, finding_id in zip(adversarial_messages(adversarial), ids, strict=True)
        ]
    if cross_vendor is not None:
        ids = [dispute_id(name, d) for d in cross_vendor.disputed]
        ids += [None] * len(cross_vendor.incomplete)
        findings += [
            Finding(rule="cross_vendor", message=message, fingerprint=finding_id)
            for message, finding_id in zip(cross_vendor_messages(cross_vendor), ids, strict=True)
        ]
    return evaluate(
        findings, name, result.gate_rules, result.exemptions, today, accepted=result.decisions
    )


def format_decision(decision: GateDecision) -> list[str]:
    """Describe what the gate let through, for a report.

    Args:
        decision: The gate's decision.

    Returns:
        Lines naming each tolerated, exempted and accepted finding; empty if
        there are none.
    """
    if not (decision.tolerated or decision.exempted or decision.accepted):
        return []
    header = f"Quality gate: {len(decision.tolerated)} tolerated, {len(decision.exempted)} exempted"
    if decision.accepted:
        header += f", {len(decision.accepted)} accepted as false positive"
    lines = [header]
    for finding in decision.tolerated:
        lines.append(f"  [{finding.severity.value}] tolerated: {finding.message}")
    for item in decision.exempted:
        lines.append(
            f"  [{item.finding.severity.value}] exempt until {item.expires.isoformat()} "
            f"({item.reason}): {item.finding.message}"
        )
    for accepted in decision.accepted:
        lines.append(
            f"  [{accepted.finding.severity.value}] accepted by {accepted.decided_by} on "
            f"{accepted.decided_on.isoformat()} ({accepted.reason}): {accepted.finding.message}"
        )
    return lines
