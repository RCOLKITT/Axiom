"""Hash-chained ledger of verification results.

Every recorded verification appends one JSON line holding the spec hash, the
code hash, the per-check counts and the hash of the previous line. Editing,
removing or reordering an earlier line breaks the chain.

The chain cannot detect truncation of its tail or a full rewrite on its own.
Pinning the head hash somewhere else (a commit, a CI log) closes that gap.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ValidationError

from axiom import __version__ as AXIOM_VERSION
from axiom._generated import hash_content
from axiom.errors import AxiomError
from axiom.gate import final_decision
from axiom.spec.models import Spec
from axiom.verify.coverage import checks_run, review_checks_run
from axiom.verify.models import CheckStatus, VerificationResult

if TYPE_CHECKING:
    from axiom.verify.adversarial import AdversarialResult
    from axiom.verify.cross_vendor import CrossVendorResult

logger = structlog.get_logger()

GENESIS_HASH = "0" * 64


class CheckCounts(BaseModel):
    """Outcome counts for one kind of check.

    Attributes:
        passed: Checks that ran and passed.
        failed: Checks that ran and failed.
        errored: Checks that could not complete.
        skipped: Checks that were defined but did not run.
    """

    passed: int = 0
    failed: int = 0
    errored: int = 0
    skipped: int = 0


class AdversarialCounts(BaseModel):
    """Outcome counts for an adversarial review.

    Attributes:
        model: The model that proposed the inputs.
        proposed: Inputs the model proposed.
        confirmed: Inputs that ran and violated an invariant.
        rejected: Inputs that ran and satisfied every invariant.
        raised: Inputs on which the code raised an exception (not judged).
        invalid: Inputs that did not fit the interface and were not run.
        incomplete: Inputs the code did not return from. Absent when there were none.
    """

    model: str
    proposed: int
    confirmed: int
    rejected: int
    raised: int
    invalid: int
    incomplete: int | None = None


class CrossVendorCounts(BaseModel):
    """Outcome counts for a cross-vendor verification.

    Attributes:
        model: The independent model that wrote the tests.
        provider: That model's provider.
        proposed: Tests the model wrote.
        agreed: Tests the code passed.
        disputed: Tests the code failed.
        unsound: Tests thrown out because the spec contradicts their expectation.
        invalid: Tests thrown out because they did not fit the interface.
        incomplete: Tests the code did not return from. Absent when there were none.
    """

    model: str
    provider: str
    proposed: int
    agreed: int
    disputed: int
    unsound: int
    invalid: int
    incomplete: int | None = None


class GateCounts(BaseModel):
    """What the quality gate let through for a verification.

    Attributes:
        tolerated: Findings within the allowance for their severity.
        exempted: Findings covered by an exemption.
        accepted: Findings a person accepted as false positives; None when there
            were none, so entries without any hash as they did before.
    """

    tolerated: int = 0
    exempted: int = 0
    accepted: int | None = None


class LedgerEntry(BaseModel):
    """One recorded verification.

    Attributes:
        index: Position in the ledger, starting at 0.
        timestamp: When the verification was recorded (UTC, ISO 8601).
        spec_name: Name of the spec that was verified.
        spec_hash: SHA-256 of the parsed spec.
        code_hash: SHA-256 of the code that was verified.
        axiom_version: Axiom version that ran the verification.
        success: Whether the verification passed overall.
        examples: Outcome counts for examples.
        invariants: Outcome counts for invariants.
        performance: Outcome counts for performance checks.
        adversarial: Adversarial review counts, absent if no review ran.
        adversarial_error: Why a requested adversarial review did not run, if it did not.
        cross_vendor: Cross-vendor verification counts, absent if none ran.
        cross_vendor_error: Why a requested cross-vendor verification did not run, if it did not.
        constitution_hash: SHA-256 of the constitution file in force, absent if there was none.
        constitution_violations: How many constitution rules were broken, absent if none.
        gate: Findings the quality gate tolerated or exempted, absent if there were none.
        code_not_run: True when a constitution rule kept the code from being executed.
        not_assessed: How many checks or rules were asked for but never ran, absent if none.
        nothing_verified: True when the entry succeeded only because no check ran.
        spec_approved: Whether a person had approved the spec version verified;
            absent when the project does not require approval.
            When present, the code was not run.
        prev_hash: Hash of the previous entry, or GENESIS_HASH for the first.
        entry_hash: SHA-256 of every other field in this entry.
    """

    index: int
    timestamp: str
    spec_name: str
    spec_hash: str
    code_hash: str
    axiom_version: str
    success: bool
    examples: CheckCounts
    invariants: CheckCounts
    performance: CheckCounts
    adversarial: AdversarialCounts | None = None
    adversarial_error: str | None = None
    cross_vendor: CrossVendorCounts | None = None
    cross_vendor_error: str | None = None
    constitution_hash: str | None = None
    constitution_violations: int | None = None
    gate: GateCounts | None = None
    code_not_run: bool | None = None
    not_assessed: int | None = None
    nothing_verified: bool | None = None
    spec_approved: bool | None = None
    prev_hash: str
    entry_hash: str


class ChainStatus(BaseModel):
    """Result of checking a ledger's hash chain.

    Attributes:
        valid: Whether every entry links correctly to the one before it.
        entries: Number of entries that were checked and found intact.
        head_hash: Hash of the last intact entry, or GENESIS_HASH if none.
        broken_at: Zero-based line number of the first bad entry, if any.
        reason: Why the chain is broken, if it is.
    """

    valid: bool
    entries: int
    head_hash: str
    broken_at: int | None = None
    reason: str | None = None


def _hash_payload(payload: dict[str, Any]) -> str:
    """Hash an entry's fields, excluding the entry hash itself.

    Args:
        payload: Entry fields without "entry_hash".

    Returns:
        SHA-256 hex digest of the canonical JSON form.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _entry_digest(entry: LedgerEntry) -> str:
    """Recompute an entry's hash from its other fields.

    Absent optional fields are left out, so entries written before a field
    existed keep the hash they were recorded with.

    Args:
        entry: The entry to hash.

    Returns:
        SHA-256 hex digest of the entry's contents.
    """
    return _hash_payload(entry.model_dump(exclude={"entry_hash"}, exclude_none=True))


