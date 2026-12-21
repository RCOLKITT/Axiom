"""Tests for coverage honesty: passed, failed and not assessed are kept apart."""

from __future__ import annotations

from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.cli.verify_cmd import verify_all
from axiom.config.settings import Settings
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify.adversarial import AdversarialResult
from axiom.verify.coverage import (
    NotAssessed,
    Outcome,
    checks_run,
    code_not_run_gap,
    format_coverage,
    gaps_after_running,
    gaps_before_running,
    outcome_of,
)
from axiom.verify.cross_vendor import CrossVendorResult
from axiom.verify.harness import verify_spec
from axiom.verify.ledger import read_entries, record_verification, verify_chain
from axiom.verify.models import CheckStatus, ExampleResult, InvariantResult, VerificationResult
from axiom.verify.reporter import format_result, format_summary

HEADER = """
axiom: "0.1"

metadata:
  name: clamp_percent
  version: 1.0.0
  description: "Clamp a number into 0..100"
  target: "python:function"

intent: Return value limited to the range 0 to 100 inclusive.

interface:
  function_name: clamp_percent
  parameters:
    - name: value
      type: int
      description: "Number to clamp"
  returns:
    type: int
    description: "Clamped number"
"""

EXAMPLES = """
examples:
  - name: inside
    input:
      value: 50
    expected_output: 50
  - name: above
    input:
      value: 150
    expected_output: 100
"""

CHECKED_INVARIANT = """
  - description: "Result is within 0..100"
    check: "0 <= output <= 100"
"""

PROSE_INVARIANT = """
  - description: "Never surprises the caller"
"""

FULL_SPEC = HEADER + EXAMPLES + "\ninvariants:" + CHECKED_INVARIANT + PROSE_INVARIANT
# Nothing in this spec can be executed: no examples, and an invariant with no check.
UNCHECKABLE_SPEC = HEADER + "\ninvariants:" + PROSE_INVARIANT

PERFORMANCE = """
constraints:
  performance:
    max_response_time_ms: 50
"""

GOOD_CODE = '''
def clamp_percent(value: int) -> int:
    """Clamp a number into 0..100."""
    return max(0, min(value, 100))
'''

SIDE_EFFECT_CODE = """
import os

def clamp_percent(value: int) -> int:
    os.system("touch ran.marker")
    return max(0, min(value, 100))
"""


@pytest.fixture
def spec() -> Spec:
    return parse_spec(FULL_SPEC)


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    (tmp_path / "specs").mkdir()
    (tmp_path / "generated").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _add(project: Path, name: str, spec_text: str, code: str | None) -> None:
    text = spec_text.replace("\n  name: clamp_percent", f"\n  name: {name}")
    (project / "specs" / f"{name}.axiom").write_text(text, encoding="utf-8")
    if code is not None:
        (project / "generated" / f"{name}.py").write_text(code, encoding="utf-8")


class TestOutcome:
    def test_a_failure_is_failed(self) -> None:
        assert outcome_of(VerificationResult(spec_name="s", success=False)) is Outcome.FAILED

    def test_success_with_a_check_that_ran_is_passed(self) -> None:
        result = VerificationResult(
            spec_name="s",
            success=True,
            example_results=[ExampleResult(name="e", status=CheckStatus.PASSED)],
        )

        assert checks_run(result) == 1
        assert outcome_of(result) is Outcome.PASSED

    def test_success_with_no_check_that_ran_is_not_verified(self) -> None:
        empty = VerificationResult(spec_name="s", success=True)
        only_skipped = VerificationResult(
            spec_name="s",
            success=True,
            invariant_results=[InvariantResult(description="i", status=CheckStatus.SKIPPED)],
        )

        assert outcome_of(empty) is Outcome.NOT_VERIFIED
        assert checks_run(only_skipped) == 0
        assert outcome_of(only_skipped) is Outcome.NOT_VERIFIED

    def test_a_tolerated_failure_still_counts_as_a_check_that_ran(self) -> None:
        result = VerificationResult(
            spec_name="s",
            success=True,
            invariant_results=[InvariantResult(description="i", status=CheckStatus.FAILED)],
        )

        assert outcome_of(result) is Outcome.PASSED


