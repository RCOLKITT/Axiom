"""The tools the MCP server offers, and what each one does.

Every tool is deterministic: none of them calls a model. The model-backed
reviews (adversarial, cross-vendor) and the verification ledger stay with
``axiom verify``, so an agent's draft checks are never recorded as evidence.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import structlog

from axiom.approval import state_for
from axiom.config import load_settings
from axiom.config.settings import Settings
from axiom.errors import AxiomError
from axiom.gate import SAFETY_RULES, format_decision
from axiom.infer.analyzer import analyze_python_file
from axiom.infer.generator import generate_spec_from_function
from axiom.scoring.completeness import score_spec
from axiom.spec import parse_spec_file
from axiom.spec.models import Invariant, Spec
from axiom.spec.parser import parse_spec
from axiom.verify.coverage import outcome_of
from axiom.verify.harness import constitution_decision, verify_spec
from axiom.verify.models import CheckStatus, InvariantResult, VerificationResult
from axiom.verify.property_runner import run_invariants

logger = structlog.get_logger()

ToolHandler = Callable[[Path, dict[str, Any]], dict[str, Any]]


class ToolInputError(AxiomError):
    """Raised when a tool is called with arguments it cannot use."""


def _text(arguments: dict[str, Any], name: str) -> str | None:
    """Read an optional text argument.

    Args:
        arguments: The tool call's arguments.
        name: The argument's name.

    Returns:
        The value, or None when it was not given.

    Raises:
        ToolInputError: If the value is not text.
    """
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ToolInputError(f"'{name}' must be non-empty text. Pass a string or leave it out.")
    return value


def _inside(root: Path, raw: str, name: str) -> Path:
    """Resolve a path argument and keep it inside the project.

    Args:
        root: The project directory the server was started for.
        raw: The path as given, absolute or relative to the project.
        name: The argument's name, for the error message.

    Returns:
        The resolved path.

    Raises:
        ToolInputError: If the path is outside the project or is not a file.
    """
    path = (root / raw).resolve()
    if not path.is_relative_to(root):
        raise ToolInputError(
            f"'{name}' points outside the project ({root}). Pass a path inside it."
        )
    if not path.is_file():
        raise ToolInputError(f"'{name}' is not a file: {path}. Check the path.")
    return path


def _load_spec(root: Path, arguments: dict[str, Any]) -> Spec:
    """Load the spec a tool call names, from a file or from text.

    Args:
        root: The project directory.
        arguments: The tool call's arguments.

    Returns:
        The parsed spec.

    Raises:
        ToolInputError: If neither or both of spec_path and spec_text are given.
    """
    spec_path = _text(arguments, "spec_path")
    spec_text = _text(arguments, "spec_text")
    if (spec_path is None) == (spec_text is None):
        raise ToolInputError("Pass exactly one of 'spec_path' and 'spec_text'.")
    if spec_path is not None:
        return parse_spec_file(_inside(root, spec_path, "spec_path"))
    return parse_spec(spec_text or "", "<spec_text>")


def _load_code(root: Path, arguments: dict[str, Any], spec: Spec, settings: Settings) -> str:
    """Load the code a tool call names.

    Args:
        root: The project directory.
        arguments: The tool call's arguments.
        spec: The spec the code is for.
        settings: Axiom settings.

    Returns:
        The code given as text, or read from code_path, or read from the spec's
        generated file when neither is given.

    Raises:
        ToolInputError: If both code and code_path are given, or no code is found.
    """
    code = _text(arguments, "code")
    code_path = _text(arguments, "code_path")
    if code is not None and code_path is not None:
        raise ToolInputError("Pass 'code' or 'code_path', not both.")
    if code is not None:
        return code
    if code_path is not None:
        return _inside(root, code_path, "code_path").read_text(encoding="utf-8")
    generated = settings.get_generated_dir(root) / f"{spec.spec_name}.py"
    if not generated.is_file():
        raise ToolInputError(
            f"No code to check: {generated} does not exist. "
            "Pass 'code' or 'code_path', or run 'axiom build' first."
        )
    return _inside(root, str(generated), "the spec's generated file").read_text(encoding="utf-8")


def _require_bounded(spec: Spec) -> None:
    """Refuse a spec whose checks would run in the server's own process.

    Function specs run in a worker with a deadline. HTTP endpoint specs load
    the code in-process, where code that never returns would stop the server
    answering anything else.

    Args:
        spec: The spec to be checked.

    Raises:
        ToolInputError: If the spec is not a function spec.
    """
    if spec.is_fastapi:
        raise ToolInputError(
            f"'{spec.spec_name}' is an HTTP endpoint spec, which the MCP server does not run. "
            "Run 'axiom verify' for it."
        )


def _model_reviews_not_run(settings: Settings) -> list[dict[str, str]]:
    """List the model-backed reviews the project asks for, which no tool here runs.

    Args:
        settings: Axiom settings.

    Returns:
        One not-assessed item per review that is turned on.
    """
    reviews = (
        (settings.verification.adversarial, "adversarial review"),
        (settings.verification.cross_vendor, "cross-vendor verification"),
    )
    reason = "this check does not call models; run 'axiom verify'"
    return [{"what": name, "reason": reason} for enabled, name in reviews if enabled]


def _invariant_report(result: InvariantResult) -> dict[str, Any]:
    """Describe one invariant's result.

    Args:
        result: The invariant result.

    Returns:
        The fields an agent needs to act on it.
    """
    report: dict[str, Any] = {"description": result.description, "status": result.status.value}
    if result.check:
        report["check"] = result.check
    if result.counterexample is not None:
        report["counterexample"] = result.counterexample
    if result.error_message:
        report["message"] = result.error_message
    return report


def _verification_report(result: VerificationResult, settings: Settings) -> dict[str, Any]:
    """Describe a verification so that what failed and what never ran are both plain.

    Args:
        result: The verification outcome.
        settings: Axiom settings.

    Returns:
        The outcome, counts, each failure, the gate's lines and what was not assessed.
    """
    not_assessed = [asdict(item) for item in result.not_assessed]
    not_assessed += _model_reviews_not_run(settings)
    failed_examples = [
        {
            "name": example.name,
            "status": example.status.value,
            "expected": repr(example.expected),
            "actual": repr(example.actual),
            "message": example.error_message,
        }
        for example in result.example_results
        if example.status in (CheckStatus.FAILED, CheckStatus.ERROR)
    ]
    report: dict[str, Any] = {
        "spec": result.spec_name,
        "outcome": outcome_of(result).value,
        "examples": {"passed": result.examples_passed, "total": result.examples_total},
        "invariants": {"passed": result.invariants_passed, "total": result.invariants_total},
        "failed_examples": failed_examples,
        "failed_invariants": [
            _invariant_report(invariant)
            for invariant in result.invariant_results
            if invariant.status in (CheckStatus.FAILED, CheckStatus.ERROR)
        ],
        "findings": [
            {"rule": finding.rule, "severity": finding.severity.value, "message": finding.message}
            for finding in (result.gate.blocking if result.gate else result.findings)
        ],
        "not_assessed": not_assessed,
        "code_was_run": result.code_was_run,
        "ledger": "not recorded; run 'axiom verify' to record this in the ledger",
    }
    gate_lines = format_decision(result.gate) if result.gate else []
    if gate_lines:
        report["gate"] = gate_lines
    if result.error:
        report["error"] = result.error
    return report


def verify_function(root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Verify code against its spec: examples, invariants, constitution and gate.

    Args:
        root: The project directory.
        arguments: spec_path or spec_text, and optionally code or code_path.

    Returns:
        The verification report.
    """
    settings = load_settings(root / "axiom.toml", search_parents=False)
    spec = _load_spec(root, arguments)
    _require_bounded(spec)
    code = _load_code(root, arguments, spec, settings)
    approval = (
        state_for(spec, settings.get_approvals_path(root)) if settings.approval.required else None
    )
    # The performance check times the code in this process with no deadline, so
    # it is left out here and reported as not assessed.
    limit = spec.constraints.performance.max_response_time_ms
    unmeasured = spec.model_copy(deep=True)
    unmeasured.constraints.performance.max_response_time_ms = None
    # This may be a draft: it must not withdraw findings 'axiom verify' offered.
    report = _verification_report(
        verify_spec(unmeasured, code, settings, keep_pending=True), settings
    )
    if limit is not None:
        report["not_assessed"].append(
            {
                "what": f"the performance limit ({limit} ms)",
                "reason": "this check does not time code; run 'axiom verify'",
            }
        )
    if approval is not None:
        report["spec_approved"] = approval.approved
        if not approval.approved:
            report["spec_not_approved"] = {
                "reason": approval.reason,
                "loosened": approval.loosened,
                "what_to_do": (
                    "A pass here is not a verified result. Ask the user to review the spec "
                    "and run 'axiom approve'; do not run it yourself."
                ),
            }
    return report


