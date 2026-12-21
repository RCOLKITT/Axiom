"""The project constitution: rules generated code and specs must obey.

A spec says what code should do. The constitution, `.axiom/constitution.yaml`,
says how the code is allowed to do it and how well a spec must be written before
it is built. Rules are checked by reading the code, never by asking a model, and
a violation fails the build.

Code rules are checked on the syntax tree for Python. For other targets only
`banned_patterns` can be checked; the rest are reported as not assessed.

These rules are a policy check, not a sandbox: code can reach a banned function
in ways a syntax check does not see, such as `getattr(module, name)`.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import structlog
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from axiom.errors import ConfigError
from axiom.gate import Exemption, Finding, GateRules

if TYPE_CHECKING:
    from axiom.spec.models import Spec

logger = structlog.get_logger()

CONSTITUTION_TEMPLATE = """# Axiom constitution: rules every build must obey.
# A violation fails the build. Remove a rule, or set it to its default, to turn it off.

generation:
  # Calls generated code may not make. "os.system" matches that function however
  # it was imported; a bare name such as "eval" matches any call with that name.
  banned_calls:
    - eval
    - exec
    - __import__
    - os.system
  # Modules generated code may not import. "subprocess" also covers "subprocess.x".
  banned_imports:
    - subprocess
    - pickle
  # Text that may not appear anywhere in generated code.
  banned_patterns: []
  # Every parameter and return value must have a type annotation.
  require_type_hints: true
  # Every public function and class must have a docstring.
  require_docstrings: false
  # Longest function allowed, in lines. Leave out for no limit.
  max_function_length: 60

spec:
  # A spec needs at least this many examples before it is built.
  min_examples: 2
  # A spec needs at least one invariant with a 'check' expression.
  require_invariants: false
  # Lowest completeness score allowed, 0.0 to 1.0 (see 'axiom score'). Leave out for no limit.
  # min_completeness_score: 0.6

# The quality gate. Every problem has a severity:
#   critical  an example fails, or a banned call, import or text is used
#   high      an invariant fails, or the adversarial review breaks one
#   medium    an independent test disagrees, a performance limit is missed, a type
#             hint is missing, or the spec falls short of a rule under 'spec'
#   low       a docstring is missing or a function is too long
# These say how many of each a spec may have and still pass. Critical always fails.
gate:
  max_high: 0
  max_medium: 0
  max_low: 0

