"""Draft Axiom specs for the code a Spec Kit feature produced.

A Spec Kit spec is prose about what users need. It names no function and no
type, so it cannot become an Axiom spec without inventing an interface. What
can be done without a model is narrower and exact:

- ``tasks.md`` names the Python files a feature wrote. Each public,
  module-level function in those files gets a draft spec built from its
  signature, annotations and doctests.
- A task's ``[US1]`` marker ties a file to a user story, so that story's
  scenarios are copied into the draft's intent as text.
- Everything else (scenarios, requirements, success criteria, constitution
  principles) is listed as not converted. Nothing is guessed.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic import BaseModel, Field

from axiom.config import Settings, load_settings
from axiom.errors import AxiomError, SpecParseError, SpecValidationError
from axiom.infer.analyzer import FunctionInfo, analyze_python_file
from axiom.infer.generator import _dump_yaml, generate_spec_from_function
from axiom.spec.parser import parse_spec, parse_spec_file
from axiom.speckit.reader import Feature, Project, SpecKitError

logger = structlog.get_logger()

DRAFT_DIR = "axiom"
_PLACEHOLDER_INVARIANT = "TODO: Add invariant"


class Draft(BaseModel):
    """A spec drafted from one function.

    Attributes:
        feature: The Spec Kit feature it belongs to.
        function: The function's name, also the spec's name.
        code_path: The file holding the function, relative to the project.
        spec_path: Where the draft goes, relative to the project.
        stories: The user stories whose tasks name the file.
        examples: How many examples the function's doctests gave.
        invariants: How many checked invariants its annotations gave.
        content: The spec as YAML.
    """

    feature: str
    function: str
    code_path: str
    spec_path: str
    stories: list[str] = Field(default_factory=list)
    examples: int = 0
    invariants: int = 0
    content: str = Field(default="", exclude=True)


class ImportPlan(BaseModel):
    """What an import would write, and what it leaves alone.

    Attributes:
        drafts: Specs to write.
        existing: Spec files already there, which are not overwritten.
        mappings: Lines to add under [hook.code]: code file to its spec files.
        not_converted: What was found and not turned into anything, with why.
    """

    drafts: list[Draft] = Field(default_factory=list)
    existing: list[str] = Field(default_factory=list)
    mappings: dict[str, list[str]] = Field(default_factory=dict)
    not_converted: list[str] = Field(default_factory=list)


def _is_test(path: Path) -> bool:
    """Say whether a file is test code, which gets no spec.

    Args:
        path: The file, relative to the project.

    Returns:
        True for test modules, conftest and package markers.
    """
    return (
        path.name.startswith("test_")
        or path.name.endswith("_test.py")
        or path.name in {"conftest.py", "__init__.py"}
        or "tests" in path.parts
    )


def _feature_files(root: Path, feature: Feature) -> tuple[dict[str, list[str]], list[str]]:
    """Find the code files a feature's tasks name.

    Args:
        root: The project directory.
        feature: The feature.

    Returns:
        Existing non-test Python files inside the project, each with the user
        stories whose tasks name it, and the named files that do not exist.
    """
    found: dict[str, list[str]] = {}
    missing: list[str] = []
    for task in feature.tasks:
        for named in task.python_files:
            path = (root / named).resolve()
            if not path.is_relative_to(root) or _is_test(Path(named)):
                continue
            if not path.is_file():
                if named not in missing:
                    missing.append(named)
                continue
            stories = found.setdefault(path.relative_to(root).as_posix(), [])
            if task.story and task.story not in stories:
                stories.append(task.story)
    return found, missing


def _public_functions(path: Path) -> tuple[list[FunctionInfo], list[str]]:
    """Analyse the module-level public functions of a file.

    Args:
        path: The Python file.

    Returns:
        The functions, and the names of public classes, whose methods are
        not specified.

    Raises:
        SpecKitError: If the file is not valid Python.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, OSError, UnicodeDecodeError) as error:
        raise SpecKitError(f"{path} cannot be read as Python: {error}") from error
    lines = {
        node.name: node.lineno
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("_")
    }
    classes = [
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_")
    ]
    functions = [
        info
        for name, line in lines.items()
        for info in analyze_python_file(path, name)
        if info.line_number == line
    ]
    return functions, classes


