"""Check a coding agent's file writes against specs and the constitution.

Claude Code runs a hook command around each tool call and passes the call as
JSON on standard input. This module answers two of those events for the tools
that write files:

- PreToolUse, before the write: refuse it if the new text breaks a banned
  call, import or pattern, or if it edits a record only Axiom may write.
- PostToolUse, after the write: verify every spec the file belongs to and
  hand any failure back to the agent.

Nothing here calls a model or writes to the ledger.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from axiom.approval import state_for
from axiom.config import load_settings
from axiom.config.settings import Settings
from axiom.constitution import check_code, load_constitution
from axiom.errors import AxiomError, ConfigError, SpecParseError, SpecValidationError
from axiom.mcp.tools import verify_function
from axiom.spec import parse_spec_file
from axiom.spec.models import Spec
from axiom.verify.coverage import Outcome
from axiom.verify.harness import constitution_decision
from axiom.verify.isolation import stop_all_workers

logger = structlog.get_logger()

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})

# Rules a write is refused for before it reaches the disk. A syntax error is
# left to the check after the write: a series of edits may pass through one.
BANNED_RULES = frozenset({"banned_calls", "banned_imports", "banned_patterns"})

SETTINGS_FILE = Path(".claude") / "settings.json"
HOOK_EVENTS = ("PreToolUse", "PostToolUse")
HOOK_MATCHER = "Write|Edit|MultiEdit"
HOOK_TIMEOUT_SECONDS = 120
# The hook answers before the host's timeout, with room to start and to stop workers.
ANSWER_DEADLINE_SECONDS = 100.0
DEFAULT_COMMAND = "axiom hook run"
# How an installed entry is recognised as Axiom's when installing again.
HOOK_MARKER = "axiom hook run"


class HookError(AxiomError):
    """Raised when the hook cannot read its input or its configuration."""


@dataclass(frozen=True)
class HookResponse:
    """What the hook command should print and exit with.

    Attributes:
        exit_code: 0 to let the agent carry on, 2 to hand stderr to the agent.
        stdout: JSON for the agent host, or empty.
        stderr: Text for the agent when exit_code is 2.
    """

    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


ALLOW = HookResponse()


def _relative(root: Path, path: Path) -> str:
    """Name a path the way the project sees it.

    Args:
        root: The project directory.
        path: A path inside it.

    Returns:
        The path relative to the project.
    """
    return path.relative_to(root).as_posix()


def _written_path(root: Path, event: dict[str, Any]) -> Path | None:
    """Find the file a tool call writes, if it is inside the project.

    Args:
        root: The project directory, resolved.
        event: The hook event.

    Returns:
        The resolved path, or None when there is none or it is outside the project.
    """
    tool_input = event.get("tool_input")
    raw = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    path = (root / raw).resolve()
    return path if path.is_relative_to(root) else None


def _apply_edit(text: str, edit: dict[str, Any]) -> str | None:
    """Apply one replacement the way the Edit tool does.

    Args:
        text: The file's text.
        edit: An edit with old_string, new_string and optionally replace_all.

    Returns:
        The new text, or None when the edit does not apply.
    """
    old, new = edit.get("old_string"), edit.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str) or not old or old not in text:
        return None
    return text.replace(old, new) if edit.get("replace_all") is True else text.replace(old, new, 1)


def proposed_text(path: Path, tool_name: str, tool_input: dict[str, Any]) -> str | None:
    """Work out what a file would hold after a tool call.

    Args:
        path: The file the call writes.
        tool_name: Write, Edit or MultiEdit.
        tool_input: The call's input.

    Returns:
        The file's text after the call, or None when it cannot be worked out,
        in which case the call is left to the check after the write.
    """
    if tool_name == "Write":
        content = tool_input.get("content")
        return content if isinstance(content, str) else None
    try:
        text: str | None = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    raw_edits = tool_input.get("edits") if tool_name == "MultiEdit" else [tool_input]
    if not isinstance(raw_edits, list):
        return None
    for edit in raw_edits:
        if text is None or not isinstance(edit, dict):
            return None
        text = _apply_edit(text, edit)
    return text


def _mapped_specs(root: Path, settings: Settings, path: Path) -> list[Path]:
    """Find the specs that axiom.toml says cover a code file.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The code file.

    Returns:
        The spec files mapped to it that exist inside the project.
    """
    specs: list[Path] = []
    for code, spec in settings.hook.code.items():
        spec_file = (root / spec).resolve()
        if (root / code).resolve() == path and spec_file.is_relative_to(root):
            if spec_file.is_file():
                specs.append(spec_file)
            else:
                logger.warning("Hook mapping names a spec that does not exist", spec=spec)
    return specs


def _generated_specs(root: Path, settings: Settings, path: Path) -> list[Path]:
    """Find the specs whose generated file is the one written.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The file written.

    Returns:
        The spec files named for generated/<name>.py. A spec that does not
        parse is skipped: it is reported when it is itself written.
    """
    generated_dir = settings.get_generated_dir(root).resolve()
    if path.parent != generated_dir or path.suffix != ".py":
        return []
    specs: list[Path] = []
    for spec_file in sorted(settings.get_spec_dir(root).rglob("*.axiom")):
        try:
            if parse_spec_file(spec_file).metadata.name == path.stem:
                specs.append(spec_file.resolve())
        except AxiomError:
            continue
    return specs


def specs_for_code(root: Path, settings: Settings, path: Path) -> list[Path]:
    """Find every spec a code file must satisfy.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The code file.

    Returns:
        The spec files, without repeats.
    """
    found = _mapped_specs(root, settings, path) + _generated_specs(root, settings, path)
    return list(dict.fromkeys(found))


def code_for_spec(root: Path, settings: Settings, spec_file: Path, spec: Spec) -> list[Path]:
    """Find the code files a spec is checked against.

    Args:
        root: The project directory.
        settings: Axiom settings.
        spec_file: The spec file.
        spec: The parsed spec.

    Returns:
        Each mapped code file and the generated file, where they exist.
    """
    candidates = [
        (root / code).resolve()
        for code, mapped in settings.hook.code.items()
        if (root / mapped).resolve() == spec_file
    ]
    candidates.append((settings.get_generated_dir(root) / f"{spec.metadata.name}.py").resolve())
    return [
        path for path in dict.fromkeys(candidates) if path.is_file() and path.is_relative_to(root)
    ]


def _protected_record(root: Path, settings: Settings, path: Path) -> str | None:
    """Say why a file may not be written by an agent, if it may not.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The file a tool call writes.

    Returns:
        The reason, or None when the file is not a protected record.
    """
    if path == settings.get_ledger_path(root).resolve():
        return (
            "is the verification ledger. Only 'axiom verify' and 'axiom build' write it, "
            "and an edit breaks its hash chain. Run 'axiom verify' to record a result."
        )
    if path == settings.get_approvals_path(root).resolve():
        return (
            "records which spec versions a person approved. Only a person adds to it. "
            "Ask the user to review the spec and run 'axiom approve'."
        )
    if path == settings.get_decisions_path(root).resolve():
        return (
            "records findings a person accepted as false positives. "
            "Ask the user to run 'axiom decisions accept' if a finding is wrong."
        )
    return None


def _banned(root: Path, settings: Settings, path: Path, text: str) -> list[str]:
    """List the banned calls, imports and patterns a file's new text would break.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The file to be written.
        text: What it would hold.

    Returns:
        One message per rule broken that no exemption or allowance covers.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    messages: list[str] = []
    spec_files = specs_for_code(root, settings, path)
    for spec_file in spec_files:
        decision = constitution_decision(parse_spec_file(spec_file), text, settings)
        messages += [f.message for f in decision.blocking if f.rule in BANNED_RULES]
    if not spec_files and settings.hook.check_all_python and path.suffix == ".py":
        constitution = load_constitution(settings.get_constitution_path(root))
        if constitution is not None:
            report = check_code(constitution, text, "python:function")
            messages += [f.message for f in report.findings if f.rule in BANNED_RULES]
    return list(dict.fromkeys(messages))


