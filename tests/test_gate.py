"""Tests for the severity-weighted quality gate. Model calls are mocked throughout."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.codegen import generator
from axiom.config.settings import Settings
from axiom.constitution import load_constitution
from axiom.errors import ConfigError, ConstitutionError
from axiom.gate import (
    RULE_SEVERITY,
    Exemption,
    Finding,
    GateRules,
    Severity,
    evaluate,
    final_decision,
)
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify.adversarial import AdversarialResult, Counterexample
from axiom.verify.harness import enforce_constitution, verify_code_string, verify_spec
from axiom.verify.ledger import read_entries, record_verification, verify_chain
from axiom.verify.models import VerificationResult
from axiom.verify.reporter import format_result

SPEC_TEXT = """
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

examples:
  - name: inside
    input:
      value: 50
    expected_output: 50
  - name: above
    input:
      value: 150
    expected_output: 100

invariants:
  - description: "Result is within 0..100"
    check: "0 <= output <= 100"
"""

# Correct, but has no docstring.
NO_DOCSTRING = "def clamp_percent(value: int) -> int:\n    return max(0, min(value, 100))\n"

# Passes both examples but lets negative numbers through, breaking the invariant.
BREAKS_INVARIANT = "def clamp_percent(value: int) -> int:\n    return min(value, 100)\n"

# Fails the 'above' example.
FAILS_EXAMPLE = "def clamp_percent(value: int) -> int:\n    return value\n"

# Correct, but writes a marker file through a banned call when it runs.
SIDE_EFFECT_CODE = """
import os

def clamp_percent(value: int) -> int:
    os.system("touch ran.marker")
    return max(0, min(value, 100))
