"""Spec approval: which version of a spec a person has agreed to.

Verification proves code against a spec. It says nothing about whether the spec
is the one a person wanted: code that fails can be made to pass by deleting the
example or invariant it fails. Approval closes that. A person approves a version
of a spec; any later change leaves the spec unapproved until a person approves
it again, and the checks the change removed or altered are named.

Approvals are appended to ``.axiom/approvals.jsonl``, which is meant to be
committed and reviewed like the constitution. Each record keeps a snapshot of
the spec's checks, so the next change can be compared with it even after the
old spec text is gone.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from axiom.config.settings import Settings
from axiom.errors import ConfigError
from axiom.spec.models import Spec
from axiom.verify.ledger import spec_hash

logger = structlog.get_logger()

# Environment variables a coding agent's shell sets. Approval is a person's act,
# so 'axiom approve' refuses to run when one is present. This stops an agent
# approving by accident; it is not a security boundary.
AGENT_MARKERS = ("CLAUDECODE", "AXIOM_AGENT")


class CheckSnapshot(BaseModel):
    """The checks a spec held when it was approved.

    Attributes:
        examples: One pair per example: its name, and a hash of its input and
            expected output. A spec may use a name twice, so this is not a mapping.
        invariants: One pair per invariant: its description, and its check
            expression or an empty string when it has none.
    """

    model_config = ConfigDict(extra="forbid")

    examples: list[tuple[str, str]] = Field(default_factory=list)
    invariants: list[tuple[str, str]] = Field(default_factory=list)


class Approval(BaseModel):
    """One recorded approval of one version of a spec.

    Attributes:
        spec: Name of the spec.
        spec_hash: Hash of the approved version, as the ledger computes it.
        previous_hash: Hash of the version approved before this one, if any.
        checks: The checks the approved version holds.
        loosened: What this version removed or altered compared with the one
            approved before it. The approver saw this list.
        reason: Why the person approved.
        approved_by: Who approved.
        approved_at: When, in UTC.
    """

    model_config = ConfigDict(extra="forbid")

    spec: str
    spec_hash: str
    previous_hash: str | None = None
    checks: CheckSnapshot
    loosened: list[str] = Field(default_factory=list)
    reason: str
    approved_by: str
    approved_at: datetime


class ApprovalState(BaseModel):
    """Whether the spec as it is now has been approved.

    Attributes:
        approved: True when the latest approval is for this exact version.
        reason: Why, for a person to read.
        loosened: For a changed spec, what it removed or altered since the
            version last approved.
        last: The latest approval of this spec, if there is one.
    """

    approved: bool
    reason: str
    loosened: list[str] = Field(default_factory=list)
    last: Approval | None = None


def _digest(value: Any) -> str:
    """Hash a JSON-serialisable value the same way however its keys were ordered.

    Args:
        value: The value.

    Returns:
        A SHA-256 hex digest.
    """
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot(spec: Spec) -> CheckSnapshot:
    """Record the checks a spec holds.

    Args:
        spec: The spec.

    Returns:
        Its examples and invariants in a form that can be compared later.
    """
    return CheckSnapshot(
        examples=[
            (
                example.name,
                _digest(
                    {
                        "input": example.input,
                        "expected": example.expected_output.model_dump(mode="json"),
                    }
                ),
            )
            for example in spec.examples
        ],
        invariants=[
            (invariant.description, invariant.check or "") for invariant in spec.invariants
        ],
    )


def _unmatched(
    old: list[tuple[str, str]], new: list[tuple[str, str]]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Pair off the checks two versions share exactly, counting repeats.

    Args:
        old: The (label, content) pairs of the version last approved.
        new: The pairs of the version as it is now.

    Returns:
        (old pairs with no identical partner, new pairs with no identical partner).
    """
    spare = list(new)
    lost: list[tuple[str, str]] = []
    for pair in old:
        if pair in spare:
            spare.remove(pair)
        else:
            lost.append(pair)
    return lost, spare


def _take(pairs: list[tuple[str, str]], index: int, value: str) -> tuple[str, str] | None:
    """Remove and return the first pair whose label or content matches.

    Args:
        pairs: The pairs to search; the match is removed from it.
        index: 0 to match on the label, 1 to match on the content.
        value: What to match.

    Returns:
        The pair, or None when nothing matches.
    """
    for pair in pairs:
        if pair[index] == value:
            pairs.remove(pair)
            return pair
    return None


def loosened(old: CheckSnapshot, new: CheckSnapshot) -> list[str]:
    """Name every check the new version removed or altered.

    Adding a check is not listed. Renaming an example or rewording an
    invariant's description without touching what it checks is not listed.

    Args:
        old: The checks of the version last approved.
        new: The checks of the version as it is now.

    Returns:
        One line per removed or altered check; empty when nothing was loosened.
    """
    lines: list[str] = []
    lost, spare = _unmatched(old.examples, new.examples)
    for name, digest in lost:
        if _take(spare, 0, name):
            lines.append(f"example '{name}' now has a different input or expected output")
        elif not _take(spare, 1, digest):
            lines.append(f"example '{name}' was removed")
    lost, spare = _unmatched(old.invariants, new.invariants)
    for description, check in lost:
        same_description = _take(spare, 0, description)
        if same_description:
            if check and not same_description[1]:
                lines.append(f"invariant '{description}' no longer has a check")
            else:
                lines.append(f"invariant '{description}' has a different check")
        elif not check or not _take(spare, 1, check):
            lines.append(f"invariant '{description}' was removed")
    return lines


