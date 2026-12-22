"""False-positive memory: findings a person has judged acceptable.

The adversarial review and the cross-vendor tests are written by a model, so
some of what they report is wrong: an input outside the intended domain, or an
expectation the spec never stated. A person can accept such a finding once, with
a reason, and it stops failing the spec.

A decision is tied to the finding, not to the code. Its identity is a hash of the
spec's name, the kind of check, the input, and the invariant check or expected
result it was judged against. Regenerated code that trips the same finding stays
accepted; changing the invariant, or a different input, is a new finding.

Decisions are appended to ``.axiom/decisions.jsonl``, which is meant to be
committed and reviewed like the constitution. Accepting never deletes anything:
revoking a decision appends a second record.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from axiom.errors import ConfigError

if TYPE_CHECKING:
    from axiom.gate import GateDecision
    from axiom.verify.adversarial import Counterexample
    from axiom.verify.cross_vendor import Dispute

logger = structlog.get_logger()

# How much of a finding's id is shown, and the fewest characters accepted when one is typed.
SHORT_ID_LENGTH = 12
MIN_ID_PREFIX = 6

AcceptableRule = Literal["adversarial", "cross_vendor"]


class Decision(BaseModel):
    """One recorded judgement about a finding.

    Attributes:
        id: The finding's identity (see fingerprint).
        action: "accept" to stop the finding failing the spec, "revoke" to undo that.
        spec: Name of the spec the finding is for.
        rule: The check that produced the finding.
        finding: The finding's message when the decision was made.
        reason: Why the person decided this.
        decided_by: Who decided.
        decided_at: When, in UTC.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    action: Literal["accept", "revoke"]
    spec: str
    rule: AcceptableRule
    finding: str
    reason: str
    decided_by: str
    decided_at: datetime


class PendingFinding(BaseModel):
    """A finding from the latest verification of a spec that a person could accept.

    Attributes:
        id: The finding's identity.
        spec: Name of the spec.
        rule: The check that produced it.
        message: What was found.
    """

    id: str
    spec: str
    rule: AcceptableRule
    message: str