def _count(statuses: list[CheckStatus]) -> CheckCounts:
    """Tally check statuses.

    Args:
        statuses: Status of each check of one kind.

    Returns:
        Counts by outcome.
    """
    return CheckCounts(
        passed=statuses.count(CheckStatus.PASSED),
        failed=statuses.count(CheckStatus.FAILED),
        errored=statuses.count(CheckStatus.ERROR),
        skipped=statuses.count(CheckStatus.SKIPPED),
    )


def _read_lines(path: Path) -> list[str]:
    """Read the non-empty lines of a ledger file.

    Args:
        path: Ledger file path.

    Returns:
        Lines in file order, or an empty list if the file does not exist.
    """
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_entries(path: Path) -> list[LedgerEntry]:
    """Read all entries from a ledger.

    Args:
        path: Ledger file path.

    Returns:
        Entries in the order they were recorded.

    Raises:
        AxiomError: If a line is not a valid ledger entry.
    """
    entries: list[LedgerEntry] = []
    for number, line in enumerate(_read_lines(path)):
        try:
            entries.append(LedgerEntry.model_validate_json(line))
        except ValidationError as e:
            raise AxiomError(
                f"{path}: line {number + 1} is not a valid ledger entry. "
                "Run 'axiom ledger verify' to find where the ledger was damaged."
            ) from e
    return entries


def verify_chain(path: Path) -> ChainStatus:
    """Check that every ledger entry is intact and linked to its predecessor.

    Args:
        path: Ledger file path.

    Returns:
        Chain status, naming the first bad line if the chain is broken.
    """
    return _chain_status(_read_lines(path))


def _chain_status(lines: list[str]) -> ChainStatus:
    """Check the hash chain of ledger lines already read.

    Args:
        lines: The ledger's non-empty lines, in file order.

    Returns:
        Whether every entry links to the one before it.
    """
    prev_hash = GENESIS_HASH
    for number, line in enumerate(lines):
        reason: str | None = None
        try:
            entry = LedgerEntry.model_validate_json(line)
        except ValidationError:
            reason = "entry is not valid JSON or is missing fields"
        else:
            if entry.index != number:
                reason = f"expected index {number}, found {entry.index}"
            elif entry.prev_hash != prev_hash:
                reason = "previous-entry hash does not match the entry before it"
            elif _entry_digest(entry) != entry.entry_hash:
                reason = "entry contents do not match its recorded hash"

        if reason:
            return ChainStatus(
                valid=False, entries=number, head_hash=prev_hash, broken_at=number, reason=reason
            )
        prev_hash = entry.entry_hash

    return ChainStatus(valid=True, entries=len(lines), head_hash=prev_hash)


def read_checked(path: Path) -> tuple[ChainStatus, list[LedgerEntry]]:
    """Read a ledger once and return its integrity check with the entries checked.

    Args:
        path: Ledger file path.

    Returns:
        The chain status, and the entries of that same read if the chain is intact;
        no entries otherwise.
    """
    lines = _read_lines(path)
    status = _chain_status(lines)
    if not status.valid:
        return status, []
    return status, [LedgerEntry.model_validate_json(line) for line in lines]


