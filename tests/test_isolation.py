"""Tests for running generated code in a worker process with a deadline."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from axiom.config.settings import Settings
from axiom.spec.parser import parse_spec
from axiom.verify import adversarial
from axiom.verify.adversarial import failure_summary, run_adversarial_review
from axiom.verify.example_runner import run_examples
from axiom.verify.harness import verify_spec
from axiom.verify.isolation import IsolatedFunction
from axiom.verify.ledger import read_entries, record_verification, verify_chain
from axiom.verify.models import CheckStatus, VerificationResult
from axiom.verify.property_runner import run_invariants

HANG_TIMEOUT = 1.5

# Correct for small inputs, loops forever on negative ones.
HANGS_ON_NEGATIVE = """
def halve(value: int) -> int:
    while value < 0:
        pass
    return value // 2
"""

SPEC_TEXT = """
axiom: "0.1"

metadata:
  name: halve
  version: 1.0.0
  description: "Halve a number"
  target: "python:function"

intent: Return value divided by two, rounded down.

interface:
  function_name: halve
  parameters:
    - name: value
      type: int
      description: "Number to halve"
  returns:
    type: int
    description: "Half of value"

examples:
  - name: four
    input:
      value: 4
    expected_output: 2
  - name: negative
    input:
      value: -4
    expected_output: -2
  - name: ten
    input:
      value: 10
    expected_output: 5

invariants:
  - description: "Result is an int"
    check: "isinstance(output, int)"
