"""Cross-vendor verification of generated code.

A model from a different provider than the one that wrote the code reads the
spec, and only the spec, and writes test cases: an input and the output it
expects. Each test is then run against the code.

The two models never see each other's work, so a mistake they share has to
come from the spec and not from one vendor's habits. A disagreement is not
proof that the code is wrong: either the code is wrong, the independent model
misread the spec, or the spec leaves the case open. It fails verification so a
person looks at it, and adding the case to the spec's examples settles it.

A test is thrown out before it runs when the spec itself contradicts it: its
expected output breaks one of the spec's invariant checks, or it disagrees with
one of the spec's own examples.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ValidationError

from axiom.codegen.prompt_builder import build_spec_description
from axiom.errors import APIError, AxiomError, require_extra
from axiom.spec.models import Example, ExpectedOutput
from axiom.verify._worker import evaluate_check
from axiom.verify.adversarial import fits_interface, parsed_reply
from axiom.verify.example_runner import run_example
from axiom.verify.isolation import IsolatedFunction
from axiom.verify.models import CheckStatus

if TYPE_CHECKING:
    from axiom.config.settings import Settings
    from axiom.spec.models import Spec

logger = structlog.get_logger()

# Generation goes through the Anthropic SDK (codegen.generator.call_llm), so the
# author of the code is always an Anthropic model.
AUTHOR_PROVIDER = "anthropic"
_AUTHOR_MARKERS = ("anthropic", "claude")

SYSTEM_PROMPT = """You are an independent tester. You are given a specification for a function. \
You will not see any implementation. Write test cases that a correct implementation must pass.

Rules:
- Work only from the specification. Where it does not determine the output for an input, \
do not write a test for that input.
- Cover cases the specification's listed examples do not: boundaries, empty values, \
unusual characters, and combinations of parameters.
- Every input must be a JSON object keyed by the function's parameter names, with JSON values \
of the declared types.
- Give the exact expected return value as "expected", or, when the specification says the \
function must raise, the exception type name as "raises". Never both.