# One spec may break one rule until a date. 'rule' is a rule name from this file,
# or one of: examples, invariants, adversarial, cross_vendor, performance.
exemptions: []
#  - spec: parse_config
#    rule: max_function_length
#    reason: One long match statement; splitting it is planned
#    expires: 2027-03-31
"""


# An empty entry would match everything (text) or nothing (names); either is a mistake.
_NonEmpty = Annotated[str, Field(min_length=1)]


class GenerationRules(BaseModel):
    """Rules for generated code.

    Attributes:
        banned_calls: Function names, plain or dotted, that code may not call.
        banned_imports: Modules that code may not import.
        banned_patterns: Text that may not appear in the code.
        require_type_hints: Whether every parameter and return needs an annotation.
        require_docstrings: Whether every public function and class needs a docstring.
        max_function_length: Longest function allowed, in lines.
    """

    model_config = ConfigDict(extra="forbid")

    banned_calls: list[_NonEmpty] = Field(default_factory=list)
    banned_imports: list[_NonEmpty] = Field(default_factory=list)
    banned_patterns: list[_NonEmpty] = Field(default_factory=list)
    require_type_hints: bool = False
    require_docstrings: bool = False
    max_function_length: int | None = Field(default=None, gt=0)

    def needs_syntax_tree(self) -> list[str]:
        """List the rules in force that can only be checked on parsed Python.

        Returns:
            Rule names.
        """
        rules = {
            "banned_calls": bool(self.banned_calls),
            "banned_imports": bool(self.banned_imports),
            "require_type_hints": self.require_type_hints,
            "require_docstrings": self.require_docstrings,
            "max_function_length": self.max_function_length is not None,
        }
        return [name for name, active in rules.items() if active]


class SpecRules(BaseModel):
    """Rules a spec must meet before it is built.

    Attributes:
        min_examples: Fewest examples allowed.
        require_invariants: Whether the spec needs an invariant with a check expression.
        min_completeness_score: Lowest completeness score allowed, 0.0 to 1.0.
    """

    model_config = ConfigDict(extra="forbid")

    min_examples: int = Field(default=0, ge=0)
    require_invariants: bool = False
    min_completeness_score: float | None = Field(default=None, ge=0.0, le=1.0)


class Constitution(BaseModel):
    """The rules in a constitution file.

    Attributes:
        generation: Rules for generated code.
        spec: Rules for specs.
        gate: How many findings of each severity a spec may have and still pass.
        exemptions: Specs allowed to break one rule until a date.
    """

    model_config = ConfigDict(extra="forbid")

    generation: GenerationRules = Field(default_factory=GenerationRules)
    spec: SpecRules = Field(default_factory=SpecRules)
    gate: GateRules = Field(default_factory=GateRules)
    exemptions: list[Exemption] = Field(default_factory=list)


class CodeReport(BaseModel):
    """Outcome of checking code against the constitution.

    Attributes:
        findings: Rules the code breaks, each with the rule's name.
        not_assessed: Rules in force that could not be checked for this target.
    """

    findings: list[Finding] = Field(default_factory=list)
    not_assessed: list[str] = Field(default_factory=list)

    @property
    def violations(self) -> list[str]:
        """The broken rules as messages."""
        return [finding.message for finding in self.findings]


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe YAML loader that refuses a mapping with the same key twice.

    Plain YAML loading keeps the last value, which would let a repeated key
    quietly replace a rule with a weaker one.
    """


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    """Build a mapping, raising if a key repeats.

    Args:
        loader: The YAML loader.
        node: The mapping node.

    Returns:
        The mapping.

    Raises:
        yaml.constructor.ConstructorError: If a key appears more than once.
    """
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)  # type: ignore[no-untyped-call]
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"the key '{key}' appears more than once", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_constitution_snapshot(path: Path) -> tuple[Constitution | None, str | None]:
    """Load a constitution file together with the hash of exactly what was loaded.

    The file is read once, so the hash always names the rules that were applied
    even if the file changes afterwards.

    Unknown keys, repeated keys and invalid values are errors, so a rule cannot
    silently do nothing.

    Args:
        path: Path to the constitution file.

    Returns:
        The constitution and the SHA-256 of the file's bytes, or (None, None) if
        the file does not exist.

    Raises:
        ConfigError: If the file cannot be read or is not a valid constitution.
    """
    if not path.exists():
        return None, None
    try:
        content = path.read_bytes()
        raw = yaml.load(content.decode("utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise ConfigError(
            f"The constitution could not be read: {e}. Fix the YAML, or run "
            "'axiom constitution init --force' to start from the template.",
            config_file=str(path),
        ) from e
    digest = hashlib.sha256(content).hexdigest()
    if raw is None:
        return Constitution(), digest
    try:
        return Constitution.model_validate(raw), digest
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'file'}: {error['msg']}"
            for error in e.errors()
        )
        raise ConfigError(
            f"The constitution is not valid ({problems}). Correct or remove the entries named.",
            config_file=str(path),
        ) from e


def load_constitution(path: Path) -> Constitution | None:
    """Load a constitution file.

    Args:
        path: Path to the constitution file.

    Returns:
        The constitution, or None if the file does not exist.

    Raises:
        ConfigError: If the file cannot be read or is not a valid constitution.
    """
    return load_constitution_snapshot(path)[0]


def constitution_hash(path: Path) -> str | None:
    """Hash the constitution file.

    Args:
        path: Path to the constitution file.

    Returns:
        SHA-256 of the file's bytes, or None if there is no file.
    """
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dotted_name(node: ast.expr) -> str | None:
    """Render a name or attribute chain such as `os.path.join`.

    Args:
        node: The expression being called.

    Returns:
        The dotted name, or None if the expression is not a plain chain of names.
    """
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _import_aliases(tree: ast.AST) -> dict[str, set[str]]:
    """Map each imported local name to every full name it stands for in the file.

    A name can be imported more than once, in different scopes, with different
    meanings. Scopes are not tracked: a call through the name is checked against
    all of its meanings, so an import elsewhere in the file cannot hide a banned
    call. The cost is that such a file can be flagged when the call is innocent.

    Args:
        tree: The parsed module.

    Returns:
        For `import os as o`, {"o": {"os"}}; for `from os import system as s`,
        {"s": {"os.system"}}.
    """
    aliases: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases.setdefault(alias.asname, set()).add(alias.name)
                else:
                    root = alias.name.split(".")[0]
                    aliases.setdefault(root, set()).add(root)
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local = alias.asname or alias.name
                aliases.setdefault(local, set()).add(f"{node.module}.{alias.name}")
    return aliases


