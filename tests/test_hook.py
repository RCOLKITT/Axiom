"""Tests for the agent write hook."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from axiom.hook import HookError, handle_event, handle_event_within, install, proposed_text
from axiom.verify import isolation
from tests.test_adversarial import BUGGY_CODE, CORRECT_CODE, SPEC_TEXT

SPEC = "specs/clamp_percent.axiom"
CODE = "generated/clamp_percent.py"
BANNED = "generation:\n  banned_calls: [eval]\n"
USES_EVAL = 'def clamp_percent(value):\n    return eval("1")\n'


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for directory in ("specs", "generated", ".axiom", "src"):
        (tmp_path / directory).mkdir()
    (tmp_path / SPEC).write_text(SPEC_TEXT, encoding="utf-8")
    (tmp_path / CODE).write_text(CORRECT_CODE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _event(event: str, tool: str, **tool_input: Any) -> str:
    return json.dumps({"hook_event_name": event, "tool_name": tool, "tool_input": tool_input})


def _denial(response: Any) -> str:
    """Return the reason a PreToolUse response gives for refusing."""
    output = json.loads(response.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    return str(output["permissionDecisionReason"])


class TestAfterWrite:
    def test_code_that_passes_its_spec_says_nothing(self, project: Path) -> None:
        response = handle_event(project, _event("PostToolUse", "Write", file_path=CODE))
        assert (response.exit_code, response.stdout, response.stderr) == (0, "", "")

    def test_code_that_fails_its_spec_is_handed_back_with_the_counterexample(
        self, project: Path
    ) -> None:
        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        response = handle_event(project, _event("PostToolUse", "Edit", file_path=CODE))
        assert response.exit_code == 2
        assert f"{CODE} FAILED verification against {SPEC}" in response.stderr
        assert "Result is within 0..100" in response.stderr
        assert "do not change its examples" in response.stderr
        # Each failure is described once.
        assert response.stderr.count("Result is within 0..100") == 1

    def test_an_absolute_path_is_understood(self, project: Path) -> None:
        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        event = _event("PostToolUse", "Write", file_path=str(project / CODE))
        assert handle_event(project, event).exit_code == 2

    def test_nothing_is_written_to_the_ledger(self, project: Path) -> None:
        handle_event(project, _event("PostToolUse", "Write", file_path=CODE))
        assert not (project / ".axiom" / "ledger.jsonl").exists()

    def test_a_file_no_spec_covers_is_left_alone(self, project: Path) -> None:
        (project / "src" / "other.py").write_text("x = 1\n", encoding="utf-8")
        response = handle_event(project, _event("PostToolUse", "Write", file_path="src/other.py"))
        assert (response.exit_code, response.stdout) == (0, "")

    def test_mapped_code_outside_generated_is_verified(self, project: Path) -> None:
        (project / "src" / "clamp.py").write_text(BUGGY_CODE, encoding="utf-8")
        (project / "axiom.toml").write_text(
            f'[hook.code]\n"src/clamp.py" = "{SPEC}"\n', encoding="utf-8"
        )
        response = handle_event(project, _event("PostToolUse", "Edit", file_path="src/clamp.py"))
        assert response.exit_code == 2
        assert f"src/clamp.py FAILED verification against {SPEC}" in response.stderr

    def test_a_spec_that_does_not_parse_is_handed_back(self, project: Path) -> None:
        (project / SPEC).write_text("axiom: [", encoding="utf-8")
        response = handle_event(project, _event("PostToolUse", "Write", file_path=SPEC))
        assert response.exit_code == 2
        assert "is not a valid spec" in response.stderr

    def test_a_spec_edit_that_its_code_no_longer_meets_says_to_rebuild(self, project: Path) -> None:
        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        response = handle_event(project, _event("PostToolUse", "Edit", file_path=SPEC))
        assert response.exit_code == 2
        assert f"axiom build {SPEC}" in response.stderr

    def test_a_spec_that_breaks_the_constitution_is_handed_back(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(
            "spec:\n  min_examples: 50\n", encoding="utf-8"
        )
        response = handle_event(project, _event("PostToolUse", "Write", file_path=SPEC))
        assert response.exit_code == 2
        assert "breaks the project constitution" in response.stderr

    def test_a_pass_that_left_a_check_out_says_so(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            "[verification]\nadversarial = true\n", encoding="utf-8"
        )
        response = handle_event(project, _event("PostToolUse", "Write", file_path=CODE))
        assert response.exit_code == 0
        context = json.loads(response.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "passed" in context and "adversarial review" in context

    def test_a_new_spec_with_no_code_is_reported_as_unverified(self, project: Path) -> None:
        (project / CODE).unlink()
        response = handle_event(project, _event("PostToolUse", "Write", file_path=SPEC))
        assert response.exit_code == 0
        context = json.loads(response.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "has no code yet" in context and f"axiom build {SPEC}" in context

    def test_verification_that_runs_out_of_time_is_reported_and_stopped(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Stopping is for a process about to exit; put the switch back afterwards.
        monkeypatch.setattr(isolation, "_stopped", False)
        slow = "import time\n\ndef clamp_percent(value: int) -> int:\n    time.sleep(30)\n    return 0\n"
        (project / CODE).write_text(slow, encoding="utf-8")
        started = time.monotonic()
        event = _event("PostToolUse", "Write", file_path=CODE)
        response = handle_event_within(project, event, 1.0)
        assert time.monotonic() - started < 8
        assert response.exit_code == 0
        context = json.loads(response.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "did not finish" in context and "NOT VERIFIED" in context
        assert not isolation._LIVE_WORKERS
        # The check that was abandoned cannot start another worker.
        with pytest.raises(ValueError, match="stopped"):
            isolation.IsolatedFunction(CORRECT_CODE, "clamp_percent", 5.0).start()

    def test_an_error_inside_the_time_limit_still_surfaces(self, project: Path) -> None:
        with pytest.raises(HookError):
            handle_event_within(project, "not json", 5.0)

    def test_a_spec_with_nothing_to_run_is_reported_as_not_verified(self, project: Path) -> None:
        bare = SPEC_TEXT.split("examples:")[0]
        (project / SPEC).write_text(bare, encoding="utf-8")
        response = handle_event(project, _event("PostToolUse", "Write", file_path=CODE))
        assert response.exit_code == 0
        output = json.loads(response.stdout)["hookSpecificOutput"]
        assert output["hookEventName"] == "PostToolUse"
        assert "NOT VERIFIED" in output["additionalContext"]


class TestBeforeWrite:
    def test_a_banned_call_in_spec_code_is_refused(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content=USES_EVAL)
        reason = _denial(handle_event(project, event))
        assert "eval" in reason and CODE in reason

    def test_an_edit_is_judged_by_the_text_it_would_leave(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        old = CORRECT_CODE.strip().splitlines()[-1]
        event = _event(
            "PreToolUse", "Edit", file_path=CODE, old_string=old, new_string='    return eval("1")'
        )
        assert "eval" in _denial(handle_event(project, event))

    def test_clean_code_is_allowed(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content=CORRECT_CODE)
        assert handle_event(project, event).stdout == ""

    def test_an_exempt_spec_is_allowed(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(
            BANNED + "exemptions:\n  - spec: clamp_percent\n    rule: banned_calls\n"
            "    reason: legacy\n    expires: 2999-01-01\n",
            encoding="utf-8",
        )
        event = _event("PreToolUse", "Write", file_path=CODE, content=USES_EVAL)
        assert handle_event(project, event).stdout == ""

    def test_other_python_is_checked_only_when_asked(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path="src/x.py", content='x = eval("1")\n')
        assert handle_event(project, event).stdout == ""
        (project / "axiom.toml").write_text("[hook]\ncheck_all_python = true\n", encoding="utf-8")
        assert "eval" in _denial(handle_event(project, event))

    def test_a_covered_write_is_refused_while_the_constitution_is_invalid(
        self, project: Path
    ) -> None:
        (project / ".axiom" / "constitution.yaml").write_text("generation: [", encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content=CORRECT_CODE)
        assert "cannot be checked" in _denial(handle_event(project, event))
        # A file no rule applies to is not held up by it.
        other = _event("PreToolUse", "Write", file_path="src/x.py", content="x = 1\n")
        assert handle_event(project, other).stdout == ""

    def test_a_syntax_error_is_not_refused_before_the_write(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content="def clamp_percent(:\n")
        assert handle_event(project, event).stdout == ""

    @pytest.mark.parametrize("record", [".axiom/ledger.jsonl", ".axiom/decisions.jsonl"])
    def test_the_ledger_and_decisions_are_not_an_agents_to_write(
        self, project: Path, record: str
    ) -> None:
        event = _event("PreToolUse", "Write", file_path=record, content="{}")
        assert record in _denial(handle_event(project, event))

    def test_a_path_outside_the_project_is_ignored(self, project: Path) -> None:
        event = _event("PreToolUse", "Write", file_path="../elsewhere.py", content=USES_EVAL)
        assert handle_event(project, event).stdout == ""


class TestEvents:
    def test_other_tools_and_events_are_allowed(self, project: Path) -> None:
        assert handle_event(project, _event("PostToolUse", "Bash", command="ls")).exit_code == 0
        assert handle_event(project, _event("Stop", "Write", file_path=CODE)).stdout == ""

    @pytest.mark.parametrize("raw", ["not json", "[]"])
    def test_an_unreadable_event_is_an_error(self, project: Path, raw: str) -> None:
        with pytest.raises(HookError):
            handle_event(project, raw)

    def test_an_edit_that_does_not_apply_has_no_proposed_text(self, project: Path) -> None:
        edit = {"old_string": "absent", "new_string": "x"}
        assert proposed_text(project / CODE, "Edit", edit) is None

    def test_a_multi_edit_applies_each_edit_in_turn(self, project: Path) -> None:
        (project / "src" / "m.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
        edits = [
            {"old_string": "a = 1", "new_string": "a = 3"},
            {"old_string": "a = 3", "new_string": "a = 4"},
        ]
        text = proposed_text(project / "src" / "m.py", "MultiEdit", {"edits": edits})
        assert text == "a = 4\nb = 2\n"


class TestInstall:
    def test_install_keeps_other_settings_and_is_repeatable(self, project: Path) -> None:
        settings = project / ".claude" / "settings.json"
        settings.parent.mkdir()
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
        settings.write_text(
            json.dumps({"permissions": {"allow": ["Read(**)"]}, "hooks": {"PostToolUse": [other]}}),
            encoding="utf-8",
        )
        install(project)
        install(project, "uv run axiom hook run")
        loaded = json.loads(settings.read_text(encoding="utf-8"))
        assert loaded["permissions"] == {"allow": ["Read(**)"]}
        assert loaded["hooks"]["PostToolUse"][0] == other
        for event in ("PreToolUse", "PostToolUse"):
            ours = [entry for entry in loaded["hooks"][event] if entry != other]
            assert len(ours) == 1
            assert ours[0]["matcher"] == "Write|Edit|MultiEdit"
            assert ours[0]["hooks"][0]["command"] == "uv run axiom hook run"

    def test_install_keeps_another_command_that_shares_its_entry(self, project: Path) -> None:
        install(project)
        settings = project / ".claude" / "settings.json"
        loaded = json.loads(settings.read_text(encoding="utf-8"))
        added = {"type": "command", "command": "echo also"}
        loaded["hooks"]["PostToolUse"][0]["hooks"].append(added)
        settings.write_text(json.dumps(loaded), encoding="utf-8")
        install(project)
        entries = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
        commands = [hook["command"] for entry in entries for hook in entry["hooks"]]
        assert sorted(commands) == ["axiom hook run", "echo also"]

    def test_install_refuses_a_settings_file_it_cannot_read(self, project: Path) -> None:
        settings = project / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text("{not json", encoding="utf-8")
        with pytest.raises(HookError):
            install(project)
        assert settings.read_text(encoding="utf-8") == "{not json"

    def test_install_refuses_a_command_it_could_not_recognise_later(self, project: Path) -> None:
        with pytest.raises(HookError):
            install(project, "echo hi")


class TestCommand:
    def _run(self, project: Path, event: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "axiom.cli.main", "hook", "run", "--root", str(project)],
            input=event,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def test_a_failure_exits_2_with_only_the_report_on_stderr(self, project: Path) -> None:
        (project / CODE).write_text(BUGGY_CODE + '\nprint("noise")\n', encoding="utf-8")
        result = self._run(project, _event("PostToolUse", "Write", file_path=CODE))
        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr.startswith("Axiom: ")
        assert "Starting verification" not in result.stderr

    def test_a_refusal_is_the_only_thing_on_stdout(self, project: Path) -> None:
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content=USES_EVAL)
        result = self._run(project, event)
        assert result.returncode == 0
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_an_invalid_axiom_toml_is_shown_without_blocking(self, project: Path) -> None:
        (project / "axiom.toml").write_text("[hook", encoding="utf-8")
        event = _event("PreToolUse", "Write", file_path=CODE, content=CORRECT_CODE)
        result = self._run(project, event)
        assert result.returncode == 1
        assert "could not check this write" in result.stderr
