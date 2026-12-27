"""High-level synchronous interactive Session and one-shot run() API."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Optional, Pattern, Sequence, Tuple, Union

from ._native import get_native
from .ansi import strip_ansi as _strip_ansi
from .exceptions import (
    KProcClosedError,
    KProcEOFError,
    KProcSpawnError,
    KProcTimeoutError,
)


@dataclass(frozen=True)
class ExpectMatch:
    """Result of Session.expect() or Session.expect_any()."""

    pattern: str
    before: str
    matched: str
    groups: Tuple[Optional[str], ...] = ()

    def group(self, index: int = 0) -> Optional[str]:
        if index == 0:
            return self.matched
        return self.groups[index - 1]


@dataclass(frozen=True)
class ProcessResult:
    """Result of one-shot run()."""

    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


def _normalize_command(command: Union[str, Sequence[str]]) -> str:
    if isinstance(command, str):
        import shlex
        parts = shlex.split(command, posix=False)
        cleaned = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
        return "\x1f".join(cleaned)
    return "\x1f".join(str(part) for part in command)


class Session:
    """Interactive child process session backed by the native KiranaLang engine.

    Supports context-manager cleanup, reliable millisecond timeouts, direct
    prompt waiting (`read_until`), regex matching (`expect` / `expect_any`),
    separate `stderr` streaming, ANSI stripping, live callbacks, and transcripts.
    """

    def __init__(
        self,
        command: Union[str, Sequence[str]],
        *,
        timeout_ms: int = 5000,
        strip_ansi: bool = False,
        on_output: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._native = get_native()
        self._default_timeout_ms = timeout_ms
        self._strip_ansi = strip_ansi
        self._on_output = on_output
        self._on_error = on_error
        self._buffer = ""
        self._transcript_parts: list[str] = []
        self._closed = False
        self._exit_code: Optional[int] = None

        cmd_str = _normalize_command(command)
        handle = self._native.start(cmd_str)
        if handle < 0:
            raise KProcSpawnError(f"Failed to start process: {cmd_str!r}")
        self._handle = handle

    def _ensure_open(self) -> None:
        if self._closed:
            raise KProcClosedError("Session is already closed")

    def _clean(self, text: str) -> str:
        return _strip_ansi(text) if self._strip_ansi else text

    def _record_out(self, text: str) -> str:
        cleaned = self._clean(text)
        if cleaned:
            self._transcript_parts.append(cleaned)
            if self._on_output:
                self._on_output(cleaned)
        return cleaned

    def _record_err(self, text: str) -> str:
        cleaned = self._clean(text)
        if cleaned and self._on_error:
            self._on_error(cleaned)
        return cleaned

    @property
    def transcript(self) -> str:
        """All stdout text read from this session so far."""
        return "".join(self._transcript_parts)

    @property
    def exit_code(self) -> Optional[int]:
        """Process exit code after join(), or None if still open/killed."""
        return self._exit_code

    def write(self, text: str) -> None:
        """Write raw text to child stdin and flush immediately."""
        self._ensure_open()
        if self._native.write(self._handle, text) < 0:
            raise KProcEOFError("Failed to write to child stdin (pipe closed)")

    def write_line(self, line: str) -> None:
        """Write a line + newline to child stdin and flush immediately."""
        self._ensure_open()
        if self._native.write_line(self._handle, line) < 0:
            raise KProcEOFError("Failed to write line to child stdin (pipe closed)")

    def read_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from stdout (without trailing CR/LF)."""
        self._ensure_open()
        if "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            return line.rstrip("\r")
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        t0 = time.monotonic()
        raw = self._native.read_line(self._handle, ms)
        if raw == "":
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if self._buffer:
                rem, self._buffer = self._buffer, ""
                return rem.rstrip("\r")
            if self.is_alive() and elapsed_ms >= max(ms - 15, 0):
                raise KProcTimeoutError(f"read_line timed out after {ms} ms")
            return ""
        combined = self._buffer + raw
        self._buffer = ""
        return self._record_out(combined)

    def read_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read any currently buffered stdout output (even without a newline)."""
        self._ensure_open()
        if self._buffer:
            out, self._buffer = self._buffer, ""
            return out
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        raw = self._native.read_available(self._handle, ms)
        return self._record_out(raw)

    def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        """Block directly in native code until `marker` appears in stdout."""
        self._ensure_open()
        if not marker:
            raise ValueError("marker must be non-empty")
        if marker in self._buffer:
            idx = self._buffer.index(marker) + len(marker)
            out, self._buffer = self._buffer[:idx], self._buffer[idx:]
            return out
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        t0 = time.monotonic()
        raw = self._native.read_until(self._handle, marker, ms)
        if raw == "":
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if self.is_alive() and elapsed_ms >= max(ms - 15, 0):
                raise KProcTimeoutError(f"read_until({marker!r}) timed out after {ms} ms")
            raise KProcEOFError(f"EOF before marker {marker!r}")
        combined = self._buffer + self._record_out(raw)
        self._buffer = ""
        if marker not in combined:
            raise KProcEOFError(f"EOF before marker {marker!r}; got {combined!r}")
        return combined

    def expect(
        self,
        pattern: Union[str, Pattern[str]],
        timeout_ms: Optional[int] = None,
    ) -> ExpectMatch:
        """Wait until regex `pattern` matches stdout, returning an ExpectMatch."""
        _, match = self.expect_any([pattern], timeout_ms=timeout_ms)
        return match

    def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        """Wait until any regex in `patterns` matches stdout."""
        self._ensure_open()
        compiled = [
            p if isinstance(p, re.Pattern) else re.compile(p) for p in patterns
        ]
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        deadline = time.monotonic() + (ms / 1000.0)

        while True:
            for idx, regex in enumerate(compiled):
                m = regex.search(self._buffer)
                if m:
                    before = self._buffer[: m.start()]
                    matched = m.group(0)
                    self._buffer = self._buffer[m.end() :]
                    return idx, ExpectMatch(
                        pattern=regex.pattern,
                        before=before,
                        matched=matched,
                        groups=m.groups(),
                    )
            remaining_ms = int((deadline - time.monotonic()) * 1000.0)
            if remaining_ms <= 0:
                raise KProcTimeoutError(
                    f"expect timed out after {ms} ms (buffer={self._buffer!r})"
                )
            chunk = self._native.read_available(self._handle, min(remaining_ms, 100))
            if chunk:
                self._buffer += self._record_out(chunk)
            elif not self.is_alive():
                raise KProcEOFError(
                    f"EOF before matching any pattern (buffer={self._buffer!r})"
                )

    def read_err_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from child stderr."""
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        return self._record_err(self._native.read_err_line(self._handle, ms))

    def read_err_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read currently buffered child stderr output."""
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        return self._record_err(self._native.read_err_available(self._handle, ms))

    def is_alive(self) -> bool:
        """Non-blocking check returning True while the child is still running."""
        if self._closed:
            return False
        return self._native.is_alive(self._handle)

    def close_stdin(self) -> None:
        """Close child stdin (send EOF) without killing or blocking on join."""
        self._ensure_open()
        self._native.close_stdin(self._handle)

    def kill(self) -> None:
        """Terminate the child process immediately and release native resources."""
        if not self._closed:
            self._native.kill(self._handle)
            self._closed = True

    def join(self) -> int:
        """Close stdin, wait for child exit, release resources, and return exit code."""
        if self._closed:
            return self._exit_code if self._exit_code is not None else 0
        code = self._native.join(self._handle)
        self._exit_code = code
        self._closed = True
        return code

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._closed:
            self.kill()


def run(
    command: Union[str, Sequence[str]],
    *,
    stdin_text: str = "",
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
) -> ProcessResult:
    """Run a command to completion with a guaranteed timeout and capture stdout/stderr."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    with Session(command, timeout_ms=timeout_ms, strip_ansi=strip_ansi) as proc:
        if stdin_text:
            proc.write(stdin_text)
        proc.close_stdin()

        while True:
            rem_ms = int((deadline - time.monotonic()) * 1000.0)
            if rem_ms <= 0:
                proc.kill()
                raise KProcTimeoutError(f"Command timed out after {timeout_ms} ms")
            chunk = proc.read_available(timeout_ms=min(rem_ms, 50))
            if chunk:
                out_chunks.append(chunk)
            err_chunk = proc.read_err_available(timeout_ms=5)
            if err_chunk:
                err_chunks.append(err_chunk)
            if not chunk and not err_chunk and not proc.is_alive():
                break

        # Drain any trailing stderr
        while True:
            tail_err = proc.read_err_available(timeout_ms=5)
            if not tail_err:
                break
            err_chunks.append(tail_err)

        code = proc.join()

    return ProcessResult(
        exit_code=code,
        stdout="".join(out_chunks),
        stderr="".join(err_chunks),
    )