class TestGaps:
    def test_settings_that_turn_checks_off_are_named(self, spec: Spec) -> None:
        settings = Settings()
        settings.verification.run_examples = False
        settings.verification.run_invariants = False

        gaps = gaps_before_running(spec, settings, [])

        assert [gap.what for gap in gaps] == ["2 examples", "2 invariants"]
        assert "run_examples" in gaps[0].reason and "run_invariants" in gaps[1].reason

    def test_a_spec_with_no_examples_and_unchecked_rules_are_named(self) -> None:
        gaps = gaps_before_running(parse_spec(UNCHECKABLE_SPEC), Settings(), ["banned_calls"])

        assert gaps[0] == NotAssessed(
            what="constitution rules: banned_calls",
            reason="they cannot be checked for the target 'python:function'",
        )
        assert gaps[1] == NotAssessed(what="examples", reason="the spec defines none")

    def test_a_performance_limit_with_no_examples_to_measure_is_named(self) -> None:
        text = UNCHECKABLE_SPEC + PERFORMANCE
        spec = parse_spec(text)

        gaps = gaps_before_running(spec, Settings(), [])

        assert (
            NotAssessed(
                what="performance limit",
                reason="it is measured on the examples, and the spec defines none",
            )
            in gaps
        )
        assert gaps_before_running(parse_spec(FULL_SPEC + PERFORMANCE), Settings(), []) == []
        assert code_not_run_gap(spec)[0].what == "1 invariant and the performance limit"

    def test_a_skipped_invariant_that_has_a_check_keeps_its_own_reason(self, spec: Spec) -> None:
        # Some runners leave `check` empty on the result even when the spec has one.
        result = VerificationResult(
            spec_name="s",
            success=True,
            invariant_results=[
                InvariantResult(
                    description="Result is within 0..100",
                    status=CheckStatus.SKIPPED,
                    error_message="Node.js not found",
                ),
                InvariantResult(
                    description="Never surprises the caller",
                    status=CheckStatus.SKIPPED,
                    error_message="No check expression",
                ),
            ],
        )

        gaps = gaps_after_running(result, spec)

        assert gaps[0].reason == "Node.js not found"
        assert gaps[1].reason == "it has no 'check' expression, so nothing can test it"

    def test_a_shared_description_does_not_hide_a_checked_invariants_reason(self) -> None:
        shared = '\n  - description: "Stays in range"'
        spec = parse_spec(
            HEADER + EXAMPLES + "\ninvariants:" + shared + '\n    check: "output >= 0"' + shared
        )
        result = VerificationResult(
            spec_name="s",
            success=True,
            invariant_results=[
                InvariantResult(
                    description="Stays in range",
                    status=CheckStatus.SKIPPED,
                    error_message="Node.js not found",
                ),
                InvariantResult(
                    description="Stays in range",
                    status=CheckStatus.SKIPPED,
                    error_message="No check expression",
                ),
            ],
        )

        reasons = [gap.reason for gap in gaps_after_running(result, spec)]

        assert reasons == ["Node.js not found", "No check expression"]

    def test_nothing_is_listed_when_every_check_ran(self) -> None:
        result = VerificationResult(
            spec_name="s",
            success=True,
            example_results=[ExampleResult(name="e", status=CheckStatus.PASSED)],
        )

        assert format_coverage(result) == []


class TestVerification:
    def test_an_invariant_with_no_check_is_reported_as_not_assessed(
        self, project: Path, spec: Spec
    ) -> None:
        result = verify_spec(spec, GOOD_CODE, Settings())
        report = format_result(result)

        assert result.success is True
        assert outcome_of(result) is Outcome.PASSED
        assert [gap.what for gap in result.not_assessed] == [
            "invariant 'Never surprises the caller'"
        ]
        assert "✓ clamp_percent — PASSED" in report
        assert "Not assessed (1):" in report
        assert "it has no 'check' expression, so nothing can test it" in report

    def test_a_spec_nothing_can_check_is_not_called_a_pass(self, project: Path) -> None:
        result = verify_spec(parse_spec(UNCHECKABLE_SPEC), GOOD_CODE, Settings())
        report = format_result(result)

        assert result.success is True
        assert outcome_of(result) is Outcome.NOT_VERIFIED
        assert "⊘ clamp_percent — NOT VERIFIED" in report
        assert "PASSED" not in report
        assert "No check ran, so nothing about this code has been verified." in report
        assert "examples: the spec defines none" in report

    def test_checks_turned_off_leave_the_result_not_verified(
        self, project: Path, spec: Spec
    ) -> None:
        settings = Settings()
        settings.verification.run_examples = False
        settings.verification.run_invariants = False

        result = verify_spec(spec, GOOD_CODE, settings)

        assert outcome_of(result) is Outcome.NOT_VERIFIED
        assert len(result.not_assessed) == 2

    def test_code_a_rule_kept_from_running_lists_what_went_unchecked(
        self, project: Path, spec: Spec
    ) -> None:
        path = project / ".axiom" / "constitution.yaml"
        path.parent.mkdir()
        path.write_text("generation:\n  banned_calls: [os.system]\n", encoding="utf-8")

        result = verify_spec(spec, SIDE_EFFECT_CODE, Settings())

        assert outcome_of(result) is Outcome.FAILED
        assert result.not_assessed == [
            NotAssessed(
                what="2 examples and 2 invariants",
                reason="the code breaks a constitution rule and was not run",
            )
        ]

    def test_the_summary_separates_not_verified_from_passed(self, project: Path) -> None:
        passed = verify_spec(parse_spec(FULL_SPEC), GOOD_CODE, Settings())
        unverified = verify_spec(parse_spec(UNCHECKABLE_SPEC), GOOD_CODE, Settings())
        unverified.spec_name = "uncheckable"

        summary = format_summary([passed, unverified])

        assert "Verification Summary: 1/2 specs passed" in summary
        assert "Not verified (no check ran):\n  - uncheckable" in summary
        assert "Not assessed: 3 items across all specs" in summary