def _deny(reason: str) -> HookResponse:
    """Refuse a tool call before it runs.

    Args:
        reason: What the agent is told.

    Returns:
        The response that makes the agent host refuse the call.
    """
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    return HookResponse(stdout=json.dumps(output))


def before_write(root: Path, settings: Settings, event: dict[str, Any]) -> HookResponse:
    """Decide whether a write may go ahead.

    Args:
        root: The project directory, resolved.
        settings: Axiom settings.
        event: The PreToolUse event.

    Returns:
        A refusal, or ALLOW. A write whose rules cannot be read is refused.
    """
    path = _written_path(root, event)
    if path is None:
        return ALLOW
    name = _relative(root, path)
    protected = _protected_record(root, settings, path)
    if protected is not None:
        return _deny(f"Axiom: {name} {protected}")
    text = proposed_text(path, str(event.get("tool_name")), event["tool_input"])
    if text is None:
        return ALLOW
    try:
        broken = _banned(root, settings, path, text)
    except ConfigError as error:
        # A guard that cannot read its rules refuses, so a broken constitution
        # does not quietly switch the check off.
        return _deny(
            f"Axiom: this write to {name} cannot be checked: {error} "
            "Tell the user. The write can go ahead once the constitution is valid."
        )
    if not broken:
        return ALLOW
    rules = "\n".join(f"  - {message}" for message in broken)
    return _deny(
        f"Axiom: this write to {name} breaks the project constitution "
        f"({_relative(root, settings.get_constitution_path(root).resolve())}):\n{rules}\n"
        "Write the code without these. The constitution is a project rule: "
        "do not change it to get this write through unless the user asks."
    )


