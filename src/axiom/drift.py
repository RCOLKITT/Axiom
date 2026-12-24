"""Tell whether each spec and its code still match what was last verified.

Nothing is run. The verification ledger records the exact spec and code every
verification judged; this module compares those records with the files as they
are now. A spec whose code, text or constitution has changed since it last
passed has drifted, whoever or whatever changed it.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from axiom._generated import hash_content
from axiom.approval import Approval, latest_approvals, state_of
from axiom.config.settings import Settings
from axiom.constitution import constitution_hash
from axiom.errors import AxiomError, ConfigError, SpecParseError, SpecValidationError
from axiom.hook import code_for_spec
from axiom.spec import parse_spec_file
from axiom.spec.models import Spec
from axiom.verify.ledger import LedgerEntry, read_checked, spec_hash

logger = structlog.get_logger()


class DriftError(AxiomError):
    """Raised when drift cannot be judged, because the ledger cannot be trusted."""


class Status(StrEnum):
    """Where a spec and its code stand. Every item has exactly one."""

    VERIFIED = "verified"
    DRIFT = "drift"
    UNAPPROVED = "unapproved"
    UNVERIFIED = "unverified"
    UNIMPLEMENTED = "unimplemented"
    UNDOCUMENTED = "undocumented"
    INVALID = "invalid"


class Item(BaseModel):
    """One spec and code pair, or one half of a pair that is missing the other.

    Attributes:
        status: Where it stands.
        spec: The spec's name, absent for undocumented code.
        spec_path: The spec file, relative to the project, absent for undocumented code.
        code_path: The code file, relative to the project, absent for an unimplemented spec.
        reason: Why it has this status, for a person to read.
        changed: For drift, what differs from the last passing verification:
            any of "spec", "code" and "constitution".
        loosened: For an unapproved spec, the checks it removed or altered
            since the version a person last approved.
        verified_at: When the verification this status rests on was recorded.
        action: What to do about it; absent when nothing needs doing.
    """

    status: Status
    spec: str | None = None
    spec_path: str | None = None
    code_path: str | None = None
    reason: str
    changed: list[str] = Field(default_factory=list)
    loosened: list[str] = Field(default_factory=list)
    verified_at: str | None = None
    action: str | None = None


class DriftReport(BaseModel):
    """Every spec and code file in a project, each with its status.

    Attributes:
        items: One per spec and code pair, undocumented file, and invalid spec.
        not_tracked: Specs left out, each with the reason.
        ledger_entries: How many verifications the ledger holds.
    """

    items: list[Item] = Field(default_factory=list)
    not_tracked: list[str] = Field(default_factory=list)
    ledger_entries: int = 0

    def count(self, status: Status) -> int:
        """Count the items with one status.

        Args:
            status: The status to count.

        Returns:
            How many items have it.
        """
        return sum(1 for item in self.items if item.status is status)


def _passed(entry: LedgerEntry) -> bool:
    """Tell whether a ledger entry records checks that ran and passed.

    Args:
        entry: The ledger entry.

    Returns:
        False for a failure and for a run that verified nothing.
    """
    return entry.success and not entry.nothing_verified and not entry.code_not_run


def judge(
    entries: list[LedgerEntry], current_spec: str, current_code: str, constitution: str | None
) -> tuple[Status, str, list[str], str | None]:
    """Decide where one spec and code pair stands from the spec's ledger entries.

    Args:
        entries: The ledger entries for this spec, oldest first.
        current_spec: Hash of the spec as it is now.
        current_code: Hash of the code as it is now.
        constitution: Hash of the constitution as it is now, or None if there is none.

    Returns:
        (status, reason, what changed, when the deciding verification was recorded).
    """
    exact = [e for e in entries if e.spec_hash == current_spec and e.code_hash == current_code]
    if exact:
        latest = exact[-1]
        if not latest.success:
            return Status.UNVERIFIED, "failed its last verification", [], latest.timestamp
        if not _passed(latest):
            reason = "its last verification ran no check against the code"
            return Status.UNVERIFIED, reason, [], latest.timestamp
        if latest.constitution_hash != constitution:
            reason = "the constitution has changed since it was verified"
            return Status.DRIFT, reason, ["constitution"], latest.timestamp
        return Status.VERIFIED, "matches its last verification, which passed", [], latest.timestamp
    passing = [e for e in entries if _passed(e)]
    if not passing:
        reason = "never verified" if not entries else "no verification of it has passed"
        return Status.UNVERIFIED, reason, [], None
    last = passing[-1]
    changed = [
        name
        for name, differs in (
            ("spec", last.spec_hash != current_spec),
            ("code", last.code_hash != current_code),
            ("constitution", last.constitution_hash != constitution),
        )
        if differs
    ]
    described = " and ".join(part for part in changed if part != "constitution") or "files"
    return Status.DRIFT, f"the {described} changed since it last passed", changed, last.timestamp


def _undocumented(root: Path, settings: Settings, claimed: set[Path]) -> list[Item]:
    """Find generated Python files that no spec accounts for.

    Args:
        root: The project directory.
        settings: Axiom settings.
        claimed: Code files a spec covers.

    Returns:
        One item per file directly in the generated directory with no spec.
    """
    generated = settings.get_generated_dir(root)
    if not generated.is_dir():
        return []
    return [
        Item(
            status=Status.UNDOCUMENTED,
            code_path=path.relative_to(root).as_posix(),
            reason="no spec covers this file",
            action="Write a spec for it ('axiom infer'), or delete it.",
        )
        for path in sorted(generated.glob("*.py"))
        if path.name != "__init__.py" and path.resolve() not in claimed
    ]


def _action(status: Status, spec_path: str, changed: list[str], code: str | None) -> str | None:
    """Say what to do about a spec and code pair.

    Args:
        status: Where the pair stands.
        spec_path: The spec file, relative to the project.
        changed: What changed, for drift.
        code: The code file to name in the command, for code that is not the
            spec's generated file; None for the generated file.

    Returns:
        The next step, or None when the pair is verified.
    """
    if status is Status.VERIFIED:
        return None
    verify = f"axiom verify {spec_path}" + (f" --code {code}" if code else "")
    if status is Status.DRIFT and "spec" in changed and "code" not in changed:
        if code:
            return f"Update {code} to match the spec, then run '{verify}'."
        return f"Run 'axiom build {spec_path}' to regenerate, or '{verify}' if the code is right."
    return f"Run '{verify}' to check it and record the result."


def _mapped_paths(root: Path, settings: Settings, spec_file: Path) -> list[Path]:
    """List the code files the project maps to a spec, whether or not they exist.

    Args:
        root: The project directory.
        settings: Axiom settings.
        spec_file: The spec file, resolved.

    Returns:
        The resolved path of each mapping under [hook.code] that names this spec.
    """
    return [
        (root / code).resolve()
        for code, mapped in settings.hook.code.items()
        if (root / mapped).resolve() == spec_file
    ]


def _claimed_elsewhere(root: Path, settings: Settings, scanned: Path) -> set[Path]:
    """Find code covered by specs outside the directory being reported on.

    Args:
        root: The project directory.
        settings: Axiom settings.
        scanned: The directory whose specs the report covers.

    Returns:
        Code files that specs elsewhere in the project's spec directory cover.
        Specs that cannot be read claim nothing.
    """
    claimed: set[Path] = set()
    project_specs = settings.get_spec_dir(root).resolve()
    if not project_specs.is_dir():
        return claimed
    for spec_file in project_specs.rglob("*.axiom"):
        spec_file = spec_file.resolve()
        if spec_file.is_relative_to(scanned):
            continue
        try:
            spec = parse_spec_file(spec_file)
        except (SpecParseError, SpecValidationError):
            continue
        claimed.update(code_for_spec(root, settings, spec_file, spec))
    return claimed


def _generated_file(root: Path, settings: Settings, spec: Spec) -> Path:
    """Name the file a spec is generated into.

    Args:
        root: The project directory.
        settings: Axiom settings.
        spec: The parsed spec.

    Returns:
        The resolved path, whether or not the file exists.
    """
    return (settings.get_generated_dir(root) / f"{spec.metadata.name}.py").resolve()


def check_drift(root: Path, settings: Settings, spec_dir: Path | None = None) -> DriftReport:
    """Give every spec and code file in a project its status.

    Args:
        root: The project directory.
        settings: Axiom settings.
        spec_dir: Where to look for specs; the project's spec directory by default.

    Returns:
        The report. Reading it runs no code and calls no model.

    Raises:
        DriftError: If the ledger fails its integrity check, since every status
            rests on it.
    """
    root = root.resolve()
    ledger_path = settings.get_ledger_path(root)
    chain, entries = read_checked(ledger_path)
    if not chain.valid:
        raise DriftError(
            f"The ledger ({ledger_path}) fails its integrity check: {chain.reason}. "
            "Drift is judged from the ledger, so it cannot be judged. "
            "Run 'axiom ledger verify' to see where it was changed."
        )
    by_spec: dict[str, list[LedgerEntry]] = {}
    for entry in entries:
        by_spec.setdefault(entry.spec_name, []).append(entry)
    constitution = constitution_hash(settings.get_constitution_path(root))
    approvals: dict[str, Approval] | None = None
    if settings.approval.required:
        try:
            approvals = latest_approvals(settings.get_approvals_path(root))
        except ConfigError as error:
            raise DriftError(
                f"{error} With approval required, no spec can be judged until it is readable."
            ) from error

    report = DriftReport(ledger_entries=len(entries))
    claimed: set[Path] = set()
    directory = (spec_dir or settings.get_spec_dir(root)).resolve()
    for spec_file in sorted(directory.rglob("*.axiom")):
        spec_file = spec_file.resolve()
        shown = (
            spec_file.relative_to(root).as_posix()
            if spec_file.is_relative_to(root)
            else str(spec_file)
        )
        try:
            spec = parse_spec_file(spec_file)
        except (SpecParseError, SpecValidationError) as error:
            report.items.append(
                Item(
                    status=Status.INVALID,
                    spec_path=shown,
                    reason=f"the spec cannot be read: {error}",
                    action="Fix the spec.",
                )
            )
            continue
        target = spec.metadata.target or "python:function"
        if not target.startswith("python"):
            report.not_tracked.append(
                f"{shown}: drift is tracked for Python targets only ({target})"
            )
            continue
        code_files = code_for_spec(root, settings, spec_file, spec)
        claimed.update(code_files)
        generated = _generated_file(root, settings, spec)
        for missing in _mapped_paths(root, settings, spec_file):
            if not missing.is_file() and missing.is_relative_to(root):
                report.items.append(
                    Item(
                        status=Status.UNIMPLEMENTED,
                        spec=spec.spec_name,
                        spec_path=shown,
                        code_path=missing.relative_to(root).as_posix(),
                        reason="the file mapped to this spec does not exist",
                        action="Restore the file, or remove its line from [hook.code] in axiom.toml.",
                    )
                )
        if not code_files:
            report.items.append(
                Item(
                    status=Status.UNIMPLEMENTED,
                    spec=spec.spec_name,
                    spec_path=shown,
                    reason="the spec has no code",
                    action=f"Run 'axiom build {shown}'.",
                )
            )
            continue
        current_spec = spec_hash(spec)
        approval = state_of(spec, approvals) if approvals is not None else None
        for code_file in code_files:
            current_code = hash_content(code_file.read_text(encoding="utf-8"))
            shown_code = code_file.relative_to(root).as_posix()
            status, reason, changed, when = judge(
                by_spec.get(spec.spec_name, []), current_spec, current_code, constitution
            )
            if approval is not None and not approval.approved:
                # Whatever the ledger says, it was not judged against a spec a person agreed to.
                report.items.append(
                    Item(
                        status=Status.UNAPPROVED,
                        spec=spec.spec_name,
                        spec_path=shown,
                        code_path=shown_code,
                        reason=approval.reason,
                        loosened=approval.loosened,
                        verified_at=when,
                        action=(
                            f"A person must review the spec, then run "
                            f"'axiom approve {shown} --reason \"...\"'."
                        ),
                    )
                )
                continue
            report.items.append(
                Item(
                    status=status,
                    spec=spec.spec_name,
                    spec_path=shown,
                    code_path=shown_code,
                    reason=reason,
                    changed=changed,
                    verified_at=when,
                    action=_action(
                        status, shown, changed, None if code_file == generated else shown_code
                    ),
                )
            )
    report.items += _undocumented(
        root, settings, claimed | _claimed_elsewhere(root, settings, directory)
    )
    return report