class TestLedgerWithReviews:
    def _record(
        self,
        tmp_path: Path,
        spec: Spec,
        adversarial: AdversarialResult | None = None,
        cross_vendor: CrossVendorResult | None = None,
    ) -> bool | None:
        result = VerificationResult(spec_name="clamp_percent", success=True)
        entry = record_verification(
            tmp_path / "ledger.jsonl",
            spec,
            GOOD_CODE,
            result,
            adversarial=adversarial,
            cross_vendor=cross_vendor,
        )
        return entry.nothing_verified

    def test_a_review_that_ran_nothing_does_not_count_as_a_check(
        self, tmp_path: Path, spec: Spec
    ) -> None:
        empty = AdversarialResult(
            model="m", proposed=0, confirmed=[], raised=[], rejected=0, invalid=0
        )
        all_invalid = CrossVendorResult(
            model="m",
            provider="p",
            proposed=3,
            agreed=0,
            disputed=[],
            incomplete=[],
            unsound=1,
            invalid=2,
        )

        assert self._record(tmp_path, spec, adversarial=empty) is True
        assert self._record(tmp_path, spec, cross_vendor=all_invalid) is True

    def test_a_review_that_ran_inputs_counts_as_a_check(self, tmp_path: Path, spec: Spec) -> None:
        ran = AdversarialResult(
            model="m", proposed=4, confirmed=[], raised=[], rejected=4, invalid=0
        )
        agreed = CrossVendorResult(
            model="m",
            provider="p",
            proposed=2,
            agreed=2,
            disputed=[],
            incomplete=[],
            unsound=0,
            invalid=0,
        )

        assert self._record(tmp_path, spec, adversarial=ran) is None
        assert self._record(tmp_path, spec, cross_vendor=agreed) is None


class TestCommands:
    def test_verify_says_not_verified_and_the_ledger_records_it(self, project: Path) -> None:
        _add(project, "clamp_percent", UNCHECKABLE_SPEC, GOOD_CODE)
        runner = CliRunner()

        result = runner.invoke(cli, ["verify", "specs/clamp_percent.axiom"])
        shown = runner.invoke(cli, ["ledger", "show"])

        assert result.exit_code == 0, result.output
        assert "NOT VERIFIED" in result.output and "PASSED" not in result.output
        ledger = project / ".axiom" / "ledger.jsonl"
        entry = read_entries(ledger)[0]
        assert entry.nothing_verified is True
        assert entry.not_assessed == 2
        assert "⊘ #0 clamp_percent" in shown.output
        assert "not verified: no check ran" in shown.output
        assert verify_chain(ledger).valid is True

    def test_a_fully_checked_spec_adds_nothing_to_its_ledger_entry(self, project: Path) -> None:
        _add(project, "clamp_percent", HEADER + EXAMPLES, GOOD_CODE)

        result = CliRunner().invoke(cli, ["verify", "specs/clamp_percent.axiom"])

        assert result.exit_code == 0, result.output
        text = (project / ".axiom" / "ledger.jsonl").read_text(encoding="utf-8")
        assert "not_assessed" not in text and "nothing_verified" not in text

    def test_verify_all_reports_gaps_and_missing_code(self, project: Path) -> None:
        _add(project, "checked", FULL_SPEC, GOOD_CODE)
        _add(project, "uncheckable", UNCHECKABLE_SPEC, GOOD_CODE)
        _add(project, "unbuilt", FULL_SPEC, None)

        result = CliRunner().invoke(verify_all, ["specs"], obj={})

        assert result.exit_code == 0, result.output
        assert "✓ checked — 2/2 examples, 1/2 invariants, 1 not assessed" in result.output
        assert "⊘ uncheckable" in result.output and "not verified: no check ran" in result.output
        assert "⊘ unbuilt — not verified: code not found" in result.output
        assert "Verification Summary: 1/2 specs passed" in result.output
        assert "Not verified: 1 spec with no generated code" in result.output

    @pytest.mark.parametrize("command", [verify_all, cli.commands["verify"]])
    def test_a_spec_that_cannot_be_verified_fails_the_run(
        self, project: Path, command: click.Command
    ) -> None:
        _add(project, "checked", FULL_SPEC, GOOD_CODE)
        path = project / ".axiom" / "constitution.yaml"
        path.parent.mkdir()
        path.write_text("generation:\n  typo_rule: true\n", encoding="utf-8")

        result = CliRunner().invoke(command, ["specs"], obj={})

        assert result.exit_code != 0
        assert "Could not be verified: 1 spec" in result.output
