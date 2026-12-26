"""Tests for the `axiom new` command."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from axiom.cli.main import cli
from axiom.spec.parser import parse_spec_file


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


class TestNew:
    def test_a_name_alone_uses_the_function_template(self, workdir: Path) -> None:
        result = CliRunner().invoke(cli, ["new", "validate_email"])

        assert result.exit_code == 0, result.output
        spec = parse_spec_file(workdir / "specs" / "validate_email.axiom")
        assert spec.metadata.target == "python:function"

    def test_a_template_can_be_named_first(self, workdir: Path) -> None:
        result = CliRunner().invoke(cli, ["new", "fastapi", "create_user"])

        assert result.exit_code == 0, result.output
        spec = parse_spec_file(workdir / "specs" / "create_user.axiom")
        assert spec.metadata.target == "python:fastapi"

    def test_an_unknown_template_is_refused(self, workdir: Path) -> None:
        result = CliRunner().invoke(cli, ["new", "widget", "thing"])

        assert result.exit_code != 0
        assert "Unknown template 'widget'" in result.output
        assert not (workdir / "specs").exists()

    def test_an_existing_spec_is_kept_without_force(self, workdir: Path) -> None:
        CliRunner().invoke(cli, ["new", "greet"])
        path = workdir / "specs" / "greet.axiom"
        path.write_text("mine")

        result = CliRunner().invoke(cli, ["new", "greet"])

        assert result.exit_code != 0
        assert path.read_text() == "mine"