Respond with JSON only, in this form:
{"tests": [{"input": {"param": "value"}, "expected": "exact return value", \
"reason": "which part of the specification decides this"},
{"input": {"param": "bad value"}, "raises": "ValueError", "reason": "..."}]}"""


class IndependentTest(BaseModel):
    """A test case written by the independent model.

    Attributes:
        input: Argument values keyed by parameter name.
        expected: The return value the model expects, when it expects one.
        raises: The exception type name the model expects, when it expects one.
        reason: Which part of the spec the model says decides the case.
    """

    input: dict[str, Any]
    expected: Any = None
    raises: str | None = None
    reason: str = ""

    def is_well_formed(self) -> bool:
        """Check that the test states exactly one expectation.

        Returns:
            True if the test gives either "expected" or "raises", and not both.
        """
        return ("expected" in self.model_fields_set) != bool(self.raises)

    def describe_expectation(self) -> str:
        """Describe what the test expects.

        Returns:
            "raises X" or the repr of the expected value.
        """
        return f"raises {self.raises}" if self.raises else repr(self.expected)


class _TestList(BaseModel):
    tests: list[IndependentTest]


class Dispute(BaseModel):
    """A test the code did not pass, or did not finish.

    Attributes:
        input: The input that was run.
        expected: What the independent model expected.
        actual: What the code did.
        reason: The model's stated reason for the expectation.
    """

    input: dict[str, Any]
    expected: str
    actual: str
    reason: str


class CrossVendorResult(BaseModel):
    """Outcome of a cross-vendor verification.

    Attributes:
        model: The independent model that wrote the tests.
        provider: That model's provider.
        proposed: How many tests the model wrote.
        agreed: Tests the code passed.
        disputed: Tests the code failed.
        incomplete: Tests the code did not return from.
        unsound: Tests thrown out because the spec contradicts their expectation.
        invalid: Tests thrown out because they did not fit the interface or stated
            no single expectation.
    """

    model: str
    provider: str
    proposed: int
    agreed: int
    disputed: list[Dispute]
    incomplete: list[Dispute]
    unsound: int
    invalid: int


def untestable_reason(spec: Spec) -> str | None:
    """Explain why a spec cannot be cross-vendor verified, if it cannot.

    Args:
        spec: The spec to check.

    Returns:
        A reason, or None if the spec can be verified this way.
    """
    if spec.is_fastapi or spec.metadata.target != "python:function":
        return "cross-vendor verification supports Python function specs only"
    return None


def resolve_provider(model: str) -> str:
    """Find which provider serves a model.

    Args:
        model: A model name as LiteLLM takes it, such as "provider/model-name".

    Returns:
        The provider name, lower case.

    Raises:
        AxiomError: If the provider cannot be determined from the name.
    """
    litellm = require_extra("litellm", "cross-vendor", "A model from another vendor")

    litellm.suppress_debug_info = True
    try:
        provider = str(litellm.get_llm_provider(model)[1]).lower()
    except Exception as e:
        raise AxiomError(
            f"Cannot tell which provider serves the model '{model}'. "
            "Write it with its provider in front, as 'provider/model-name'."
        ) from e
    return provider


def model_provider(model: str) -> str:
    """Name the vendor behind a model, wherever it is hosted.

    Args:
        model: A model name.

    Returns:
        The author's vendor for any of its models, even one hosted by
        another provider; otherwise the provider that serves the model.

    Raises:
        AxiomError: If the provider cannot be determined.
    """
    lowered = model.lower()
    if any(marker in lowered for marker in _AUTHOR_MARKERS):
        return AUTHOR_PROVIDER
    return resolve_provider(model)


def require_independent(model: str) -> str:
    """Check that a model comes from a different vendor than the code's author.

    A model that is hosted by another provider but made by the author's vendor
    does not count as independent.

    Args:
        model: The model proposed as the independent tester.

    Returns:
        The model's provider.

    Raises:
        AxiomError: If the model is from the author's vendor, or its provider is unknown.
    """
    provider = model_provider(model)
    if provider == AUTHOR_PROVIDER:
        raise AxiomError(
            f"Cross-vendor verification did not run: '{model}' comes from the same vendor "
            f"({AUTHOR_PROVIDER}) as the model that writes the code. "
            "Set cross_vendor_model to a model from another vendor."
        )
    return provider


def call_independent_model(
    system_prompt: str,
    user_prompt: str,
    model: str,
    provider: str,
    temperature: float,
    timeout: int,
) -> str:
    """Call a model from another provider through LiteLLM.

    LiteLLM reads the provider's API key from that provider's usual
    environment variable.

    Args:
        system_prompt: The system prompt.
        user_prompt: The user prompt.
        model: Model name as LiteLLM takes it.
        provider: The model's provider, for error messages.
        temperature: Sampling temperature.
        timeout: Request timeout in seconds.

    Returns:
        The raw response text.

    Raises:
        APIError: If the call fails or returns no text.
    """
    litellm = require_extra("litellm", "cross-vendor", "A model from another vendor")
    from litellm.exceptions import BadRequestError

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    try:
        try:
            response = litellm.completion(
                model=model, messages=messages, temperature=temperature, timeout=timeout
            )
        except BadRequestError as refused:
            if "temperature" not in str(refused).lower():
                raise
            # Some models accept only their own default temperature.
            logger.info("Model refused the temperature; using its default", model=model)
            response = litellm.completion(model=model, messages=messages, timeout=timeout)
        text = response.choices[0].message.content
    except Exception as e:
        raise APIError(
            f"{type(e).__name__}: {e}. Check that the API key for '{provider}' is set "
            "in its environment variable and that the model name is right.",
            provider=provider,
            retryable=False,
        ) from e
    if not isinstance(text, str) or not text.strip():
        raise APIError("Empty response from API", provider=provider, retryable=True)
    return text


def _parse_tests(response: str) -> list[IndependentTest]:
    """Extract test cases from the model's response.

    Args:
        response: Raw model output.

    Returns:
        The test cases.

    Raises:
        AxiomError: If the response does not contain the expected JSON.
    """
    start, end = response.find("{"), response.rfind("}")
    try:
        if start == -1 or end <= start:
            raise ValueError("no JSON object found")
        return _TestList.model_validate(json.loads(response[start : end + 1])).tests
    except (ValueError, ValidationError) as e:
        raise AxiomError(
            f"Cross-vendor verification did not run: the model's response could not be "
            f"parsed ({e}). Run it again, or set a different cross_vendor_model."
        ) from e


def _contradicts_spec(test: IndependentTest, spec: Spec) -> bool:
    """Check whether the spec itself rules out a test's expectation.

    Args:
        test: The independent test.
        spec: The spec the test was written from.

    Returns:
        True if the expectation disagrees with one of the spec's examples for the
        same input, or the expected value breaks one of the spec's invariant checks.
    """
    for example in spec.examples:
        if example.input != test.input:
            continue
        own = example.expected_output
        if own.is_exception() != bool(test.raises):
            return True
        if own.is_exception():
            return own.raises != test.raises
        return bool(own.value != test.expected)

    if test.raises:
        return False
    for invariant in spec.invariants:
        if not invariant.check:
            continue
        try:
            holds = evaluate_check(invariant.check, test.input, test.expected)
        except Exception:
            # A check that cannot be evaluated on the expected value counts
            # against it, as an erroring check does for real output.
            holds = False
        if not holds:
            return True
    return False


def run_cross_vendor_verification(spec: Spec, code: str, settings: Settings) -> CrossVendorResult:
    """Have a model from another vendor write tests from the spec, then run them.

    Args:
        spec: The spec the code was generated from.
        code: The code to test. The independent model never sees it.
        settings: Axiom settings.

    Returns:
        Which tests the code passed, failed or did not finish, and which were thrown out.

    Raises:
        AxiomError: If the spec is not supported, API calls are disabled, no
            independent model is configured or it is not independent, the
            response cannot be parsed, or the code cannot be loaded.
        APIError: If the model call fails.
    """
    reason = untestable_reason(spec)
    if reason:
        raise AxiomError(f"Cross-vendor verification did not run for '{spec.spec_name}': {reason}.")
    if settings.security.local_only:
        raise AxiomError(
            "Cross-vendor verification did not run: local-only mode forbids LLM API calls. "
            "Turn off local_only or drop --cross-vendor."
        )
    model = settings.verification.cross_vendor_model
    if not model:
        raise AxiomError(
            "Cross-vendor verification did not run: no independent model is set. "
            "Pass --cross-vendor-model, or set cross_vendor_model under [verification] "
            "in axiom.toml, to a model from a vendor other than the one that writes the code."
        )
    provider = require_independent(model)

    limit = settings.verification.cross_vendor_tests
    description = build_spec_description(spec, include_intent=not settings.security.strip_intent)
    tests = parsed_reply(
        lambda: call_independent_model(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=(
                f"Write up to {limit} test cases.\n\n"
                f"<specification>\n{description}\n</specification>"
            ),
            model=model,
            provider=provider,
            temperature=settings.generation.temperature,
            timeout=settings.generation.timeout_seconds,
        ),
        _parse_tests,
    )[:limit]

    param_types = spec.get_parameter_types()
    disputed: list[Dispute] = []
    incomplete: list[Dispute] = []
    agreed = 0
    unsound = 0
    invalid = 0

    worker = IsolatedFunction(code, spec.function_name, settings.verification.call_timeout_seconds)
    try:
        worker.start()
    except ValueError as e:
        raise AxiomError(
            f"Cross-vendor verification did not run: the code could not be loaded ({e})."
        ) from e

    try:
        for number, test in enumerate(tests, start=1):
            if not test.is_well_formed() or not fits_interface(test.input, param_types):
                invalid += 1
                continue
            if _contradicts_spec(test, spec):
                unsound += 1
                continue

            example = Example(
                name=f"independent test {number}",
                input=test.input,
                expected_output=ExpectedOutput(value=test.expected, raises=test.raises),
            )
            result = run_example(worker, example)
            if result.status == CheckStatus.PASSED:
                agreed += 1
                continue
            dispute = Dispute(
                input=test.input,
                expected=test.describe_expectation(),
                actual=result.error_message or repr(result.actual),
                reason=test.reason,
            )
            (incomplete if result.status == CheckStatus.ERROR else disputed).append(dispute)
    finally:
        worker.close()

    logger.info(
        "Cross-vendor verification complete",
        spec=spec.spec_name,
        model=model,
        provider=provider,
        proposed=len(tests),
        disputed=len(disputed),
    )
    return CrossVendorResult(
        model=model,
        provider=provider,
        proposed=len(tests),
        agreed=agreed,
        disputed=disputed,
        incomplete=incomplete,
        unsound=unsound,
        invalid=invalid,
    )


def failure_messages(result: CrossVendorResult) -> list[str]:
    """Describe each test that fails the verification.

    Args:
        result: The cross-vendor outcome.

    Returns:
        One message per disputed test and per test that did not complete.
    """
    disputes = [
        f"Independent test disagrees for input {d.input}: expected {d.expected}; {d.actual}"
        for d in result.disputed
    ]
    hangs = [
        f"The code did not complete for input {d.input}: {d.actual}" for d in result.incomplete
    ]
    return disputes + hangs


def failure_summary(result: CrossVendorResult) -> str | None:
    """Summarise why a cross-vendor verification failed, if it did.

    Args:
        result: The cross-vendor outcome.

    Returns:
        A one-line summary, or None if it passed.
    """
    parts = []
    if result.disputed:
        count = len(result.disputed)
        parts.append(f"{count} independent test{'s' if count != 1 else ''} disagreed with the code")
    if result.incomplete:
        count = len(result.incomplete)
        parts.append(f"{count} test{'s' if count != 1 else ''} did not complete")
    if not parts:
        return None
    return (
        f"Cross-vendor verification: {' and '.join(parts)}. Either the code is wrong or the "
        "spec leaves the case open; add the case to the spec's examples to settle it."
    )


def format_cross_vendor_result(result: CrossVendorResult) -> str:
    """Format a cross-vendor verification for terminal output.

    Args:
        result: The cross-vendor outcome.

    Returns:
        A multi-line summary.
    """
    lines = [
        f"Cross-vendor verification ({result.model}, {result.provider}): "
        f"{result.proposed} tests written, {result.agreed} agreed, "
        f"{len(result.disputed)} disagreed, {result.unsound} contradicted the spec, "
        f"{result.invalid} unusable"
        + (f", {len(result.incomplete)} did not complete" if result.incomplete else "")
    ]
    for message, dispute in zip(
        failure_messages(result), result.disputed + result.incomplete, strict=True
    ):
        lines.append(f"  ✗ {message}")
        if dispute.reason:
            lines.append(f"      tester's reason: {dispute.reason}")
    return "\n".join(lines)
