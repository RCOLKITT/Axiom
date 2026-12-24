"""Read a GitHub Spec Kit project: its features, tasks and constitution.

Spec Kit keeps each feature in ``specs/<feature>/`` as Markdown: ``spec.md``
(user stories with Given/When/Then scenarios, ``FR-`` requirements, ``SC-``
success criteria) and ``tasks.md`` (a checklist whose items name the files
to write). Its constitution is prose in ``.specify/memory/constitution.md``.

This module only reads. Nothing here calls a model or interprets the prose:
it finds the numbered items and keeps their text as written.
"""

from __future__ import annotations

import re
from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from axiom.errors import AxiomError

logger = structlog.get_logger()

CONSTITUTION_PATH = ".specify/memory/constitution.md"

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TITLE = re.compile(r"^#\s+Feature Specification:\s*(.+?)\s*$", re.MULTILINE)
_STORY = re.compile(r"^###\s+User Story\s+(\d+)\s*[-–—:]\s*(.+?)\s*$")
_PRIORITY = re.compile(r"\s*\(Priority:\s*(P\d+)\)\s*$")
_NUMBERED = re.compile(r"^\s*(\d+)\.\s+(.+?)\s*$")
_ITEM = re.compile(r"^\s*[-*]\s+\*\*((?:FR|SC)-\d+)\*\*\s*:?\s*(.+?)\s*$")
_TASK = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(T\d+)((?:\s+\[[^\]]+\])*)\s+(.+?)\s*$")
_MARKER = re.compile(r"\[([^\]]+)\]")
_PYTHON_PATH = re.compile(r"(?<![\w./-])([\w.-]+(?:/[\w.-]+)*\.py)\b")
_PRINCIPLE = re.compile(r"^###\s+(.+?)\s*$")
_LIST_START = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
_UNCLEAR = "[NEEDS CLARIFICATION"


class SpecKitError(AxiomError):
    """Raised when a directory cannot be read as a Spec Kit project."""


class Scenario(BaseModel):
    """One Given/When/Then acceptance scenario.

    Attributes:
        id: Story and position, such as "US1.2".
        text: The scenario as written, without Markdown emphasis.
    """

    id: str
    text: str


class Story(BaseModel):
    """A user story from a feature's spec.

    Attributes:
        id: "US" and the story's number, as tasks.md refers to it.
        title: The story's title.
        priority: The priority, such as "P1", when given.
        scenarios: Its acceptance scenarios.
    """

    id: str
    title: str
    priority: str | None = None
    scenarios: list[Scenario] = Field(default_factory=list)


class Statement(BaseModel):
    """A numbered requirement or success criterion.

    Attributes:
        id: The identifier, such as "FR-003" or "SC-001".
        text: The statement as written.
        unclear: True when it still carries a NEEDS CLARIFICATION marker.
    """

    id: str
    text: str
    unclear: bool = False


class Task(BaseModel):
    """One item of a feature's task list.

    Attributes:
        id: The task identifier, such as "T014".
        done: Whether its box is ticked.
        story: The user story it belongs to, such as "US1", when marked.
        text: The task's description.
        python_files: Python files the description names, as written.
    """

    id: str
    done: bool
    story: str | None = None
    text: str
    python_files: list[str] = Field(default_factory=list)


class Feature(BaseModel):
    """One Spec Kit feature directory.

    Attributes:
        name: The directory name, such as "001-user-accounts".
        path: The directory, relative to the project.
        title: The feature's title, when the spec gives one.
        stories: User stories in the order written.
        requirements: The FR- statements.
        criteria: The SC- statements.
        tasks: The task list, empty when there is no tasks.md.
        has_tasks: Whether tasks.md exists.
    """

    name: str
    path: str
    title: str | None = None
    stories: list[Story] = Field(default_factory=list)
    requirements: list[Statement] = Field(default_factory=list)
    criteria: list[Statement] = Field(default_factory=list)
    tasks: list[Task] = Field(default_factory=list)
    has_tasks: bool = False

    def scenarios(self) -> list[Scenario]:
        """List every acceptance scenario of the feature.

        Returns:
            The scenarios of all stories, in order.
        """
        return [scenario for story in self.stories for scenario in story.scenarios]


class Project(BaseModel):
    """A Spec Kit project.

    Attributes:
        features: Its features, by directory name.
        principles: The headings under "Core Principles" in the constitution.
        constitution: The constitution file relative to the project, if present.
    """

    features: list[Feature] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    constitution: str | None = None


def _plain(text: str) -> str:
    """Remove Markdown emphasis and code marks from a line.

    Args:
        text: The line.

    Returns:
        The same words without asterisks or backticks.
    """
    return text.replace("**", "").replace("`", "").strip()


def _logical_lines(text: str) -> list[str]:
    """Split text into lines, joining a wrapped list item into one line.

    Args:
        text: Markdown text.

    Returns:
        The lines. An indented line that follows a list item, and does not
        start an item or heading itself, is appended to that item.
    """
    lines: list[str] = []
    in_item = False
    for line in text.splitlines():
        if not line.strip():
            in_item = False
            lines.append(line)
            continue
        starts_item = bool(_LIST_START.match(line))
        wrapped = line[0] in " \t" and not starts_item and not line.lstrip().startswith("#")
        if in_item and wrapped:
            lines[-1] = f"{lines[-1].rstrip()} {line.strip()}"
        else:
            lines.append(line)
            in_item = starts_item
    return lines