"""


class TestIsolatedFunction:
    def test_returns_values_and_reports_exceptions(self) -> None:
        code = "def f(x):\n    if x < 0:\n        raise ValueError('negative')\n    return x * 2\n"
        with IsolatedFunction(code, "f") as worker:
            ok = worker.call({"x": 4})
            bad = worker.call({"x": -1})

        assert (ok.kind, ok.value) == ("returned", 8)
        assert (bad.kind, bad.exception_type, bad.message) == ("raised", "ValueError", "negative")

    def test_hanging_call_times_out_and_the_next_call_still_works(self) -> None:
        with IsolatedFunction(HANGS_ON_NEGATIVE, "halve", timeout=HANG_TIMEOUT) as worker:
            started = time.monotonic()
            hung = worker.call({"value": -1})
            elapsed = time.monotonic() - started
            after = worker.call({"value": 8})

        assert hung.kind == "timed_out"
        assert HANG_TIMEOUT <= elapsed < HANG_TIMEOUT + 5
        assert (after.kind, after.value) == ("returned", 4)

    def test_worker_that_exits_is_reported_and_replaced(self) -> None:
        code = "import os\ndef f(x):\n    if x == 0:\n        os._exit(3)\n    return x\n"
        with IsolatedFunction(code, "f") as worker:
            crashed = worker.call({"x": 0})
            after = worker.call({"x": 5})

        assert crashed.kind == "crashed"
        assert (after.kind, after.value) == ("returned", 5)

    def test_result_that_cannot_cross_the_process_boundary(self) -> None:
        with IsolatedFunction("def f():\n    return lambda: 1\n", "f") as worker:
            outcome = worker.call({})

        assert outcome.kind == "unreturnable"

    def test_checks_are_evaluated_in_the_worker(self) -> None:
        with IsolatedFunction("def f(x):\n    return x + 1\n", "f") as worker:
            outcome = worker.call(
                {"x": 1}, checks=["output == input['x'] + 1", "output > 10", "missing(output)"]
            )

        assert outcome.kind == "checked"
        assert outcome.output_repr == "2"
        assert outcome.checks[:2] == [True, False]
        assert isinstance(outcome.checks[2], str) and "NameError" in outcome.checks[2]

    def test_printing_and_reading_stdin_do_not_break_the_channel(self) -> None:
        code = (
            "import sys\n"
            "def f(x):\n"
            "    print('noise')\n"
            "    sys.stdout.flush()\n"
            "    sys.stdin.read()\n"
            "    return x\n"
        )
        with IsolatedFunction(code, "f") as worker:
            outcomes = [worker.call({"x": i}) for i in range(3)]

        assert [o.value for o in outcomes] == [0, 1, 2]

    def test_caller_arguments_are_not_mutated(self) -> None:
        code = "def f(items):\n    items.append(99)\n    return len(items)\n"
        items = [1, 2]
        with IsolatedFunction(code, "f") as worker:
            outcome = worker.call({"items": items})

        assert outcome.value == 3
        assert items == [1, 2]

    def test_missing_function_fails_to_load(self) -> None:
        with pytest.raises(ValueError, match="not found"):
            IsolatedFunction("def g():\n    pass\n", "f").start()

    def test_code_that_hangs_on_import_fails_to_load(self) -> None:
        with pytest.raises(ValueError, match="did not finish loading"):
            IsolatedFunction("while True:\n    pass\n", "f", timeout=HANG_TIMEOUT).start()

    def test_extra_path_is_importable(self, tmp_path: Path) -> None:
        (tmp_path / "helper_mod.py").write_text("VALUE = 41\n", encoding="utf-8")
        code = "from helper_mod import VALUE\ndef f():\n    return VALUE + 1\n"
        with IsolatedFunction(code, "f", extra_path=tmp_path) as worker:
            assert worker.call({}).value == 42


class TestRunnersWithHangingCode:
    def test_hanging_example_is_an_error_and_the_rest_still_run(self) -> None:
        results = run_examples(parse_spec(SPEC_TEXT), HANGS_ON_NEGATIVE, timeout=HANG_TIMEOUT)

        statuses = {r.name: r.status for r in results}
        assert statuses == {
            "four": CheckStatus.PASSED,
            "negative": CheckStatus.ERROR,
            "ten": CheckStatus.PASSED,
        }
        hung = next(r for r in results if r.name == "negative")
        assert "no result within" in (hung.error_message or "")

    def test_hanging_property_test_is_an_error_and_stops_quickly(self) -> None:
        started = time.monotonic()
        results = run_invariants(
            parse_spec(SPEC_TEXT), HANGS_ON_NEGATIVE, max_examples=100, timeout=HANG_TIMEOUT
        )
        elapsed = time.monotonic() - started

        assert results[0].status == CheckStatus.ERROR
        assert "no result within" in (results[0].error_message or "")
        # One deadline, not one per Hypothesis example or shrink attempt.
        assert elapsed < HANG_TIMEOUT * 4

    def test_verification_fails_instead_of_hanging(self) -> None:
        settings = Settings()
        settings.verification.call_timeout_seconds = HANG_TIMEOUT

        result = verify_spec(parse_spec(SPEC_TEXT), HANGS_ON_NEGATIVE, settings)

        assert result.success is False


class TestAdversarialWithHangingCode:
    def _review(self, monkeypatch: pytest.MonkeyPatch) -> adversarial.AdversarialResult:
        settings = Settings()
        settings.verification.call_timeout_seconds = HANG_TIMEOUT
        monkeypatch.setattr(
            adversarial,
            "call_llm",
            lambda **_: '{"candidates": [{"input": {"value": -3}}, {"input": {"value": 6}}]}',
        )
        return run_adversarial_review(parse_spec(SPEC_TEXT), HANGS_ON_NEGATIVE, settings)

    def test_hanging_input_fails_the_review_without_being_called_a_violation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        review = self._review(monkeypatch)

        assert review.confirmed == []
        assert [item.input for item in review.incomplete] == [{"value": -3}]
        assert review.rejected == 1
        assert failure_summary(review) == "Adversarial review 1 input did not complete"

    def test_ledger_records_incomplete_inputs_and_fails_the_entry(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        review = self._review(monkeypatch)
        spec = parse_spec(SPEC_TEXT)
        base = VerificationResult(spec_name="halve", success=True)
        path = tmp_path / "ledger.jsonl"

        record_verification(path, spec, HANGS_ON_NEGATIVE, base, review)

        entry = read_entries(path)[0]
        assert entry.success is False
        assert entry.adversarial is not None
        assert entry.adversarial.incomplete == 1
        assert verify_chain(path).valid is True

    def test_review_entries_without_incomplete_inputs_keep_their_format(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Entries written before the field existed have no such key, and still verify."""
        monkeypatch.setattr(
            adversarial, "call_llm", lambda **_: '{"candidates": [{"input": {"value": 6}}]}'
        )
        spec = parse_spec(SPEC_TEXT)
        review = run_adversarial_review(spec, HANGS_ON_NEGATIVE, Settings())
        path = tmp_path / "ledger.jsonl"

        record_verification(
            path,
            spec,
            HANGS_ON_NEGATIVE,
            VerificationResult(spec_name="halve", success=True),
            review,
        )

        assert "incomplete" not in path.read_text(encoding="utf-8")
        assert verify_chain(path).valid is True


