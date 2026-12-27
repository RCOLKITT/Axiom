"""Run generated code in a child process with a deadline on every call.

Generated code can loop forever. Calling it in-process would hang verification,
so each runner loads the code in a worker process and kills that process when a
call does not answer in time.

The parent unpickles what the worker sends back. That is no wider than before:
the same generated code used to run inside the parent process.

Where the platform has no processes (Python compiled to WebAssembly, as in a
browser), the code runs in this process and no deadline applies here. The host
must supply one, for example by running Axiom in a Web Worker it can terminate.
"""

from __future__ import annotations

import contextlib
import copy
import pickle
import queue
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import structlog

from axiom.verify._worker import (
    GENERATED_MODULE_NAME,
    handle_call,
    load_function,
    read_frame,
    write_frame,
)

logger = structlog.get_logger()

DEFAULT_CALL_TIMEOUT = 10.0

_WORKER_SCRIPT = Path(__file__).with_name("_worker.py")

# Every worker process that has been started and not yet closed.
_LIVE_WORKERS: set[subprocess.Popen[bytes]] = set()
# Set once a caller has given up on its checks: no worker may start after that.
_stopped = False


def stop_all_workers() -> None:
    """Kill every worker still running and let no new one start in this process.

    For a caller that has run out of time and is about to exit without waiting
    for its checks. A worker left behind, or started by a check that is still
    unwinding, could keep running the code it was given.
    """
    global _stopped
    _stopped = True
    for process in list(_LIVE_WORKERS):
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
        _LIVE_WORKERS.discard(process)


def processes_supported() -> bool:
    """Say whether this platform can start a worker process.

    Returns:
        False for Python compiled to WebAssembly, which has no processes.
    """
    return sys.platform not in ("emscripten", "wasi")


@dataclass(frozen=True)
class CallOutcome:
    """What happened when generated code was called.

    Attributes:
        kind: "returned" (value holds the result), "checked" (checks were evaluated
            on the result), "raised" (the code raised), "timed_out" (no answer before
            the deadline), "crashed" (the worker exited) or "unreturnable" (the result
            could not be sent back to this process).
        value: The returned value, for "returned".
        output_repr: repr() of the returned value, for "checked" and "unreturnable".
        checks: One entry per requested check, for "checked": True, False, or a
            string describing the error the check itself raised.
        exception_type: Name of the raised exception type, for "raised".
        message: The exception message, or detail for the failure kinds.
    """

    kind: Literal["returned", "checked", "raised", "timed_out", "crashed", "unreturnable"]
    value: Any = None
    output_repr: str = ""
    checks: list[bool | str] = field(default_factory=list)
    exception_type: str = ""
    message: str = ""

    def describe_failure(self) -> str:
        """Describe a timed-out, crashed or unreturnable call.

        Returns:
            A sentence fragment suitable for an error message.
        """
        return self.message or self.kind


