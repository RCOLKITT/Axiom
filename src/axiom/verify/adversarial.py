"""Adversarial review of generated code.

A model reads the spec and the implementation and proposes inputs it expects
to break the code. The model's opinion is never the verdict: every proposed
input is executed, and only an input whose output violates one of the spec's
invariant checks counts as a counterexample.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ValidationError

from axiom.codegen.generator import call_llm
from axiom.codegen.prompt_builder import build_spec_description
from axiom.errors import AxiomError
from axiom.verify.property_runner import evaluate_check, load_function

if TYPE_CHECKING:
    from axiom.config.settings import Settings
    from axiom.spec.models import Spec

logger = structlog.get_logger()

SYSTEM_PROMPT = """You are an adversarial tester. An implementation was generated from a \
specification and already passes the specification's listed examples. Assume it is wrong. \
Your job is to find inputs for which its output violates one of the specification's invariants.

Rules:
- Propose inputs the listed examples do not cover: boundaries, empty values, unusual \
characters, very large or very small numbers, and combinations of parameters.
- Read the implementation for branches, off-by-one errors and unhandled cases, and aim at them.
- Every input must be a JSON object keyed by the function's parameter names, with JSON values \
of the declared types.
- Do not decide whether an input breaks the code. Each one will be executed and checked.

