"""Tests for the project constitution. Model calls are mocked throughout."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.codegen import generator
from axiom.config.settings import Settings
from axiom.constitution import (
    CONSTITUTION_TEMPLATE,
    Constitution,
    GenerationRules,
    SpecRules,
    check_code,
    check_spec,
    constitution_hash,
    describe_generation_rules,
    load_constitution,
)
from axiom.errors import ConfigError, ConstitutionError
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify.harness import enforce_constitution, verify_code_string, verify_spec
from axiom.verify.ledger import read_entries, verify_chain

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

GOOD_CODE = '''
def clamp_percent(value: int) -> int:
    """Clamp a number into 0..100."""
    return max(0, min(value, 100))
'''

# Correct, but writes a marker file through a banned call when it runs.
SIDE_EFFECT_CODE = """
import os

def clamp_percent(value: int) -> int:
    os.system("touch ran.marker")
    return max(0, min(value, 100))
"""


def _python(rules: GenerationRules, code: str) -> list[str]:
    return check_code(Constitution(generation=rules), code, "python:function").violations


@pytest.fixture
def spec() -> Spec:
    return parse_spec(SPEC_TEXT)


def _write_constitution(root: Path, text: str) -> Path:
    path = root / ".axiom" / "constitution.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TestLoad:
    def test_missing_file_means_no_constitution(self, tmp_path: Path) -> None:
        assert load_constitution(tmp_path / "constitution.yaml") is None
        assert constitution_hash(tmp_path / "constitution.yaml") is None

    def test_template_loads(self, tmp_path: Path) -> None:
        path = _write_constitution(tmp_path, CONSTITUTION_TEMPLATE)

        rules = load_constitution(path)

        assert rules is not None
        assert "eval" in rules.generation.banned_calls
        assert rules.generation.require_type_hints is True
        assert rules.spec.min_examples == 2
        assert len(constitution_hash(path) or "") == 64

    def test_empty_file_has_no_rules(self, tmp_path: Path) -> None:
        assert load_constitution(_write_constitution(tmp_path, "")) == Constitution()

    @pytest.mark.parametrize(
        "text",
        [
            "generation:\n  baned_calls: [eval]\n",
            "generations: {}\n",
            "generation:\n  max_function_length: 0\n",
            "spec:\n  min_completeness_score: 1.5\n",
            "generation: [unclosed\n",
        ],
    )
    def test_invalid_file_is_an_error_and_never_ignored(self, tmp_path: Path, text: str) -> None:
        with pytest.raises(ConfigError, match="constitution"):
            load_constitution(_write_constitution(tmp_path, text))


class TestBannedCalls:
    @pytest.mark.parametrize(
        "code",
        [
            "x = eval('1')",
            "import builtins\nx = builtins.eval('1')",
            "def f():\n    return eval('1')",
        ],
    )
    def test_plain_name_matches_any_call_with_that_name(self, code: str) -> None:
        assert len(_python(GenerationRules(banned_calls=["eval"]), code)) == 1

    @pytest.mark.parametrize(
        "code",
        [
            "import os\nos.system('ls')",
            "import os as o\no.system('ls')",
            "from os import system\nsystem('ls')",
            "from os import system as run\nrun('ls')",
        ],
    )
    def test_dotted_name_is_found_however_it_was_imported(self, code: str) -> None:
        violations = _python(GenerationRules(banned_calls=["os.system"]), code)
        assert len(violations) == 1
        assert "os.system" in violations[0] and "line" in violations[0]

    @pytest.mark.parametrize(
        "code",
        [
            "import os\nos.getcwd()",
            "def system(x): return x\nsystem('ls')",
            "text = 'os.system(1)'  # os.system in a string or comment is not a call",
            "evaluate = 1",
        ],
    )
    def test_other_code_is_left_alone(self, code: str) -> None:
        assert _python(GenerationRules(banned_calls=["os.system", "eval"]), code) == []


class TestBannedImports:
    @pytest.mark.parametrize(
        "code",
        [
            "import subprocess",
            "import subprocess as sp",
            "from subprocess import run",
            "import os, subprocess",
            "def f():\n    import subprocess",
        ],
    )
    def test_banned_module(self, code: str) -> None:
        assert len(_python(GenerationRules(banned_imports=["subprocess"]), code)) == 1

    @pytest.mark.parametrize(
        "code", ["import os.path", "from os import path", "from os.path import join"]
    )
    def test_banned_submodule(self, code: str) -> None:
        assert len(_python(GenerationRules(banned_imports=["os.path"]), code)) == 1

    def test_similar_names_are_not_matched(self) -> None:
        rules = GenerationRules(banned_imports=["os.path", "sub"])
        assert _python(rules, "import os\nimport subprocess\nimport pathlib") == []


class TestFunctionRules:
    def test_type_hints(self) -> None:
        code = (
            "def a(x, y: int, *args, **kwargs) -> int:\n    return 1\n"
            "def b(x: int):\n    return 1\n"
            "class C:\n    def m(self, z: int) -> int:\n        return z\n"
        )
        violations = _python(GenerationRules(require_type_hints=True), code)

        assert len(violations) == 2
        assert "'a' has no type hint for: x, args, kwargs" in violations[0]
        assert "'b' has no return type hint" in violations[1]

    def test_docstrings_for_public_names_only(self) -> None:
        code = (
            'def documented():\n    """Yes."""\n'
            "def bare():\n    pass\n"
            "def _private():\n    pass\n"
            "class Thing:\n    pass\n"
        )
        violations = _python(GenerationRules(require_docstrings=True), code)

        assert len(violations) == 2
        assert "'bare'" in violations[0] and "'Thing'" in violations[1]

    def test_function_length(self) -> None:
        long_function = "def f():\n" + "    x = 1\n" * 5
        rules = GenerationRules(max_function_length=5)

        assert "is 6 lines long; the limit is 5" in _python(rules, long_function)[0]
        assert _python(GenerationRules(max_function_length=6), long_function) == []


class TestCheckCode:
    def test_banned_text_is_found_once_with_its_line(self) -> None:
        rules = GenerationRules(banned_patterns=["TODO"])
        assert _python(rules, "x = 1\n# TODO later\n# TODO again") == ["line 2: banned text 'TODO'"]

    def test_code_that_does_not_parse_is_a_violation(self) -> None:
        violations = _python(GenerationRules(require_type_hints=True), "def broken(:\n")
        assert len(violations) == 1 and "not valid Python" in violations[0]

    def test_unparseable_code_is_fine_when_no_rule_needs_parsing(self) -> None:
        assert _python(GenerationRules(banned_patterns=["zzz"]), "def broken(:\n") == []

    def test_other_targets_report_what_was_not_assessed(self) -> None:
        rules = Constitution(
            generation=GenerationRules(
                banned_patterns=["eval("], banned_calls=["eval"], require_type_hints=True
            )
        )
        report = check_code(rules, "const x = eval('1');", "typescript:function")

        assert report.violations == ["line 1: banned text 'eval('"]
        assert report.not_assessed == ["banned_calls", "require_type_hints"]

    def test_no_rules_no_violations(self) -> None:
        assert check_code(Constitution(), "import subprocess\neval('1')", "python:function") == (
            check_code(Constitution(), "", "python:function")
        )


class TestCheckSpec:
    def test_spec_that_meets_the_rules(self, spec: Spec) -> None:
        rules = Constitution(spec=SpecRules(min_examples=2, require_invariants=True))
        assert check_spec(rules, spec) == []

    def test_too_few_examples(self, spec: Spec) -> None:
        violations = check_spec(Constitution(spec=SpecRules(min_examples=3)), spec)
        assert violations == ["the spec has 2 examples; the constitution requires at least 3"]

    def test_invariant_without_a_check_does_not_count(self, spec: Spec) -> None:
        spec.invariants[0].check = None
        violations = check_spec(Constitution(spec=SpecRules(require_invariants=True)), spec)
        assert len(violations) == 1 and "'check'" in violations[0]

    def test_completeness_score(self, spec: Spec) -> None:
        assert check_spec(Constitution(spec=SpecRules(min_completeness_score=0.0)), spec) == []
        violations = check_spec(Constitution(spec=SpecRules(min_completeness_score=1.0)), spec)
        assert len(violations) == 1 and "completeness score" in violations[0]


class TestVerification:
    def test_violating_code_fails_and_is_never_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")

        result = verify_spec(spec, SIDE_EFFECT_CODE, Settings())

        assert result.success is False
        assert len(result.constitution_violations) == 1
        assert result.example_results == []
        assert not (tmp_path / "ran.marker").exists()
        assert result.get_failure_messages()[0].startswith("Constitution: line 5")

    def test_without_the_rule_the_same_code_runs(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)

        result = verify_spec(spec, SIDE_EFFECT_CODE, Settings())

        assert result.success is True
        assert (tmp_path / "ran.marker").exists()

    def test_violations_reach_the_retry_loop(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)
        _write_constitution(tmp_path, "generation:\n  require_docstrings: true\n")

        success, failures = verify_code_string(
            spec,
            "def clamp_percent(value: int) -> int:\n    return max(0, min(value, 100))\n",
            Settings(),
        )

        assert success is False
        assert failures == ["Constitution: line 1: function 'clamp_percent' has no docstring"]

    def test_spec_rules_fail_verification(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)
        _write_constitution(tmp_path, "spec:\n  min_examples: 5\n")

        assert verify_spec(spec, GOOD_CODE, Settings()).success is False
        with pytest.raises(ConstitutionError, match="requires at least 5"):
            enforce_constitution(spec, Settings())

    def test_invalid_constitution_stops_verification(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)
        _write_constitution(tmp_path, "generation:\n  typo_rule: true\n")

        with pytest.raises(ConfigError):
            verify_spec(spec, GOOD_CODE, Settings())


class TestPrompt:
    def test_rules_are_described_for_the_model(self) -> None:
        rules = Constitution(
            generation=GenerationRules(
                banned_calls=["eval"], require_type_hints=True, max_function_length=40
            )
        )
        text = describe_generation_rules(rules)

        assert "Do not call: eval" in text
        assert "type hint" in text and "40 lines" in text
        assert describe_generation_rules(Constitution()) == ""


class _Project:
    """A temporary project with one spec, a mocked generator and an optional constitution."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
        (root / "specs").mkdir()
        (root / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        monkeypatch.chdir(root)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        self.root = root
        self.prompts: list[str] = []
        self.responses = [code]

        def fake_call_llm(**kwargs: Any) -> str:
            self.prompts.append(kwargs["user_prompt"])
            body = self.responses[min(len(self.prompts), len(self.responses)) - 1]
            return f"```python\n{body}\n```"

        monkeypatch.setattr(generator, "call_llm", fake_call_llm)

    @property
    def output(self) -> Path:
        return self.root / "generated" / "clamp_percent.py"

    def build(self, *extra: str) -> Any:
        return CliRunner().invoke(cli, ["build", "specs/clamp_percent.axiom", *extra])


class TestBuildCommand:
    def test_rules_go_into_the_prompt_and_a_violation_is_retried(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, SIDE_EFFECT_CODE)
        project.responses.append(GOOD_CODE)
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")

        result = project.build()

        assert result.exit_code == 0, result.output
        assert "Do not call: os.system" in project.prompts[0]
        assert len(project.prompts) == 2
        assert "banned function 'os.system'" in project.prompts[1]
        assert "os.system" not in project.output.read_text(encoding="utf-8")
        assert not (tmp_path / "ran.marker").exists()

    def test_no_verify_cannot_write_forbidden_code(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, SIDE_EFFECT_CODE)
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")

        result = project.build("--no-verify")

        assert result.exit_code != 0
        assert "breaks the project constitution" in result.output
        assert not project.output.exists()

    def test_spec_rules_stop_the_build_before_any_model_call(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, GOOD_CODE)
        _write_constitution(tmp_path, "spec:\n  min_examples: 5\n")

        result = project.build()

        assert result.exit_code != 0
        assert "requires at least 5" in result.output
        assert project.prompts == []

    def test_cached_code_is_checked_against_a_new_rule(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, SIDE_EFFECT_CODE)
        first = project.build("--no-verify")
        project.output.unlink()
        _write_constitution(tmp_path, "generation:\n  banned_imports: [os]\n")

        second = project.build("--no-verify")

        assert first.exit_code == 0, first.output
        assert second.exit_code != 0
        assert "banned module 'os'" in second.output
        assert not project.output.exists()

    def test_ledger_records_which_constitution_was_in_force(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, GOOD_CODE)
        path = _write_constitution(tmp_path, "generation:\n  require_type_hints: true\n")

        result = project.build()

        assert result.exit_code == 0, result.output
        ledger_path = tmp_path / ".axiom" / "ledger.jsonl"
        entry = read_entries(ledger_path)[-1]
        assert entry.constitution_hash == constitution_hash(path)
        assert entry.success is True
        assert verify_chain(ledger_path).valid is True


class TestVerifyCommand:
    def test_violation_fails_and_is_recorded_without_running_the_code(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(SIDE_EFFECT_CODE, encoding="utf-8")
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        result = runner.invoke(cli, ["verify", "specs/clamp_percent.axiom", "--no-interactive"])
        shown = runner.invoke(cli, ["ledger", "show"])

        assert result.exit_code != 0
        assert "[Constitution] line 5: call to banned function 'os.system'" in result.output
        assert not (tmp_path / "ran.marker").exists()
        entry = read_entries(tmp_path / ".axiom" / "ledger.jsonl")[0]
        assert entry.success is False
        assert entry.constitution_violations == 1
        assert "constitution: 1 rule broken; the code was not run" in shown.output
        assert "constitution " + (entry.constitution_hash or "")[:12] in shown.output

    def test_entries_without_a_constitution_are_unchanged(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(GOOD_CODE, encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["verify", "specs/clamp_percent.axiom"])

        assert result.exit_code == 0, result.output
        ledger_path = tmp_path / ".axiom" / "ledger.jsonl"
        assert "constitution" not in ledger_path.read_text(encoding="utf-8")
        assert verify_chain(ledger_path).valid is True


class TestConstitutionCommand:
    def test_init_writes_the_template_and_refuses_to_overwrite(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        first = runner.invoke(cli, ["constitution", "init"])
        path = tmp_path / ".axiom" / "constitution.yaml"
        path.write_text("spec:\n  min_examples: 1\n", encoding="utf-8")
        second = runner.invoke(cli, ["constitution", "init"])
        kept = path.read_text(encoding="utf-8")
        forced = runner.invoke(cli, ["constitution", "init", "--force"])

        assert first.exit_code == 0, first.output
        assert second.exit_code != 0 and "already exists" in second.output
        assert kept == "spec:\n  min_examples: 1\n"
        assert forced.exit_code == 0
        assert path.read_text(encoding="utf-8") == CONSTITUTION_TEMPLATE

    def test_check_reports_specs_and_generated_code(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(SIDE_EFFECT_CODE, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        missing = runner.invoke(cli, ["constitution", "check"])
        _write_constitution(
            tmp_path, "generation:\n  banned_calls: [os.system]\nspec:\n  min_examples: 3\n"
        )
        broken = runner.invoke(cli, ["constitution", "check"])
        _write_constitution(tmp_path, "spec:\n  min_examples: 2\n")
        clean = runner.invoke(cli, ["constitution", "check", "specs/clamp_percent.axiom"])

        assert missing.exit_code != 0 and "axiom constitution init" in missing.output
        assert broken.exit_code != 0
        assert "requires at least 3" in broken.output
        assert "banned function 'os.system'" in broken.output
        assert "1 spec of 1 break the constitution" in broken.output
        assert not (tmp_path / "ran.marker").exists()
        assert clean.exit_code == 0, clean.output

    def test_check_says_when_there_is_no_code_yet(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        _write_constitution(tmp_path, "generation:\n  require_type_hints: true\n")
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["constitution", "check"])

        assert result.exit_code == 0, result.output
        assert "no generated code yet" in result.output


class TestReviewFindings:
    """One test per gap a review of the first version found."""

    @pytest.mark.parametrize(
        "text",
        [
            "generation:\n  banned_calls: [eval]\n  banned_calls: []\n",
            "generation:\n  banned_calls: [eval]\ngeneration: {}\n",
            "generation:\n  banned_patterns: ['']\n",
        ],
    )
    def test_repeated_keys_and_empty_entries_are_errors(self, tmp_path: Path, text: str) -> None:
        with pytest.raises(ConfigError, match="constitution"):
            load_constitution(_write_constitution(tmp_path, text))

    def test_an_import_in_another_scope_cannot_hide_a_banned_call(self) -> None:
        code = (
            "import os as api\n\n"
            "def helper():\n    import math as api\n\n"
            "api.system('echo example')\n"
        )
        violations = _python(GenerationRules(banned_calls=["os.system"]), code)
        assert violations == ["line 6: call to banned function 'os.system'"]

    def test_only_a_methods_receiver_is_exempt_from_type_hints(self) -> None:
        code = (
            "def free(value: int, *, cls=None, self=None) -> int:\n    return value\n"
            "class C:\n"
            "    def method(self, x: int) -> int:\n        return x\n"
            "    @classmethod\n    def make(cls) -> int:\n        return 1\n"
            "    @staticmethod\n    def static(self) -> int:\n        return 1\n"
        )
        violations = _python(GenerationRules(require_type_hints=True), code)

        assert len(violations) == 2
        assert "'free' has no type hint for: cls, self" in violations[0]
        assert "'static' has no type hint for: self" in violations[1]

    def test_a_static_method_is_recognised_under_any_spelling(self) -> None:
        code = (
            "import builtins\n"
            "from builtins import staticmethod as sm\n"
            "class C:\n"
            "    @builtins.staticmethod\n    def qualified(self) -> int:\n        return 1\n"
            "    @sm\n    def aliased(self) -> int:\n        return 1\n"
        )
        violations = _python(GenerationRules(require_type_hints=True), code)

        assert len(violations) == 2
        assert "'qualified' has no type hint for: self" in violations[0]
        assert "'aliased' has no type hint for: self" in violations[1]

    def test_banned_text_can_span_lines(self) -> None:
        rules = GenerationRules(banned_patterns=["TODO\n", "a = 1\nb = 2"])
        violations = _python(rules, "x = 0\n# TODO\na = 1\nb = 2\n")
        assert [v.split(":")[0] for v in violations] == ["line 2", "line 3"]

    def test_sandboxed_verify_checks_the_rules_before_running_anything(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from axiom.cli import verify_cmd

        (tmp_path / "specs").mkdir()
        (tmp_path / "generated").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "clamp_percent.py").write_text(SIDE_EFFECT_CODE, encoding="utf-8")
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")
        monkeypatch.chdir(tmp_path)
        executed: list[str] = []

        class FakeSandbox:
            def execute_verification(self, **kwargs: Any) -> None:
                executed.append(kwargs["spec_name"])
                raise AssertionError("forbidden code reached the sandbox")

        monkeypatch.setattr(verify_cmd, "create_sandbox", lambda config: FakeSandbox())

        result = CliRunner().invoke(cli, ["verify", "specs/clamp_percent.axiom", "--sandboxed"])

        assert result.exit_code != 0
        assert "breaks the constitution; the code was not run" in result.output
        assert executed == []

    def test_forbidden_code_is_not_cached_by_a_no_verify_build(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, SIDE_EFFECT_CODE)
        project.responses.append(GOOD_CODE)
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")

        first = project.build("--no-verify")
        second = project.build("--no-verify")

        assert first.exit_code != 0
        assert second.exit_code == 0, second.output
        assert len(project.prompts) == 2
        assert "os.system" not in project.output.read_text(encoding="utf-8")

    def test_cached_code_that_breaks_a_new_rule_is_regenerated(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, SIDE_EFFECT_CODE)
        project.responses.append(GOOD_CODE)
        first = project.build("--no-verify")
        _write_constitution(tmp_path, "generation:\n  banned_imports: [os]\n")

        second = project.build("--no-verify")

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output
        assert "cached code breaks the constitution" in second.output
        assert len(project.prompts) == 2
        assert "import os" not in project.output.read_text(encoding="utf-8")

    def test_ledger_hash_is_the_constitution_that_was_checked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Spec
    ) -> None:
        monkeypatch.chdir(tmp_path)
        path = _write_constitution(tmp_path, "generation:\n  require_type_hints: true\n")
        checked_against = constitution_hash(path)

        result = verify_spec(spec, GOOD_CODE, Settings())
        _write_constitution(tmp_path, "generation:\n  require_docstrings: true\n")

        assert result.constitution_hash == checked_against
        assert constitution_hash(path) != checked_against

    def test_check_finds_what_build_all_wrote(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "specs").mkdir()
        (tmp_path / "generated" / "python").mkdir(parents=True)
        (tmp_path / "generated" / "typescript").mkdir()
        (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
        (tmp_path / "generated" / "python" / "clamp_percent.py").write_text(
            SIDE_EFFECT_CODE, encoding="utf-8"
        )
        (tmp_path / "generated" / "typescript" / "clamp_percent.ts").write_text(
            "export const x = 1;\n", encoding="utf-8"
        )
        _write_constitution(tmp_path, "generation:\n  banned_calls: [os.system]\n")
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["constitution", "check"])

        assert result.exit_code != 0
        assert "python/clamp_percent.py: line 5: call to banned function" in result.output
        assert "typescript/clamp_percent.ts: not assessed: banned_calls" in result.output
        assert "no generated code yet" not in result.output

    def test_build_all_refuses_a_spec_before_calling_the_model(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        project = _Project(tmp_path, monkeypatch, GOOD_CODE)
        _write_constitution(tmp_path, "spec:\n  min_examples: 5\n")

        result = CliRunner().invoke(cli, ["build-all", "specs", "--targets", "python:function"])

        assert "requires at least 5" in result.output
        assert project.prompts == []
        assert not (tmp_path / "generated" / "python" / "clamp_percent.py").exists()
