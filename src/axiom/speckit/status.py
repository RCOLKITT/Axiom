"""Report, per Spec Kit feature, what Axiom has verified.

Nothing is run. Each feature's Axiom specs are judged against the
verification ledger exactly as 'axiom drift' judges them.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from axiom.config import Settings
from axiom.drift import Status, check_drift
from axiom.errors import SpecParseError, SpecValidationError
from axiom.spec.parser import parse_spec_file
from axiom.speckit.reader import Project

_STORY_TAG = "speckit:US"


class SpecStatus(BaseModel):
    """Where one Axiom spec of a feature stands.

    Attributes:
        spec_path: The spec file, relative to the project.
        code_path: The code it is checked against, when it has any.
        status: The drift status: verified, drift, unverified and so on.
        reason: Why it has that status.
        stories: The user stories the spec is tagged with.
        examples: How many examples the spec holds.
        checks: How many of its invariants have a checkable expression.
    """

    spec_path: str
    code_path: str | None = None
    status: str
    reason: str
    stories: list[str] = Field(default_factory=list)
    examples: int = 0
    checks: int = 0


class FeatureStatus(BaseModel):
    """What a Spec Kit feature holds and how much of it is verified.

    Attributes:
        name: The feature directory name.
        title: The feature's title.
        stories: Number of user stories.
        scenarios: Number of acceptance scenarios.
        requirements: Number of FR- requirements.
        unclear: Requirements still marked NEEDS CLARIFICATION.
        tasks: Number of tasks.
        tasks_done: Number of ticked tasks.
        specs: The feature's Axiom specs.
        stories_without_spec: User stories no Axiom spec is tagged with.
        verified: True when the feature has specs and every one is verified.
    """

    name: str
    title: str | None = None
    stories: int = 0
    scenarios: int = 0
    requirements: int = 0
    unclear: int = 0
    tasks: int = 0
    tasks_done: int = 0
    specs: list[SpecStatus] = Field(default_factory=list)
    stories_without_spec: list[str] = Field(default_factory=list)
    verified: bool = False


def _contents(spec_file: Path) -> tuple[list[str], int, int]:
    """Read what a spec is tagged with and how much it checks.

    Args:
        spec_file: The spec file.

    Returns:
        Story identifiers from its 'speckit:US<n>' tags, its number of
        examples and its number of checked invariants; empty if it cannot be read.
    """
    try:
        spec = parse_spec_file(spec_file)
    except (SpecParseError, SpecValidationError):
        return [], 0, 0
    stories = [tag.split(":", 1)[1] for tag in spec.metadata.tags if tag.startswith(_STORY_TAG)]
    return stories, len(spec.examples), sum(1 for item in spec.invariants if item.check)


def project_status(root: Path, settings: Settings, project: Project) -> list[FeatureStatus]:
    """Judge every feature's Axiom specs against the ledger.

    Args:
        root: The project directory.
        settings: Axiom settings.
        project: The Spec Kit project, as read.

    Returns:
        One status per feature, in directory order.

    Raises:
        DriftError: If the ledger, constitution or approvals cannot be trusted.
    """
    root = root.resolve()
    statuses: list[FeatureStatus] = []
    for feature in project.features:
        status = FeatureStatus(
            name=feature.name,
            title=feature.title,
            stories=len(feature.stories),
            scenarios=len(feature.scenarios()),
            requirements=len(feature.requirements),
            unclear=sum(item.unclear for item in feature.requirements),
            tasks=len(feature.tasks),
            tasks_done=sum(task.done for task in feature.tasks),
        )
        directory = root / feature.path
        if any(directory.rglob("*.axiom")):
            report = check_drift(root, settings, directory)
            for item in report.items:
                if item.status is Status.UNDOCUMENTED or not item.spec_path:
                    continue
                stories, examples, checks = _contents(root / item.spec_path)
                status.specs.append(
                    SpecStatus(
                        spec_path=item.spec_path,
                        code_path=item.code_path,
                        status=item.status.value,
                        reason=item.reason,
                        stories=stories,
                        examples=examples,
                        checks=checks,
                    )
                )
        covered = {story for spec in status.specs for story in spec.stories}
        status.stories_without_spec = [
            story.id for story in feature.stories if story.id not in covered
        ]
        status.verified = bool(status.specs) and all(
            spec.status == Status.VERIFIED.value for spec in status.specs
        )
        statuses.append(status)
    return statuses