def _story_text(feature: Feature, stories: list[str]) -> str:
    """Write a feature's scenarios for the named stories as plain text.

    Args:
        feature: The feature.
        stories: Story identifiers, such as "US1".

    Returns:
        A paragraph for a spec's intent, empty when no story has scenarios.
    """
    lines: list[str] = []
    for story in feature.stories:
        if story.id not in stories or not story.scenarios:
            continue
        lines.append(f"{story.id}, {story.title}:")
        lines.extend(f"  {scenario.id}: {scenario.text}" for scenario in story.scenarios)
    if not lines:
        return ""
    header = (
        f"Acceptance scenarios from Spec Kit feature {feature.name}. They are prose: "
        "Axiom checks the examples and invariants below, not these."
    )
    return "\n".join([header, *lines])


def _draft_content(info: FunctionInfo, feature: Feature, stories: list[str]) -> dict[str, Any]:
    """Build a draft spec from a function, keeping only what its code states.

    Args:
        info: The analysed function.
        feature: The feature it belongs to.
        stories: The user stories tied to its file.

    Returns:
        The spec as data. Examples come from doctests alone and invariants
        from annotations alone; the generator's placeholders are dropped.
    """
    data: dict[str, Any] = yaml.safe_load(generate_spec_from_function(info).content)
    data["examples"] = [
        {"name": f"doctest_example_{index}", "input": example.input, "expected_output": expected}
        for index, example in enumerate(info.examples, start=1)
        for expected in [example.expected_output]
    ]
    data["invariants"] = [
        invariant
        for invariant in data.get("invariants", [])
        if invariant.get("description") != _PLACEHOLDER_INVARIANT
    ]
    data["metadata"]["tags"] = ["speckit", f"speckit:{feature.name}"] + [
        f"speckit:{story}" for story in stories
    ]
    scenarios = _story_text(feature, stories)
    if scenarios:
        data["intent"] = f"{str(data.get('intent', '')).strip()}\n\n{scenarios}\n"
    return data


def _existing_names(root: Path, settings: Settings) -> dict[str, str]:
    """Map the name of each spec already in the project to its file.

    Args:
        root: The project directory.
        settings: Axiom settings.

    Returns:
        Spec name to path relative to the project. Unreadable specs are skipped.
    """
    names: dict[str, str] = {}
    spec_dir = settings.get_spec_dir(root)
    if not spec_dir.is_dir():
        return names
    for spec_file in sorted(spec_dir.rglob("*.axiom")):
        try:
            name = parse_spec_file(spec_file).metadata.name
        except (SpecParseError, SpecValidationError):
            continue
        names.setdefault(name, spec_file.resolve().relative_to(root).as_posix())
    return names


def _plan_feature(
    root: Path, settings: Settings, feature: Feature, names: dict[str, str], plan: ImportPlan
) -> None:
    """Add one feature's drafts and leftovers to a plan.

    Args:
        root: The project directory.
        settings: Axiom settings.
        feature: The feature.
        names: Spec names in use, updated as drafts are planned.
        plan: The plan to extend.
    """
    skipped = plan.not_converted
    if not feature.has_tasks:
        skipped.append(
            f"{feature.name}: no tasks.md, so the feature's code files are not known. "
            "Run Spec Kit's tasks and implement steps, then import again."
        )
    files, missing = _feature_files(root, feature)
    if missing:
        skipped.append(
            f"{feature.name}: {len(missing)} file(s) named in tasks.md do not exist yet "
            f"({', '.join(missing)})."
        )
    for code_path, stories in files.items():
        try:
            functions, classes = _public_functions(root / code_path)
        except SpecKitError as error:
            skipped.append(f"{feature.name}: {error}")
            continue
        if classes:
            skipped.append(
                f"{code_path}: class(es) {', '.join(classes)}. Axiom specs describe "
                "functions; methods are not converted."
            )
        for info in functions:
            spec_path = f"{feature.path}/{DRAFT_DIR}/{info.name}.axiom"
            if (root / spec_path).exists():
                plan.existing.append(spec_path)
                continue
            if info.name in names:
                skipped.append(
                    f"{code_path}: {info.name}() not drafted, a spec with that name "
                    f"exists at {names[info.name]}."
                )
                continue
            data = _draft_content(info, feature, stories)
            content = _dump_yaml(data)
            try:
                parse_spec(content, spec_path)
            except (SpecParseError, SpecValidationError) as error:
                reason = str(error).splitlines()[0]
                skipped.append(
                    f"{code_path}: {info.name}() not drafted, its signature does not make "
                    f"a valid spec ({reason}). Add type annotations, then import again."
                )
                continue
            names[info.name] = spec_path
            plan.drafts.append(
                Draft(
                    feature=feature.name,
                    function=info.name,
                    code_path=code_path,
                    spec_path=spec_path,
                    stories=stories,
                    examples=len(data["examples"]),
                    invariants=len(data["invariants"]),
                    content=content,
                )
            )
            mapped = settings.hook.code.get(code_path)
            if mapped is None:
                plan.mappings.setdefault(code_path, []).append(spec_path)
            elif spec_path not in ([mapped] if isinstance(mapped, str) else mapped):
                skipped.append(
                    f"{code_path}: already listed under [hook.code] in axiom.toml. Add "
                    f"{spec_path} to its entry by hand so drift and the hook cover it."
                )
    prose = [
        f"{len(ids)} {label} ({', '.join(ids)})"
        for label, ids in (
            ("acceptance scenario(s)", [scenario.id for scenario in feature.scenarios()]),
            ("requirement(s)", [item.id for item in feature.requirements]),
            ("success criteria", [item.id for item in feature.criteria]),
        )
        if ids
    ]
    if prose:
        skipped.append(f"{feature.name}: prose, not checkable as written: {'; '.join(prose)}.")


