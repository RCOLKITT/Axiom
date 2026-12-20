"""Run I/O examples against generated code."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import structlog

from axiom._generated import values_equal
from axiom.spec.models import Example, Spec
from axiom.verify.isolation import DEFAULT_CALL_TIMEOUT, CallOutcome, IsolatedFunction
from axiom.verify.models import CheckStatus, ExampleResult

logger = structlog.get_logger()


def run_examples(
    spec: Spec,
    code: str,
    generated_dir: Path | None = None,
    timeout: float = DEFAULT_CALL_TIMEOUT,
) -> list[ExampleResult]:
    """Run all examples from a spec against generated code.

    The code runs in a worker process, so an example that never returns is
    reported as an error and the remaining examples still run.

    Args:
        spec: The parsed spec with examples.
        code: The generated Python code.
        generated_dir: Optional path to generated code directory for dependency imports.
        timeout: Seconds allowed for loading the code and for each example.

    Returns:
        List of ExampleResult for each example.
    """
    if not spec.examples:
        logger.debug("No examples to run", spec=spec.spec_name)
        return []

    worker = IsolatedFunction(code, spec.function_name, timeout, extra_path=generated_dir)
    try:
        worker.start()
    except Exception as e:
        return [
            ExampleResult(
                name=ex.name,
                status=CheckStatus.ERROR,
                error_message=f"Failed to load function: {e}",
            )
            for ex in spec.examples
        ]

    results = []
    try:
        for example in spec.examples:
            result = run_example(worker, example)
            results.append(result)
            logger.debug("Example result", name=example.name, status=result.status.value)
    finally:
        worker.close()

    return results


def run_example(worker: IsolatedFunction, example: Example) -> ExampleResult:
    """Run a single example against a loaded function.

    Args:
        worker: The loaded function.
        example: The example to run.

    Returns:
        ExampleResult with pass/fail status.
    """
    start_time = time.time()
    outcome = worker.call(example.input)
    duration_ms = int((time.time() - start_time) * 1000)

    if outcome.kind in ("timed_out", "crashed", "unreturnable"):
        expects_exception = example.expected_output.is_exception()
        return ExampleResult(
            name=example.name,
            status=CheckStatus.ERROR,
            expected=(
                f"raises {example.expected_output.raises}"
                if expects_exception
                else example.expected_output.value
            ),
            error_message=f"Could not get a result: {outcome.describe_failure()}",
            duration_ms=duration_ms,
        )

    if example.expected_output.is_exception():
        return _check_exception_example(outcome, example, duration_ms)
    return _check_value_example(outcome, example, duration_ms)


def _check_value_example(outcome: CallOutcome, example: Example, duration_ms: int) -> ExampleResult:
    """Judge an example that expects a return value.

    Args:
        outcome: What the call did.
        example: The example that was run.
        duration_ms: How long the call took.

    Returns:
        ExampleResult with pass/fail status.
    """
    expected = example.expected_output.value

    if outcome.kind == "raised":
        return ExampleResult(
            name=example.name,
            status=CheckStatus.FAILED,
            expected=expected,
            error_message=f"Unexpected exception: {outcome.exception_type}: {outcome.message}",
            duration_ms=duration_ms,
        )

    actual = outcome.value
    if _values_equal(actual, expected):
        return ExampleResult(
            name=example.name,
            status=CheckStatus.PASSED,
            expected=expected,
            actual=actual,
            duration_ms=duration_ms,
        )
    return ExampleResult(
        name=example.name,
        status=CheckStatus.FAILED,
        expected=expected,
        actual=actual,
        error_message=f"Expected {_format_value(expected)}, got {_format_value(actual)}",
        duration_ms=duration_ms,
    )


def _check_exception_example(
    outcome: CallOutcome, example: Example, duration_ms: int
) -> ExampleResult:
    """Judge an example that expects an exception.

    Args:
        outcome: What the call did.
        example: The example that was run.
        duration_ms: How long the call took.

    Returns:
        ExampleResult with pass/fail status.
    """
    expected_exc = example.expected_output.raises
    message_contains = example.expected_output.message_contains

    if outcome.kind != "raised":
        return ExampleResult(
            name=example.name,
            status=CheckStatus.FAILED,
            expected=f"raises {expected_exc}",
            actual=outcome.value,
            error_message=(
                f"Expected {expected_exc} to be raised, but got return value: {outcome.value}"
            ),
            duration_ms=duration_ms,
        )

    actual_exc_name = outcome.exception_type
    if actual_exc_name != expected_exc:
        return ExampleResult(
            name=example.name,
            status=CheckStatus.FAILED,
            expected=f"raises {expected_exc}",
            actual=f"raises {actual_exc_name}",
            error_message=f"Expected {expected_exc}, got {actual_exc_name}: {outcome.message}",
            duration_ms=duration_ms,
        )

    if message_contains and message_contains.lower() not in outcome.message.lower():
        return ExampleResult(
            name=example.name,
            status=CheckStatus.FAILED,
            expected=f'raises {expected_exc} with message containing "{message_contains}"',
            actual=f'raises {actual_exc_name}: "{outcome.message}"',
            error_message=f"Exception message doesn't contain '{message_contains}'",
            duration_ms=duration_ms,
        )

    return ExampleResult(
        name=example.name,
        status=CheckStatus.PASSED,
        expected=f"raises {expected_exc}",
        actual=f"raises {actual_exc_name}",
        duration_ms=duration_ms,
    )


def _values_equal(actual: Any, expected: Any) -> bool:
    """Check if two values are equal.

    Delegates to spec-driven values_equal from _generated module.
    """
    return values_equal(actual, expected)


def _format_value(value: Any) -> str:
    """Format a value for display."""
    if isinstance(value, str):
        return repr(value)
    return str(value)
