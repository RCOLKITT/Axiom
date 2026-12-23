"""Tests for false-positive memory. The model calls are mocked throughout."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.config.settings import Settings
from axiom.decisions import (
    PendingFinding,
    dispute_id,
    fingerprint,
    load_accepted,
    match_id,
    read_decisions,
    read_pending,
    record_decision,
    remember_pending,
    short_id,
)
from axiom.errors import ConfigError
from axiom.gate import Finding, GateDecision, GateRules, evaluate
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec
from axiom.verify.cross_vendor import Dispute
from axiom.verify.harness import verify_code_string
from axiom.verify.ledger import read_entries, verify_chain
from tests.test_adversarial import BUGGY_CODE, CORRECT_CODE, SPEC_TEXT, _mock_model
from tests.test_cross_vendor import TESTER, _mock_tester

TODAY = date(2026, 12, 22)
VERIFY = ["verify", "specs/clamp_percent.axiom", "--adversarial", "--no-invariants"]


@pytest.fixture
def spec() -> Spec:
    return parse_spec(SPEC_TEXT)


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    (tmp_path / "specs").mkdir()
    (tmp_path / "generated").mkdir()
    (tmp_path / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT, encoding="utf-8")
    (tmp_path / "generated" / "clamp_percent.py").write_text(BUGGY_CODE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _pending(finding_id: str = "a" * 64, rule: str = "adversarial") -> PendingFinding:
    return PendingFinding(id=finding_id, spec="clamp_percent", rule=rule, message="it broke")  # type: ignore[arg-type]


def _run(*args: str) -> Any:
    return CliRunner().invoke(cli, list(args))


def _only_pending_id(project: Path) -> str:
    pending = read_pending(project / ".axiom-cache")
    assert len(pending) == 1
    return pending[0].id


class TestFingerprint:
    def test_same_finding_has_the_same_id_whatever_the_key_order(self) -> None:
        first = fingerprint("s", "adversarial", {"a": 1, "b": 2}, "output > 0")
        second = fingerprint("s", "adversarial", {"b": 2, "a": 1}, "output > 0")

        assert first == second

    @pytest.mark.parametrize(
        "changed",
        [
            ("other", "adversarial", {"a": 1}, "output > 0"),
            ("s", "cross_vendor", {"a": 1}, "output > 0"),
            ("s", "adversarial", {"a": 2}, "output > 0"),
            ("s", "adversarial", {"a": 1}, "output >= 0"),
        ],
    )
    def test_a_different_spec_check_input_or_invariant_is_a_different_finding(
        self, changed: tuple[str, str, dict[str, Any], str]
    ) -> None:
        assert fingerprint(*changed) != fingerprint("s", "adversarial", {"a": 1}, "output > 0")

    def test_an_expected_value_written_in_another_order_is_the_same_finding(self) -> None:
        def dispute(expected: str) -> Dispute:
            return Dispute(input={"value": 1}, expected=expected, actual="0", reason="")

        same = dispute_id("s", dispute("{'a': 1, 'b': {2, 3}}"))

        assert dispute_id("s", dispute("{'b': {3, 2}, 'a': 1}")) == same
        assert dispute_id("s", dispute("{'a': 1, 'b': [2, 3]}")) != same
        assert dispute_id("s", dispute("raises ValueError")) != dispute_id(
            "s", dispute("'raises ValueError'")
        )


class TestDecisionsFile:
    def test_missing_file_means_nothing_is_accepted(self, tmp_path: Path) -> None:
        assert load_accepted(tmp_path / "decisions.jsonl") == {}

    def test_an_accepted_finding_is_in_force_until_revoked(self, tmp_path: Path) -> None:
        path = tmp_path / ".axiom" / "decisions.jsonl"

        record_decision(path, "accept", _pending(), "out of range input", "sam")
        assert list(load_accepted(path)) == ["a" * 64]

        record_decision(path, "revoke", _pending(), "it was a real bug", "sam")
        assert load_accepted(path) == {}
        assert [d.action for d in read_decisions(path)] == ["accept", "revoke"]

    def test_a_decision_needs_a_reason_and_a_name(self, tmp_path: Path) -> None:
        path = tmp_path / "decisions.jsonl"

        with pytest.raises(ConfigError, match="needs a reason"):
            record_decision(path, "accept", _pending(), "  ", "sam")
        with pytest.raises(ConfigError, match="needs a name"):
            record_decision(path, "accept", _pending(), "fine", "")
        assert not path.exists()

    def test_a_damaged_line_is_an_error_with_its_line_number(self, tmp_path: Path) -> None:
        path = tmp_path / "decisions.jsonl"
        record_decision(path, "accept", _pending(), "fine", "sam")
        with path.open("a", encoding="utf-8") as f:
            f.write('{"id": "b", "action": "accept"}\n')

        with pytest.raises(ConfigError, match=r"decisions\.jsonl:2: not a valid decision"):
            load_accepted(path)

    def test_appending_to_a_file_with_no_final_newline_keeps_both_records(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "decisions.jsonl"
        record_decision(path, "accept", _pending("a" * 64), "fine", "sam")
        path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")

        record_decision(path, "accept", _pending("b" * 64), "fine", "sam")

        assert sorted(load_accepted(path)) == ["a" * 64, "b" * 64]

    def test_an_id_prefix_must_be_long_enough_and_match_exactly_one(self) -> None:
        candidates = [_pending("abcdef" + "0" * 58), _pending("abcdef" + "1" * 58)]

        assert match_id("abcdef0", candidates) is candidates[0]
        with pytest.raises(ConfigError, match="too short"):
            match_id("abc", candidates)
        with pytest.raises(ConfigError, match="matches 2 findings"):
            match_id("abcdef", candidates)
        with pytest.raises(ConfigError, match="No finding has an id"):
            match_id("ffffff", candidates)


class TestGate:
    def _accepted(self, tmp_path: Path, finding_id: str) -> dict[str, Any]:
        path = tmp_path / "decisions.jsonl"
        record_decision(path, "accept", _pending(finding_id), "out of range input", "sam")
        return dict(load_accepted(path))

    def test_an_accepted_finding_does_not_block_and_is_reported(self, tmp_path: Path) -> None:
        finding = Finding(rule="adversarial", message="it broke", fingerprint="a" * 64)

        decision = evaluate(
            [finding], "clamp_percent", GateRules(), [], TODAY, self._accepted(tmp_path, "a" * 64)
        )

        assert decision.passed
        assert decision.accepted[0].finding == finding
        assert decision.accepted[0].reason == "out of range input"
        assert decision.accepted[0].decided_by == "sam"

    def test_other_findings_still_block(self, tmp_path: Path) -> None:
        accepted = self._accepted(tmp_path, "a" * 64)
        findings = [
            Finding(rule="adversarial", message="known", fingerprint="a" * 64),
            Finding(rule="adversarial", message="new", fingerprint="b" * 64),
            Finding(rule="examples", message="no identity"),
        ]

        decision = evaluate(findings, "clamp_percent", GateRules(), [], TODAY, accepted)

        assert [f.message for f in decision.blocking] == ["no identity", "new"]
        assert len(decision.accepted) == 1

    def test_an_accepted_finding_does_not_use_up_an_allowance(self, tmp_path: Path) -> None:
        accepted = self._accepted(tmp_path, "a" * 64)
        findings = [
            Finding(rule="adversarial", message="known", fingerprint="a" * 64),
            Finding(rule="adversarial", message="new", fingerprint="b" * 64),
        ]

        decision = evaluate(findings, "s", GateRules(max_high=1), [], TODAY, accepted)

        assert decision.passed
        assert [f.message for f in decision.tolerated] == ["new"]


class TestAdversarialFlow:
    def test_a_failing_run_offers_the_finding_and_accepting_it_passes_the_next_run(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])

        first = _run(*VERIFY)
        finding_id = _only_pending_id(project)

        assert first.exit_code != 0
        assert "If a finding below is a false positive" in first.output
        assert short_id(finding_id) in first.output

        accept = _run(
            "decisions",
            "accept",
            short_id(finding_id),
            "--reason",
            "negatives never reach it",
            "--by",
            "sam",
        )
        second = _run(*VERIFY)

        assert accept.exit_code == 0, accept.output
        assert second.exit_code == 0, second.output
        assert "1 accepted as false positive" in second.output
        assert "accepted by sam on" in second.output
        assert "negatives never reach it" in second.output
        assert "If a finding below" not in second.output
        assert read_pending(project / ".axiom-cache") == []

    def test_the_ledger_records_the_accepted_finding_and_stays_valid(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        _run("decisions", "accept", _only_pending_id(project), "--reason", "ok", "--by", "sam")
        _run(*VERIFY)

        ledger = project / ".axiom" / "ledger.jsonl"
        entries = read_entries(ledger)
        shown = _run("ledger", "show")

        assert [entry.success for entry in entries] == [False, True]
        assert entries[0].gate is None
        assert entries[1].gate is not None and entries[1].gate.accepted == 1
        assert '"accepted"' not in ledger.read_text(encoding="utf-8").splitlines()[0]
        assert "1 accepted as false positive" in shown.output
        assert verify_chain(ledger).valid is True

    def test_a_different_input_is_a_new_finding(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        _run("decisions", "accept", _only_pending_id(project), "--reason", "ok", "--by", "sam")
        _mock_model(monkeypatch, [{"value": -5}, {"value": -6}])

        result = _run(*VERIFY)

        assert result.exit_code != 0
        assert "1 accepted as false positive" in result.output
        assert "-6" in read_pending(project / ".axiom-cache")[0].message

    def test_changing_the_invariant_ends_the_decision(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        _run("decisions", "accept", _only_pending_id(project), "--reason", "ok", "--by", "sam")
        spec_file = project / "specs" / "clamp_percent.axiom"
        spec_file.write_text(
            SPEC_TEXT.replace("0 <= output <= 100", "output >= 0 and output <= 100"),
            encoding="utf-8",
        )

        result = _run(*VERIFY)

        assert result.exit_code != 0
        assert "accepted as false positive" not in result.output

    def test_revoking_makes_the_finding_fail_again(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        finding_id = _only_pending_id(project)
        _run("decisions", "accept", finding_id, "--reason", "ok", "--by", "sam")

        listed = _run("decisions", "list")
        revoke = _run(
            "decisions", "revoke", short_id(finding_id), "--reason", "real bug", "--by", "sam"
        )
        after = _run(*VERIFY)

        assert short_id(finding_id) in listed.output and "accepted by sam" in listed.output
        assert revoke.exit_code == 0, revoke.output
        assert after.exit_code != 0
        assert "No findings have been accepted." in _run("decisions", "list").output

    def test_an_accepted_finding_is_not_sent_back_to_the_generator(
        self, monkeypatch: pytest.MonkeyPatch, project: Path, spec: Spec
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        _run("decisions", "accept", _only_pending_id(project), "--reason", "ok", "--by", "sam")
        settings = Settings()
        settings.verification.adversarial = True
        settings.verification.run_invariants = False

        assert verify_code_string(spec, BUGGY_CODE, settings) == (True, [])

    def test_an_input_the_code_never_returns_from_cannot_be_accepted(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        (project / "generated" / "clamp_percent.py").write_text(
            CORRECT_CODE.replace("return", "while value == -999:\n        pass\n    return"),
            encoding="utf-8",
        )
        (project / "axiom.toml").write_text(
            "[verification]\ncall_timeout_seconds = 1\n", encoding="utf-8"
        )
        _mock_model(monkeypatch, [{"value": -999}])

        result = _run(*VERIFY)

        assert result.exit_code != 0
        assert "did not complete" in result.output
        assert "If a finding below" not in result.output
        assert read_pending(project / ".axiom-cache") == []

    def test_accepting_one_broken_invariant_leaves_another_blocking(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        second = '\n  - description: "Result is even"\n    check: "output % 2 == 0"\n'
        (project / "specs" / "clamp_percent.axiom").write_text(SPEC_TEXT + second, encoding="utf-8")
        _mock_model(monkeypatch, [{"value": -5}])

        first = _run(*VERIFY)
        pending = read_pending(project / ".axiom-cache")
        _run("decisions", "accept", pending[0].id, "--reason", "ok", "--by", "sam")
        second_run = _run(*VERIFY)

        assert "1 inputs proposed, 1 broke an invariant" in first.output
        assert ["0 <= output <= 100" in p.message for p in pending] == [True, False]
        assert second_run.exit_code != 0
        assert "1 accepted as false positive" in second_run.output
        assert "Result is even" in read_pending(project / ".axiom-cache")[0].message

    def test_a_build_that_runs_out_of_retries_still_offers_the_finding(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        from axiom.codegen import generator

        (project / "generated" / "clamp_percent.py").unlink()
        monkeypatch.setattr(generator, "call_llm", lambda **_: f"```python\n{BUGGY_CODE}\n```")
        _mock_model(monkeypatch, [{"value": -5}])
        (project / "axiom.toml").write_text(
            "[verification]\nrun_invariants = false\n", encoding="utf-8"
        )
        build = ["build", "specs/clamp_percent.axiom", "--adversarial"]

        failed = _run(*build)
        finding_id = _only_pending_id(project)
        _run("decisions", "accept", finding_id, "--reason", "ok", "--by", "sam")
        passed = _run(*build)

        assert failed.exit_code != 0
        assert short_id(finding_id) in failed.output
        assert passed.exit_code == 0, passed.output
        assert "1 accepted as false positive" in passed.output

    def test_verifying_a_directory_forgets_what_the_last_review_offered(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        _mock_model(monkeypatch, [{"value": -5}])
        _run(*VERIFY)
        assert len(read_pending(project / ".axiom-cache")) == 1
        (project / "generated" / "clamp_percent.py").write_text(CORRECT_CODE, encoding="utf-8")

        result = _run("verify", "specs")

        assert result.exit_code == 0, result.output
        assert read_pending(project / ".axiom-cache") == []

    def test_a_cache_that_cannot_be_written_does_not_change_the_outcome(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        (project / ".axiom-cache").write_text("a file where the cache folder should be")
        blocking = GateDecision(
            blocking=[Finding(rule="adversarial", message="it broke", fingerprint="a" * 64)]
        )

        assert remember_pending(project / ".axiom-cache", "clamp_percent", blocking) == []


class TestCrossVendorFlow:
    def test_a_wrong_expectation_can_be_accepted(
        self, monkeypatch: pytest.MonkeyPatch, project: Path
    ) -> None:
        (project / "generated" / "clamp_percent.py").write_text(CORRECT_CODE, encoding="utf-8")
        _mock_tester(monkeypatch, [{"input": {"value": 7}, "expected": 8}])
        verify = [
            "verify",
            "specs/clamp_percent.axiom",
            "--cross-vendor",
            "--cross-vendor-model",
            TESTER,
        ]

        first = _run(*verify)
        pending = _run("decisions", "pending")
        _run("decisions", "accept", _only_pending_id(project), "--reason", "7 is 7", "--by", "sam")
        second = _run(*verify)

        assert first.exit_code != 0
        assert "clamp_percent [cross_vendor]" in pending.output
        assert second.exit_code == 0, second.output
        assert "[medium] accepted by sam" in second.output


class TestCommands:
    def test_empty_states(self, project: Path) -> None:
        assert "No findings waiting for a decision." in _run("decisions", "pending").output
        assert "No findings have been accepted." in _run("decisions", "list").output

    def test_accept_refuses_an_unknown_id_and_writes_nothing(self, project: Path) -> None:
        result = _run("decisions", "accept", "abcdef123456", "--reason", "ok", "--by", "sam")

        assert result.exit_code != 0
        assert "No finding has an id starting with 'abcdef123456'" in result.output
        assert not (project / ".axiom" / "decisions.jsonl").exists()

    def test_accept_requires_a_reason(self, project: Path) -> None:
        result = _run("decisions", "accept", "abcdef123456")

        assert result.exit_code != 0
        assert "--reason" in result.output

    def test_a_damaged_decisions_file_fails_verification_with_the_line(self, project: Path) -> None:
        (project / ".axiom").mkdir()
        (project / ".axiom" / "decisions.jsonl").write_text("not json\n", encoding="utf-8")

        result = _run("verify", "specs/clamp_percent.axiom")

        assert result.exit_code != 0
        assert "decisions.jsonl:1: not a valid decision" in result.output

    def test_an_unreadable_pending_file_is_skipped(self, project: Path) -> None:
        directory = project / ".axiom-cache" / "findings"
        directory.mkdir(parents=True)
        (directory / "broken.json").write_text("{", encoding="utf-8")
        (directory / "ok.json").write_text(json.dumps([_pending().model_dump()]), encoding="utf-8")

        assert [item.id for item in read_pending(project / ".axiom-cache")] == ["a" * 64]