def _failure_lines(report: dict[str, Any]) -> list[str]:
    """Describe what failed in a verification report.

    Args:
        report: The report from verify_function.

    Returns:
        One line per failed example, failed invariant and blocking finding.
    """
    lines: list[str] = []
    for example in report["failed_examples"]:
        line = f"  example '{example['name']}': expected {example['expected']}"
        line += f", got {example['actual']}"
        if example["message"]:
            line += f" ({example['message']})"
        lines.append(line)
    for invariant in report["failed_invariants"]:
        line = f"  invariant '{invariant['description']}'"
        if "counterexample" in invariant:
            line += f": fails for {invariant['counterexample']}"
        if "message" in invariant:
            line += f" ({invariant['message']})"
        lines.append(line)
    # Each failed example and invariant is already described above in full.
    detailed = {
        rule
        for rule, key in (("examples", "failed_examples"), ("invariants", "failed_invariants"))
        if report[key]
    }
    rules = {finding["rule"] for finding in report["findings"]}
    for finding in report["findings"]:
        if finding["rule"] not in detailed:
            lines.append(f"  [{finding['severity']}] {finding['message']}")
    if "error" in report and "error" not in rules:
        lines.append(f"  {report['error']}")
    return lines


def _verify(root: Path, spec_file: Path, code_file: Path) -> tuple[str, list[str]]:
    """Verify one code file against one spec.

    Args:
        root: The project directory.
        spec_file: The spec file.
        code_file: The code file.

    Returns:
        The outcome, and the lines describing it: failures for a failed run,
        what was not assessed for any other run that left something out, else nothing.
    """
    spec_name, code_name = _relative(root, spec_file), _relative(root, code_file)
    try:
        report = verify_function(root, {"spec_path": spec_name, "code_path": code_name})
    except AxiomError as error:
        reason = str(error).replace("the MCP server does not run", "this hook does not run")
        return Outcome.NOT_VERIFIED.value, [
            f"{code_name} was not checked against {spec_name}: {reason}"
        ]
    outcome = report["outcome"]
    if outcome == Outcome.FAILED.value:
        header = f"{code_name} FAILED verification against {spec_name}:"
        return outcome, [header, *_failure_lines(report)]
    gaps = "; ".join(f"{item['what']} ({item['reason']})" for item in report["not_assessed"])
    if outcome == Outcome.NOT_VERIFIED.value:
        return outcome, [f"{code_name} is NOT VERIFIED against {spec_name}: {gaps}"]
    if gaps:
        return outcome, [f"{code_name} passed {spec_name}, but not everything was assessed: {gaps}"]
    return outcome, []


