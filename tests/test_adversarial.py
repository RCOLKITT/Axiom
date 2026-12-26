"""Tests for adversarial review. The model call is mocked throughout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.config.settings import Settings
from axiom.errors import AxiomError
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify import adversarial
from axiom.verify.adversarial import run_adversarial_review, unreviewable_reason
from axiom.verify.harness import verify_code_string
from axiom.verify.ledger import read_entries, record_verification, verify_chain
from axiom.verify.models import VerificationResult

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

# Passes both examples but does not clamp negative numbers.
BUGGY_CODE = """
def clamp_percent(value: int) -> int:
    if value > 1000:
        raise OverflowError("too big")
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
    return Settings()


def _mock_model(monkeypatch: pytest.MonkeyPatch, inputs: list[dict[str, Any]]) -> list[dict]:
    """Make the adversarial model propose the given inputs. Returns the captured calls."""
    calls: list[dict] = []
    response = json.dumps({"candidates": [{"input": i, "reason": "probe"} for i in inputs]})

    def fake_call_llm(**kwargs: Any) -> str:
        calls.append(kwargs)
        return response

    monkeypatch.setattr(adversarial, "call_llm", fake_call_llm)
    return calls


class TestRunAdversarialReview:
    def test_confirms_only_inputs_that_violate_an_invariant(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}, {"value": 7}])

        result = run_adversarial_review(spec, BUGGY_CODE, settings)

        assert result.proposed == 2
        assert result.rejected == 1
        assert len(result.confirmed) == 1
        assert result.confirmed[0].input == {"value": -5}
        assert result.confirmed[0].output == "-5"
        assert result.confirmed[0].check == "0 <= output <= 100"

    def test_model_claims_do_not_count_without_a_violation(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}, {"value": 0}, {"value": 100}])

        result = run_adversarial_review(spec, CORRECT_CODE, settings)

        assert result.confirmed == []
        assert result.rejected == 3

    def test_exceptions_are_reported_but_not_judged(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [{"value": 5000}])

        result = run_adversarial_review(spec, BUGGY_CODE, settings)

        assert result.confirmed == []
        assert len(result.raised) == 1
        assert result.raised[0].exception.startswith("OverflowError")

    @pytest.mark.parametrize(
        "bad_input",
        [{"wrong_name": 1}, {"value": "not an int"}, {"value": True}, {"value": 1, "extra": 2}, {}],
    )
    def test_inputs_that_do_not_fit_the_interface_are_not_run(
        self,
        monkeypatch: pytest.MonkeyPatch,
        spec: Spec,
        settings: Settings,
        bad_input: dict[str, Any],
    ) -> None:
        _mock_model(monkeypatch, [bad_input])

        result = run_adversarial_review(spec, BUGGY_CODE, settings)

        assert result.invalid == 1
        assert result.confirmed == []
        assert result.raised == []

    def test_candidate_limit_is_applied(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.adversarial_candidates = 2
        _mock_model(monkeypatch, [{"value": i} for i in range(5)])

        assert run_adversarial_review(spec, CORRECT_CODE, settings).proposed == 2

    def test_prompt_contains_spec_and_code_and_uses_configured_model(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.adversarial_model = "some-other-model"
        calls = _mock_model(monkeypatch, [])

        result = run_adversarial_review(spec, CORRECT_CODE, settings)

        assert result.model == "some-other-model"
        assert calls[0]["model"] == "some-other-model"
        assert "0 <= output <= 100" in calls[0]["user_prompt"]
        assert "def clamp_percent" in calls[0]["user_prompt"]

    def test_defaults_to_the_generation_model(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [])

        result = run_adversarial_review(spec, CORRECT_CODE, settings)

        assert result.model == settings.get_model_for_target("python:function")

    def test_parses_json_wrapped_in_a_code_fence(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        fenced = 'Here you go:\n```json\n{"candidates": [{"input": {"value": -1}}]}\n```'
        monkeypatch.setattr(adversarial, "call_llm", lambda **_: fenced)

        assert len(run_adversarial_review(spec, BUGGY_CODE, settings).confirmed) == 1

    @pytest.mark.parametrize("response", ["I could not find any.", '{"candidates": "nope"}', "{"])
    def test_unparseable_response_is_an_error_not_a_pass(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings, response: str
    ) -> None:
        monkeypatch.setattr(adversarial, "call_llm", lambda **_: response)

        with pytest.raises(AxiomError, match="did not run"):
            run_adversarial_review(spec, BUGGY_CODE, settings)

    def test_refuses_in_local_only_mode(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.security.local_only = True
        calls = _mock_model(monkeypatch, [{"value": -5}])

        with pytest.raises(AxiomError, match="local-only"):
            run_adversarial_review(spec, BUGGY_CODE, settings)
        assert calls == []

    def test_spec_without_checks_cannot_be_reviewed(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        no_checks = parse_spec(SPEC_TEXT.split("invariants:")[0])
        calls = _mock_model(monkeypatch, [{"value": -5}])

        assert unreviewable_reason(no_checks) is not None
        with pytest.raises(AxiomError, match="no invariant"):
            run_adversarial_review(no_checks, BUGGY_CODE, settings)
        assert calls == []


class TestRetryLoopHook:
    def test_counterexamples_become_failures_for_the_retry_prompt(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.adversarial = True
        settings.verification.run_invariants = False  # let the adversary be what catches it
        _mock_model(monkeypatch, [{"value": -5}])

        success, failures = verify_code_string(spec, BUGGY_CODE, settings)

        assert success is False
        assert len(failures) == 1
        assert "{'value': -5}" in failures[0]

    def test_passes_when_no_counterexample_is_confirmed(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.adversarial = True
        _mock_model(monkeypatch, [{"value": -5}])

        assert verify_code_string(spec, CORRECT_CODE, settings) == (True, [])

    def test_model_is_not_called_when_base_verification_fails(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.verification.adversarial = True
        calls = _mock_model(monkeypatch, [{"value": -5}])
        broken = "def clamp_percent(value: int) -> int:\n    return 0\n"

        success, _ = verify_code_string(spec, broken, settings)

        assert success is False
        assert calls == []

    def test_unreviewable_spec_is_skipped_not_failed(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        settings.verification.adversarial = True
        no_checks = parse_spec(SPEC_TEXT.split("invariants:")[0])
        calls = _mock_model(monkeypatch, [{"value": -5}])

        assert verify_code_string(no_checks, BUGGY_CODE, settings) == (True, [])
        assert calls == []


class TestLedgerIntegration:
    def test_adversarial_counts_are_recorded_and_fail_the_entry(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}, {"value": 7}, {"value": 5000}, {"value": "x"}])
        review = run_adversarial_review(spec, BUGGY_CODE, settings)
        base = VerificationResult(spec_name="clamp_percent", success=True)
        path = tmp_path / "ledger.jsonl"

        entry = record_verification(path, spec, BUGGY_CODE, base, review)

        assert entry.success is False
        assert entry.adversarial is not None
        assert (entry.adversarial.proposed, entry.adversarial.confirmed) == (4, 1)
        assert (entry.adversarial.rejected, entry.adversarial.raised) == (1, 1)
        assert entry.adversarial.invalid == 1
        assert verify_chain(path).valid is True

    def test_entries_with_and_without_a_review_chain_together(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec, settings: Settings
    ) -> None:
        _mock_model(monkeypatch, [{"value": 7}])
        review = run_adversarial_review(spec, CORRECT_CODE, settings)
        base = VerificationResult(spec_name="clamp_percent", success=True)
        path = tmp_path / "ledger.jsonl"

        record_verification(path, spec, CORRECT_CODE, base)
        record_verification(path, spec, CORRECT_CODE, base, review)
        record_verification(path, spec, CORRECT_CODE, base)

        assert "adversarial" not in path.read_text(encoding="utf-8").splitlines()[0]
        assert verify_chain(path).valid is True
        assert [e.adversarial is not None for e in read_entries(path)] == [False, True, False]


class TestVerifyCommand:
    def _project(self, tmp_path: Path, code: str) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(code, encoding="utf-8")

    def test_fails_and_records_when_a_counterexample_is_confirmed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, BUGGY_CODE)
        monkeypatch.chdir(tmp_path)
        _mock_model(monkeypatch, [{"value": -5}])

        result = CliRunner().invoke(
            cli, ["verify", "specs/clamp_percent.axiom", "--adversarial", "--no-invariants"]
        )

        assert result.exit_code != 0
        assert "1 broke an invariant" in result.output
        assert "found 1 counterexample" in result.output
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[0].success is False
        assert entries[0].adversarial is not None

    def test_passes_when_every_proposed_input_holds(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)
        _mock_model(monkeypatch, [{"value": -5}, {"value": 101}])

        result = CliRunner().invoke(cli, ["verify", "specs/clamp_percent.axiom", "--adversarial"])

        assert result.exit_code == 0
        assert "2 inputs proposed, 0 broke an invariant, 2 held" in result.output

    def test_directory_is_rejected(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["verify", "specs", "--adversarial"])

        assert result.exit_code != 0
        assert "one spec at a time" in result.output


class TestGenerationRetryLoop:
    def test_confirmed_counterexample_drives_a_regeneration(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        """Attempt 1 passes the examples but is broken by the adversary; attempt 2 is fixed."""
        from axiom.codegen import generator

        settings.verification.adversarial = True
        settings.verification.run_invariants = False
        _mock_model(monkeypatch, [{"value": -5}])
        attempts = [BUGGY_CODE, CORRECT_CODE]
        prompts: list[str] = []

        def fake_generation(**kwargs: Any) -> str:
            prompts.append(kwargs["user_prompt"])
            return f"```python\n{attempts[len(prompts) - 1]}\n```"

        monkeypatch.setattr(generator, "call_llm", fake_generation)

        result = generator.generate_with_verification(
            spec, settings, lambda code: verify_code_string(spec, code, settings)
        )

        assert result.attempts == 2
        assert "max(0," in result.code
        assert "{'value': -5}" in prompts[1]


class TestInputValidation:
    @pytest.mark.parametrize(
        ("value", "annotation", "fits"),
        [
            ([1, 2], "list[int]", True),
            (["x"], "list[int]", False),
            ([], "list[int]", True),
            ([[1], [2, 3]], "list[list[int]]", True),
            ([[1], ["x"]], "list[list[int]]", False),
            ({"a": 1}, "dict[str, int]", True),
            ({"a": "b"}, "dict[str, int]", False),
            ({"a": [1]}, "dict[str, list[int]]", True),
            ({"a": 1}, "dict", True),
            (None, "Optional[int]", True),
            (3, "Optional[int]", True),
            ("x", "Optional[int]", False),
            (None, "int | None", True),
            ("x", "int | str", True),
            (1.5, "int | str", False),
            (2, "float", True),
            (True, "float", False),
            ("x", "Any", True),
            ("2024-01-01", "datetime", False),
            ([1], "tuple[int]", False),
        ],
    )
    def test_value_fits(self, value: Any, annotation: str, fits: bool) -> None:
        assert adversarial._value_fits(value, annotation) is fits

    def test_wrong_element_type_is_not_run(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        """A correct function must not be failed by an input its signature excludes."""
        list_spec = parse_spec(
            SPEC_TEXT.replace(
                'type: int\n      description: "Number to clamp"',
                'type: list[int]\n      description: "Numbers"',
            )
            .replace("value: 50\n    expected_output: 50", "value: [50]\n    expected_output: 50")
            .replace(
                "value: 150\n    expected_output: 100", "value: [100]\n    expected_output: 100"
            )
            .replace("0 <= output <= 100", "isinstance(output, int)")
        )
        code = "def clamp_percent(value: list[int]) -> int:\n    return value[0]\n"
        _mock_model(monkeypatch, [{"value": ["x"]}])

        result = run_adversarial_review(list_spec, code, settings)

        assert result.invalid == 1
        assert result.confirmed == []


class TestScopeAndPrivacy:
    def test_typescript_spec_cannot_be_reviewed(self) -> None:
        ts_spec = parse_spec(SPEC_TEXT.replace("python:function", "typescript:function"))

        assert "Python function specs only" in (unreviewable_reason(ts_spec) or "")

    def test_strip_intent_keeps_intent_out_of_the_prompt(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        settings.security.strip_intent = True
        calls = _mock_model(monkeypatch, [])

        run_adversarial_review(spec, CORRECT_CODE, settings)

        assert "limited to the range" not in calls[0]["user_prompt"]
        assert "0 <= output <= 100" in calls[0]["user_prompt"]

    def test_intent_is_sent_by_default(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        calls = _mock_model(monkeypatch, [])

        run_adversarial_review(spec, CORRECT_CODE, settings)

        assert "limited to the range" in calls[0]["user_prompt"]


class TestCommandGuards:
    def _project(self, tmp_path: Path, code: str | None = None) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        if code:
            (tmp_path / "generated" / "clamp_percent.py").write_text(code, encoding="utf-8")

    def test_verify_rejects_sandboxed_with_adversarial(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path, CORRECT_CODE)
        monkeypatch.chdir(tmp_path)
        calls = _mock_model(monkeypatch, [{"value": -5}])

        result = CliRunner().invoke(
            cli, ["verify", "specs/clamp_percent.axiom", "--sandboxed", "--adversarial"]
        )

        assert result.exit_code != 0
        assert "cannot run with --sandboxed" in result.output
        assert calls == []

    def test_build_rejects_adversarial_with_no_verify(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(
            cli, ["build", "specs/clamp_percent.axiom", "--adversarial", "--no-verify"]
        )

        assert result.exit_code != 0
        assert "cannot be combined with --no-verify" in result.output

    def test_build_local_only_never_calls_the_reviewer(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        calls = _mock_model(monkeypatch, [{"value": -5}])

        result = CliRunner().invoke(
            cli, ["build", "specs/clamp_percent.axiom", "--adversarial", "--local-only"]
        )

        assert result.exit_code != 0
        assert "local-only mode forbids" in result.output
        assert calls == []


class TestBuildCommand:
    def _project(self, tmp_path: Path) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")

    def _mock_generation(self, monkeypatch: pytest.MonkeyPatch, code: str) -> list[dict]:
        from axiom.codegen import generator

        calls: list[dict] = []

        def fake_generation(**kwargs: Any) -> str:
            calls.append(kwargs)
            return f"```python\n{code}\n```"

        monkeypatch.setattr(generator, "call_llm", fake_generation)
        return calls

    def test_reviewer_defaults_to_the_model_override_and_review_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        self._project(tmp_path)
        monkeypatch.chdir(tmp_path)
        self._mock_generation(monkeypatch, CORRECT_CODE)
        review_calls = _mock_model(monkeypatch, [{"value": -5}])

        result = CliRunner().invoke(
            cli, ["build", "specs/clamp_percent.axiom", "--adversarial", "--model", "writer-model"]
        )

        assert result.exit_code == 0, result.output
        assert review_calls
        assert {call["model"] for call in review_calls} == {"writer-model"}
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[-1].adversarial is not None
        assert entries[-1].success is True

    def test_cached_code_is_still_reviewed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A build without the flag fills the cache; a later --adversarial build reviews the hit."""
        self._project(tmp_path)
        # Property tests off, so the reviewer is what has to catch the bug
        (tmp_path / "axiom.toml").write_text(
            "[verification]\nrun_invariants = false\n", encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        generation_calls = self._mock_generation(monkeypatch, BUGGY_CODE)
        review_calls = _mock_model(monkeypatch, [{"value": -5}])
        runner = CliRunner()
        spec_arg = "specs/clamp_percent.axiom"

        first = runner.invoke(cli, ["build", spec_arg, "--no-verify"])
        second = runner.invoke(cli, ["build", spec_arg, "--adversarial"])

        assert first.exit_code == 0, first.output
        assert len(generation_calls) == 1, "second build should be a cache hit"
        assert review_calls, "cached code must still go through the review"
        assert second.exit_code != 0
        assert "counterexample" in second.output


class TestReviewFollowUps:
    @pytest.mark.parametrize(
        ("value", "annotation", "fits"),
        [
            (1, "Union[int, str]", True),
            ("x", "typing.Union[int, str]", True),
            (1.5, "Union[int, str]", False),
            ([1, "x"], "list[Union[int, str]]", True),
            (None, "Union[int, None]", True),
        ],
    )
    def test_union_forms(self, value: Any, annotation: str, fits: bool) -> None:
        assert adversarial._value_fits(value, annotation) is fits

    def test_counterexample_records_the_input_as_passed_in(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        """Code that mutates its argument must not change the recorded reproducer."""
        list_spec = parse_spec(
            SPEC_TEXT.replace(
                'type: int\n      description: "Number to clamp"',
                'type: list[int]\n      description: "Numbers"',
            )
            .replace("value: 50\n    expected_output: 50", "value: [50]\n    expected_output: 50")
            .replace(
                "value: 150\n    expected_output: 100", "value: [100]\n    expected_output: 100"
            )
        )
        code = "def clamp_percent(value: list[int]) -> int:\n    return value.pop()\n"
        _mock_model(monkeypatch, [{"value": [1, 2, 500]}])

        result = run_adversarial_review(list_spec, code, settings)

        assert len(result.confirmed) == 1
        assert result.confirmed[0].input == {"value": [1, 2, 500]}

    def test_review_that_cannot_run_is_recorded_as_such(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(CORRECT_CODE, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(adversarial, "call_llm", lambda **_: "no json here")
        runner = CliRunner()

        result = runner.invoke(cli, ["verify", "specs/clamp_percent.axiom", "--adversarial"])
        shown = runner.invoke(cli, ["ledger", "show"])

        assert result.exit_code != 0
        entry = read_entries(tmp_path / ".axiom" / "ledger.jsonl")[0]
        assert entry.success is False
        assert entry.adversarial is None
        assert "could not be parsed" in (entry.adversarial_error or "")
        assert verify_chain(tmp_path / ".axiom" / "ledger.jsonl").valid is True
        assert "requested but did not run" in shown.output

    def test_stale_cache_entry_is_reviewed_as_written(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A stale entry is re-checked, then the file that is written is reviewed and recorded."""
        from axiom.cache.store import CacheStore
        from axiom.codegen import generator

        (tmp_path / "specs").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        settings = Settings()
        model = settings.get_model_for_target("python:function")
        CacheStore(settings.get_cache_dir()).put(
            parse_spec(SPEC_TEXT), model, CORRECT_CODE, "0.0.0-older"
        )
        generation_calls: list[dict] = []
        monkeypatch.setattr(
            generator, "call_llm", lambda **kwargs: generation_calls.append(kwargs) or ""
        )
        review_calls = _mock_model(monkeypatch, [{"value": -5}])

        result = CliRunner().invoke(cli, ["build", "specs/clamp_percent.axiom", "--adversarial"])

        assert result.exit_code == 0, result.output
        assert generation_calls == [], "the stale entry should be reused, not regenerated"
        assert "AXIOM GENERATED" in review_calls[-1]["user_prompt"], "last review sees the file"
        entries = read_entries(tmp_path / ".axiom" / "ledger.jsonl")
        assert entries[-1].adversarial is not None


class TestReviewerVendor:
    def test_a_model_from_another_vendor_is_called_through_its_own_client(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        from axiom.verify import cross_vendor

        calls: list[dict[str, Any]] = []

        def fake_independent(**kwargs: Any) -> str:
            calls.append(kwargs)
            return json.dumps({"candidates": [{"input": {"value": -5}, "reason": "probe"}]})

        def author_client(**_: Any) -> str:
            raise AssertionError("the author's client must not be used for another vendor")

        monkeypatch.setattr(cross_vendor, "call_independent_model", fake_independent)
        monkeypatch.setattr(adversarial, "call_llm", author_client)
        settings.verification.adversarial_model = "openai/some-model"

        result = run_adversarial_review(spec, BUGGY_CODE, settings)

        assert calls[0]["model"] == "openai/some-model"
        assert calls[0]["provider"] == "openai"
        assert len(result.confirmed) == 1

    def test_the_authors_models_keep_their_client(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        calls = _mock_model(monkeypatch, [{"value": 7}])
        settings.verification.adversarial_model = "claude-some-model"

        run_adversarial_review(spec, CORRECT_CODE, settings)

        assert calls[0]["model"] == "claude-some-model"


class TestMalformedReply:
    def test_a_malformed_reply_is_asked_for_once_more(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        good = json.dumps({"candidates": [{"input": {"value": 7}, "reason": "probe"}]})
        replies = iter(['{"candidates": [{"input": {value: 7}}]}', good])
        monkeypatch.setattr(adversarial, "call_llm", lambda **_: next(replies))

        result = run_adversarial_review(spec, CORRECT_CODE, settings)

        assert result.proposed == 1

    def test_two_malformed_replies_are_reported(
        self, monkeypatch: pytest.MonkeyPatch, spec: Spec, settings: Settings
    ) -> None:
        calls: list[int] = []

        def broken(**_: Any) -> str:
            calls.append(1)
            return "not json"

        monkeypatch.setattr(adversarial, "call_llm", broken)

        with pytest.raises(AxiomError, match="could not be parsed"):
            run_adversarial_review(spec, CORRECT_CODE, settings)
        assert len(calls) == 2
