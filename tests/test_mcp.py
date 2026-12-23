"""Tests for the MCP server and its tools."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from axiom.mcp.server import PROTOCOL_VERSIONS, handle_message, serve
from axiom.mcp.tools import TOOLS
from tests.test_adversarial import BUGGY_CODE, CORRECT_CODE, SPEC_TEXT

SPEC_PATH = "specs/clamp_percent.axiom"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "specs").mkdir()
    (tmp_path / "generated").mkdir()
    (tmp_path / SPEC_PATH).write_text(SPEC_TEXT, encoding="utf-8")
    (tmp_path / "generated" / "clamp_percent.py").write_text(CORRECT_CODE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _request(method: str, params: dict[str, Any] | None = None, request_id: int = 1) -> dict:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _call(root: Path, tool: str, **arguments: Any) -> tuple[bool, Any]:
    """Call a tool and return (is_error, decoded payload or error text)."""
    response = handle_message(root, _request("tools/call", {"name": tool, "arguments": arguments}))
    assert response is not None
    result = response["result"]
    text = result["content"][0]["text"]
    return result["isError"], text if result["isError"] else json.loads(text)


class TestProtocol:
    def test_initialize_offers_tools_and_echoes_a_known_version(self, tmp_path: Path) -> None:
        response = handle_message(
            tmp_path, _request("initialize", {"protocolVersion": PROTOCOL_VERSIONS[-1]})
        )

        assert response is not None
        assert response["result"]["protocolVersion"] == PROTOCOL_VERSIONS[-1]
        assert response["result"]["capabilities"] == {"tools": {}}
        assert response["result"]["serverInfo"]["name"] == "axiom"

    def test_an_unknown_version_gets_the_newest_one(self, tmp_path: Path) -> None:
        response = handle_message(tmp_path, _request("initialize", {"protocolVersion": "1999"}))

        assert response is not None
        assert response["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]

    def test_a_notification_gets_no_response(self, tmp_path: Path) -> None:
        message = {"jsonrpc": "2.0", "method": "notifications/initialized"}

        assert handle_message(tmp_path, message) is None

    def test_every_tool_is_listed_with_a_schema(self, tmp_path: Path) -> None:
        response = handle_message(tmp_path, _request("tools/list"))

        assert response is not None
        tools = response["result"]["tools"]
        assert [tool["name"] for tool in tools] == list(TOOLS)
        assert all(tool["inputSchema"]["type"] == "object" for tool in tools)
        assert all(tool["description"] for tool in tools)

    @pytest.mark.parametrize(
        ("message", "code"),
        [
            (_request("no/such/method"), -32601),
            (_request("tools/call", {"name": "no_such_tool"}), -32602),
            (_request("tools/call", {"name": []}), -32602),
            ({"jsonrpc": "2.0", "id": 1}, -32600),
            ([1, 2], -32600),
        ],
    )
    def test_bad_requests_get_a_protocol_error(
        self, tmp_path: Path, message: Any, code: int
    ) -> None:
        response = handle_message(tmp_path, message)

        assert response is not None
        assert response["error"]["code"] == code

    def test_serve_answers_line_by_line_and_survives_bad_json(self, tmp_path: Path) -> None:
        lines = [
            json.dumps(_request("ping", request_id=1)),
            "{not json",
            "",
            json.dumps(_request("ping", request_id=2)),
        ]
        writer = io.StringIO()

        serve(tmp_path, io.StringIO("\n".join(lines) + "\n"), writer)

        responses = [json.loads(line) for line in writer.getvalue().splitlines()]
        assert [r.get("id") for r in responses] == [1, None, 2]
        assert responses[1]["error"]["code"] == -32700


class TestVerifyFunction:
    def test_the_generated_file_is_checked_when_no_code_is_given(self, project: Path) -> None:
        is_error, report = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert not is_error
        assert report["outcome"] == "passed"
        assert report["examples"]["passed"] == report["examples"]["total"] > 0

    def test_code_given_as_text_fails_with_the_counterexample(self, project: Path) -> None:
        is_error, report = _call(
            project, "axiom_verify_function", spec_path=SPEC_PATH, code=BUGGY_CODE
        )

        assert not is_error
        assert report["outcome"] == "failed"
        assert report["failed_invariants"][0]["counterexample"] is not None
        assert report["findings"][0]["rule"] == "invariants"

    def test_nothing_is_written_to_the_ledger(self, project: Path) -> None:
        _, report = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert not (project / ".axiom" / "ledger.jsonl").exists()
        assert "not recorded" in report["ledger"]

    def test_a_spec_with_nothing_to_run_is_not_verified(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            "[verification]\nrun_examples = false\nrun_invariants = false\n", encoding="utf-8"
        )

        _, report = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert report["outcome"] == "not verified"
        assert report["not_assessed"]

    def test_a_configured_model_review_is_reported_as_not_assessed(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            "[verification]\nadversarial = true\n", encoding="utf-8"
        )

        _, report = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert "adversarial review" in [item["what"] for item in report["not_assessed"]]

    def test_missing_code_is_a_tool_error_that_says_what_to_do(self, project: Path) -> None:
        (project / "generated" / "clamp_percent.py").unlink()

        is_error, text = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert is_error
        assert "axiom build" in text

    @pytest.mark.parametrize("path", ["../outside.axiom", "/etc/hostname"])
    def test_a_path_outside_the_project_is_refused(self, project: Path, path: str) -> None:
        (project.parent / "outside.axiom").write_text(SPEC_TEXT, encoding="utf-8")

        is_error, text = _call(project, "axiom_verify_function", spec_path=path)

        assert is_error
        assert "outside the project" in text

    def test_an_invalid_spec_is_a_tool_error(self, project: Path) -> None:
        is_error, text = _call(project, "axiom_verify_function", spec_text="not: a spec")

        assert is_error
        assert text

    def test_a_malformed_spec_is_a_tool_error_and_not_a_crash(self, project: Path) -> None:
        text = '{axiom: "0.1", metadata: null, intent: x, interface: {}}'

        is_error, message = _call(project, "axiom_score_spec", spec_text=text)

        assert is_error
        assert message

    def test_a_generated_file_that_links_outside_the_project_is_refused(
        self, project: Path
    ) -> None:
        outside = project.parent / "outside.py"
        outside.write_text(CORRECT_CODE, encoding="utf-8")
        generated = project / "generated" / "clamp_percent.py"
        generated.unlink()
        generated.symlink_to(outside)

        is_error, text = _call(project, "axiom_verify_function", spec_path=SPEC_PATH)

        assert is_error
        assert "outside the project" in text

    def test_a_performance_limit_is_not_timed_and_is_reported(self, project: Path) -> None:
        limited = SPEC_TEXT + "\nconstraints:\n  performance:\n    max_response_time_ms: 50\n"

        _, report = _call(project, "axiom_verify_function", spec_text=limited, code=CORRECT_CODE)

        assert report["outcome"] == "passed"
        assert any("performance limit" in item["what"] for item in report["not_assessed"])

    def test_findings_offered_for_a_decision_are_left_alone(self, project: Path) -> None:
        offered = project / ".axiom-cache" / "findings" / "clamp_percent.json"
        offered.parent.mkdir(parents=True)
        offered.write_text("[]", encoding="utf-8")

        _call(project, "axiom_verify_function", spec_path=SPEC_PATH, code=BUGGY_CODE)

        assert offered.exists()


BANNED = "generation:\n  banned_calls: [open]\n"


class TestCheckInvariant:
    def test_code_that_breaks_a_safety_rule_is_not_run(self, project: Path) -> None:
        (project / ".axiom").mkdir()
        (project / ".axiom" / "constitution.yaml").write_text(BANNED, encoding="utf-8")
        (project / "axiom.toml").write_text(
            "[verification]\nadversarial = true\n", encoding="utf-8"
        )
        marker = project / "ran.txt"
        code = CORRECT_CODE + f"\nopen({str(marker)!r}, 'w').close()\n"

        _, report = _call(
            project, "axiom_check_invariant", spec_path=SPEC_PATH, code=code, check="output >= 0"
        )

        assert report["code_was_run"] is False
        assert report["constitution_violations"]
        assert not marker.exists()
        assert [item["what"] for item in report["not_assessed"]] == [
            "the invariant",
            "adversarial review",
        ]

    def test_a_configured_model_review_is_reported_as_not_assessed(self, project: Path) -> None:
        (project / "axiom.toml").write_text(
            "[verification]\ncross_vendor = true\n", encoding="utf-8"
        )

        _, report = _call(
            project, "axiom_check_invariant", spec_path=SPEC_PATH, check="output >= 0"
        )

        assert [item["what"] for item in report["not_assessed"]] == ["cross-vendor verification"]

    def test_an_expression_finds_a_counterexample(self, project: Path) -> None:
        _, report = _call(
            project,
            "axiom_check_invariant",
            spec_path=SPEC_PATH,
            code=BUGGY_CODE,
            check="output >= 0",
        )

        assert report["results"][0]["status"] == "failed"
        assert report["results"][0]["counterexample"] is not None

    def test_an_invariant_is_chosen_by_its_description(self, project: Path) -> None:
        _, report = _call(
            project,
            "axiom_check_invariant",
            spec_path=SPEC_PATH,
            description="Result is within 0..100",
        )

        assert [r["status"] for r in report["results"]] == ["passed"]

    def test_an_unknown_description_is_a_tool_error(self, project: Path) -> None:
        is_error, text = _call(
            project, "axiom_check_invariant", spec_path=SPEC_PATH, description="no such"
        )

        assert is_error
        assert "no invariant" in text


class TestScoreAndSuggest:
    def test_score_reports_each_area(self, project: Path) -> None:
        _, report = _call(project, "axiom_score_spec", spec_path=SPEC_PATH)

        assert 0 < report["overall"] <= 1
        assert {"example_coverage", "invariant_coverage", "suggestions"} <= set(report)

    def test_suggest_drafts_a_spec_that_parses_and_writes_nothing(self, project: Path) -> None:
        before = sorted(p.name for p in project.rglob("*"))
        code = 'def add(a: int, b: int) -> int:\n    """Add two numbers."""\n    return a + b\n'

        _, report = _call(project, "axiom_suggest_spec", code=code)

        assert report["specs"][0]["name"] == "add"
        assert "function_name: add" in report["specs"][0]["content"]
        assert sorted(p.name for p in project.rglob("*")) == before

    def test_code_that_is_not_python_is_a_tool_error(self, project: Path) -> None:
        is_error, text = _call(project, "axiom_suggest_spec", code="def (:")

        assert is_error
        assert "not valid Python" in text


class TestStdio:
    def test_what_the_checked_code_prints_never_reaches_the_protocol_stream(
        self, project: Path
    ) -> None:
        noisy = BUGGY_CODE + "\nprint('NOISE')\n"
        requests = [
            _request("initialize", {"protocolVersion": PROTOCOL_VERSIONS[0]}, 1),
            _request(
                "tools/call",
                {
                    "name": "axiom_verify_function",
                    "arguments": {"spec_path": SPEC_PATH, "code": noisy},
                },
                2,
            ),
        ]

        done = subprocess.run(
            [sys.executable, "-m", "axiom.cli.main", "mcp-server"],
            input="\n".join(json.dumps(r) for r in requests) + "\n",
            capture_output=True,
            text=True,
            cwd=project,
            timeout=120,
            check=False,
        )

        responses = [json.loads(line) for line in done.stdout.splitlines()]
        assert [r["id"] for r in responses] == [1, 2]
        assert "NOISE" not in done.stdout
        assert json.loads(responses[1]["result"]["content"][0]["text"])["outcome"] == "failed"