Respond with JSON only, in this form:
{"candidates": [{"input": {"param": "value"}, "reason": "which invariant this targets and why"}]}"""

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "str": (str,),
    "int": (int,),
    "float": (int, float),
    "bool": (bool,),
    "list": (list,),
    "dict": (dict,),
}


class Candidate(BaseModel):
    """An input proposed by the adversarial model.

    Attributes:
        input: Argument values keyed by parameter name.
        reason: Why the model expects this input to break the code.
    """

    input: dict[str, Any]
    reason: str = ""


class _CandidateList(BaseModel):
    candidates: list[Candidate]


class Counterexample(BaseModel):
    """A proposed input that was executed and violated an invariant.

    Attributes:
        input: The input that was run.
        output: repr() of what the code returned.
        invariant: Description of the violated invariant.
        check: The invariant's check expression.
        reason: The model's stated reason for proposing the input.
    """

    input: dict[str, Any]
    output: str
    invariant: str
    check: str
    reason: str


class RaisedCandidate(BaseModel):
    """A proposed input on which the code raised an exception.

    These are not judged: the spec may or may not intend the exception.

    Attributes:
        input: The input that was run.
        exception: The exception type and message.
        reason: The model's stated reason for proposing the input.
    """

    input: dict[str, Any]
    exception: str
    reason: str


class AdversarialResult(BaseModel):
    """Outcome of an adversarial review.

    Attributes:
        model: The model that proposed the inputs.
        proposed: How many inputs the model proposed.
        confirmed: Inputs that ran and violated an invariant.
        raised: Inputs on which the code raised an exception (not judged).
        rejected: Inputs that ran and satisfied every invariant.
        invalid: Inputs that were not run because they did not fit the interface.
    """

    model: str
    proposed: int
    confirmed: list[Counterexample]
    raised: list[RaisedCandidate]
    rejected: int
    invalid: int


def unreviewable_reason(spec: Spec) -> str | None:
    """Explain why a spec cannot be adversarially reviewed, if it cannot.

    Args:
        spec: The spec to check.

    Returns:
        A reason, or None if the spec can be reviewed.
    """
    if spec.is_fastapi:
        return "adversarial review supports function specs only"
    if not any(inv.check for inv in spec.invariants):
        return (
            "the spec has no invariant with a 'check' expression, "
            "so there is nothing to test proposed inputs against"
        )
    return None


def _parse_candidates(response: str) -> list[Candidate]:
    """Extract proposed inputs from the model's response.

    Args:
        response: Raw model output.

    Returns:
        The proposed candidates.

    Raises:
        AxiomError: If the response does not contain the expected JSON.
    """
    start, end = response.find("{"), response.rfind("}")
    try:
        if start == -1 or end <= start:
            raise ValueError("no JSON object found")
        return _CandidateList.model_validate(json.loads(response[start : end + 1])).candidates
    except (ValueError, ValidationError) as e:
        raise AxiomError(
            f"Adversarial review did not run: the model's response could not be parsed ({e}). "
            "Run it again, or set a different adversarial model."
        ) from e


def _fits_interface(candidate: Candidate, param_types: dict[str, str]) -> bool:
    """Check that a candidate supplies every parameter with a value of its declared type.

    Parameters whose declared type is not a plain JSON type are not type-checked.

    Args:
        candidate: The proposed input.
        param_types: Declared type of each parameter.

    Returns:
        True if the candidate is a fair input for the function.
    """
    if set(candidate.input) != set(param_types):
        return False
    for name, value in candidate.input.items():
        declared = param_types[name].strip().lower()
        expected = _JSON_TYPES.get(declared.split("[")[0])
        if expected is None:
            continue
        if not isinstance(value, expected) or (isinstance(value, bool) and bool not in expected):
            return False
    return True


def run_adversarial_review(spec: Spec, code: str, settings: Settings) -> AdversarialResult:
    """Ask a model for inputs that break the code, then run each one.

    Args:
        spec: The spec the code was generated from.
        code: The code to attack.
        settings: Axiom settings.

    Returns:
        Which proposed inputs violated an invariant, raised, passed or were unusable.

    Raises:
        AxiomError: If the spec cannot be reviewed, API calls are disabled,
            or the model's response cannot be parsed.
        APIError: If the model call fails.
    """
    reason = unreviewable_reason(spec)
    if reason:
        raise AxiomError(f"Adversarial review did not run for '{spec.spec_name}': {reason}.")
    if settings.security.local_only:
        raise AxiomError(
            "Adversarial review did not run: local-only mode forbids LLM API calls. "
            "Turn off local_only or drop --adversarial."
        )

    model = settings.verification.adversarial_model or settings.get_model_for_target(
        spec.metadata.target
    )
    limit = settings.verification.adversarial_candidates
    user_prompt = (
        f"Propose up to {limit} inputs.\n\n"
        f"<specification>\n{build_spec_description(spec)}\n</specification>\n\n"
        f"<implementation>\n{code}\n</implementation>"
    )
    response = call_llm(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        model=model,
        temperature=settings.generation.temperature,
        timeout=settings.generation.timeout_seconds,
    )
    candidates = _parse_candidates(response)[:limit]

    func = load_function(code, spec.function_name)
    param_types = spec.get_parameter_types()
    checks = [inv for inv in spec.invariants if inv.check]

    confirmed: list[Counterexample] = []
    raised: list[RaisedCandidate] = []
    rejected = 0
    invalid = 0

    for candidate in candidates:
        if not _fits_interface(candidate, param_types):
            invalid += 1
            continue
        try:
            output = func(**candidate.input)
        except Exception as e:
            raised.append(
                RaisedCandidate(
                    input=candidate.input,
                    exception=f"{type(e).__name__}: {e}",
                    reason=candidate.reason,
                )
            )
            continue

        violated = next(
            (inv for inv in checks if not _check_holds(inv.check or "", candidate.input, output)),
            None,
        )
        if violated is None:
            rejected += 1
        else:
            confirmed.append(
                Counterexample(
                    input=candidate.input,
                    output=repr(output),
                    invariant=violated.description,
                    check=violated.check or "",
                    reason=candidate.reason,
                )
            )

    logger.info(
        "Adversarial review complete",
        spec=spec.spec_name,
        model=model,
        proposed=len(candidates),
        confirmed=len(confirmed),
    )
    return AdversarialResult(
        model=model,
        proposed=len(candidates),
        confirmed=confirmed,
        raised=raised,
        rejected=rejected,
        invalid=invalid,
    )


def _check_holds(check: str, inputs: dict[str, Any], output: Any) -> bool:
    """Evaluate an invariant check, treating an error in the check as a violation.

    This matches the property runner, where a check that cannot be evaluated fails.

    Args:
        check: The check expression.
        inputs: The input that was run.
        output: What the code returned.

    Returns:
        True if the check evaluated to a truthy value.
    """
    try:
        return evaluate_check(check, inputs, output)
    except Exception:
        return False


def counterexample_messages(result: AdversarialResult) -> list[str]:
    """Describe each confirmed counterexample for a retry prompt or a report.

    Args:
        result: The adversarial review outcome.

    Returns:
        One message per confirmed counterexample.
    """
    return [
        f"Invariant '{c.invariant}' (check: {c.check}) failed for input {c.input}: "
        f"the code returned {c.output}"
        for c in result.confirmed
    ]


def format_adversarial_result(result: AdversarialResult) -> str:
    """Format an adversarial review for terminal output.

    Args:
        result: The adversarial review outcome.

    Returns:
        A multi-line summary.
    """
    lines = [
        f"Adversarial review ({result.model}): {result.proposed} inputs proposed, "
        f"{len(result.confirmed)} broke an invariant, {result.rejected} held, "
        f"{len(result.raised)} raised, {result.invalid} unusable"
    ]
    for message in counterexample_messages(result):
        lines.append(f"  ✗ {message}")
    for item in result.raised:
        lines.append(f"  ? {item.input} raised {item.exception} (not judged)")
    return "\n".join(lines)
