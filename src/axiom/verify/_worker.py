"""Child process that loads generated code and runs calls against it.

Run as a script by ``axiom.verify.isolation``. It imports only the standard
library, so it starts quickly and does not depend on the parent's state.

Protocol: length-prefixed pickle frames on stdin and stdout. The first frame
is the load request; each later frame is one call. Anything the generated code
prints goes to stderr, so it cannot corrupt the frames.
"""

from __future__ import annotations

import importlib.util
import os
import pickle
import struct
import sys
import tempfile
from collections.abc import Callable
from typing import IO, Any

_HEADER = struct.Struct(">Q")

GENERATED_MODULE_NAME = "_axiom_generated_code"

SAFE_BUILTINS: dict[str, Any] = {
    "all": all,
    "any": any,
    "len": len,
    "abs": abs,
    "min": min,
    "max": max,
    "sum": sum,
    "sorted": sorted,
    "list": list,
    "dict": dict,
    "set": set,
    "tuple": tuple,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "isinstance": isinstance,
    "hasattr": hasattr,
    "getattr": getattr,
    "True": True,
    "False": False,
    "None": None,
}


def evaluate_check(check_expr: str, inputs: dict[str, Any], output: Any) -> bool:
    """Evaluate an invariant check expression for one input and output.

    SECURITY: eval() with restricted builtins. Check expressions come from
    .axiom spec files (developer-written, version-controlled, reviewed).

    Args:
        check_expr: The check expression from the spec.
        inputs: Argument values keyed by parameter name.
        output: What the function returned.

    Returns:
        Whether the check evaluated to a truthy value.
    """
    context = {"input": inputs, "output": output, "__builtins__": SAFE_BUILTINS}
    return bool(eval(check_expr, context))


def write_frame(stream: IO[bytes], payload: bytes) -> None:
    """Write one length-prefixed frame.

    Args:
        stream: Binary stream to write to.
        payload: The frame body.
    """
    stream.write(_HEADER.pack(len(payload)) + payload)
    stream.flush()


def read_frame(stream: IO[bytes]) -> bytes | None:
    """Read one length-prefixed frame.

    Args:
        stream: Binary stream to read from.

    Returns:
        The frame body, or None if the stream ended.
    """
    header = stream.read(_HEADER.size)
    if len(header) < _HEADER.size:
        return None
    (length,) = _HEADER.unpack(header)
    body = stream.read(length)
    return body if len(body) == length else None


def load_function(code: str, function_name: str) -> Callable[..., Any]:
    """Import generated code from a temporary file and return its function.

    Args:
        code: Python source containing the function.
        function_name: Name of the function to load.

    Returns:
        The loaded function.

    Raises:
        ValueError: If the code lacks the function.
    """
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(code)
        path = handle.name
    try:
        module_spec = importlib.util.spec_from_file_location(GENERATED_MODULE_NAME, path)
        if module_spec is None or module_spec.loader is None:
            raise ValueError(f"Could not load module from {path}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[GENERATED_MODULE_NAME] = module
        module_spec.loader.exec_module(module)
    finally:
        os.unlink(path)

    if not hasattr(module, function_name):
        available = [n for n in dir(module) if not n.startswith("_")]
        raise ValueError(f"Function '{function_name}' not found in module. Available: {available}")
    func: Callable[..., Any] = getattr(module, function_name)
    return func


def handle_call(func: Callable[..., Any], request: dict[str, Any]) -> tuple[Any, ...]:
    """Run one call and describe what happened.

    Args:
        func: The loaded function.
        request: "kwargs" for the call and, optionally, "checks" to evaluate on its output.

    Returns:
        ("raised", type name, message), ("returned", value), or
        ("checked", repr of the output, one result per check). A check result is
        True, False, or a string describing the error the check itself raised.
    """
    kwargs: dict[str, Any] = request["kwargs"]
    checks: list[str] | None = request.get("checks")
    try:
        output = func(**kwargs)
    except KeyboardInterrupt:
        raise
    except BaseException as e:
        return ("raised", type(e).__name__, str(e))

    if checks is None:
        return ("returned", output)

    results: list[bool | str] = []
    for check in checks:
        try:
            results.append(evaluate_check(check, kwargs, output))
        except Exception as e:
            results.append(f"{type(e).__name__}: {e}")
    return ("checked", repr(output), results)


def main() -> None:
    """Serve load and call requests until stdin closes."""
    # Keep private handles to the protocol pipes, then point the process's own
    # stdin and stdout away from them so generated code cannot touch the frames.
    requests = os.fdopen(os.dup(0), "rb")
    replies = os.fdopen(os.dup(1), "wb")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)

    first = read_frame(requests)
    if first is None:
        return
    init: dict[str, Any] = pickle.loads(first)
    sys.path[:] = init["sys_path"]

    try:
        func = load_function(init["code"], init["function_name"])
    except KeyboardInterrupt:
        raise
    except BaseException as e:
        write_frame(replies, pickle.dumps(("load_error", f"{type(e).__name__}: {e}")))
        return
    write_frame(replies, pickle.dumps(("ready",)))

    while (frame := read_frame(requests)) is not None:
        reply = handle_call(func, pickle.loads(frame))
        try:
            payload = pickle.dumps(reply)
        except Exception as e:
            payload = pickle.dumps(("unreturnable", repr(reply[1]), f"{type(e).__name__}: {e}"))
        write_frame(replies, payload)


if __name__ == "__main__":
    main()