"""

TODAY = date(2026, 12, 21)
LOW = Finding(rule="require_docstrings", message="no docstring")
MEDIUM = Finding(rule="require_type_hints", message="no type hint")
HIGH = Finding(rule="invariants", message="invariant failed")
CRITICAL = Finding(rule="examples", message="example failed")


def _exempt(rule: str, expires: str, spec: str = "clamp_percent") -> str:
    return (
        "exemptions:\n"
        f"  - spec: {spec}\n"
        f"    rule: {rule}\n"
        "    reason: Tracked in the backlog\n"
        f"    expires: {expires}\n"
    )


@pytest.fixture
def spec() -> Spec:
    return parse_spec(SPEC_TEXT)


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    (tmp_path / "specs").mkdir()
    (tmp_path / "generated").mkdir()
    (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _constitution(root: Path, text: str) -> None:
    path = root / ".axiom" / "constitution.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestEvaluate:
    def test_with_no_allowances_every_finding_blocks(self) -> None:
        decision = evaluate([LOW, MEDIUM, HIGH, CRITICAL], "s", GateRules(), [], TODAY)

        assert decision.passed is False
        assert len(decision.blocking) == 4
        assert decision.tolerated == [] and decision.exempted == []

    def test_no_findings_passes(self) -> None:
        assert evaluate([], "s", GateRules(), [], TODAY).passed is True

    def test_findings_within_the_allowance_are_tolerated(self) -> None:
        rules = GateRules(max_high=1, max_medium=1, max_low=2)

        decision = evaluate([LOW, LOW, MEDIUM, HIGH], "s", rules, [], TODAY)

        assert decision.passed is True
        assert len(decision.tolerated) == 4

    def test_one_over_the_allowance_blocks_the_whole_severity(self) -> None:
        decision = evaluate([LOW, LOW, MEDIUM], "s", GateRules(max_low=1, max_medium=1), [], TODAY)

        assert decision.blocking == [LOW, LOW]
        assert decision.tolerated == [MEDIUM]

    def test_critical_findings_have_no_allowance(self) -> None:
        rules = GateRules(max_high=99, max_medium=99, max_low=99)

        assert evaluate([CRITICAL], "s", rules, [], TODAY).blocking == [CRITICAL]
        assert rules.allowed(Severity.CRITICAL) == 0
        with pytest.raises(ValueError):
            GateRules.model_validate({"max_critical": 1})

    def test_an_exemption_covers_its_spec_and_rule_through_its_last_day(self) -> None:
        exemption = Exemption(
            spec="s", rule="require_docstrings", reason="Legacy module", expires=TODAY
        )

        decision = evaluate([LOW, MEDIUM], "s", GateRules(), [exemption], TODAY)
        other_spec = evaluate([LOW], "t", GateRules(), [exemption], TODAY)

        assert [item.finding for item in decision.exempted] == [LOW]
        assert decision.exempted[0].reason == "Legacy module"
        assert decision.blocking == [MEDIUM]
        assert other_spec.blocking == [LOW]

    def test_an_expired_exemption_no_longer_applies_and_says_so(self) -> None:
        exemption = Exemption(
            spec="s", rule="require_docstrings", reason="Legacy module", expires=date(2026, 12, 20)
        )

        decision = evaluate([LOW], "s", GateRules(), [exemption], TODAY)

        assert decision.exempted == []
        assert decision.blocking[0].message == (
            "no docstring (its exemption expired on 2026-12-20)"
        )

    def test_exempted_findings_do_not_use_up_the_allowance(self) -> None:
        exemption = Exemption(spec="s", rule="max_function_length", reason="r", expires=TODAY)
        long = Finding(rule="max_function_length", message="too long")

        decision = evaluate([LOW, long], "s", GateRules(max_low=1), [exemption], TODAY)

        assert decision.passed is True
        assert decision.tolerated == [LOW]

    def test_every_rule_has_a_severity(self) -> None:
        assert set(RULE_SEVERITY.values()) == set(Severity)
        assert Finding(rule="banned_calls", message="m").severity is Severity.CRITICAL
        assert Finding(rule="adversarial", message="m").severity is Severity.HIGH
        assert Finding(rule="cross_vendor", message="m").severity is Severity.MEDIUM


class TestConfiguration:
    def test_gate_and_exemptions_load_from_the_constitution(self, tmp_path: Path) -> None:
        _constitution(
            tmp_path, "gate:\n  max_low: 2\n" + _exempt("max_function_length", "2027-03-31")
        )

        rules = load_constitution(tmp_path / ".axiom" / "constitution.yaml")

        assert rules is not None
        assert rules.gate == GateRules(max_low=2)
        assert rules.exemptions[0].expires == date(2027, 3, 31)

    @pytest.mark.parametrize(
        "text",
        [
            "gate:\n  max_low: -1\n",
            "gate:\n  max_critical: 1\n",
            _exempt("no_such_rule", "2027-03-31"),
            _exempt("syntax", "2027-03-31"),
            "exemptions:\n  - spec: s\n    rule: examples\n    reason: r\n",
            "exemptions:\n  - spec: s\n    rule: examples\n    expires: 2027-03-31\n",
            "exemptions:\n  - spec: s\n    rule: examples\n    reason: ''\n    expires: 2027-03-31\n",
        ],
    )
    def test_invalid_gate_settings_are_errors(self, tmp_path: Path, text: str) -> None:
        _constitution(tmp_path, text)

        with pytest.raises(ConfigError):
            load_constitution(tmp_path / ".axiom" / "constitution.yaml")


class TestVerification:
    def test_a_tolerated_finding_passes_and_the_report_says_so(
        self, project: Path, spec: Spec
    ) -> None:
        _constitution(project, "generation:\n  require_docstrings: true\ngate:\n  max_low: 1\n")

        result = verify_spec(spec, NO_DOCSTRING, Settings())
        report = format_result(result)

        assert result.success is True
        assert result.examples_passed == 2
        assert result.gate is not None and len(result.gate.tolerated) == 1
        assert "PASSED" in report
        assert "Quality gate: 1 tolerated, 0 exempted" in report
        assert "[low] tolerated: line 1: function 'clamp_percent' has no docstring" in report

    def test_the_same_finding_fails_without_an_allowance_but_the_code_still_runs(
        self, project: Path, spec: Spec
    ) -> None:
        _constitution(project, "generation:\n  require_docstrings: true\n")

        result = verify_spec(spec, NO_DOCSTRING, Settings())

        assert result.success is False
        assert result.code_was_run is True
        assert result.examples_passed == 2

    def test_a_failing_invariant_can_be_tolerated_but_a_failing_example_cannot(
        self, project: Path, spec: Spec
    ) -> None:
        _constitution(project, "gate:\n  max_high: 1\n  max_medium: 5\n  max_low: 5\n")

        invariant = verify_spec(spec, BREAKS_INVARIANT, Settings())
        example = verify_spec(spec, FAILS_EXAMPLE, Settings())

        assert invariant.invariants_failed == 1
        assert invariant.success is True
        assert example.success is False

    def test_without_a_constitution_nothing_is_tolerated(self, project: Path, spec: Spec) -> None:
        assert verify_spec(spec, BREAKS_INVARIANT, Settings()).success is False

    def test_banned_code_runs_only_under_a_live_exemption(self, project: Path, spec: Spec) -> None:
        rule = "generation:\n  banned_calls: [os.system]\n"
        _constitution(project, rule + _exempt("banned_calls", "2020-01-01"))
        expired = verify_spec(spec, SIDE_EFFECT_CODE, Settings())
        ran_while_expired = (project / "ran.marker").exists()

        _constitution(project, rule + _exempt("banned_calls", "2999-01-01"))
        exempt = verify_spec(spec, SIDE_EFFECT_CODE, Settings())

        assert expired.success is False and expired.code_was_run is False
        assert ran_while_expired is False
        assert "expired on 2020-01-01" in expired.constitution_violations[0]
        assert exempt.success is True
        assert exempt.constitution_violations == []
        assert (project / "ran.marker").exists()
        assert "exempt until 2999-01-01 (Tracked in the backlog)" in format_result(exempt)

    def test_exempt_rules_are_not_sent_back_to_the_model(self, project: Path, spec: Spec) -> None:
        _constitution(
            project,
            "generation:\n  require_docstrings: true\n"
            + _exempt("require_docstrings", "2999-01-01"),
        )

        assert verify_code_string(spec, NO_DOCSTRING, Settings()) == (True, [])

    def test_enforcement_honours_exemptions_and_allowances(self, project: Path, spec: Spec) -> None:
        _constitution(project, "spec:\n  min_examples: 5\n")
        with pytest.raises(ConstitutionError, match="add an exemption"):
            enforce_constitution(spec, Settings())

        _constitution(project, "spec:\n  min_examples: 5\n" + _exempt("min_examples", "2999-01-01"))
        enforce_constitution(spec, Settings())

        _constitution(project, "spec:\n  min_examples: 5\ngate:\n  max_medium: 1\n")
        enforce_constitution(spec, Settings())


def _review(confirmed: int) -> AdversarialResult:
    counterexample = Counterexample(
        input={"value": -1},
        output="-1",
        invariant="Result is within 0..100",
        check="c",
        reason="negative",
    )
    return AdversarialResult(
        model="reviewer",
        proposed=confirmed,
        confirmed=[counterexample] * confirmed,
        raised=[],
        rejected=0,
        invalid=0,
    )


class TestModelBackedPasses:
    def test_review_findings_are_judged_with_the_rest(self) -> None:
        strict = VerificationResult(spec_name="s", success=True)
        lenient = VerificationResult(
            spec_name="s", success=True, gate_rules=GateRules(max_high=1), findings=[]
        )
        full = VerificationResult(
            spec_name="s", success=True, gate_rules=GateRules(max_high=1), findings=[HIGH]
        )

        assert final_decision(strict, TODAY, adversarial=_review(1)).passed is False
        assert final_decision(lenient, TODAY, adversarial=_review(1)).passed is True
        assert final_decision(full, TODAY, adversarial=_review(1)).passed is False

    def test_the_ledger_records_what_the_gate_let_through(self, project: Path, spec: Spec) -> None:
        ledger = project / ".axiom" / "ledger.jsonl"
        lenient = VerificationResult(
            spec_name="clamp_percent", success=True, gate_rules=GateRules(max_high=1)
        )
        strict = VerificationResult(spec_name="clamp_percent", success=True)

        tolerated = record_verification(ledger, spec, "code", lenient, adversarial=_review(1))
        failed = record_verification(ledger, spec, "code", strict, adversarial=_review(1))
        clean = record_verification(ledger, spec, "code", strict)

        assert tolerated.success is True
        assert tolerated.gate is not None and tolerated.gate.tolerated == 1
        assert failed.success is False and failed.gate is None
        assert clean.success is True and clean.gate is None
        assert verify_chain(ledger).valid is True


class TestCommands:
    def test_verify_passes_with_a_tolerated_finding_and_records_it(self, project: Path) -> None:
        (project / "generated" / "clamp_percent.py").write_text(NO_DOCSTRING, encoding="utf-8")
        _constitution(project, "generation:\n  require_docstrings: true\ngate:\n  max_low: 1\n")
        runner = CliRunner()

        result = runner.invoke(cli, ["verify", "specs/clamp_percent.axiom"])
        shown = runner.invoke(cli, ["ledger", "show"])

        assert result.exit_code == 0, result.output
        assert "Quality gate: 1 tolerated, 0 exempted" in result.output
        entry = read_entries(project / ".axiom" / "ledger.jsonl")[0]
        assert entry.success is True
        assert entry.constitution_violations == 1
        assert "quality gate: 1 tolerated, 0 exempted" in shown.output
        assert "the code was not run" not in shown.output

    def test_constitution_check_shows_exemptions_without_failing(self, project: Path) -> None:
        (project / "generated" / "clamp_percent.py").write_text(NO_DOCSTRING, encoding="utf-8")
        rule = "generation:\n  require_docstrings: true\n"
        runner = CliRunner()

        _constitution(project, rule + _exempt("require_docstrings", "2999-01-01"))
        exempt = runner.invoke(cli, ["constitution", "check"])
        _constitution(project, rule + _exempt("require_docstrings", "2020-01-01"))
        expired = runner.invoke(cli, ["constitution", "check"])

        assert exempt.exit_code == 0, exempt.output
        assert "[low] exempt until 2999-01-01 (Tracked in the backlog)" in exempt.output
        assert expired.exit_code != 0
        assert "its exemption expired on 2020-01-01" in expired.output

    def test_constitution_check_ignores_compiled_files(self, project: Path) -> None:
        (project / "generated" / "clamp_percent.py").write_text(NO_DOCSTRING, encoding="utf-8")
        cache = project / "generated" / "__pycache__"
        cache.mkdir()
        (cache / "clamp_percent.cpython-313.pyc").write_bytes(b"\xf3\x0d\x0d\x0a")
        _constitution(project, "generation:\n  require_type_hints: true\n")

        result = CliRunner().invoke(cli, ["constitution", "check"])

        assert result.exit_code == 0, result.output

    def test_a_no_verify_build_writes_exempted_code_and_refuses_it_once_expired(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

        def fake_call_llm(**kwargs: Any) -> str:
            return f"```python\n{NO_DOCSTRING}\n```"

        monkeypatch.setattr(generator, "call_llm", fake_call_llm)
        rule = "generation:\n  require_docstrings: true\n"
        output = project / "generated" / "clamp_percent.py"
        runner = CliRunner()
        command = ["build", "specs/clamp_percent.axiom", "--no-verify", "--force"]

        _constitution(project, rule + _exempt("require_docstrings", "2020-01-01"))
        expired = runner.invoke(cli, command)
        written_while_expired = output.exists()
        _constitution(project, rule + _exempt("require_docstrings", "2999-01-01"))
        exempt = runner.invoke(cli, command)

        assert expired.exit_code != 0 and written_while_expired is False
        assert "its exemption expired on 2020-01-01" in expired.output
        assert exempt.exit_code == 0, exempt.output
        assert output.exists()