class TestWithoutProcesses:
    """Where no worker process can start, as in a browser, the code runs in this process."""

    @pytest.fixture(autouse=True)
    def no_processes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import subprocess

        from axiom.verify import isolation

        def refuse(*_: object, **__: object) -> None:
            raise OSError("this platform does not support processes")

        monkeypatch.setattr(isolation, "processes_supported", lambda: False)
        monkeypatch.setattr(subprocess, "Popen", refuse)

    def test_returns_values_reports_exceptions_and_evaluates_checks(self) -> None:
        code = "def halve(value: int) -> int:\n    return 10 // value\n"

        with IsolatedFunction(code, "halve") as function:
            returned = function.call({"value": 5})
            raised = function.call({"value": 0})
            checked = function.call({"value": 2}, checks=["output == 5", "output > 9"])

        assert (returned.kind, returned.value) == ("returned", 2)
        assert (raised.kind, raised.exception_type) == ("raised", "ZeroDivisionError")
        assert (checked.kind, checked.output_repr, checked.checks) == (
            "checked",
            "5",
            [True, False],
        )

    def test_code_that_does_not_load_is_reported(self) -> None:
        with pytest.raises(ValueError, match="not found"):
            IsolatedFunction("x = 1\n", "missing").start()
        with pytest.raises(ValueError, match="SyntaxError"):
            IsolatedFunction("def broken(:\n", "broken").start()

    def test_a_spec_is_verified_end_to_end(self) -> None:
        spec = parse_spec(SPEC_TEXT, "halve.axiom")
        code = "def halve(value: int) -> int:\n    return value // 2\n"

        result = verify_spec(spec, code, Settings())

        assert result.success, result

    def test_code_that_exits_on_import_is_a_load_failure(self) -> None:
        with pytest.raises(ValueError, match="SystemExit"):
            IsolatedFunction("raise SystemExit('bad module')\n", "f").start()

    def test_caller_arguments_are_not_mutated(self) -> None:
        code = "def drain(items: list[int]) -> int:\n    items.clear()\n    return 1\n"
        items = [1, 2, 3]

        with IsolatedFunction(code, "drain") as function:
            outcome = function.call({"items": items})

        assert outcome.value == 1
        assert items == [1, 2, 3]

    def test_a_dependency_imported_inside_the_function_is_found(self, tmp_path: Path) -> None:
        (tmp_path / "late_helper_mod.py").write_text("VALUE = 7\n")
        code = "def f() -> int:\n    import late_helper_mod\n    return late_helper_mod.VALUE\n"

        with IsolatedFunction(code, "f", extra_path=tmp_path) as function:
            assert function.call({}).value == 7

    def test_dependencies_with_the_same_name_do_not_cross(self, tmp_path: Path) -> None:
        import sys

        code = "import shared_helper_mod\n\ndef f() -> int:\n    return shared_helper_mod.VALUE\n"
        for name, value in (("a", 1), ("b", 2)):
            (tmp_path / name).mkdir()
            (tmp_path / name / "shared_helper_mod.py").write_text(f"VALUE = {value}\n")

        with IsolatedFunction(code, "f", extra_path=tmp_path / "a") as first:
            assert first.call({}).value == 1
            with IsolatedFunction(code, "f", extra_path=tmp_path / "b") as second:
                assert second.call({}).value == 2
                assert first.call({}).value == 1
        with IsolatedFunction(code, "f", extra_path=tmp_path / "b") as later:
            assert later.call({}).value == 2

        assert "shared_helper_mod" not in sys.modules
        assert "_axiom_generated_code" not in sys.modules
        assert str(tmp_path / "a") not in sys.path and str(tmp_path / "b") not in sys.path

    def test_a_host_module_of_the_same_name_is_not_used(self, tmp_path: Path) -> None:
        import sys
        import types

        host = types.ModuleType("host_clash_mod")
        host.VALUE = 99  # type: ignore[attr-defined]
        sys.modules["host_clash_mod"] = host
        (tmp_path / "host_clash_mod.py").write_text("VALUE = 5\n")
        code = "import host_clash_mod\n\ndef f() -> int:\n    return host_clash_mod.VALUE\n"

        try:
            with IsolatedFunction(code, "f", extra_path=tmp_path) as function:
                assert function.call({}).value == 5
                assert sys.modules["host_clash_mod"] is host
            assert sys.modules["host_clash_mod"] is host
        finally:
            del sys.modules["host_clash_mod"]
