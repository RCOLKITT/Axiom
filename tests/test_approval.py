"""Tests for spec approval."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from axiom.approval import (
    latest_approvals,
    loosened,
    record_approval,
    snapshot,
    state_for,
)
from axiom.cli.main import cli
from axiom.config import load_settings
from axiom.drift import Status, check_drift
from axiom.errors import ConfigError
from axiom.hook import handle_event
from axiom.mcp.tools import verify_function
from axiom.spec import parse_spec_file
from axiom.spec.models import Spec
from axiom.verify.ledger import read_checked
from tests.test_adversarial import BUGGY_CODE, CORRECT_CODE, SPEC_TEXT

SPEC = "specs/clamp_percent.axiom"
CODE = "generated/clamp_percent.py"
APPROVALS = ".axiom/approvals.jsonl"
REQUIRED = "[approval]\nrequired = true\n"

# The edit that turns BUGGY_CODE's failure into a pass: drop the invariant it breaks.
NO_INVARIANT = SPEC_TEXT.split("invariants:")[0]
NO_EXAMPLE = SPEC_TEXT.replace(
    "  - name: above\n    input:\n      value: 150\n    expected_output: 100\n", ""
)
MORE = SPEC_TEXT.replace(
    "invariants:",
    "  - name: below\n    input:\n      value: -5\n    expected_output: 0\n\ninvariants:",
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for directory in ("specs", "generated", ".axiom"):
        (tmp_path / directory).mkdir()
    (tmp_path / SPEC).write_text(SPEC_TEXT, encoding="utf-8")
    (tmp_path / CODE).write_text(CORRECT_CODE, encoding="utf-8")
    (tmp_path / "axiom.toml").write_text(REQUIRED, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    # These tests run inside a coding agent's shell; the command must see a person's.
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("AXIOM_AGENT", raising=False)
    return tmp_path


def _spec(project: Path) -> Spec:
    return parse_spec_file(project / SPEC)


def _approve(project: Path) -> None:
    record_approval(project / APPROVALS, _spec(project), "agreed", "ada")


def _status(project: Path) -> Status:
    settings = load_settings(project / "axiom.toml", search_parents=False)
    items = check_drift(project, settings).items
    assert len(items) == 1
    return items[0].status


def _run(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(cli, list(args))
    return result.exit_code, result.output


class TestLoosened:
    def _compare(self, project: Path, new_text: str) -> list[str]:
        old = snapshot(_spec(project))
        (project / SPEC).write_text(new_text, encoding="utf-8")
        return loosened(old, snapshot(_spec(project)))

    def test_a_removed_invariant_is_named(self, project: Path) -> None:
        assert self._compare(project, NO_INVARIANT) == [
            "invariant 'Result is within 0..100' was removed"
        ]

    def test_a_removed_example_is_named(self, project: Path) -> None:
        assert self._compare(project, NO_EXAMPLE) == ["example 'above' was removed"]

    def test_a_changed_expected_output_is_named(self, project: Path) -> None:
        lines = self._compare(
            project, SPEC_TEXT.replace("expected_output: 100", "expected_output: 150")
        )
        assert lines == ["example 'above' now has a different input or expected output"]

    def test_a_changed_check_is_named(self, project: Path) -> None:
        lines = self._compare(project, SPEC_TEXT.replace("0 <= output <= 100", "output <= 1000"))
        assert lines == ["invariant 'Result is within 0..100' has a different check"]

    def test_a_check_that_was_dropped_is_named(self, project: Path) -> None:
        lines = self._compare(project, SPEC_TEXT.replace('    check: "0 <= output <= 100"\n', ""))
        assert lines == ["invariant 'Result is within 0..100' no longer has a check"]

    def test_adding_checks_loosens_nothing(self, project: Path) -> None:
        assert self._compare(project, MORE) == []

    def test_renaming_and_rewording_loosen_nothing(self, project: Path) -> None:
        renamed = SPEC_TEXT.replace("name: above", "name: over the top").replace(
            "Result is within 0..100", "Stays in range"
        )
        assert self._compare(project, renamed) == []

    def test_one_of_two_invariants_with_the_same_description_is_missed_by_neither(
        self, project: Path
    ) -> None:
        twice = SPEC_TEXT + '  - description: "Result is within 0..100"\n    check: "output >= 0"\n'
        (project / SPEC).write_text(twice, encoding="utf-8")
        assert self._compare(project, SPEC_TEXT) == [
            "invariant 'Result is within 0..100' was removed"
        ]

    def test_one_of_two_examples_with_the_same_name_is_missed_by_neither(
        self, project: Path
    ) -> None:
        twice = SPEC_TEXT.replace(
            "invariants:",
            "  - name: above\n    input:\n      value: 900\n    expected_output: 100\n\ninvariants:",
        )
        (project / SPEC).write_text(twice, encoding="utf-8")
        assert self._compare(project, SPEC_TEXT) == ["example 'above' was removed"]


class TestState:
    def test_a_spec_nobody_approved_is_not_approved(self, project: Path) -> None:
        state = state_for(_spec(project), project / APPROVALS)
        assert not state.approved and "no version" in state.reason

    def test_the_approved_version_is_approved(self, project: Path) -> None:
        _approve(project)
        state = state_for(_spec(project), project / APPROVALS)
        assert state.approved and "ada" in state.reason

    def test_a_comment_or_reformat_keeps_the_approval(self, project: Path) -> None:
        _approve(project)
        (project / SPEC).write_text("# a note\n" + SPEC_TEXT, encoding="utf-8")
        assert state_for(_spec(project), project / APPROVALS).approved

    def test_a_change_withdraws_it_and_names_what_was_loosened(self, project: Path) -> None:
        _approve(project)
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        state = state_for(_spec(project), project / APPROVALS)
        assert not state.approved
        assert state.loosened == ["invariant 'Result is within 0..100' was removed"]

    def test_going_back_to_an_older_approved_version_needs_approving_again(
        self, project: Path
    ) -> None:
        _approve(project)
        (project / SPEC).write_text(MORE, encoding="utf-8")
        _approve(project)
        (project / SPEC).write_text(SPEC_TEXT, encoding="utf-8")
        state = state_for(_spec(project), project / APPROVALS)
        assert not state.approved and state.loosened == ["example 'below' was removed"]

    def test_an_approval_records_what_it_loosened_and_what_it_replaced(self, project: Path) -> None:
        _approve(project)
        first = latest_approvals(project / APPROVALS)["clamp_percent"]
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        second = record_approval(project / APPROVALS, _spec(project), "range dropped", "ada")
        assert second.previous_hash == first.spec_hash
        assert second.loosened == ["invariant 'Result is within 0..100' was removed"]

    def test_a_reason_and_a_name_are_required(self, project: Path) -> None:
        with pytest.raises(ConfigError, match="reason"):
            record_approval(project / APPROVALS, _spec(project), " ", "ada")
        with pytest.raises(ConfigError, match="name"):
            record_approval(project / APPROVALS, _spec(project), "agreed", "")

    def test_a_damaged_file_is_reported_with_its_line(self, project: Path) -> None:
        (project / APPROVALS).write_text("{not json\n", encoding="utf-8")
        with pytest.raises(ConfigError, match=r"approvals\.jsonl:1"):
            latest_approvals(project / APPROVALS)


class TestTheHoleItCloses:
    """Failing code must not become verified by deleting the check it fails."""

    def test_deleting_the_failing_invariant_does_not_produce_verified(self, project: Path) -> None:
        _approve(project)
        assert _run("verify", SPEC)[0] == 0
        assert _status(project) is Status.VERIFIED

        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        assert _run("verify", SPEC)[0] != 0

        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        code, output = _run("verify", SPEC)
        assert code != 0
        assert "Spec not approved" in output
        assert "invariant 'Result is within 0..100' was removed" in output
        assert _status(project) is Status.UNAPPROVED

        _, entries = read_checked(project / ".axiom" / "ledger.jsonl")
        assert [e.spec_approved for e in entries] == [True, True, False]

    def test_without_the_setting_nothing_changes(self, project: Path) -> None:
        (project / "axiom.toml").write_text("", encoding="utf-8")
        assert _run("verify", SPEC)[0] == 0
        assert _status(project) is Status.VERIFIED
        _, entries = read_checked(project / ".axiom" / "ledger.jsonl")
        assert entries[0].spec_approved is None

    def test_verifying_a_directory_does_not_count_an_unapproved_pass(self, project: Path) -> None:
        code, output = _run("verify", "specs")
        assert code != 0
        assert "0/1 specs passed" in output and "spec not approved" in output

    def test_verifying_a_directory_names_what_was_loosened_and_agrees_with_itself(
        self, project: Path
    ) -> None:
        _approve(project)
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        code, output = _run("verify", "specs")
        assert code != 0
        assert "loosened: invariant 'Result is within 0..100' was removed" in output
        assert "Verification Summary: 0/1 specs passed" in output
        assert "1/1 specs passed" not in output

    def test_the_ledger_shows_an_unapproved_pass_as_not_a_verified_result(
        self, project: Path
    ) -> None:
        _run("verify", SPEC)
        output = _run("ledger", "show")[1]
        assert "not approved when this was recorded" in output and "✓" not in output

    def test_approving_after_the_checks_passed_makes_the_pair_verified(self, project: Path) -> None:
        _run("verify", SPEC)
        assert _status(project) is Status.UNAPPROVED
        _approve(project)
        assert _status(project) is Status.VERIFIED

    def test_drift_lists_what_was_loosened_and_fails(self, project: Path) -> None:
        _approve(project)
        _run("verify", SPEC)
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        code, output = _run("drift", "--json")
        report = json.loads(output)
        assert code == 1
        assert report["items"][0]["status"] == "unapproved"
        assert report["items"][0]["loosened"] == ["invariant 'Result is within 0..100' was removed"]

    def test_the_mcp_check_says_a_pass_is_not_a_verified_result(self, project: Path) -> None:
        report = verify_function(project, {"spec_path": SPEC})
        assert report["outcome"] == "passed" and report["spec_approved"] is False
        _approve(project)
        assert verify_function(project, {"spec_path": SPEC})["spec_approved"] is True


class TestCommand:
    def test_approve_records_and_verify_then_passes(self, project: Path) -> None:
        assert _run("verify", SPEC)[0] != 0
        code, output = _run("approve", SPEC, "--reason", "agreed", "--by", "ada", "--yes")
        assert code == 0 and "Approved clamp_percent" in output
        assert _run("verify", SPEC)[0] == 0

    def test_it_asks_before_recording_and_shows_what_is_loosened(self, project: Path) -> None:
        _approve(project)
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        result = CliRunner().invoke(cli, ["approve", SPEC, "--reason", "x"], input="n\n")
        assert "invariant 'Result is within 0..100' was removed" in result.output
        assert "Not approved." in result.output
        assert not state_for(_spec(project), project / APPROVALS).approved

    def test_a_coding_agent_is_refused(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CLAUDECODE", "1")
        code, output = _run("approve", SPEC, "--reason", "agreed", "--yes")
        assert code != 0 and "a person's decision" in output
        assert not (project / APPROVALS).exists()

    def test_an_agent_marker_that_is_set_but_empty_still_refuses(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AXIOM_AGENT", "")
        code, output = _run("approve", SPEC, "--reason", "agreed", "--yes")
        assert code != 0 and "AXIOM_AGENT" in output

    def test_from_a_subdirectory_the_projects_own_file_is_used(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(project / "specs")
        code, _ = _run("approve", "clamp_percent.axiom", "--reason", "agreed", "--yes")
        assert code == 0
        assert (project / APPROVALS).exists()
        assert not (project / "specs" / ".axiom").exists()
        assert "approved by" in _run("approve", "--status", "clamp_percent.axiom")[1]

    def test_status_lists_each_spec(self, project: Path) -> None:
        code, output = _run("approve", "--status")
        assert code == 0 and f"{SPEC}: no version of this spec has been approved" in output
        _approve(project)
        assert "approved by ada" in _run("approve", "--status")[1]

    def test_a_reason_is_required(self, project: Path) -> None:
        code, output = _run("approve", SPEC, "--yes")
        assert code != 0 and "--reason" in output


class TestHook:
    def _event(self, event: str, tool: str, **tool_input: str) -> str:
        return json.dumps({"hook_event_name": event, "tool_name": tool, "tool_input": tool_input})

    def test_an_agent_may_not_write_the_approvals_file(self, project: Path) -> None:
        event = self._event("PreToolUse", "Write", file_path=APPROVALS, content="{}")
        output = json.loads(handle_event(project, event).stdout)["hookSpecificOutput"]
        assert output["permissionDecision"] == "deny"
        assert "axiom approve" in output["permissionDecisionReason"]

    def test_a_spec_edit_that_loosens_checks_is_handed_back(self, project: Path) -> None:
        _approve(project)
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        response = handle_event(project, self._event("PostToolUse", "Edit", file_path=SPEC))
        assert response.exit_code == 2
        assert "invariant 'Result is within 0..100' was removed" in response.stderr
        assert "do not run it yourself" in response.stderr

    def test_a_spec_edit_that_only_adds_is_noted_as_unapproved(self, project: Path) -> None:
        _approve(project)
        (project / SPEC).write_text(MORE, encoding="utf-8")
        response = handle_event(project, self._event("PostToolUse", "Edit", file_path=SPEC))
        assert response.exit_code == 0
        assert "is not approved" in response.stdout

    def test_the_hook_says_nothing_about_approval_when_it_is_not_required(
        self, project: Path
    ) -> None:
        (project / "axiom.toml").write_text("", encoding="utf-8")
        (project / SPEC).write_text(NO_INVARIANT, encoding="utf-8")
        response = handle_event(project, self._event("PostToolUse", "Edit", file_path=SPEC))
        assert "approved" not in response.stdout + response.stderr