def _matches_banned(name: str, banned: str) -> bool:
    """Check a resolved call name against one banned entry.

    Args:
        name: Full dotted name of the function being called.
        banned: A banned entry, plain or dotted.

    Returns:
        True if the names are the same, or the entry is a plain name and the
        call's last part is that name.
    """
    if name == banned:
        return True
    return "." not in banned and name.rsplit(".", 1)[-1] == banned


def _check_calls(tree: ast.AST, banned_calls: list[str]) -> list[str]:
    """Find calls to banned functions.

    Args:
        tree: The parsed module.
        banned_calls: Banned function names.

    Returns:
        One message per banned call.
    """
    aliases = _import_aliases(tree)
    violations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        written = _dotted_name(node.func)
        if written is None:
            continue
        root, _, rest = written.partition(".")
        candidates = {written} | {
            meaning + (f".{rest}" if rest else "") for meaning in aliases.get(root, ())
        }
        for banned in banned_calls:
            if any(_matches_banned(candidate, banned) for candidate in candidates):
                violations.append(f"line {node.lineno}: call to banned function '{banned}'")
                break
    return violations


def _check_imports(tree: ast.AST, banned_imports: list[str]) -> list[str]:
    """Find imports of banned modules.

    Args:
        tree: The parsed module.
        banned_imports: Banned module names.

    Returns:
        One message per banned import.
    """
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            # "from os import path" imports os.path as much as "import os.path" does
            modules = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for banned in banned_imports:
            if any(module == banned or module.startswith(f"{banned}.") for module in modules):
                violations.append(f"line {node.lineno}: import of banned module '{banned}'")
    return violations


def _is_staticmethod(decorator: ast.expr, aliases: dict[str, set[str]]) -> bool:
    """Tell whether a decorator is `staticmethod` under any spelling.

    Args:
        decorator: One entry of a function's decorator list.
        aliases: Imported names and what they stand for, from `_import_aliases`.

    Returns:
        True for `@staticmethod`, a qualified form such as
        `@builtins.staticmethod`, or a name imported from it.
    """
    name = _dotted_name(decorator)
    if name is None:
        return False
    meanings = {name, *aliases.get(name, set())}
    return any(meaning.split(".")[-1] == "staticmethod" for meaning in meanings)


def _receiver(
    method: ast.FunctionDef | ast.AsyncFunctionDef, aliases: dict[str, set[str]]
) -> ast.arg | None:
    """Find a method's implicit first parameter, which needs no type hint.

    Args:
        method: A function defined directly in a class body.
        aliases: Imported names and what they stand for, from `_import_aliases`.

    Returns:
        The `self` or `cls` parameter, or None for a static method or a method
        with no positional parameters.
    """
    if any(_is_staticmethod(decorator, aliases) for decorator in method.decorator_list):
        return None
    positional = [*method.args.posonlyargs, *method.args.args]
    return positional[0] if positional else None