def _read(path: Path) -> str:
    """Read a Markdown file with its HTML comments removed.

    Args:
        path: The file.

    Returns:
        The text. Spec Kit's templates carry instructions in comments, which
        are not part of the specification.

    Raises:
        SpecKitError: If the file cannot be read as UTF-8 text.
    """
    try:
        return _COMMENT.sub("", path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise SpecKitError(
            f"Cannot read {path}: {error}. Check the file is UTF-8 text and readable."
        ) from error


def parse_spec(text: str) -> tuple[str | None, list[Story], list[Statement], list[Statement]]:
    """Find the numbered items in a feature's spec.md.

    Args:
        text: The file's text, comments removed.

    Returns:
        The title, the user stories with their scenarios, the FR- statements
        and the SC- statements.
    """
    title_match = _TITLE.search(text)
    title = title_match.group(1) if title_match else None
    stories: list[Story] = []
    requirements: list[Statement] = []
    criteria: list[Statement] = []
    current: Story | None = None
    for line in _logical_lines(text):
        if line.startswith("#"):
            story_match = _STORY.match(line)
            current = None
            if story_match:
                heading = story_match.group(2)
                priority = _PRIORITY.search(heading)
                current = Story(
                    id=f"US{int(story_match.group(1))}",
                    title=_plain(_PRIORITY.sub("", heading)),
                    priority=priority.group(1) if priority else None,
                )
                stories.append(current)
            continue
        item = _ITEM.match(line)
        if item:
            statement = Statement(
                id=item.group(1), text=_plain(item.group(2)), unclear=_UNCLEAR in line
            )
            (requirements if statement.id.startswith("FR") else criteria).append(statement)
            continue
        numbered = _NUMBERED.match(line)
        if current is not None and numbered and "given" in numbered.group(2).lower():
            current.scenarios.append(
                Scenario(
                    id=f"{current.id}.{len(current.scenarios) + 1}",
                    text=_plain(numbered.group(2)),
                )
            )
    return title, stories, requirements, criteria


def parse_tasks(text: str) -> list[Task]:
    """Find the checklist items in a feature's tasks.md.

    Args:
        text: The file's text, comments removed.

    Returns:
        Each task with its story marker and the Python files it names.
    """
    tasks: list[Task] = []
    for line in _logical_lines(text):
        match = _TASK.match(line)
        if not match:
            continue
        story = next(
            (
                marker.upper()
                for marker in _MARKER.findall(match.group(3))
                if re.fullmatch(r"US\d+", marker, re.IGNORECASE)
            ),
            None,
        )
        description = match.group(4)
        tasks.append(
            Task(
                id=match.group(2),
                done=match.group(1) != " ",
                story=story,
                text=_plain(description),
                python_files=list(dict.fromkeys(_PYTHON_PATH.findall(description))),
            )
        )
    return tasks


def parse_principles(text: str) -> list[str]:
    """List the principles a Spec Kit constitution declares.

    Args:
        text: The constitution's text, comments removed.

    Returns:
        The third-level headings under "Core Principles".
    """
    principles: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower() == "core principles"
            continue
        match = _PRINCIPLE.match(line)
        if inside and match:
            principles.append(_plain(match.group(1)))
    return principles


def read_feature(root: Path, directory: Path) -> Feature:
    """Read one feature directory.

    Args:
        root: The project directory.
        directory: The feature directory, holding spec.md.

    Returns:
        The feature.

    Raises:
        SpecKitError: If one of its files cannot be read.
    """
    title, stories, requirements, criteria = parse_spec(_read(directory / "spec.md"))
    tasks_file = directory / "tasks.md"
    return Feature(
        name=directory.name,
        path=directory.relative_to(root).as_posix(),
        title=title,
        stories=stories,
        requirements=requirements,
        criteria=criteria,
        tasks=parse_tasks(_read(tasks_file)) if tasks_file.is_file() else [],
        has_tasks=tasks_file.is_file(),
    )


def read_project(root: Path) -> Project:
    """Read the Spec Kit project in a directory.

    Args:
        root: The project directory.

    Returns:
        Its features and constitution principles.

    Raises:
        SpecKitError: If the directory holds no Spec Kit feature, or a file
            cannot be read.
    """
    spec_files = sorted((root / "specs").glob("*/spec.md")) if (root / "specs").is_dir() else []
    if not spec_files:
        raise SpecKitError(
            f"No Spec Kit feature found in {root}: expected specs/<feature>/spec.md. "
            "Run this from the project's top directory, or pass that directory."
        )
    project = Project(features=[read_feature(root, path.parent) for path in spec_files])
    constitution = root / CONSTITUTION_PATH
    if constitution.is_file():
        project.constitution = CONSTITUTION_PATH
        project.principles = parse_principles(_read(constitution))
    logger.debug("Read Spec Kit project", features=len(project.features))
    return project