def _after_spec_write(
    root: Path, settings: Settings, spec_file: Path
) -> tuple[list[str], list[str]]:
    """Check a spec an agent wrote, and the code it covers.

    Args:
        root: The project directory.
        settings: Axiom settings.
        spec_file: The spec file written.

    Returns:
        (failures, notes): lines the agent must act on, and lines it should know.

    Raises:
        ConfigError: If the constitution file is not valid.
    """
    name = _relative(root, spec_file)
    try:
        spec = parse_spec_file(spec_file)
    except (SpecParseError, SpecValidationError) as error:
        return [f"{name} is not a valid spec: {error}"], []
    # An invalid constitution is the project's fault, not this spec's: it propagates.
    broken = [f.message for f in constitution_decision(spec, None, settings).blocking]
    failures = (
        [f"{name} breaks the project constitution:", *[f"  - {m}" for m in broken]]
        if broken
        else []
    )
    notes: list[str] = []
    if settings.approval.required:
        state = state_for(spec, settings.get_approvals_path(root))
        if state.loosened:
            # Removing a check is the one spec edit that can turn a failure into a pass.
            failures += [
                f"{name} is no longer the version a person approved, and it loosens checks:",
                *[f"  - {line}" for line in state.loosened],
                "Restore them unless the user asked for this change. If they did, tell them "
                f"to review the spec and run 'axiom approve {name}'; do not run it yourself.",
            ]
        elif not state.approved:
            notes.append(
                f"{name} is not approved ({state.reason}), so nothing counts as verified "
                f"against it. Tell the user to review it and run 'axiom approve {name}'; "
                "do not run it yourself."
            )
    code_files = code_for_spec(root, settings, spec_file, spec)
    if not code_files:
        notes.append(
            f"{name} has no code yet, so nothing is verified against it. "
            f"Run 'axiom build {name}' to generate it."
        )
    for code_file in code_files:
        outcome, lines = _verify(root, spec_file, code_file)
        if outcome == Outcome.FAILED.value:
            lines.append(
                f"The spec and its code now disagree. Run 'axiom build {name}' to regenerate "
                "the code, or correct the spec if the code is right."
            )
            failures += lines
        else:
            notes += lines
    return failures, notes


def _after_code_write(root: Path, settings: Settings, path: Path) -> tuple[list[str], list[str]]:
    """Verify a code file an agent wrote against every spec that covers it.

    Args:
        root: The project directory.
        settings: Axiom settings.
        path: The code file written.

    Returns:
        (failures, notes): lines the agent must act on, and lines it should know.
    """
    failures: list[str] = []
    notes: list[str] = []
    for spec_file in specs_for_code(root, settings, path):
        outcome, lines = _verify(root, spec_file, path)
        if outcome == Outcome.FAILED.value:
            failures += lines
        else:
            notes += lines
    if failures:
        failures.append(
            "Fix the code. The spec is the contract: do not change its examples or "
            "invariants to make this pass unless the user asks."
        )
    return failures, notes


def after_write(root: Path, settings: Settings, event: dict[str, Any]) -> HookResponse:
    """Verify what a write touched and report back to the agent.

    Args:
        root: The project directory, resolved.
        settings: Axiom settings.
        event: The PostToolUse event.

    Returns:
        Exit code 2 with the failures, or exit code 0 with any notes as context.
    """
    path = _written_path(root, event)
    if path is None or not path.is_file():
        return ALLOW
    if path.suffix == ".axiom":
        failures, notes = _after_spec_write(root, settings, path)
    else:
        failures, notes = _after_code_write(root, settings, path)
    if failures:
        return HookResponse(exit_code=2, stderr="Axiom: " + "\n".join(failures + notes))
    if not notes:
        return ALLOW
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": "Axiom: " + "\n".join(notes),
        }
    }
    return HookResponse(stdout=json.dumps(output))


def handle_event(root: Path, raw: str) -> HookResponse:
    """Answer one hook event.

    Args:
        root: The project directory.
        raw: The event as the agent host sent it, a JSON object.

    Returns:
        What to print and exit with. Events for other tools get ALLOW.

    Raises:
        HookError: If the event is not a JSON object.
        ConfigError: If axiom.toml or the constitution is not valid.
    """
    try:
        event = json.loads(raw)
    except json.JSONDecodeError as error:
        raise HookError(
            f"The hook event is not valid JSON ({error.msg}). "
            "'axiom hook run' is meant to be called by the agent host with the event on stdin."
        ) from error
    if not isinstance(event, dict):
        raise HookError("The hook event is not a JSON object. Pass the event the agent host sends.")
    if event.get("tool_name") not in WRITE_TOOLS or not isinstance(event.get("tool_input"), dict):
        return ALLOW
    root = root.resolve()
    settings = load_settings(root / "axiom.toml", search_parents=False)
    if event.get("hook_event_name") == "PreToolUse":
        return before_write(root, settings, event)
    if event.get("hook_event_name") == "PostToolUse":
        return after_write(root, settings, event)
    return ALLOW


