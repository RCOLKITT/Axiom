"""Tests for the hash-chained verification ledger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.errors import AxiomError
from axiom.spec.models import Spec
from axiom.spec.parser import parse_spec_file
from axiom.verify.ledger import (
    GENESIS_HASH,
    read_entries,
    record_verification,
    verify_chain,
)
from axiom.verify.models import (
    CheckStatus,
    ExampleResult,
    InvariantResult,
    VerificationResult,
)

SPEC_PATH = Path(__file__).parent.parent / "specs" / "examples" / "validate_email.axiom"


@pytest.fixture
def spec() -> Spec:
    return parse_spec_file(SPEC_PATH)


def _result(success: bool = True) -> VerificationResult:
    return VerificationResult(
        spec_name="validate_email",
        success=success,
        example_results=[
            ExampleResult(name="a", status=CheckStatus.PASSED),
            ExampleResult(name="b", status=CheckStatus.PASSED if success else CheckStatus.FAILED),
            ExampleResult(name="c", status=CheckStatus.SKIPPED),
        ],
        invariant_results=[
            InvariantResult(description="i", status=CheckStatus.PASSED),
            InvariantResult(description="j", status=CheckStatus.ERROR),
        ],
    )


def _write_lines(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestRecordVerification:
    def test_first_entry_links_to_genesis(self, tmp_path: Path, spec: Spec) -> None:
        entry = record_verification(tmp_path / "ledger.jsonl", spec, "code", _result())

        assert entry.index == 0
        assert entry.prev_hash == GENESIS_HASH
        assert entry.success is True

    def test_entries_chain_to_previous(self, tmp_path: Path, spec: Spec) -> None:
        path = tmp_path / "ledger.jsonl"
        first = record_verification(path, spec, "code v1", _result())
        second = record_verification(path, spec, "code v2", _result(success=False))

        assert second.index == 1
        assert second.prev_hash == first.entry_hash
        assert second.code_hash != first.code_hash
        assert second.spec_hash == first.spec_hash
        assert read_entries(path) == [first, second]

    def test_counts_keep_unrun_checks_separate_from_passes(
        self, tmp_path: Path, spec: Spec
    ) -> None:
        entry = record_verification(tmp_path / "ledger.jsonl", spec, "code", _result())

        assert entry.examples.passed == 2
        assert entry.examples.skipped == 1
        assert entry.invariants.passed == 1
        assert entry.invariants.errored == 1

    def test_creates_parent_directory(self, tmp_path: Path, spec: Spec) -> None:
        path = tmp_path / ".axiom" / "ledger.jsonl"
        record_verification(path, spec, "code", _result())

        assert path.exists()

    def test_refuses_to_append_after_damaged_last_line(self, tmp_path: Path, spec: Spec) -> None:
        path = tmp_path / "ledger.jsonl"
        record_verification(path, spec, "code", _result())
        with open(path, "a", encoding="utf-8") as f:
            f.write("not json\n")

        with pytest.raises(AxiomError, match="last ledger entry is damaged"):
            record_verification(path, spec, "code", _result())


class TestVerifyChain:
    def _ledger(self, tmp_path: Path, spec: Spec, count: int = 3) -> Path:
        path = tmp_path / "ledger.jsonl"
        for i in range(count):
            record_verification(path, spec, f"code {i}", _result())
        return path

    def test_missing_ledger_is_valid_and_empty(self, tmp_path: Path) -> None:
        status = verify_chain(tmp_path / "ledger.jsonl")

        assert status.valid is True
        assert status.entries == 0
        assert status.head_hash == GENESIS_HASH

    def test_intact_ledger_reports_head_hash(self, tmp_path: Path, spec: Spec) -> None:
        path = self._ledger(tmp_path, spec)
        status = verify_chain(path)

        assert status.valid is True
        assert status.entries == 3
        assert status.head_hash == read_entries(path)[-1].entry_hash

    def test_detects_edited_field(self, tmp_path: Path, spec: Spec) -> None:
        path = self._ledger(tmp_path, spec)
        lines = path.read_text(encoding="utf-8").splitlines()
        edited = json.loads(lines[1])
        edited["success"] = False
        lines[1] = json.dumps(edited)
        _write_lines(path, lines)

        status = verify_chain(path)

        assert status.valid is False
        assert status.broken_at == 1
        assert status.entries == 1
        assert "do not match its recorded hash" in (status.reason or "")

    def test_detects_edit_with_recomputed_hash(self, tmp_path: Path, spec: Spec) -> None:
        """Rehashing an edited entry still breaks the link from the next entry."""
        from axiom.verify.ledger import _hash_payload

        path = self._ledger(tmp_path, spec)
        lines = path.read_text(encoding="utf-8").splitlines()
        edited = json.loads(lines[1])
        edited["success"] = False
        del edited["entry_hash"]
        edited["entry_hash"] = _hash_payload(edited)
        lines[1] = json.dumps(edited)
        _write_lines(path, lines)

        status = verify_chain(path)

        assert status.valid is False
        assert status.broken_at == 2

    def test_detects_removed_entry(self, tmp_path: Path, spec: Spec) -> None:
        path = self._ledger(tmp_path, spec)
        lines = path.read_text(encoding="utf-8").splitlines()
        _write_lines(path, [lines[0], lines[2]])

        status = verify_chain(path)

        assert status.valid is False
        assert status.broken_at == 1

    def test_detects_reordered_entries(self, tmp_path: Path, spec: Spec) -> None:
        path = self._ledger(tmp_path, spec)
        lines = path.read_text(encoding="utf-8").splitlines()
        _write_lines(path, [lines[1], lines[0], lines[2]])

        assert verify_chain(path).broken_at == 0

    def test_detects_malformed_line(self, tmp_path: Path, spec: Spec) -> None:
        path = self._ledger(tmp_path, spec)
        lines = path.read_text(encoding="utf-8").splitlines()
        _write_lines(path, [lines[0], "garbage", lines[2]])

        status = verify_chain(path)

        assert status.valid is False
        assert status.broken_at == 1

    def test_truncated_tail_is_not_detected_but_changes_head(
        self, tmp_path: Path, spec: Spec
    ) -> None:
        """Documents the limit: dropping the tail passes, but the head hash moves."""
        path = self._ledger(tmp_path, spec)
        full_head = verify_chain(path).head_hash
        lines = path.read_text(encoding="utf-8").splitlines()
        _write_lines(path, lines[:2])

        status = verify_chain(path)

        assert status.valid is True
        assert status.head_hash != full_head


class TestLedgerCli:
    def test_show_and_verify(self, tmp_path: Path, spec: Spec, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        path = tmp_path / ".axiom" / "ledger.jsonl"
        record_verification(path, spec, "code", _result())
        runner = CliRunner()

        shown = runner.invoke(cli, ["ledger", "show"])
        verified = runner.invoke(cli, ["ledger", "verify"])

        assert shown.exit_code == 0
        assert "validate_email" in shown.output
        assert "2 passed, 1 skipped" in shown.output
        assert verified.exit_code == 0
        assert "1 entry" in verified.output

    def test_verify_fails_on_tampered_ledger(self, tmp_path: Path, spec: Spec, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        path = tmp_path / ".axiom" / "ledger.jsonl"
        record_verification(path, spec, "code", _result())
        path.write_text(path.read_text(encoding="utf-8").replace("true", "false", 1))

        result = CliRunner().invoke(cli, ["ledger", "verify"])

        assert result.exit_code != 0
        assert "broken at line 1" in result.output

    def test_show_empty(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["ledger", "show"])

        assert result.exit_code == 0
        assert "No verifications recorded" in result.output
