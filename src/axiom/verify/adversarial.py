"""Adversarial review of generated code.

A model reads the spec and the implementation and proposes inputs it expects
to break the code. The model's opinion is never the verdict: every proposed
input is executed, and only an input whose output violates one of the spec's
invariant checks counts as a counterexample.

Inputs run in a worker process with a deadline. An input the code never returns
from is reported separately and fails the review, but is not called a violation.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ValidationError

from axiom.codegen.generator import call_llm
from axiom.codegen.prompt_builder import build_spec_description
from axiom.errors import AxiomError, MissingExtraError
from axiom.verify.isolation import IsolatedFunction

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

_SCALAR_TYPES: dict[str, tuple[type, ...]] = {
    "str": (str,),
    "int": (int,),
    "float": (int, float),
    "bool": (bool,),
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
    """A proposed input that produced no output to check.

    Used both for inputs on which the code raised (not judged: the spec may or
    may not intend the exception) and for inputs that did not complete.

    Attributes:
        input: The input that was run.
        exception: The exception type and message, or why the call did not complete.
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
        confirmed: One entry for each invariant an input violated, so an input
            that breaks two invariants appears twice.
        raised: Inputs on which the code raised an exception (not judged).
        rejected: Inputs that ran and satisfied every invariant.
        invalid: Inputs that were not run because they did not fit the interface.
        incomplete: Inputs the code did not return from: it ran past the deadline,
            the worker exited, or the result could not be read back.
    """

    model: str
    proposed: int
    confirmed: list[Counterexample]
    raised: list[RaisedCandidate]
    rejected: int
    invalid: int
    incomplete: list[RaisedCandidate] = []


def unreviewable_reason(spec: Spec) -> str | None:
    """Explain why a spec cannot be adversarially reviewed, if it cannot.

    Args:
        spec: The spec to check.

    Returns:
        A reason, or None if the spec can be reviewed.
    """
    if spec.is_fastapi or spec.metadata.target != "python:function":
        return "adversarial review supports Python function specs only"
    if not any(inv.check for inv in spec.invariants):
        return (
            "the spec has no invariant with a 'check' expression, "
            "so there is nothing to test proposed inputs against"
        )
    return None


def parsed_reply[T](ask: Callable[[], str], parse: Callable[[str], list[T]]) -> list[T]:
    """Ask a model and parse its reply, asking once more if the reply is malformed.

    Models now and then return JSON that does not parse. One more request
    costs little; a second malformed reply is reported.

    Args:
        ask: Makes the model call and returns the raw reply.
        parse: Turns a reply into items, raising AxiomError if it cannot.

    Returns:
        The parsed items.

    Raises:
        AxiomError: If the second reply cannot be parsed either.
        APIError: If a model call fails.
    """
    reply = ask()
    try:
        return parse(reply)
    except AxiomError as error:
        logger.info("Model reply could not be parsed; asking once more", error=str(error))
    return parse(ask())


def _ask_reviewer(user_prompt: str, model: str, temperature: float, timeout: int) -> str:
    """Send the review prompt to the model, through the client its vendor needs.

    Args:
        user_prompt: The spec and the code to review.
        model: The reviewing model. A model from another vendor is written
            as LiteLLM takes it, such as "provider/model-name".
        temperature: Sampling temperature.
        timeout: Request timeout in seconds.

    Returns:
        The raw response text.

    Raises:
        APIError: If the call fails.
        AxiomError: If the model needs a missing extra, or names a provider
            that cannot be resolved.
    """
    # Imported here: cross_vendor imports this module.
    from axiom.verify.cross_vendor import (
        AUTHOR_PROVIDER,
        call_independent_model,
        model_provider,
    )

    try:
        provider = model_provider(model)
    except MissingExtraError:
        raise
    except AxiomError:
        if "/" in model:
            # Written with a provider that could not be resolved: not the author's.
            raise
        # A bare name is one of the author's models, as it is for generation.
        provider = AUTHOR_PROVIDER
    if provider == AUTHOR_PROVIDER:
        return call_llm(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model=model,
            temperature=temperature,
            timeout=timeout,
        )
    return call_independent_model(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        model=model,
        provider=provider,
        temperature=temperature,
        timeout=timeout,
    )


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


def _split_top_level(text: str, separator: str) -> list[str]:
    """Split a type annotation on a separator that is not inside brackets.

    Args:
        text: The annotation text.
        separator: A single-character separator such as "|" or ",".

    Returns:
        The stripped parts.
    """
    parts: list[str] = []
    depth = 0
    current = ""
    for char in text:
        if char == separator and depth == 0:
            parts.append(current.strip())
            current = ""
            continue
        depth += char == "["
        depth -= char == "]"
        current += char
    parts.append(current.strip())
    return parts


def _value_fits(value: Any, annotation: str) -> bool:
    """Check a JSON value against a declared type, including container elements.

    A type this function does not recognise never fits, so an input is only
    run when it is known to be a fair one for the function.

    Args:
        value: The proposed JSON value.
        annotation: The declared type, such as "list[int]" or "str | None".

    Returns:
        True if the value is a valid instance of the declared type.
    """
    members = _split_top_level(annotation.strip(), "|")
    if len(members) > 1:
        return any(_value_fits(value, member) for member in members)

    text = members[0]
    base, _, rest = text.partition("[")
    base = base.strip().split(".")[-1].lower()
    args = _split_top_level(rest[:-1], ",") if rest.endswith("]") else []

    if base == "none":
        return value is None
    if base in ("any", "object"):
        return True
    if base == "union" and args:
        return any(_value_fits(value, arg) for arg in args)
    if base == "optional" and len(args) == 1:
        return value is None or _value_fits(value, args[0])
    if base in _SCALAR_TYPES:
        expected = _SCALAR_TYPES[base]
        return isinstance(value, expected) and (bool in expected or not isinstance(value, bool))
    if base == "list" and len(args) <= 1:
        return isinstance(value, list) and all(_value_fits(item, args[0]) for item in value if args)
    if base == "dict" and len(args) in (0, 2):
        return isinstance(value, dict) and all(
            _value_fits(key, args[0]) and _value_fits(item, args[1])
            for key, item in value.items()
            if args
        )
    return False


def fits_interface(inputs: dict[str, Any], param_types: dict[str, str]) -> bool:
    """Check that an input supplies every parameter with a value of its declared type.

    Args:
        inputs: Proposed argument values keyed by parameter name.
        param_types: Declared type of each parameter.

    Returns:
        True if the input is a fair one for the function.
    """
    if set(inputs) != set(param_types):
        return False
    return all(_value_fits(value, param_types[name]) for name, value in inputs.items())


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
            the model's response cannot be parsed, or the code cannot be loaded.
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
    description = build_spec_description(spec, include_intent=not settings.security.strip_intent)
    user_prompt = (
        f"Propose up to {limit} inputs.\n\n"
        f"<specification>\n{description}\n</specification>\n\n"
        f"<implementation>\n{code}\n</implementation>"
    )
    candidates = parsed_reply(
        lambda: _ask_reviewer(
            user_prompt,
            model,
            settings.generation.temperature,
            settings.generation.timeout_seconds,
        ),
        _parse_candidates,
    )[:limit]

    param_types = spec.get_parameter_types()
    checks = [inv for inv in spec.invariants if inv.check]
    check_exprs = [inv.check or "" for inv in checks]

    confirmed: list[Counterexample] = []
    raised: list[RaisedCandidate] = []
    incomplete: list[RaisedCandidate] = []
    rejected = 0
    invalid = 0

    worker = IsolatedFunction(code, spec.function_name, settings.verification.call_timeout_seconds)
    try:
        worker.start()
    except ValueError as e:
        raise AxiomError(
            f"Adversarial review did not run: the code could not be loaded ({e})."
        ) from e

    try:
        for candidate in candidates:
            if not fits_interface(candidate.input, param_types):
                invalid += 1
                continue

            # The worker gets its own copy of the input, so what is recorded here
            # is the input as passed in even if the code mutates its arguments.
            outcome = worker.call(candidate.input, checks=check_exprs)
            if outcome.kind == "raised":
                raised.append(
                    RaisedCandidate(
                        input=candidate.input,
                        exception=f"{outcome.exception_type}: {outcome.message}",
                        reason=candidate.reason,
                    )
                )
                continue
            if outcome.kind != "checked":
                incomplete.append(
                    RaisedCandidate(
                        input=candidate.input,
                        exception=outcome.describe_failure(),
                        reason=candidate.reason,
                    )
                )
                continue

            # A check that errors counts as violated, as in the property runner.
            # Every violated invariant is recorded: each is its own finding, so
            # accepting one as a false positive cannot hide another.
            violated = [
                inv
                for inv, verdict in zip(checks, outcome.checks, strict=False)
                if verdict is not True
            ]
            if not violated:
                rejected += 1
            confirmed += [
                Counterexample(
                    input=candidate.input,
                    output=outcome.output_repr,
                    invariant=invariant.description,
                    check=invariant.check or "",
                    reason=candidate.reason,
                )
                for invariant in violated
            ]
    finally:
        worker.close()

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
        incomplete=incomplete,
    )


def inputs_confirmed(result: AdversarialResult) -> int:
    """Count the inputs that violated at least one invariant.

    Args:
        result: The adversarial review outcome.

    Returns:
        The number of distinct inputs among the confirmed counterexamples.
    """
    return len({repr(sorted(c.input.items(), key=lambda item: item[0])) for c in result.confirmed})


def failure_messages(result: AdversarialResult) -> list[str]:
    """Describe each input that fails the review, for a retry prompt or a report.

    Args:
        result: The adversarial review outcome.

    Returns:
        One message per confirmed counterexample and per input that did not complete.
    """
    violations = [
        f"Invariant '{c.invariant}' (check: {c.check}) failed for input {c.input}: "
        f"the code returned {c.output}"
        for c in result.confirmed
    ]
    hangs = [
        f"The code did not complete for input {item.input}: {item.exception}"
        for item in result.incomplete
    ]
    return violations + hangs


def failure_summary(result: AdversarialResult) -> str | None:
    """Summarise why a review failed, if it did.

    Args:
        result: The adversarial review outcome.

    Returns:
        A one-line summary, or None if the review passed.
    """
    parts = []
    if result.confirmed:
        count = inputs_confirmed(result)
        parts.append(f"found {count} counterexample{'s' if count != 1 else ''}")
    if result.incomplete:
        count = len(result.incomplete)
        parts.append(f"{count} input{'s' if count != 1 else ''} did not complete")
    return f"Adversarial review {' and '.join(parts)}" if parts else None


def format_adversarial_result(result: AdversarialResult) -> str:
    """Format an adversarial review for terminal output.

    Args:
        result: The adversarial review outcome.

    Returns:
        A multi-line summary.
    """
    lines = [
        f"Adversarial review ({result.model}): {result.proposed} inputs proposed, "
        f"{inputs_confirmed(result)} broke an invariant, {result.rejected} held, "
        f"{len(result.raised)} raised, {result.invalid} unusable"
        + (f", {len(result.incomplete)} did not complete" if result.incomplete else "")
    ]
    for message in failure_messages(result):
        lines.append(f"  ✗ {message}")
    for item in result.raised:
        lines.append(f"  ? {item.input} raised {item.exception} (not judged)")
    return "\n".join(lines)