def fingerprint(spec_name: str, rule: str, inputs: dict[str, Any], judged_against: str) -> str:
    """Compute a finding's identity.

    Args:
        spec_name: Name of the spec.
        rule: The check that produced the finding.
        inputs: The input the code was run on.
        judged_against: The invariant check expression, or the expected result.

    Returns:
        A SHA-256 hex digest that is the same whenever these four are the same.
    """
    canonical = json.dumps(
        {"spec": spec_name, "rule": rule, "input": inputs, "against": judged_against},
        sort_keys=True,
        default=repr,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def counterexample_id(spec_name: str, counterexample: Counterexample) -> str:
    """Identify an adversarial counterexample by its input and the invariant it broke.

    Args:
        spec_name: Name of the spec.
        counterexample: The confirmed counterexample.

    Returns:
        The finding's identity.
    """
    return fingerprint(spec_name, "adversarial", counterexample.input, counterexample.check)


def dispute_id(spec_name: str, dispute: Dispute) -> str:
    """Identify a disputed independent test by its input and what it expected.

    Args:
        spec_name: Name of the spec.
        dispute: The disputed test.

    Returns:
        The finding's identity.
    """
    return fingerprint(spec_name, "cross_vendor", dispute.input, dispute.expected)


def short_id(finding_id: str) -> str:
    """Shorten a finding's identity for display.

    Args:
        finding_id: The full identity.

    Returns:
        Its first characters.
    """
    return finding_id[:SHORT_ID_LENGTH]


def read_decisions(path: Path) -> list[Decision]:
    """Read every recorded decision, oldest first.

    Args:
        path: The decisions file.

    Returns:
        The decisions; empty if the file does not exist.

    Raises:
        ConfigError: If a line is not a valid decision.
    """
    if not path.exists():
        return []
    decisions: list[Decision] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            decisions.append(Decision.model_validate_json(line))
        except ValidationError as e:
            raise ConfigError(
                f"{path}:{number}: not a valid decision ({e.error_count()} problem(s): "
                f"{e.errors()[0]['msg']}). Fix or remove the line; decisions are added with "
                "'axiom decisions accept'."
            ) from e
    return decisions


def load_accepted(path: Path) -> dict[str, Decision]:
    """Return the decisions currently in force.

    Args:
        path: The decisions file.

    Returns:
        The latest "accept" for each finding that has not since been revoked,
        keyed by the finding's identity.

    Raises:
        ConfigError: If the file is not valid.
    """
    accepted: dict[str, Decision] = {}
    for decision in read_decisions(path):
        if decision.action == "accept":
            accepted[decision.id] = decision
        else:
            accepted.pop(decision.id, None)
    return accepted


def record_decision(
    path: Path,
    action: Literal["accept", "revoke"],
    finding: PendingFinding,
    reason: str,
    decided_by: str,
) -> Decision:
    """Append a decision to the decisions file.

    Args:
        path: The decisions file; created with its directory if missing.
        action: "accept" or "revoke".
        finding: The finding being decided.
        reason: Why.
        decided_by: Who.

    Returns:
        The decision that was written.

    Raises:
        ConfigError: If the reason or the name is empty.
    """
    if not reason.strip():
        raise ConfigError("A decision needs a reason. Pass one with --reason.")
    if not decided_by.strip():
        raise ConfigError("A decision needs a name. Pass one with --by.")
    decision = Decision(
        id=finding.id,
        action=action,
        spec=finding.spec,
        rule=finding.rule,
        finding=finding.message,
        reason=reason.strip(),
        decided_by=decided_by.strip(),
        decided_at=datetime.now(UTC).replace(microsecond=0),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(decision.model_dump_json() + "\n")
    logger.info("Decision recorded", action=action, spec=finding.spec, id=short_id(finding.id))
    return decision


def _pending_path(cache_dir: Path, spec_name: str) -> Path:
    return cache_dir / "findings" / f"{spec_name}.json"


def remember_pending(
    cache_dir: Path, spec_name: str, decision: GateDecision
) -> list[PendingFinding]:
    """Save the findings a person could accept from a spec's latest verification.

    The file replaces the one from the previous run, so it never offers a
    finding the latest run did not produce.

    Args:
        cache_dir: The cache directory.
        spec_name: Name of the spec.
        decision: The gate's decision for the run.

    Returns:
        The findings that fail the spec and can be accepted.
    """
    pending = [
        PendingFinding(
            id=finding.fingerprint,
            spec=spec_name,
            rule=finding.rule,  # type: ignore[arg-type]
            message=finding.message,
        )
        for finding in decision.blocking
        if finding.fingerprint
    ]
    path = _pending_path(cache_dir, spec_name)
    if pending:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps([item.model_dump() for item in pending], indent=2), encoding="utf-8"
        )
    elif path.exists():
        path.unlink()
    return pending


def read_pending(cache_dir: Path) -> list[PendingFinding]:
    """Read the findings a person could accept, across all specs.

    Args:
        cache_dir: The cache directory.

    Returns:
        The findings from each spec's latest verification. A file that cannot be
        read is skipped: it is a cache, and the next verification rewrites it.
    """
    directory = cache_dir / "findings"
    if not directory.is_dir():
        return []
    pending: list[PendingFinding] = []
    for path in sorted(directory.glob("*.json")):
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
            pending += [PendingFinding.model_validate(item) for item in items]
        except (OSError, ValueError) as e:
            logger.warning("Skipping unreadable findings file", path=str(path), error=str(e))
    return pending


def match_id[T: (PendingFinding, Decision)](prefix: str, candidates: list[T]) -> T:
    """Find the one candidate whose identity starts with what was typed.

    Args:
        prefix: The start of a finding's identity.
        candidates: The findings or decisions to search.

    Returns:
        The single match.

    Raises:
        ConfigError: If the prefix is too short, matches nothing, or matches
            more than one finding.
    """
    prefix = prefix.strip().lower()
    if len(prefix) < MIN_ID_PREFIX:
        raise ConfigError(
            f"'{prefix}' is too short to identify a finding. "
            f"Give at least {MIN_ID_PREFIX} characters of its id."
        )
    by_id = {candidate.id: candidate for candidate in candidates if candidate.id.startswith(prefix)}
    if not by_id:
        raise ConfigError(
            f"No finding has an id starting with '{prefix}'. "
            "Run 'axiom decisions pending' to see the findings that can be accepted, "
            "or 'axiom decisions list' for the ones already accepted."
        )
    if len(by_id) > 1:
        raise ConfigError(
            f"'{prefix}' matches {len(by_id)} findings. Give more characters of the id."
        )
    return next(iter(by_id.values()))


def format_pending(pending: list[PendingFinding]) -> list[str]:
    """Tell the user how to accept findings that failed a spec.

    Args:
        pending: The findings that can be accepted.

    Returns:
        Lines for the terminal; empty if there is nothing to accept.
    """
    if not pending:
        return []
    lines = ["If a finding below is a false positive, accept it so it stops failing the spec:"]
    lines += [f"  {short_id(item.id)}  {item.message}" for item in pending]
    lines.append('  axiom decisions accept <id> --reason "why it is acceptable"')
    return lines
