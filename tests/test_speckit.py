"""Tests for the Spec Kit adapter."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.config import Settings, load_settings
from axiom.drift import Status, check_drift
from axiom.hook import specs_for_code
from axiom.spec import parse_spec_file
from axiom.speckit import (
    SpecKitError,
    apply_import,
    plan_import,
    project_status,
    read_project,
)
from axiom.speckit.importer import ImportPlan, add_mappings
from axiom.speckit.reader import parse_principles, parse_spec, parse_tasks
from axiom.verify.harness import verify_spec
from axiom.verify.ledger import record_verification

FIXTURE = Path(__file__).parent / "fixtures" / "speckit" / "project"
FEATURE = "001-discount-codes"
DRAFTS = f"specs/{FEATURE}/axiom"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _settings(project: Path) -> Settings:
    return load_settings(project / "axiom.toml", search_parents=False)


def _plan(project: Path, feature: str | None = None) -> ImportPlan:
    return plan_import(project, _settings(project), read_project(project), feature)


def _import(project: Path) -> ImportPlan:
    plan = _plan(project)
    apply_import(project, _settings(project), plan)
    return plan


def _verify(project: Path, name: str, code_path: str) -> None:
    """Verify a draft against its code and record it, as 'axiom verify --code' does."""
    settings = _settings(project)
    spec = parse_spec_file(project / DRAFTS / f"{name}.axiom")
    code = (project / code_path).read_text(encoding="utf-8")
    result = verify_spec(spec, code, settings)
    record_verification(settings.get_ledger_path(project), spec, code, result)


class TestReader:
    def test_reads_title_stories_and_priorities(self, project: Path) -> None:
        feature = read_project(project).features[0]
        assert (feature.name, feature.title) == (FEATURE, "Discount Codes")
        assert [(s.id, s.title, s.priority) for s in feature.stories] == [
            ("US1", "Apply a discount code", "P1"),
            ("US2", "Show the saving", "P2"),
        ]

    def test_scenarios_are_numbered_within_their_story(self, project: Path) -> None:
        scenarios = read_project(project).features[0].scenarios()
        assert [s.id for s in scenarios] == ["US1.1", "US1.2", "US2.1"]
        assert scenarios[0].text == (
            "Given a basket totalling 80.00, When a 25 percent code is applied, "
            "Then the total is 60.00"
        )

    def test_template_comments_are_not_read_as_content(self, project: Path) -> None:
        texts = [s.text for s in read_project(project).features[0].scenarios()]
        assert not any("comment" in text for text in texts)

    def test_requirements_criteria_and_open_questions(self, project: Path) -> None:
        feature = read_project(project).features[0]
        assert [r.id for r in feature.requirements] == ["FR-001", "FR-002", "FR-003"]
        assert [r.unclear for r in feature.requirements] == [False, False, True]
        assert [c.id for c in feature.criteria] == ["SC-001"]

    def test_tasks_carry_state_story_and_files(self, project: Path) -> None:
        tasks = {task.id: task for task in read_project(project).features[0].tasks}
        assert tasks["T001"].story is None and tasks["T001"].python_files == []
        assert tasks["T003"].done and tasks["T003"].story == "US1"
        assert tasks["T003"].python_files == ["src/pricing/discount.py"]
        assert not tasks["T004"].done
        assert tasks["T005"].python_files == ["src/pricing/summary.py"]

    def test_only_core_principles_are_listed(self, project: Path) -> None:
        assert read_project(project).principles == [
            "I. Library-First",
            "II. Test-First (NON-NEGOTIABLE)",
        ]

    def test_a_feature_without_tasks_is_still_read(self, project: Path) -> None:
        gift = read_project(project).features[1]
        assert (gift.name, gift.has_tasks, gift.tasks) == ("002-gift-cards", False, [])

    def test_a_directory_without_features_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SpecKitError, match="expected specs/<feature>/spec.md"):
            read_project(tmp_path)

    def test_a_numbered_line_outside_a_story_is_not_a_scenario(self) -> None:
        _, stories, _, _ = parse_spec("## Notes\n\n1. Given this, nothing follows\n")
        assert stories == []

    def test_a_task_line_without_an_id_is_ignored(self) -> None:
        assert parse_tasks("- [ ] write the thing in src/a.py\n") == []

    def test_a_constitution_without_the_section_has_no_principles(self) -> None:
        assert parse_principles("# C\n\n## Governance\n\n### Rule\n") == []


class TestPlan:
    def test_drafts_one_spec_per_public_function(self, project: Path) -> None:
        plan = _plan(project)
        assert [(d.function, d.code_path) for d in plan.drafts] == [
            ("apply_discount", "src/pricing/discount.py"),
            ("saving", "src/pricing/summary.py"),
            ("saving_line", "src/pricing/summary.py"),
            ("untyped", "src/pricing/summary.py"),
        ]

    def test_planning_writes_nothing(self, project: Path) -> None:
        _plan(project)
        assert not (project / DRAFTS).exists() and not (project / "axiom.toml").exists()

    def test_examples_come_from_doctests_only(self, project: Path) -> None:
        drafts = {d.function: d for d in _plan(project).drafts}
        assert drafts["apply_discount"].examples == 1
        assert drafts["saving"].examples == 0
        assert "TODO: Replace" not in drafts["saving"].content
        assert "TODO: Add invariant" not in drafts["untyped"].content

    def test_a_draft_is_tagged_with_its_feature_and_stories(self, project: Path) -> None:
        drafts = {d.function: d for d in _plan(project).drafts}
        assert drafts["apply_discount"].stories == ["US1"]
        assert "speckit:US2" in drafts["saving"].content
        assert f"speckit:{FEATURE}" in drafts["saving"].content

    def test_a_storys_scenarios_go_into_the_intent_as_text(self, project: Path) -> None:
        drafts = {d.function: d for d in _plan(project).drafts}
        assert "US1.2: Given a basket" in drafts["apply_discount"].content
        assert "US2.1" not in drafts["apply_discount"].content
        assert "They are prose" in drafts["apply_discount"].content

    def test_one_file_with_several_functions_maps_to_several_specs(self, project: Path) -> None:
        plan = _plan(project)
        assert plan.mappings["src/pricing/discount.py"] == [f"{DRAFTS}/apply_discount.axiom"]
        assert len(plan.mappings["src/pricing/summary.py"]) == 3

    def test_what_was_not_converted_is_named(self, project: Path) -> None:
        text = "\n".join(_plan(project).not_converted)
        assert "src/pricing/lookup.py" in text
        assert "class(es) Basket" in text
        assert "3 acceptance scenario(s) (US1.1, US1.2, US2.1)" in text
        assert "3 requirement(s) (FR-001, FR-002, FR-003)" in text
        assert "002-gift-cards: no tasks.md" in text
        assert "2 principle(s)" in text

    def test_test_files_and_private_functions_get_no_spec(self, project: Path) -> None:
        (project / "tests/unit").mkdir(parents=True)
        (project / "tests/unit/test_discount.py").write_text("def test_it() -> None: ...\n")
        names = [d.function for d in _plan(project).drafts]
        assert "test_it" not in names and "_round" not in names

    def test_a_file_outside_the_project_is_ignored(self, project: Path) -> None:
        tasks = project / f"specs/{FEATURE}/tasks.md"
        tasks.write_text(tasks.read_text() + "- [x] T009 [US1] Edit ../outside.py\n")
        (project.parent / "outside.py").write_text("def leak() -> int:\n    return 1\n")
        assert "leak" not in [d.function for d in _plan(project).drafts]

    def test_a_file_that_is_not_python_is_reported(self, project: Path) -> None:
        (project / "src/pricing/discount.py").write_text("def broken(:\n")
        plan = _plan(project)
        assert "apply_discount" not in [d.function for d in plan.drafts]
        assert any("cannot be read as Python" in line for line in plan.not_converted)

    def test_a_name_already_used_by_a_spec_is_not_drafted(self, project: Path) -> None:
        _import(project)
        other = project / "specs/saving.axiom"
        shutil.move(project / DRAFTS / "saving.axiom", other)
        plan = _plan(project)
        assert "saving" not in [d.function for d in plan.drafts]
        assert any("exists at specs/saving.axiom" in line for line in plan.not_converted)

    def test_one_feature_can_be_chosen(self, project: Path) -> None:
        plan = _plan(project, "002-gift-cards")
        assert plan.drafts == []
        assert not any("principle" in line for line in plan.not_converted)

    def test_an_unknown_feature_is_refused(self, project: Path) -> None:
        with pytest.raises(SpecKitError, match="The project has: 001-discount-codes"):
            _plan(project, "009-nope")


class TestApply:
    def test_drafts_are_valid_specs(self, project: Path) -> None:
        plan = _import(project)
        for draft in plan.drafts:
            spec = parse_spec_file(project / draft.spec_path)
            assert spec.metadata.name == draft.function

    def test_mappings_are_written_and_load(self, project: Path) -> None:
        _import(project)
        pairs = _settings(project).hook.pairs()
        assert ("src/pricing/discount.py", f"{DRAFTS}/apply_discount.axiom") in pairs
        assert len([code for code, _ in pairs if code == "src/pricing/summary.py"]) == 3

    def test_the_rest_of_axiom_toml_is_kept(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            '# mine\n[project]\nname = "shop"\n\n[hook.code]\n"src/a.py" = "specs/a.axiom"\n'
            "\n[approval]\nrequired = true\n"
        )
        _import(project)
        text = (project / "axiom.toml").read_text()
        settings = _settings(project)
        assert text.startswith("# mine\n") and settings.approval.required
        assert settings.hook.code["src/a.py"] == "specs/a.axiom"
        assert "src/pricing/discount.py" in settings.hook.code

    def test_a_second_import_changes_nothing(self, project: Path) -> None:
        _import(project)
        (project / DRAFTS / "saving.axiom").write_text(
            (project / DRAFTS / "saving.axiom").read_text() + "# edited by a person\n"
        )
        config = (project / "axiom.toml").read_text()
        plan = _import(project)
        assert plan.drafts == [] and len(plan.existing) == 4 and plan.mappings == {}
        assert (project / "axiom.toml").read_text() == config
        assert "# edited by a person" in (project / DRAFTS / "saving.axiom").read_text()

    def test_a_new_function_in_a_mapped_file_is_drafted_and_flagged(self, project: Path) -> None:
        _import(project)
        code = project / "src/pricing/discount.py"
        code.write_text(
            code.read_text() + "\n\ndef half(total: float) -> float:\n    return total / 2\n"
        )
        plan = _plan(project)
        assert [d.function for d in plan.drafts] == ["half"]
        assert plan.mappings == {}
        assert any("Add specs/001-discount-codes/axiom/half.axiom" in n for n in plan.not_converted)

    def test_a_config_that_cannot_take_the_lines_is_put_back(self, tmp_path: Path) -> None:
        config = tmp_path / "axiom.toml"
        config.write_text('[hook]\ncode = "not a table"\n[hook.code]\n')
        before = config.read_text()
        with pytest.raises(SpecKitError, match="left unchanged"):
            add_mappings(config, {"src/a.py": ["specs/a.axiom"]})
        assert config.read_text() == before

    def test_a_config_that_did_not_exist_is_not_left_behind_on_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from axiom.errors import ConfigError
        from axiom.speckit import importer

        def refuse(*_: object, **__: object) -> Settings:
            raise ConfigError("no", config_file="axiom.toml")

        monkeypatch.setattr(importer, "load_settings", refuse)
        with pytest.raises(SpecKitError):
            add_mappings(tmp_path / "axiom.toml", {"src/a.py": ["specs/a.axiom"]})
        assert not (tmp_path / "axiom.toml").exists()


class TestSeveralSpecsPerFile:
    def test_the_hook_finds_every_spec_of_a_file(self, project: Path) -> None:
        _import(project)
        found = specs_for_code(project, _settings(project), project / "src/pricing/summary.py")
        assert sorted(path.name for path in found) == [
            "saving.axiom",
            "saving_line.axiom",
            "untyped.axiom",
        ]

    def test_drift_judges_each_spec_of_a_file(self, project: Path) -> None:
        _import(project)
        _verify(project, "saving", "src/pricing/summary.py")
        items = {i.spec: i.status for i in check_drift(project, _settings(project)).items}
        assert items["saving"] is Status.VERIFIED
        assert items["saving_line"] is Status.UNVERIFIED

    def test_a_single_spec_mapping_still_reads_as_one_pair(self) -> None:
        from axiom.config.settings import HookSettings

        hook = HookSettings(code={"a.py": "a.axiom", "b.py": ["b1.axiom", "b2.axiom"]})
        assert hook.pairs() == [("a.py", "a.axiom"), ("b.py", "b1.axiom"), ("b.py", "b2.axiom")]


class TestStatus:
    def test_before_import_no_feature_has_a_spec(self, project: Path) -> None:
        statuses = project_status(project, _settings(project), read_project(project))
        assert [(s.name, s.specs, s.verified) for s in statuses] == [
            (FEATURE, [], False),
            ("002-gift-cards", [], False),
        ]

    def test_counts_come_from_the_spec_kit_files(self, project: Path) -> None:
        status = project_status(project, _settings(project), read_project(project))[0]
        assert (status.stories, status.scenarios, status.requirements, status.unclear) == (
            2,
            3,
            3,
            1,
        )
        assert (status.tasks_done, status.tasks) == (5, 6)

    def test_imported_drafts_start_unverified(self, project: Path) -> None:
        _import(project)
        status = project_status(project, _settings(project), read_project(project))[0]
        assert {spec.status for spec in status.specs} == {"unverified"}
        assert status.stories_without_spec == []

    def test_a_feature_is_verified_when_every_spec_is(self, project: Path) -> None:
        _import(project)
        (project / DRAFTS / "untyped.axiom").unlink()
        for name, code in (
            ("apply_discount", "src/pricing/discount.py"),
            ("saving", "src/pricing/summary.py"),
        ):
            _verify(project, name, code)
        first = project_status(project, _settings(project), read_project(project))[0]
        assert not first.verified
        _verify(project, "saving_line", "src/pricing/summary.py")
        first = project_status(project, _settings(project), read_project(project))[0]
        assert first.verified
        by_name = {Path(spec.spec_path).stem: spec for spec in first.specs}
        assert (by_name["apply_discount"].examples, by_name["apply_discount"].checks) == (1, 2)
        assert by_name["saving"].examples == 0

    def test_a_draft_that_checks_nothing_does_not_become_verified(self, project: Path) -> None:
        _import(project)
        _verify(project, "untyped", "src/pricing/summary.py")
        status = project_status(project, _settings(project), read_project(project))[0]
        by_name = {Path(spec.spec_path).stem: spec for spec in status.specs}
        assert by_name["untyped"].status == "unverified"

    def test_a_story_with_no_tagged_spec_is_named(self, project: Path) -> None:
        _import(project)
        for name in ("saving", "saving_line", "untyped"):
            (project / DRAFTS / f"{name}.axiom").unlink()
        status = project_status(project, _settings(project), read_project(project))[0]
        assert status.stories_without_spec == ["US2"]


class TestCommands:
    def test_dry_run_writes_nothing(self, project: Path) -> None:
        result = CliRunner().invoke(cli, ["speckit", "import", "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Would draft 4 spec(s); would map 2 code file(s)" in result.output
        assert not (project / "axiom.toml").exists()

    def test_import_reports_drafts_and_leftovers(self, project: Path) -> None:
        result = CliRunner().invoke(cli, ["speckit", "import"])
        assert result.exit_code == 0, result.output
        assert f"+ {DRAFTS}/apply_discount.axiom" in result.output
        assert "Not converted:" in result.output
        assert f"axiom verify {DRAFTS}/apply_discount.axiom --code src/pricing/discount.py" in (
            result.output
        )
        assert (project / DRAFTS / "saving_line.axiom").is_file()

    def test_import_as_json(self, project: Path) -> None:
        result = CliRunner().invoke(cli, ["speckit", "import", "--json"])
        report = json.loads(result.output)
        assert len(report["written"]) == 4 and "content" not in report["drafts"][0]

    def test_import_takes_a_directory(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(project.parent)
        result = CliRunner().invoke(cli, ["speckit", "import", str(project)])
        assert result.exit_code == 0, result.output
        assert (project / "axiom.toml").is_file()

    def test_lint_accepts_the_drafts(self, project: Path) -> None:
        CliRunner().invoke(cli, ["speckit", "import"])
        result = CliRunner().invoke(cli, ["lint", DRAFTS])
        assert result.exit_code == 0, result.output

    def test_status_fails_until_every_feature_is_verified(self, project: Path) -> None:
        CliRunner().invoke(cli, ["speckit", "import"])
        result = CliRunner().invoke(cli, ["speckit", "status"])
        assert result.exit_code == 1
        assert "0 of 2 feature(s) verified" in result.output
        assert "No example yet, so no scenario is checked." in result.output
        assert "no Axiom spec. Run 'axiom speckit import'." in result.output

    def test_status_as_json(self, project: Path) -> None:
        result = CliRunner().invoke(cli, ["speckit", "status", "--json"])
        report = json.loads(result.output)
        assert [feature["name"] for feature in report] == [FEATURE, "002-gift-cards"]

    def test_status_passes_when_all_features_are_verified(self, project: Path) -> None:
        shutil.rmtree(project / "specs/002-gift-cards")
        _import(project)
        for name in ("saving", "saving_line", "untyped"):
            (project / DRAFTS / f"{name}.axiom").unlink()
        _verify(project, "apply_discount", "src/pricing/discount.py")
        result = CliRunner().invoke(cli, ["speckit", "status"])
        assert result.exit_code == 0, result.output
        assert "no Axiom spec is tagged with: US2" in result.output

    def test_outside_a_spec_kit_project_the_commands_say_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        for command in ("import", "status"):
            result = CliRunner().invoke(cli, ["speckit", command])
            assert result.exit_code == 1
            assert "No Spec Kit feature found" in result.output
