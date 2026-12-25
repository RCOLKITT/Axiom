"""Tests for cross-vendor verification. The independent model call is mocked throughout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.codegen import generator
from axiom.config.settings import Settings
from axiom.errors import APIError, AxiomError
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify import cross_vendor
from axiom.verify.cross_vendor import (
    failure_summary,
    format_cross_vendor_result,
    require_independent,
    resolve_provider,
    run_cross_vendor_verification,
    untestable_reason,
)
from axiom.verify.ledger import read_entries, record_verification, verify_chain
from axiom.verify.models import VerificationResult

TESTER = "openai/independent-tester"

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

# Passes both examples but does not clamp negative numbers, and rejects huge ones.
BUGGY_CODE = """
def clamp_percent(value: int) -> int:
    if value > 1000:
        raise OverflowError("too big")
    while value == -999:
        pass
    return min(value, 100)
"""

CORRECT_CODE = """
def clamp_percent(value: int) -> int:
    return max(0, min(value, 100))
"""


@pytest.fixture
def spec() -> Spec:
    return parse_spec(SPEC_TEXT)


@pytest.fixture
def settings() -> Settings:
    settings = Settings()
    settings.verification.cross_vendor_model = TESTER
    return settings


def _mock_tester(monkeypatch: pytest.MonkeyPatch, tests: list[dict[str, Any]]) -> list[dict]:
    """Make the independent model return the given tests. Returns the captured calls."""
    calls: list[dict] = []
    response = json.dumps({"tests": tests})

    def fake_call(**kwargs: Any) -> str:
        calls.append(kwargs)
        return response

    monkeypatch.setattr(cross_vendor, "call_independent_model", fake_call)
    return calls


class TestIndependence:
    def test_provider_comes_from_the_model_prefix(self) -> None:
        assert resolve_provider(TESTER) == "openai"

    def test_unknown_provider_is_an_error(self) -> None:
        with pytest.raises(AxiomError, match="provider/model-name"):
            resolve_provider("some-unheard-of-model")

    @pytest.mark.parametrize(
        "model",
        [
            "anthropic/some-model",
            "claude-anything",
            "bedrock/anthropic.claude-x",
            "vertex_ai/claude-y",
        ],
    )
    def test_models_from_the_authors_vendor_are_rejected(self, model: str) -> None:
        with pytest.raises(AxiomError, match="same vendor"):
            require_independent(model)

    def test_a_model_from_another_vendor_is_accepted(self) -> None:
        assert require_independent(TESTER) == "openai"


class TestRunCrossVendorVerification:
    def test_counts_agreement_and_disagreement(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(
            monkeypatch,
            [
                {"input": {"value": 7}, "expected": 7},
                {"input": {"value": -5}, "expected": 0, "reason": "lower bound is 0"},
            ],
        )

        result = run_cross_vendor_verification(spec, BUGGY_CODE, settings)

        assert (result.model, result.provider) == (TESTER, "openai")
        assert result.proposed == 2
        assert result.agreed == 1
        assert len(result.disputed) == 1
        assert result.disputed[0].input == {"value": -5}
        assert result.disputed[0].expected == "0"
        assert "-5" in result.disputed[0].actual
        assert "1 independent test disagreed" in (failure_summary(result) or "")
        assert "lower bound is 0" in format_cross_vendor_result(result)

    def test_correct_code_passes(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(
            monkeypatch,
            [{"input": {"value": -5}, "expected": 0}, {"input": {"value": 100}, "expected": 100}],
        )

        result = run_cross_vendor_verification(spec, CORRECT_CODE, settings)

        assert result.agreed == 2
        assert failure_summary(result) is None

    def test_the_tester_never_sees_the_code(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        calls = _mock_tester(monkeypatch, [])

        run_cross_vendor_verification(spec, CORRECT_CODE, settings)

        prompt = calls[0]["system_prompt"] + calls[0]["user_prompt"]
        assert "max(0, min(value, 100))" not in prompt
        assert "def clamp_percent" not in prompt
        assert "0 <= output <= 100" in prompt
        assert calls[0]["model"] == TESTER

    def test_expectations_the_spec_contradicts_are_thrown_out(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(
            monkeypatch,
            [
                # Breaks the invariant 0 <= output <= 100
                {"input": {"value": 200}, "expected": 200},
                # Disagrees with the spec's own example for the same input
                {"input": {"value": 50}, "expected": 49},
                {"input": {"value": 150}, "raises": "ValueError"},
            ],
        )

        result = run_cross_vendor_verification(spec, CORRECT_CODE, settings)

        assert result.unsound == 3
        assert result.disputed == []
        assert failure_summary(result) is None

    def test_unusable_tests_are_not_run(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(
            monkeypatch,
            [
                {"input": {"value": "ten"}, "expected": 10},
                {"input": {"other": 1}, "expected": 1},
                {"input": {"value": 1}},
                {"input": {"value": 1}, "expected": 1, "raises": "ValueError"},
            ],
        )

        result = run_cross_vendor_verification(spec, CORRECT_CODE, settings)

        assert result.invalid == 4
        assert result.agreed == 0

    def test_expected_exceptions(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(
            monkeypatch,
            [
                {"input": {"value": 5000}, "raises": "OverflowError"},
                {"input": {"value": 6000}, "raises": "ValueError"},
                {"input": {"value": 7000}, "expected": 100},
                {"input": {"value": 3}, "raises": "ValueError"},
            ],
        )

        result = run_cross_vendor_verification(spec, BUGGY_CODE, settings)

        assert result.agreed == 1
        assert [d.input["value"] for d in result.disputed] == [6000, 7000, 3]

    def test_a_test_that_never_returns_fails_without_hanging(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.call_timeout_seconds = 1.5
        _mock_tester(
            monkeypatch,
            [{"input": {"value": -999}, "expected": 0}, {"input": {"value": 3}, "expected": 3}],
        )

        result = run_cross_vendor_verification(spec, BUGGY_CODE, settings)

        assert len(result.incomplete) == 1
        assert result.agreed == 1
        assert "1 test did not complete" in (failure_summary(result) or "")

    def test_respects_the_test_limit(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.cross_vendor_tests = 2
        _mock_tester(monkeypatch, [{"input": {"value": n}, "expected": n} for n in range(5)])

        assert run_cross_vendor_verification(spec, CORRECT_CODE, settings).proposed == 2

    def test_intent_is_left_out_when_strip_intent_is_set(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.security.strip_intent = True
        calls = _mock_tester(monkeypatch, [])

        run_cross_vendor_verification(spec, CORRECT_CODE, settings)

        assert "limited to the range" not in calls[0]["user_prompt"]


class TestDidNotRun:
    def test_no_model_configured(self, spec: Spec) -> None:
        with pytest.raises(AxiomError, match="no independent model is set"):
            run_cross_vendor_verification(spec, CORRECT_CODE, Settings())

    def test_same_vendor_model(self, spec: Spec, settings: Settings) -> None:
        settings.verification.cross_vendor_model = "anthropic/some-model"
        with pytest.raises(AxiomError, match="same vendor"):
            run_cross_vendor_verification(spec, CORRECT_CODE, settings)

    def test_local_only(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.security.local_only = True
        calls = _mock_tester(monkeypatch, [])

        with pytest.raises(AxiomError, match="local-only"):
            run_cross_vendor_verification(spec, CORRECT_CODE, settings)
        assert calls == []

    def test_unparseable_response(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        monkeypatch.setattr(cross_vendor, "call_independent_model", lambda **_: "no json here")

        with pytest.raises(AxiomError, match="could not be parsed"):
            run_cross_vendor_verification(spec, CORRECT_CODE, settings)

    def test_code_that_does_not_load(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(monkeypatch, [])

        with pytest.raises(AxiomError, match="could not be loaded"):
            run_cross_vendor_verification(spec, "def other(): pass", settings)

    def test_unsupported_target(self, spec: Spec) -> None:
        spec.metadata.target = "typescript:function"
        assert untestable_reason(spec) is not None

    def test_a_failed_model_call_names_the_provider(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import litellm

        def boom(**_: Any) -> None:
            raise RuntimeError("no key")

        monkeypatch.setattr(litellm, "completion", boom)

        with pytest.raises(APIError, match="openai") as error:
            cross_vendor.call_independent_model(
                system_prompt="s",
                user_prompt="u",
                model=TESTER,
                provider="openai",
                temperature=0.0,
                timeout=5,
            )
        assert "no key" in str(error.value)

    def test_a_model_that_refuses_the_temperature_is_asked_again_without_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        import litellm

        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> Any:
            calls.append(kwargs)
            if "temperature" in kwargs:
                raise litellm.BadRequestError(
                    message="'temperature' does not support 0.0 with this model",
                    model=TESTER,
                    llm_provider="openai",
                )
            message = SimpleNamespace(content="ok")
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        monkeypatch.setattr(litellm, "completion", completion)

        text = cross_vendor.call_independent_model(
            system_prompt="s",
            user_prompt="u",
            model=TESTER,
            provider="openai",
            temperature=0.0,
            timeout=5,
        )

        assert text == "ok"
        assert ["temperature" in call for call in calls] == [True, False]

    def test_another_refusal_is_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import litellm

        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> None:
            calls.append(kwargs)
            raise litellm.BadRequestError(
                message="unknown model", model=TESTER, llm_provider="openai"
            )

        monkeypatch.setattr(litellm, "completion", completion)

        with pytest.raises(APIError, match="unknown model"):
            cross_vendor.call_independent_model(
                system_prompt="s",
                user_prompt="u",
                model=TESTER,
                provider="openai",
                temperature=0.0,
                timeout=5,
            )
        assert len(calls) == 1


class TestLedger:
    def test_records_counts_and_fails_on_a_dispute(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec, settings: Settings
    ) -> None:
        _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])
        outcome = run_cross_vendor_verification(spec, BUGGY_CODE, settings)
        path = tmp_path / "ledger.jsonl"
        base = VerificationResult(spec_name="clamp_percent", success=True)

        record_verification(path, spec, BUGGY_CODE, base)
        entry = record_verification(path, spec, BUGGY_CODE, base, cross_vendor=outcome)
        errored = record_verification(path, spec, BUGGY_CODE, base, cross_vendor_error="no key")

        assert entry.success is False
        assert entry.cross_vendor is not None
        assert (entry.cross_vendor.disputed, entry.cross_vendor.provider) == (1, "openai")
        assert errored.success is False
        assert "cross_vendor" not in path.read_text(encoding="utf-8").splitlines()[0]
        assert verify_chain(path).valid is True


class TestVerifyCommand:
    def _project(self, tmp_path: Path, code: str) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(code, encoding="utf-8")

    def _verify(self, *extra: str) -> Any:
        args = ["verify", "specs/clamp_percent.axiom", "--cross-vendor", *extra]
        return CliRunner().invoke(cli, args)

    def test_fails_and_records_a_dispute(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, BUGGY_CODE)
        monkeypatch.chdir(tmp_path)
        _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])

        result = self._verify("--cross-vendor-model", TESTER, "--no-invariants")

        assert result.exit_code != 0
        assert "1 disagreed" in result.output
        assert "add the case to the spec's examples" in result.output
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[0].success is False
        assert entries[0].cross_vendor is not None

    def test_passes_and_shows_in_ledger(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, CORRECT_CODE)
        (tmp_path / "axiom.toml").write_text(
            f'[verification]\ncross_vendor_model = "{TESTER}"\n', encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])

        result = self._verify()
        shown = CliRunner().invoke(cli, ["ledger", "show"])

        assert result.exit_code == 0, result.output
        assert "1 tests written, 1 agreed" in result.output
        assert "cross-vendor: 1 tests, 1 agreed, 0 disagreed" in shown.output
        assert TESTER in shown.output

    def test_missing_model_is_recorded_as_not_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)

        result = self._verify()

        assert result.exit_code != 0
        assert "no independent model is set" in result.output
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[0].success is False
        assert entries[0].cross_vendor_error

    def test_runs_alongside_the_adversarial_review(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from axiom.verify import adversarial

        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)
        _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])
        monkeypatch.setattr(
            adversarial,
            "call_llm",
            lambda **_: json.dumps({"candidates": [{"input": {"value": -1}}]}),
        )

        result = self._verify("--cross-vendor-model", TESTER, "--adversarial")

        assert result.exit_code == 0, result.output
        entry = read_entries(tmp_path / ".axiom" / "ledger.jsonl")[0]
        assert entry.adversarial is not None and entry.cross_vendor is not None

    def test_directory_and_sandbox_are_rejected(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)

        directory = CliRunner().invoke(cli, ["verify", "specs", "--cross-vendor"])
        sandboxed = self._verify("--sandboxed")

        assert directory.exit_code != 0 and "one spec at a time" in directory.output
        assert sandboxed.exit_code != 0 and "--sandboxed" in sandboxed.output


class TestBuildCommand:
    def _project(self, tmp_path: Path) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "axiom.toml").write_text(
            "[verification]\nrun_invariants = false\n", encoding="utf-8"
        )

    def _mock_generation(self, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(generator, "call_llm", lambda **_: f"```python\n{code}\n```")

    def _build(self, *extra: str) -> Any:
        args = ["build", "specs/clamp_percent.axiom", "--cross-vendor", *extra]
        return CliRunner().invoke(cli, args)

    def test_a_dispute_fails_the_build_and_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        self._mock_generation(monkeypatch, BUGGY_CODE)
        _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])

        result = self._build("--cross-vendor-model", TESTER)

        assert result.exit_code != 0
        assert "1 independent test disagreed" in result.output
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[-1].cross_vendor is not None
        assert entries[-1].success is False

    def test_agreement_passes_the_build(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        self._mock_generation(monkeypatch, CORRECT_CODE)
        calls = _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])

        result = self._build("--cross-vendor-model", TESTER)

        assert result.exit_code == 0, result.output
        assert len(calls) == 1
        assert read_entries(tmp_path / ".axiom" / "ledger.jsonl")[-1].success is True

    def test_cached_code_is_still_tested(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        self._mock_generation(monkeypatch, BUGGY_CODE)
        calls = _mock_tester(monkeypatch, [{"input": {"value": -5}, "expected": 0}])
        runner = CliRunner()

        first = runner.invoke(cli, ["build", "specs/clamp_percent.axiom"])
        second = self._build("--cross-vendor-model", TESTER)

        assert first.exit_code == 0, first.output
        assert "HIT" in second.output
        assert len(calls) == 1
        assert second.exit_code != 0

    def test_rejected_combinations(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        calls = _mock_tester(monkeypatch, [])

        no_verify = self._build("--no-verify")
        local_only = self._build("--local-only")
        directory = CliRunner().invoke(cli, ["build", "specs", "--cross-vendor"])

        assert no_verify.exit_code != 0 and "--no-verify" in no_verify.output
        assert local_only.exit_code != 0 and "local-only" in local_only.output
        assert directory.exit_code != 0 and "one spec at a time" in directory.output
        assert calls == []