def spec_hash(spec: Spec) -> str:
    """Hash a parsed spec the way the ledger records it.

    Args:
        spec: The parsed spec.

    Returns:
        SHA-256 of the spec's canonical JSON, so formatting and comments do not count.
    """
    spec_json = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hash_content(spec_json)


def record_verification(
    path: Path,
    spec: Spec,
    code: str,
    result: VerificationResult,
    adversarial: AdversarialResult | None = None,
    adversarial_error: str | None = None,
    cross_vendor: CrossVendorResult | None = None,
    cross_vendor_error: str | None = None,
    spec_approved: bool | None = None,
) -> LedgerEntry:
    """Append a verification result to the ledger.

    Args:
        path: Ledger file path. Created if it does not exist.
        spec: The spec that was verified.
        code: The exact code that was verified.
        result: The verification outcome.
        adversarial: The adversarial review outcome, if one ran.
        adversarial_error: Why a requested review did not run. Marks the entry as failed.
        cross_vendor: The cross-vendor verification outcome, if one ran.
        cross_vendor_error: Why a requested cross-vendor verification did not run.
            Marks the entry as failed.
        spec_approved: Whether a person had approved this version of the spec;
            None when the project does not require approval.

    Returns:
        The entry that was appended.

    Raises:
        AxiomError: If the existing ledger's last line is damaged.
    """
    lines = _read_lines(path)
    prev_hash = GENESIS_HASH
    if lines:
        try:
            prev_hash = LedgerEntry.model_validate_json(lines[-1]).entry_hash
        except ValidationError as e:
            raise AxiomError(
                f"{path}: the last ledger entry is damaged, so a new entry cannot be linked "
                "to it. Run 'axiom ledger verify' to inspect the ledger."
            ) from e

    # The gate judges the review findings together with the ones verification recorded.
    decision = final_decision(result, date.today(), adversarial, cross_vendor)
    payload: dict[str, Any] = {
        "index": len(lines),
        "timestamp": datetime.now(UTC).isoformat(),
        "spec_name": result.spec_name,
        "spec_hash": spec_hash(spec),
        "code_hash": hash_content(code),
        "axiom_version": AXIOM_VERSION,
        "success": result.success
        and decision.passed
        and not adversarial_error
        and not cross_vendor_error,
        "examples": _count([r.status for r in result.example_results]).model_dump(),
        "invariants": _count([r.status for r in result.invariant_results]).model_dump(),
        "performance": _count([r.status for r in result.performance_results]).model_dump(),
        "prev_hash": prev_hash,
    }
    if spec_approved is not None:
        payload["spec_approved"] = spec_approved
    if adversarial_error:
        payload["adversarial_error"] = adversarial_error
    if adversarial:
        from axiom.verify.adversarial import inputs_confirmed

        payload["adversarial"] = AdversarialCounts(
            model=adversarial.model,
            proposed=adversarial.proposed,
            confirmed=inputs_confirmed(adversarial),
            rejected=adversarial.rejected,
            raised=len(adversarial.raised),
            invalid=adversarial.invalid,
            incomplete=len(adversarial.incomplete) or None,
        ).model_dump(exclude_none=True)
    if result.constitution_hash:
        payload["constitution_hash"] = result.constitution_hash
    if result.constitution_violations:
        payload["constitution_violations"] = len(result.constitution_violations)
    if not result.code_was_run:
        payload["code_not_run"] = True
    if result.not_assessed:
        payload["not_assessed"] = len(result.not_assessed)
    if (
        payload["success"]
        and not checks_run(result)
        and not review_checks_run(adversarial, cross_vendor)
    ):
        payload["nothing_verified"] = True
    if decision.tolerated or decision.exempted or decision.accepted:
        payload["gate"] = GateCounts(
            tolerated=len(decision.tolerated),
            exempted=len(decision.exempted),
            accepted=len(decision.accepted) or None,
        ).model_dump(exclude_none=True)
    if cross_vendor_error:
        payload["cross_vendor_error"] = cross_vendor_error
    if cross_vendor:
        payload["cross_vendor"] = CrossVendorCounts(
            model=cross_vendor.model,
            provider=cross_vendor.provider,
            proposed=cross_vendor.proposed,
            agreed=cross_vendor.agreed,
            disputed=len(cross_vendor.disputed),
            unsound=cross_vendor.unsound,
            invalid=cross_vendor.invalid,
            incomplete=len(cross_vendor.incomplete) or None,
        ).model_dump(exclude_none=True)
    entry = LedgerEntry(**payload, entry_hash=_hash_payload(payload))

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(entry.model_dump_json(exclude_none=True) + "\n")

    logger.debug("Recorded verification", spec=entry.spec_name, index=entry.index)
    return entry