def read_approvals(path: Path) -> list[Approval]:
    """Read every recorded approval, oldest first.

    Args:
        path: The approvals file.

    Returns:
        The approvals; empty if the file does not exist.

    Raises:
        ConfigError: If a line is not a valid approval.
    """
    if not path.exists():
        return []
    approvals: list[Approval] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            approvals.append(Approval.model_validate_json(line))
        except ValidationError as e:
            raise ConfigError(
                f"{path}:{number}: not a valid approval ({e.error_count()} problem(s): "
                f"{e.errors()[0]['msg']}). Fix or remove the line; approvals are added with "
                "'axiom approve'."
            ) from e
    return approvals


def latest_approvals(path: Path) -> dict[str, Approval]:
    """Return the approval in force for each spec.

    Args:
        path: The approvals file.

    Returns:
        The most recent approval of each spec, keyed by the spec's name.

    Raises:
        ConfigError: If the file is not valid.
    """
    return {approval.spec: approval for approval in read_approvals(path)}


def state_of(spec: Spec, latest: dict[str, Approval]) -> ApprovalState:
    """Decide whether a spec, as it is now, has been approved.

    Only the most recent approval counts: going back to an older approved
    version is a change like any other and needs approving again.

    Args:
        spec: The spec as it is now.
        latest: The approval in force for each spec (see latest_approvals).

    Returns:
        The state, with what was loosened when the spec has changed.
    """
    last = latest.get(spec.spec_name)
    if last is None:
        return ApprovalState(approved=False, reason="no version of this spec has been approved")
    if last.spec_hash == spec_hash(spec):
        return ApprovalState(
            approved=True,
            reason=f"approved by {last.approved_by} on {last.approved_at.date().isoformat()}",
            last=last,
        )
    return ApprovalState(
        approved=False,
        reason=(
            f"the spec has changed since {last.approved_by} approved it on "
            f"{last.approved_at.date().isoformat()}"
        ),
        loosened=loosened(last.checks, snapshot(spec)),
        last=last,
    )


def approvals_path(settings: Settings) -> Path:
    """Find the approvals file of the project the settings were loaded from.

    Settings are found by searching parent directories, so a command run from
    a subdirectory must not look for approvals beside itself.

    Args:
        settings: Axiom settings.

    Returns:
        The approvals file beside the project's axiom.toml, or under the
        current directory when no axiom.toml was found.
    """
    root = settings.config_path.parent if settings.config_path else None
    return settings.get_approvals_path(root)


def state_for(spec: Spec, path: Path) -> ApprovalState:
    """Decide whether a spec has been approved, reading the approvals file.

    Args:
        spec: The spec as it is now.
        path: The approvals file.

    Returns:
        The state.

    Raises:
        ConfigError: If the approvals file is not valid.
    """
    return state_of(spec, latest_approvals(path))


def describe(state: ApprovalState, spec_path: str) -> list[str]:
    """Explain an unapproved spec in lines a person or an agent can act on.

    Args:
        state: The spec's approval state.
        spec_path: The spec file, as it should be typed in a command.

    Returns:
        The lines; empty when the spec is approved.
    """
    if state.approved:
        return []
    lines = [f"Spec not approved: {state.reason}."]
    if state.loosened:
        lines.append("Since the approved version:")
        lines += [f"  - {line}" for line in state.loosened]
    lines.append(
        f"A person must review the spec and run 'axiom approve {spec_path} --reason \"...\"'."
    )
    return lines


def agent_marker() -> str | None:
    """Name the environment variable that shows a coding agent is running this.

    A variable that is set but empty still counts: it was set by something.

    Returns:
        The variable's name, or None when none is set.
    """
    return next((name for name in AGENT_MARKERS if name in os.environ), None)


def record_approval(path: Path, spec: Spec, reason: str, approved_by: str) -> Approval:
    """Append an approval of a spec, as it is now, to the approvals file.

    Args:
        path: The approvals file; created with its directory if missing.
        spec: The spec being approved.
        reason: Why.
        approved_by: Who.

    Returns:
        The approval that was written.

    Raises:
        ConfigError: If the reason or the name is empty, or the file is not valid.
    """
    if not reason.strip():
        raise ConfigError("An approval needs a reason. Pass one with --reason.")
    if not approved_by.strip():
        raise ConfigError("An approval needs a name. Pass one with --by.")
    state = state_for(spec, path)
    approval = Approval(
        spec=spec.spec_name,
        spec_hash=spec_hash(spec),
        previous_hash=state.last.spec_hash if state.last else None,
        checks=snapshot(spec),
        loosened=state.loosened,
        reason=reason.strip(),
        approved_by=approved_by.strip(),
        approved_at=datetime.now(UTC).replace(microsecond=0),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    # A file edited by hand may not end with a newline; without one this record
    # would be joined to the last and neither could be read.
    existing = path.read_bytes() if path.exists() else b""
    separator = "\n" if existing and not existing.endswith(b"\n") else ""
    with path.open("a", encoding="utf-8") as f:
        f.write(separator + approval.model_dump_json() + "\n")
    logger.info("Spec approved", spec=spec.spec_name, by=approval.approved_by)
    return approval