def check_invariant(root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Test one invariant against code with generated inputs.

    Args:
        root: The project directory.
        arguments: spec_path or spec_text, code or code_path, and either
            ``check`` (an expression over input and output) or ``description``
            (the description of an invariant already in the spec).

    Returns:
        The invariant's result, with a counterexample when one was found.

    Raises:
        ToolInputError: If the invariant to test is not identified.
    """
    settings = load_settings(root / "axiom.toml", search_parents=False)
    spec = _load_spec(root, arguments)
    _require_bounded(spec)
    code = _load_code(root, arguments, spec, settings)
    # Code that breaks a safety rule of the constitution is not run, as in verification.
    banned = [
        finding.message
        for finding in constitution_decision(spec, code, settings).blocking
        if finding.rule in SAFETY_RULES
    ]
    if banned:
        return {
            "spec": spec.spec_name,
            "code_was_run": False,
            "constitution_violations": banned,
            "results": [],
            "not_assessed": [
                {
                    "what": "the invariant",
                    "reason": "the code was not run: it breaks the constitution",
                },
                *_model_reviews_not_run(settings),
            ],
        }
    check = _text(arguments, "check")
    description = _text(arguments, "description")
    if check is not None:
        chosen = [Invariant(description=description or check, check=check)]
    elif description is not None:
        chosen = [inv for inv in spec.invariants if inv.description == description and inv.check]
        if not chosen:
            raise ToolInputError(
                f"The spec has no invariant with a check described as '{description}'. "
                "Pass 'check' with the expression to test."
            )
    else:
        raise ToolInputError("Pass 'check' (an expression) or 'description' (one in the spec).")
    results = run_invariants(
        spec.model_copy(update={"invariants": chosen}),
        code,
        max_examples=settings.verification.hypothesis_max_examples,
        timeout=settings.verification.call_timeout_seconds,
    )
    return {
        "spec": spec.spec_name,
        "code_was_run": True,
        "results": [_invariant_report(r) for r in results],
        "not_assessed": _model_reviews_not_run(settings),
    }


def score(root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Score how completely a spec pins down its behaviour.

    Args:
        root: The project directory.
        arguments: spec_path or spec_text.

    Returns:
        The overall score, the score by area, and what is missing.
    """
    spec = _load_spec(root, arguments)
    return {"spec": spec.spec_name, **asdict(score_spec(spec))}


def suggest_spec(root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Draft a spec from existing Python code, read statically.

    Args:
        root: The project directory.
        arguments: code or code_path, and optionally function_name.

    Returns:
        One drafted spec per function found, as YAML text. Nothing is written.

    Raises:
        ToolInputError: If no code is given or no function is found in it.
    """
    code = _text(arguments, "code")
    code_path = _text(arguments, "code_path")
    function_name = _text(arguments, "function_name")
    if (code is None) == (code_path is None):
        raise ToolInputError("Pass exactly one of 'code' and 'code_path'.")
    try:
        if code_path is not None:
            functions = analyze_python_file(_inside(root, code_path, "code_path"), function_name)
        else:
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / "draft.py"
                source.write_text(code or "", encoding="utf-8")
                functions = analyze_python_file(source, function_name)
    except SyntaxError as e:
        raise ToolInputError(f"The code is not valid Python: {e}. Fix it and try again.") from e
    if not functions:
        raise ToolInputError("No function found in the code. Pass 'function_name' or other code.")
    drafts = [generate_spec_from_function(function) for function in functions]
    return {
        "specs": [
            {
                "name": draft.name,
                "content": draft.content,
                "confidence": draft.confidence,
                "warnings": draft.warnings,
            }
            for draft in drafts
        ]
    }


_SPEC_INPUT: dict[str, Any] = {
    "spec_path": {
        "type": "string",
        "description": "Path to the .axiom spec, inside the project.",
    },
    "spec_text": {
        "type": "string",
        "description": "The spec's YAML text, in place of spec_path.",
    },
}
_CODE_INPUT: dict[str, Any] = {
    "code": {"type": "string", "description": "The code to check, as text."},
    "code_path": {
        "type": "string",
        "description": "Path to the code, inside the project, in place of code.",
    },
}


def _schema(properties: dict[str, Any]) -> dict[str, Any]:
    """Build a tool's input schema.

    Args:
        properties: The tool's arguments.

    Returns:
        A JSON Schema object that allows only those arguments.
    """
    return {"type": "object", "properties": properties, "additionalProperties": False}


TOOLS: dict[str, tuple[str, dict[str, Any], ToolHandler]] = {
    "axiom_verify_function": (
        "Verify code against its .axiom spec. Runs the spec's examples, its invariants "
        "with generated inputs, the project constitution and the quality gate, and reports "
        "PASSED, FAILED or NOT VERIFIED with each failure and everything that was not "
        "checked. THIS RUNS THE CODE on this machine. With neither code nor code_path it "
        "checks the spec's generated file. Calls no model and does not write the ledger.",
        _schema({**_SPEC_INPUT, **_CODE_INPUT}),
        verify_function,
    ),
    "axiom_check_invariant": (
        "Test a single invariant against code with generated inputs and return a "
        "counterexample if one is found. Pass 'check', a Python expression over 'input' "
        "and 'output', or 'description' to pick an invariant already in the spec. "
        "THIS RUNS THE CODE on this machine.",
        _schema(
            {
                **_SPEC_INPUT,
                **_CODE_INPUT,
                "check": {
                    "type": "string",
                    "description": "Python boolean expression over 'input' and 'output'.",
                },
                "description": {
                    "type": "string",
                    "description": "Description of an invariant in the spec.",
                },
            }
        ),
        check_invariant,
    ),
    "axiom_score_spec": (
        "Score how completely a .axiom spec pins down behaviour (0 to 1), by area, with "
        "what is missing and how to improve it. Reads the spec only; runs nothing.",
        _schema(_SPEC_INPUT),
        score,
    ),
    "axiom_suggest_spec": (
        "Draft a .axiom spec from existing Python code by reading its signature, types and "
        "docstring. Returns YAML text for review; writes nothing and does not run the code. "
        "The draft's examples are placeholders until someone confirms them.",
        _schema(
            {
                **_CODE_INPUT,
                "function_name": {
                    "type": "string",
                    "description": "The function to draft a spec for. Default: every public one.",
                },
            }
        ),
        suggest_spec,
    ),
}