class IsolatedFunction:
    """A generated function loaded in a worker process.

    Attributes:
        timeout: Seconds allowed for loading the code and for each call.
    """

    def __init__(
        self,
        code: str,
        function_name: str,
        timeout: float = DEFAULT_CALL_TIMEOUT,
        extra_path: Path | None = None,
    ) -> None:
        """Describe the function to load. The worker starts on start() or first call.

        Args:
            code: Python source containing the function.
            function_name: Name of the function to call.
            timeout: Seconds allowed for loading the code and for each call.
            extra_path: Directory to put first on the worker's import path.
        """
        self.timeout = timeout
        self._code = code
        self._function_name = function_name
        self._extra_path = extra_path
        self._process: subprocess.Popen[bytes] | None = None
        self._replies: queue.Queue[bytes | None] = queue.Queue()
        # The loaded function, only where the platform has no processes.
        self._local: Callable[..., Any] | None = None
        # Modules that code imported from extra_path, kept out of sys.modules between calls.
        self._own_modules: dict[str, ModuleType] = {}

    def __enter__(self) -> IsolatedFunction:
        """Start the worker and load the code.

        Returns:
            This object.

        Raises:
            ValueError: If the code cannot be loaded in time.
        """
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Stop the worker."""
        self.close()

    def start(self) -> None:
        """Start a worker and load the code in it.

        Raises:
            ValueError: If the code fails to load or does not load before the deadline.
        """
        self.close()
        if _stopped:
            raise ValueError("Verification was stopped before this check could run")
        if not processes_supported():
            self._start_in_process()
            return
        sys_path = list(sys.path)
        if self._extra_path and self._extra_path.exists():
            sys_path.insert(0, str(self._extra_path.absolute()))

        process = subprocess.Popen(
            [sys.executable, str(_WORKER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self._process = process
        _LIVE_WORKERS.add(process)
        self._replies = queue.Queue()
        threading.Thread(target=_pump_replies, args=(process, self._replies), daemon=True).start()

        self._send({"code": self._code, "function_name": self._function_name, "sys_path": sys_path})
        status, reply = self._receive()
        if reply is None:
            self.close()
            if status == "exited":
                raise ValueError("Worker exited while loading the code")
            raise ValueError(f"Code did not finish loading within {self.timeout:g}s")
        message = pickle.loads(reply)
        if message[0] != "ready":
            self.close()
            raise ValueError(message[1] if len(message) > 1 else "Worker failed to load the code")

    def call(self, kwargs: dict[str, Any], checks: list[str] | None = None) -> CallOutcome:
        """Call the function, killing the worker if it does not answer in time.

        Args:
            kwargs: Arguments for the call.
            checks: Check expressions to evaluate on the result inside the worker.
                When given, the result comes back as its repr() and not as a value.

        Returns:
            What happened. A worker that was killed or died is replaced on the next call.
        """
        if not processes_supported():
            return self._call_in_process(kwargs, checks)
        if self._process is None or self._process.poll() is not None:
            try:
                self.start()
            except ValueError as e:
                return CallOutcome(kind="crashed", message=f"worker could not restart: {e}")

        if not self._send({"kwargs": kwargs, "checks": checks}):
            self.close()
            return CallOutcome(kind="crashed", message="worker exited before the call")

        status, reply = self._receive()
        if reply is None:
            self.close()
            if status == "exited":
                return CallOutcome(kind="crashed", message="worker exited during the call")
            return CallOutcome(kind="timed_out", message=f"no result within {self.timeout:g}s")

        try:
            message = pickle.loads(reply)
        except Exception as e:
            return CallOutcome(
                kind="unreturnable",
                message=f"result could not be read back: {type(e).__name__}: {e}",
            )
        return _outcome(message)

    def _start_in_process(self) -> None:
        """Load the code in this process, where no worker process can be started.

        Raises:
            ValueError: If the code fails to load.
        """
        self._own_modules = {}
        try:
            with self._in_process_imports():
                self._local = load_function(self._code, self._function_name)
        except (ValueError, KeyboardInterrupt):
            raise
        except BaseException as e:
            # As the worker does: code that exits or raises on import did not load.
            raise ValueError(f"{type(e).__name__}: {e}") from e

    def _call_in_process(self, kwargs: dict[str, Any], checks: list[str] | None) -> CallOutcome:
        """Call the function in this process. No deadline applies.

        Args:
            kwargs: Arguments for the call. The function gets a copy, as it
                does when they are sent to a worker.
            checks: Check expressions to evaluate on the result.

        Returns:
            What happened.
        """
        if self._local is None:
            try:
                self.start()
            except ValueError as e:
                return CallOutcome(kind="crashed", message=f"code could not be loaded: {e}")
        assert self._local is not None
        try:
            own_kwargs = copy.deepcopy(kwargs)
        except Exception as e:
            return CallOutcome(
                kind="crashed", message=f"arguments could not be copied: {type(e).__name__}: {e}"
            )
        with self._in_process_imports():
            reply = handle_call(self._local, {"kwargs": own_kwargs, "checks": checks})
        return _outcome(reply)

    @contextlib.contextmanager
    def _in_process_imports(self) -> Iterator[None]:
        """Give the code its own import path and dependency modules while it runs.

        A worker process has both to itself. Here they are put in place for the
        length of one load or call and taken away again, so that a dependency
        loaded for this function is not seen by another one with a module of the
        same name, and nothing is left behind in this process.
        """
        extra = None
        if self._extra_path and self._extra_path.exists():
            extra = str(self._extra_path.absolute())
        # Set aside what this process holds under a name the code's own files use,
        # so the code imports its file and not a module loaded here for something else.
        shadowed = _importable_names(self._extra_path) if extra is not None else set()
        displaced = {
            name: module
            for name, module in list(sys.modules.items())
            if name in self._own_modules or name.partition(".")[0] in shadowed
        }
        for name in displaced:
            del sys.modules[name]
        sys.modules.update(self._own_modules)
        if extra is not None:
            sys.path.insert(0, extra)
        try:
            yield
        finally:
            if extra is not None:
                with contextlib.suppress(ValueError):
                    sys.path.remove(extra)
            for name, module in list(sys.modules.items()):
                if name in self._own_modules or _belongs_to(module, name, extra):
                    self._own_modules[name] = module
                    del sys.modules[name]
            sys.modules.update(displaced)

    def close(self) -> None:
        """Stop the worker if it is running."""
        self._local = None
        self._own_modules = {}
        process, self._process = self._process, None
        if process is None:
            return
        _LIVE_WORKERS.discard(process)
        if process.poll() is None:
            process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()

    def _send(self, message: dict[str, Any]) -> bool:
        """Send one request frame.

        Args:
            message: The request.

        Returns:
            False if the worker is gone.
        """
        if self._process is None or self._process.stdin is None:
            return False
        try:
            write_frame(self._process.stdin, pickle.dumps(message))
        except (OSError, ValueError):
            return False
        return True

    def _receive(self) -> tuple[Literal["ok", "exited", "timeout"], bytes | None]:
        """Wait for one reply frame.

        Returns:
            ("ok", frame), ("exited", None) if the worker's output ended, or
            ("timeout", None) if the deadline passed first.
        """
        try:
            frame = self._replies.get(timeout=self.timeout)
        except queue.Empty:
            return "timeout", None
        return ("ok", frame) if frame is not None else ("exited", None)


def _importable_names(directory: Path | None) -> set[str]:
    """List the top-level module names a directory provides.

    Args:
        directory: A directory put on the import path for generated code.

    Returns:
        The name of each Python file and each package directly inside it.
    """
    if directory is None:
        return set()
    names: set[str] = set()
    try:
        entries = list(directory.iterdir())
    except OSError:
        return names
    for entry in entries:
        if entry.suffix == ".py" or (entry.is_dir() and (entry / "__init__.py").exists()):
            names.add(entry.stem)
    return names


def _belongs_to(module: ModuleType, name: str, extra: str | None) -> bool:
    """Say whether a module was loaded for generated code and not for this process.

    Args:
        module: A module in sys.modules.
        name: Its name there.
        extra: The directory added to the import path for the code, if any.

    Returns:
        True for the generated module itself and for a module whose file is under extra.
    """
    if name == GENERATED_MODULE_NAME:
        return True
    origin = getattr(module, "__file__", None)
    if extra is None or not isinstance(origin, str):
        return False
    return Path(origin).absolute().is_relative_to(extra)


def _outcome(message: tuple[Any, ...]) -> CallOutcome:
    """Turn a worker's reply into a CallOutcome.

    Args:
        message: The reply tuple, as handle_call builds it.

    Returns:
        The outcome it describes.
    """
    if message[0] == "raised":
        return CallOutcome(kind="raised", exception_type=message[1], message=message[2])
    if message[0] == "returned":
        return CallOutcome(kind="returned", value=message[1])
    if message[0] == "checked":
        return CallOutcome(kind="checked", output_repr=message[1], checks=message[2])
    return CallOutcome(
        kind="unreturnable",
        output_repr=message[1],
        message=f"result could not be sent back: {message[2]}",
    )


def _pump_replies(process: subprocess.Popen[bytes], replies: queue.Queue[bytes | None]) -> None:
    """Move reply frames from the worker's stdout onto a queue.

    Puts None when the stream ends, so a waiting caller learns the worker exited.

    Args:
        process: The worker process.
        replies: Queue the waiting caller reads from.
    """
    stream = process.stdout
    if stream is None:
        replies.put(None)
        return
    try:
        while (frame := read_frame(stream)) is not None:
            replies.put(frame)
    except (OSError, ValueError):
        pass
    replies.put(None)