def _check_functions(tree: ast.AST, rules: GenerationRules) -> list[Finding]:
    """Check type hints, docstrings and length for every function and class.

    Args:
        tree: The parsed module.
        rules: The generation rules.

    Returns:
        One finding per broken rule.
    """
    violations: list[Finding] = []

    def report(rule: str, message: str) -> None:
        violations.append(Finding(rule=rule, message=message))

    aliases = _import_aliases(tree)
    methods = {
        id(member)
        for owner in ast.walk(tree)
        if isinstance(owner, ast.ClassDef)
        for member in owner.body
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            if rules.require_docstrings and not node.name.startswith("_"):
                if ast.get_docstring(node) is None:
                    report(
                        "require_docstrings",
                        f"line {node.lineno}: class '{node.name}' has no docstring",
                    )
            continue
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue

        label = f"line {node.lineno}: function '{node.name}'"
        if rules.require_type_hints:
            arguments = node.args
            params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            params += [extra for extra in (arguments.vararg, arguments.kwarg) if extra]
            receiver = _receiver(node, aliases) if id(node) in methods else None
            missing = [
                param.arg for param in params if param.annotation is None and param is not receiver
            ]
            if missing:
                report("require_type_hints", f"{label} has no type hint for: {', '.join(missing)}")
            if node.returns is None:
                report("require_type_hints", f"{label} has no return type hint")
        if rules.require_docstrings and not node.name.startswith("_"):
            if ast.get_docstring(node) is None:
                report("require_docstrings", f"{label} has no docstring")
        if rules.max_function_length is not None:
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length > rules.max_function_length:
                report(
                    "max_function_length",
                    f"{label} is {length} lines long; the limit is {rules.max_function_length}",
                )
    return violations


def check_code(constitution: Constitution, code: str, target: str) -> CodeReport:
    """Check generated code against the constitution's generation rules.

    Args:
        constitution: The rules.
        code: The generated source.
        target: The spec's target, such as "python:function".

    Returns:
        The rules the code breaks, and the rules that could not be checked.
    """
    rules = constitution.generation
    report = CodeReport()

    for pattern in rules.banned_patterns:
        position = code.find(pattern)
        if position != -1:
            line = code.count("\n", 0, position) + 1
            report.findings.append(
                Finding(rule="banned_patterns", message=f"line {line}: banned text {pattern!r}")
            )

    tree_rules = rules.needs_syntax_tree()
    if not tree_rules:
        return report
    if not target.lower().startswith("python"):
        report.not_assessed = tree_rules
        return report

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        report.findings.append(
            Finding(
                rule="syntax",
                message=f"line {e.lineno or 0}: the code is not valid Python ({e.msg}), "
                "so the constitution's rules cannot be checked",
            )
        )
        return report

    report.findings += [
        Finding(rule="banned_calls", message=message)
        for message in _check_calls(tree, rules.banned_calls)
    ]
    report.findings += [
        Finding(rule="banned_imports", message=message)
        for message in _check_imports(tree, rules.banned_imports)
    ]
    report.findings += _check_functions(tree, rules)
    return report


def check_spec(constitution: Constitution, spec: Spec) -> list[str]:
    """Check a spec against the constitution's spec rules.

    Args:
        constitution: The rules.
        spec: The parsed spec.

    Returns:
        One message per rule the spec does not meet.
    """
    return [finding.message for finding in spec_findings(constitution, spec)]


def spec_findings(constitution: Constitution, spec: Spec) -> list[Finding]:
    """Check a spec against the constitution's spec rules, naming each rule broken.

    Args:
        constitution: The rules.
        spec: The parsed spec.

    Returns:
        One finding per rule the spec does not meet.
    """
    rules = constitution.spec
    violations: list[Finding] = []
    if len(spec.examples) < rules.min_examples:
        violations.append(
            Finding(
                rule="min_examples",
                message=f"the spec has {len(spec.examples)} examples; the constitution requires "
                f"at least {rules.min_examples}",
            )
        )
    if rules.require_invariants and not any(inv.check for inv in spec.invariants):
        violations.append(
            Finding(
                rule="require_invariants",
                message="the spec has no invariant with a 'check' expression; "
                "the constitution requires one",
            )
        )
    if rules.min_completeness_score is not None:
        from axiom.scoring.completeness import score_spec

        overall = score_spec(spec).overall
        if overall < rules.min_completeness_score:
            violations.append(
                Finding(
                    rule="min_completeness_score",
                    message=f"the spec's completeness score is {overall:.2f}; the constitution "
                    f"requires at least {rules.min_completeness_score:.2f} "
                    "(run 'axiom score' for what is missing)",
                )
            )
    return violations


def describe_generation_rules(constitution: Constitution) -> str:
    """Describe the generation rules for the model that writes the code.

    Telling the model the rules up front saves a failed attempt; the rules are
    still checked on what it writes.

    Args:
        constitution: The rules.

    Returns:
        A prompt section, or an empty string if there are no generation rules.
    """
    rules = constitution.generation
    lines = []
    if rules.banned_calls:
        lines.append(f"- Do not call: {', '.join(rules.banned_calls)}")
    if rules.banned_imports:
        lines.append(f"- Do not import: {', '.join(rules.banned_imports)}")
    if rules.banned_patterns:
        quoted = ", ".join(repr(pattern) for pattern in rules.banned_patterns)
        lines.append(f"- The code must not contain this text anywhere: {quoted}")
    if rules.require_type_hints:
        lines.append("- Give every parameter and every return value a type hint")
    if rules.require_docstrings:
        lines.append("- Give every public function and class a docstring")
    if rules.max_function_length is not None:
        lines.append(f"- Keep every function to {rules.max_function_length} lines or fewer")
    if not lines:
        return ""
    return "## Project rules\n\nThe code is rejected if it breaks any of these:\n" + "\n".join(
        lines
    )