def handle_event_within(root: Path, raw: str, seconds: float) -> HookResponse:
    """Answer one hook event before the agent host gives up on the hook.

    The host stops a hook that runs past its timeout and the agent then hears
    nothing. Each call into checked code has its own deadline, but a spec with
    many checks can add up past the host's, so the whole answer has one too.

    Args:
        root: The project directory.
        raw: The event as the agent host sent it.
        seconds: How long the answer may take.

    Returns:
        The answer, or, when time runs out, a note that the write was not
        verified. Checks still running are stopped.

    Raises:
        HookError: If the event is not a JSON object.
        ConfigError: If axiom.toml or the constitution is not valid.
    """
    outcome: list[HookResponse | BaseException] = []

    def answer() -> None:
        try:
            outcome.append(handle_event(root, raw))
        except BaseException as error:  # Re-raised below, in the caller's thread.
            outcome.append(error)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    thread.join(seconds)
    if not outcome:
        stop_all_workers()
        logger.warning("Agent write hook ran out of time", seconds=seconds)
        if '"PostToolUse"' not in raw:
            return ALLOW
        note = (
            f"Axiom: verification of this write did not finish within {seconds:g}s, so it is "
            "NOT VERIFIED. Run 'axiom verify' on the spec to get the result."
        )
        output = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}
        return HookResponse(stdout=json.dumps(output))
    result = outcome[0]
    if isinstance(result, BaseException):
        raise result
    return result


def _is_axiom_command(hook: Any) -> bool:
    """Tell whether one hook command is the one an earlier install added.

    Args:
        hook: An item of a matcher entry's hooks list.

    Returns:
        True if it runs the Axiom hook.
    """
    return isinstance(hook, dict) and HOOK_MARKER in str(hook.get("command", ""))


def _without_axiom(entries: list[Any]) -> list[Any]:
    """Drop the hook commands an earlier install added, and nothing else.

    Args:
        entries: The matcher entries for one event.

    Returns:
        The entries with Axiom's commands removed. An entry that held other
        commands too keeps them; one left with no commands is dropped.
    """
    kept: list[Any] = []
    for entry in entries:
        commands = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(commands, list) or not any(map(_is_axiom_command, commands)):
            kept.append(entry)
            continue
        others = [hook for hook in commands if not _is_axiom_command(hook)]
        if others:
            kept.append({**entry, "hooks": others})
    return kept


def install(root: Path, command: str = DEFAULT_COMMAND) -> Path:
    """Register the hook in the project's Claude Code settings.

    Other settings and other hooks are kept. Installing again replaces the
    entries an earlier install added.

    Args:
        root: The project directory.
        command: The command the agent host should run.

    Returns:
        The settings file written.

    Raises:
        HookError: If the command is not one a later install would recognise,
            or the settings file exists but cannot be used.
    """
    if HOOK_MARKER not in command:
        raise HookError(
            f"The command must contain '{HOOK_MARKER}', for example 'uv run {HOOK_MARKER}'."
        )
    path = root / SETTINGS_FILE
    settings: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise HookError(
                f"{path} could not be read as JSON ({error}). Fix the file, then install again."
            ) from error
        if not isinstance(loaded, dict) or not isinstance(loaded.get("hooks", {}), dict):
            raise HookError(
                f"{path} does not hold a settings object with a 'hooks' object. "
                "Fix the file, then install again."
            )
        settings = loaded
    hooks = settings.setdefault("hooks", {})
    for event in HOOK_EVENTS:
        existing = hooks.get(event, [])
        if not isinstance(existing, list):
            raise HookError(f"'hooks.{event}' in {path} is not a list. Fix it, then install again.")
        entry = {
            "matcher": HOOK_MATCHER,
            "hooks": [
                {
                    "type": "command",
                    "command": command,
                    "timeout": HOOK_TIMEOUT_SECONDS,
                }
            ],
        }
        hooks[event] = [*_without_axiom(existing), entry]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path