def plan_import(
    root: Path, settings: Settings, project: Project, feature: str | None = None
) -> ImportPlan:
    """Work out what importing a Spec Kit project would write. Writes nothing.

    Args:
        root: The project directory.
        settings: Axiom settings.
        project: The Spec Kit project, as read.
        feature: Limit the import to this feature directory name.

    Returns:
        The drafts, the mappings and everything that was not converted.

    Raises:
        SpecKitError: If the named feature does not exist.
    """
    root = root.resolve()
    features = [item for item in project.features if feature in (None, item.name)]
    if not features:
        known = ", ".join(item.name for item in project.features)
        raise SpecKitError(f"No feature named '{feature}'. The project has: {known}.")
    plan = ImportPlan()
    names = _existing_names(root, settings)
    for item in features:
        _plan_feature(root, settings, item, names, plan)
    if project.principles and feature is None:
        plan.not_converted.append(
            f"{project.constitution}: {len(project.principles)} principle(s) "
            f"({', '.join(project.principles)}) are prose. Axiom's constitution checks "
            "banned calls, imports and patterns; write those rules in "
            ".axiom/constitution.yaml (see 'axiom constitution init')."
        )
    return plan


def _mapping_lines(mappings: dict[str, list[str]]) -> list[str]:
    """Write code-to-spec mappings as TOML lines.

    Args:
        mappings: Code file to the spec files that cover it.

    Returns:
        One line per code file: a string for one spec, an array for several.
    """
    return [
        f"{json.dumps(code)} = {json.dumps(specs[0] if len(specs) == 1 else specs)}"
        for code, specs in mappings.items()
    ]


def add_mappings(config_path: Path, mappings: dict[str, list[str]]) -> None:
    """Add code-to-spec mappings to a project's axiom.toml.

    The rest of the file is kept as written. If the result does not load,
    the file is put back as it was.

    Args:
        config_path: The axiom.toml to change, created if absent.
        mappings: Code file to spec files, for code files not yet mapped.

    Raises:
        SpecKitError: If the changed file is not valid configuration.
    """
    if not mappings:
        return
    before = config_path.read_text(encoding="utf-8") if config_path.exists() else None
    lines = (before or "").splitlines()
    new = _mapping_lines(mappings)
    header = next((i for i, line in enumerate(lines) if line.strip() == "[hook.code]"), None)
    if header is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += ["[hook.code]", *new]
    else:
        lines[header + 1 : header + 1] = new
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        load_settings(config_path, search_parents=False)
    except AxiomError as error:
        if before is None:
            config_path.unlink()
        else:
            config_path.write_text(before, encoding="utf-8")
        raise SpecKitError(
            f"Could not add the mappings to {config_path}; the file was left unchanged "
            f"({error}). Add these lines under [hook.code] by hand:\n" + "\n".join(new)
        ) from error


def apply_import(root: Path, settings: Settings, plan: ImportPlan) -> list[str]:
    """Write a plan's draft specs and mappings.

    Args:
        root: The project directory.
        settings: Axiom settings, for the location of axiom.toml.
        plan: The plan from plan_import.

    Returns:
        The spec files written, relative to the project.

    Raises:
        SpecKitError: If axiom.toml cannot take the mappings.
    """
    root = root.resolve()
    written: list[str] = []
    for draft in plan.drafts:
        path = root / draft.spec_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(draft.content, encoding="utf-8")
        written.append(draft.spec_path)
    add_mappings(settings.config_path or root / "axiom.toml", plan.mappings)
    logger.debug("Imported Spec Kit project", specs=len(written), mappings=len(plan.mappings))
    return written
