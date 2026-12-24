"""Tests for drift detection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.config import load_settings
from axiom.drift import DriftError, Item, Status, check_drift
from axiom.spec import parse_spec_file
from axiom.verify.harness import verify_spec
from axiom.verify.ledger import record_verification
from tests.test_adversarial import BUGGY_CODE, CORRECT_CODE, SPEC_TEXT

SPEC = "specs/clamp_percent.axiom"
CODE = "generated/clamp_percent.py"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for directory in ("specs", "generated", ".axiom"):
        (tmp_path / directory).mkdir()
    (tmp_path / SPEC).write_text(SPEC_TEXT, encoding="utf-8")
    (tmp_path / CODE).write_text(CORRECT_CODE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _verify(project: Path, code_path: str = CODE) -> None:
    """Verify the spec against a code file and record it, as 'axiom verify' does."""
    settings = load_settings(project / "axiom.toml", search_parents=False)
    spec = parse_spec_file(project / SPEC)
    code = (project / code_path).read_text(encoding="utf-8")
    result = verify_spec(spec, code, settings)
    record_verification(settings.get_ledger_path(project), spec, code, result)


def _only(project: Path) -> Item:
    settings = load_settings(project / "axiom.toml", search_parents=False)
    items = check_drift(project, settings).items
    assert len(items) == 1
    return items[0]


class TestStatus:
    def test_code_never_verified_is_unverified(self, project: Path) -> None:
        item = _only(project)
        assert (item.status, item.reason) == (Status.UNVERIFIED, "never verified")

    def test_spec_and_code_that_passed_are_verified(self, project: Path) -> None:
        _verify(project)
        item = _only(project)
        assert item.status is Status.VERIFIED
        assert item.action is None and item.verified_at is not None

    def test_changed_code_is_drift(self, project: Path) -> None:
        _verify(project)
        (project / CODE).write_text(CORRECT_CODE + "\n# edited\n", encoding="utf-8")
        item = _only(project)
        assert (item.status, item.changed) == (Status.DRIFT, ["code"])
        assert "axiom verify" in (item.action or "")

    def test_changed_spec_is_drift_and_says_to_rebuild(self, project: Path) -> None:
        _verify(project)
        (project / SPEC).write_text(SPEC_TEXT.replace("100", "99"), encoding="utf-8")
        item = _only(project)
        assert (item.status, item.changed) == (Status.DRIFT, ["spec"])
        assert f"axiom build {SPEC}" in (item.action or "")

    def test_a_comment_in_the_spec_is_not_a_change(self, project: Path) -> None:
        _verify(project)
        (project / SPEC).write_text(SPEC_TEXT + "\n# a note\n", encoding="utf-8")
        assert _only(project).status is Status.VERIFIED

    def test_a_changed_constitution_is_drift(self, project: Path) -> None:
        _verify(project)
        (project / ".axiom" / "constitution.yaml").write_text(
            "generation:\n  banned_calls: [eval]\n", encoding="utf-8"
        )
        item = _only(project)
        assert (item.status, item.changed) == (Status.DRIFT, ["constitution"])

    def test_code_that_failed_its_last_verification_is_unverified(self, project: Path) -> None:
        _verify(project)
        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        _verify(project)
        item = _only(project)
        assert (item.status, item.reason) == (Status.UNVERIFIED, "failed its last verification")

    def test_code_put_back_as_it_was_verified_is_verified_again(self, project: Path) -> None:
        _verify(project)
        (project / CODE).write_text(BUGGY_CODE, encoding="utf-8")
        _verify(project)
        (project / CODE).write_text(CORRECT_CODE, encoding="utf-8")
        assert _only(project).status is Status.VERIFIED

    def test_a_run_that_checked_nothing_does_not_count_as_verified(self, project: Path) -> None:
        (project / SPEC).write_text(SPEC_TEXT.split("examples:")[0], encoding="utf-8")
        _verify(project)
        assert _only(project).status is Status.UNVERIFIED

    def test_a_spec_with_no_code_is_unimplemented(self, project: Path) -> None:
        (project / CODE).unlink()
        item = _only(project)
        assert (item.status, item.code_path) == (Status.UNIMPLEMENTED, None)

    def test_generated_code_with_no_spec_is_undocumented(self, project: Path) -> None:
        (project / SPEC).unlink()
        (project / "generated" / "__init__.py").write_text("", encoding="utf-8")
        item = _only(project)
        assert (item.status, item.code_path, item.spec) == (Status.UNDOCUMENTED, CODE, None)

    def test_a_spec_that_cannot_be_read_is_invalid(self, project: Path) -> None:
        (project / CODE).unlink()
        (project / SPEC).write_text("axiom: [", encoding="utf-8")
        assert _only(project).status is Status.INVALID

    def test_mapped_code_is_tracked_separately_from_the_generated_file(self, project: Path) -> None:
        (project / "src").mkdir()
        (project / "src" / "clamp.py").write_text(CORRECT_CODE + "\n# mine\n", encoding="utf-8")
        (project / "axiom.toml").write_text(
            f'[hook.code]\n"src/clamp.py" = "{SPEC}"\n', encoding="utf-8"
        )
        _verify(project, "src/clamp.py")
        settings = load_settings(project / "axiom.toml", search_parents=False)
        statuses = {item.code_path: item.status for item in check_drift(project, settings).items}
        assert statuses == {"src/clamp.py": Status.VERIFIED, CODE: Status.DRIFT}

    def test_a_non_python_spec_is_listed_as_not_tracked(self, project: Path) -> None:
        (project / CODE).unlink()
        text = SPEC_TEXT.replace("python:function", "typescript:function")
        assert text != SPEC_TEXT
        (project / SPEC).write_text(text, encoding="utf-8")
        settings = load_settings(project / "axiom.toml", search_parents=False)
        report = check_drift(project, settings)
        assert report.items == [] and len(report.not_tracked) == 1

    def test_an_edited_ledger_stops_the_check(self, project: Path) -> None:
        _verify(project)
        ledger = project / ".axiom" / "ledger.jsonl"
        ledger.write_text(
            ledger.read_text(encoding="utf-8").replace('"success":true', '"success":false'),
            encoding="utf-8",
        )
        settings = load_settings(project / "axiom.toml", search_parents=False)
        with pytest.raises(DriftError, match="integrity"):
            check_drift(project, settings)


class TestReviewCases:
    def test_generated_code_with_an_underscore_name_is_still_reported(self, project: Path) -> None:
        (project / SPEC).unlink()
        (project / CODE).rename(project / "generated" / "_helper.py")
        assert _only(project).code_path == "generated/_helper.py"

    def test_mapped_code_is_told_to_verify_with_its_own_path(self, project: Path) -> None:
        (project / CODE).unlink()
        (project / "src").mkdir()
        (project / "src" / "clamp.py").write_text(CORRECT_CODE, encoding="utf-8")
        (project / "axiom.toml").write_text(
            f'[hook.code]\n"src/clamp.py" = "{SPEC}"\n', encoding="utf-8"
        )
        assert f"axiom verify {SPEC} --code src/clamp.py" in (_only(project).action or "")

    def test_a_missing_mapped_file_is_reported(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            f'[hook.code]\n"src/gone.py" = "{SPEC}"\n', encoding="utf-8"
        )
        _verify(project)
        settings = load_settings(project / "axiom.toml", search_parents=False)
        statuses = {item.code_path: item.status for item in check_drift(project, settings).items}
        assert statuses == {"src/gone.py": Status.UNIMPLEMENTED, CODE: Status.VERIFIED}

    def test_code_of_specs_outside_the_chosen_directory_is_not_undocumented(
        self, project: Path
    ) -> None:
        (project / "specs" / "a").mkdir()
        (project / "specs" / "b").mkdir()
        (project / SPEC).rename(project / "specs" / "b" / "clamp_percent.axiom")
        settings = load_settings(project / "axiom.toml", search_parents=False)
        assert check_drift(project, settings, project / "specs" / "a").items == []

    def test_a_spec_that_is_not_text_or_has_no_metadata_is_invalid(self, project: Path) -> None:
        (project / CODE).unlink()
        (project / SPEC).write_bytes(b"\xff\xfe\x00bad")
        assert _only(project).status is Status.INVALID
        head, rest = SPEC_TEXT.split("metadata:", 1)
        no_metadata = head + "metadata:\n" + rest[rest.index("\nintent:") + 1 :]
        (project / SPEC).write_text(no_metadata, encoding="utf-8")
        item = _only(project)
        assert item.status is Status.INVALID
        assert "metadata must be a mapping" in item.reason

    def test_verbose_logs_stay_out_of_the_json(self, project: Path) -> None:
        import subprocess
        import sys

        done = subprocess.run(
            [sys.executable, "-m", "axiom.cli.main", "-v", "drift", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert json.loads(done.stdout)["items"][0]["status"] == "unverified"


class TestLedgerTurnedOff:
    def test_entries_already_recorded_still_count(self, project: Path) -> None:
        _verify(project)
        (project / "axiom.toml").write_text(
            "[verification]\nenable_ledger = false\n", encoding="utf-8"
        )
        settings = load_settings(project / "axiom.toml", search_parents=False)
        assert settings.verification.enable_ledger is False
        assert _only(project).status is Status.VERIFIED
        (project / CODE).write_text(CORRECT_CODE + "\n# edited\n", encoding="utf-8")
        assert _only(project).status is Status.DRIFT


class TestCommand:
    def test_everything_verified_exits_0(self, project: Path) -> None:
        _verify(project)
        result = CliRunner().invoke(cli, ["drift"])
        assert result.exit_code == 0
        assert "verified" in result.output and "nothing was run" in result.output

    def test_drift_exits_1_and_json_says_what_changed(self, project: Path) -> None:
        _verify(project)
        (project / CODE).write_text(CORRECT_CODE + "\n# edited\n", encoding="utf-8")
        result = CliRunner().invoke(cli, ["drift", "--json"])
        assert result.exit_code == 1
        report = json.loads(result.output)
        assert report["items"][0]["status"] == "drift"
        assert report["items"][0]["changed"] == ["code"]
        assert report["ledger_entries"] == 1

    def test_strict_also_fails_on_a_spec_with_no_code(self, project: Path) -> None:
        (project / CODE).unlink()
        assert CliRunner().invoke(cli, ["drift"]).exit_code == 0
        assert CliRunner().invoke(cli, ["drift", "--strict"]).exit_code == 1

    def test_an_edited_ledger_exits_2(self, project: Path) -> None:
        _verify(project)
        ledger = project / ".axiom" / "ledger.jsonl"
        ledger.write_text(
            ledger.read_text(encoding="utf-8").replace('"success":true', '"success":false'),
            encoding="utf-8",
        )
        result = CliRunner().invoke(cli, ["drift"])
        assert result.exit_code == 2
        assert "axiom ledger verify" in result.output
