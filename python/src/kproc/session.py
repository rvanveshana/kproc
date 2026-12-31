"""High-level synchronous interactive Session and one-shot run() API."""

from __future__ import annotations

import codecs
import os
import re
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Callable, Optional, Pattern, Sequence, Tuple, Union

from ._native import (
    STATUS_EOF,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_TIMEOUT,
    _NativeKProc,
    encode_argv,
    get_native,
)
from .ansi import AnsiStripper
from .exceptions import (
    KProcClosedError,
    KProcEOFError,
    KProcError,
    KProcSpawnError,
    KProcTimeoutError,
)

CommandInput = Union[str, os.PathLike[str], Sequence[Union[str, os.PathLike[str]]]]


@dataclass(frozen=True)
class ExpectMatch:
    """Result of Session.expect(), Session.expect_regex(), or Session.expect_any()."""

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


class _HandleState:
    """Minimal finalizable handle state (holds no reference back to Session)."""

    __slots__ = ("native", "handle", "closed", "lock")

    def __init__(self, native: _NativeKProc, handle: int) -> None:
        self.native = native
        self.handle = handle
        self.closed = False
        self.lock = threading.Lock()


def _finalize_handle(state: _HandleState) -> None:
    """Terminate and release an unclosed native handle when Session is garbage-collected."""
    with state.lock:
        if state.closed:
            return
        state.closed = True
        handle = state.handle
    try:
        state.native.kill(handle)
    except Exception:
        pass


class Session:
    """Interactive child process session backed by the native KiranaLang engine.

    Supports context-manager and GC (`weakref.finalize`) cleanup, reliable
    millisecond timeouts via OS condition variables, deterministic timeout vs
    EOF distinction (`kirana_proc_last_status`), incremental UTF-8 decoding,
    streaming CSI + OSC ANSI stripping, direct prompt waiting (`read_until`),
    regex matching (`expect` / `expect_regex` / `expect_any`), separate `stderr`
    streaming, live callbacks, and full transcripts.
    """

    def __init__(
        self,
        command: CommandInput,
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
        self._exit_code: Optional[int] = None
        self._last_status: int = STATUS_OK

        self._out_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._err_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._out_ansi = AnsiStripper()
        self._err_ansi = AnsiStripper()

        cmd_str = encode_argv(command)
        handle = self._native.start(cmd_str)
        if handle < 0:
            raise KProcSpawnError(f"Failed to start process: {command!r}")

        self._state = _HandleState(self._native, handle)
        self._finalizer = weakref.finalize(self, _finalize_handle, self._state)

    @property
    def _handle(self) -> int:
        return self._state.handle

    @property
    def _closed(self) -> bool:
        return self._state.closed

    def _ensure_open(self) -> None:
        if self._state.closed:
            raise KProcClosedError("Session is already closed")

    def _decode_out(self, raw: bytes, *, final: bool = False) -> str:
        text = self._out_decoder.decode(raw, final=final)
        if self._strip_ansi:
            text = self._out_ansi.feed(text, final=final)
        if text:
            self._transcript_parts.append(text)
            if self._on_output:
                self._on_output(text)
        return text

    def _decode_err(self, raw: bytes, *, final: bool = False) -> str:
        text = self._err_decoder.decode(raw, final=final)
        if self._strip_ansi:
            text = self._err_ansi.feed(text, final=final)
        if text and self._on_error:
            self._on_error(text)
        return text

    @property
    def transcript(self) -> str:
        """All stdout text read from this session so far."""
        return "".join(self._transcript_parts)

    @property
    def exit_code(self) -> Optional[int]:
        """Process exit code after join(), or None if still open/killed."""
        return self._exit_code

    @property
    def last_status(self) -> int:
        """Last native read status: STATUS_OK (0), STATUS_TIMEOUT (1), STATUS_EOF (2), or STATUS_ERROR (-1)."""
        return self._last_status

    def write(self, text: str) -> None:
        """Write raw UTF-8 text to child stdin and flush immediately."""
        self._ensure_open()
        if self._native.write(self._handle, text) < 0:
            raise KProcEOFError("Failed to write to child stdin (pipe closed)")

    def write_line(self, line: str) -> None:
        """Write a line + newline to child stdin and flush immediately."""
        self._ensure_open()
        if self._native.write_line(self._handle, line) < 0:
            raise KProcEOFError("Failed to write line to child stdin (pipe closed)")

    def read_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from stdout (without trailing CR/LF).

        Returns `""` for an empty line (`"\\n"`), raises `KProcTimeoutError` if
        `timeout_ms` elapses before a line arrives, and raises `KProcEOFError`
        when the stream reaches EOF with no remaining buffered text.
        """
        self._ensure_open()
        if "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._last_status = STATUS_OK
            return line.rstrip("\r")

        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        raw, status = self._native.read_line_bytes(self._handle, ms)
        self._last_status = status

        if status == STATUS_OK:
            decoded = self._decode_out(raw, final=False)
            combined = self._buffer + decoded
            self._buffer = ""
            return combined.rstrip("\r")

        if status == STATUS_TIMEOUT:
            raise KProcTimeoutError(f"read_line timed out after {ms} ms")

        if status == STATUS_EOF:
            tail = self._decode_out(b"", final=True)
            rem = self._buffer + tail
            self._buffer = ""
            if rem:
                return rem.rstrip("\r")
            raise KProcEOFError("EOF reached on child stdout")

        raise KProcError("Native read_line failed (invalid or closed handle)")

    def _read_available_with_status(self, timeout_ms: int) -> Tuple[str, int]:
        """Internal helper returning `(decoded_text, native_status)`."""
        if self._buffer:
            out, self._buffer = self._buffer, ""
            self._last_status = STATUS_OK
            return out, STATUS_OK

        deadline = time.monotonic() + (max(timeout_ms, 0) / 1000.0)
        rem_ms = max(timeout_ms, 0)
        while True:
            raw, status = self._native.read_available_bytes(self._handle, rem_ms)
            self._last_status = status

            if status == STATUS_OK:
                text = self._decode_out(raw, final=False)
                if text:
                    return text, STATUS_OK
                # Bytes were buffered inside the incremental UTF-8 decoder or ANSI stripper;
                # wait for the remaining bytes of the sequence up to the original deadline.
                rem_ms = int((deadline - time.monotonic()) * 1000.0)
                if rem_ms <= 0:
                    return "", STATUS_OK
                continue

            if status == STATUS_EOF:
                tail = self._decode_out(raw, final=True)
                return tail, STATUS_EOF

            return "", status

    def _read_err_available_with_status(self, timeout_ms: int) -> Tuple[str, int]:
        """Internal helper returning `(decoded_stderr_text, native_status)`."""
        deadline = time.monotonic() + (max(timeout_ms, 0) / 1000.0)
        rem_ms = max(timeout_ms, 0)
        while True:
            raw, status = self._native.read_err_available_bytes(self._handle, rem_ms)
            self._last_status = status

            if status == STATUS_OK:
                text = self._decode_err(raw, final=False)
                if text:
                    return text, STATUS_OK
                rem_ms = int((deadline - time.monotonic()) * 1000.0)
                if rem_ms <= 0:
                    return "", STATUS_OK
                continue

            if status == STATUS_EOF:
                tail = self._decode_err(raw, final=True)
                return tail, STATUS_EOF

            return "", status

    def read_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read any currently buffered stdout output (even without a newline)."""
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        text, _ = self._read_available_with_status(ms)
        return text

    def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        """Block until `marker` appears in stdout, raising KProcTimeoutError or KProcEOFError."""
        self._ensure_open()
        if not marker:
            raise ValueError("marker must be non-empty")

        if marker in self._buffer:
            idx = self._buffer.index(marker) + len(marker)
            out, self._buffer = self._buffer[:idx], self._buffer[idx:]
            self._last_status = STATUS_OK
            return out

        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms

        # Zero-polling native fast path when no buffered text, no ANSI stripping, and clean UTF-8 state.
        if (
            not self._buffer
            and not self._strip_ansi
            and self._out_decoder.getstate()[0] == b""
        ):
            raw, status = self._native.read_until_bytes(
                self._handle, marker.encode("utf-8"), ms
            )
            self._last_status = status
            if status == STATUS_OK:
                return self._decode_out(raw, final=False)
            if status == STATUS_TIMEOUT:
                raise KProcTimeoutError(f"read_until({marker!r}) timed out after {ms} ms")
            if status == STATUS_EOF:
                partial = self._decode_out(raw, final=True)
                raise KProcEOFError(f"EOF before marker {marker!r}; got {partial!r}")
            raise KProcError("Native read_until failed (invalid or closed handle)")

        # Streaming path (native blocking condvar wait, zero polling).
        deadline = time.monotonic() + (max(ms, 0) / 1000.0)
        while True:
            if marker in self._buffer:
                idx = self._buffer.index(marker) + len(marker)
                out, self._buffer = self._buffer[:idx], self._buffer[idx:]
                self._last_status = STATUS_OK
                return out

            rem_ms = int((deadline - time.monotonic()) * 1000.0)
            if rem_ms <= 0:
                self._last_status = STATUS_TIMEOUT
                raise KProcTimeoutError(f"read_until({marker!r}) timed out after {ms} ms")

            raw, status = self._native.read_available_bytes(self._handle, rem_ms)
            self._last_status = status

            if status == STATUS_OK:
                self._buffer += self._decode_out(raw, final=False)
            elif status == STATUS_TIMEOUT:
                raise KProcTimeoutError(f"read_until({marker!r}) timed out after {ms} ms")
            elif status == STATUS_EOF:
                self._buffer += self._decode_out(raw, final=True)
                if marker in self._buffer:
                    idx = self._buffer.index(marker) + len(marker)
                    out, self._buffer = self._buffer[:idx], self._buffer[idx:]
                    return out
                partial, self._buffer = self._buffer, ""
                raise KProcEOFError(f"EOF before marker {marker!r}; got {partial!r}")
            else:
                raise KProcError("Native read_until failed (invalid or closed handle)")

    def expect(
        self,
        pattern: Union[str, Pattern[str]],
        timeout_ms: Optional[int] = None,
    ) -> ExpectMatch:
        """Wait until regex `pattern` matches stdout, returning an ExpectMatch."""
        _, match = self.expect_any([pattern], timeout_ms=timeout_ms)
        return match

    def expect_regex(
        self,
        pattern: Union[str, Pattern[str]],
        timeout_ms: Optional[int] = None,
    ) -> ExpectMatch:
        """Alias for `expect(pattern, timeout_ms=...)`."""
        return self.expect(pattern, timeout_ms=timeout_ms)

    def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        """Wait until any regex in `patterns` matches stdout (zero-polling native condvar wait)."""
        self._ensure_open()
        if not patterns:
            raise ValueError("patterns must be non-empty")

        compiled = [
            p if isinstance(p, re.Pattern) else re.compile(p) for p in patterns
        ]
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        deadline = time.monotonic() + (max(ms, 0) / 1000.0)

        def _match_buffer() -> Optional[Tuple[int, ExpectMatch]]:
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
            return None

        while True:
            hit = _match_buffer()
            if hit is not None:
                self._last_status = STATUS_OK
                return hit

            remaining_ms = int((deadline - time.monotonic()) * 1000.0)
            if remaining_ms <= 0:
                self._last_status = STATUS_TIMEOUT
                raise KProcTimeoutError(
                    f"expect timed out after {ms} ms (buffer={self._buffer!r})"
                )

            raw, status = self._native.read_available_bytes(self._handle, remaining_ms)
            self._last_status = status

            if status == STATUS_OK:
                self._buffer += self._decode_out(raw, final=False)
            elif status == STATUS_TIMEOUT:
                raise KProcTimeoutError(
                    f"expect timed out after {ms} ms (buffer={self._buffer!r})"
                )
            elif status == STATUS_EOF:
                self._buffer += self._decode_out(raw, final=True)
                hit = _match_buffer()
                if hit is not None:
                    return hit
                raise KProcEOFError(
                    f"EOF before matching any pattern (buffer={self._buffer!r})"
                )
            else:
                raise KProcError("Native expect read failed (invalid or closed handle)")

    def read_err_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from child stderr (raises KProcTimeoutError / KProcEOFError)."""
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        raw, status = self._native.read_err_line_bytes(self._handle, ms)
        self._last_status = status

        if status == STATUS_OK:
            return self._decode_err(raw, final=False).rstrip("\r")
        if status == STATUS_TIMEOUT:
            raise KProcTimeoutError(f"read_err_line timed out after {ms} ms")
        if status == STATUS_EOF:
            tail = self._decode_err(b"", final=True)
            if tail:
                return tail.rstrip("\r")
            raise KProcEOFError("EOF reached on child stderr")
        raise KProcError("Native read_err_line failed (invalid or closed handle)")

    def read_err_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read currently buffered child stderr output."""
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        text, _ = self._read_err_available_with_status(ms)
        return text

    def is_alive(self) -> bool:
        """Non-blocking check returning True while the child is still running."""
        if self._state.closed:
            return False
        return self._native.is_alive(self._handle)

    def close_stdin(self) -> None:
        """Close child stdin (send EOF) without killing or blocking on join."""
        self._ensure_open()
        self._native.close_stdin(self._handle)

    def kill(self) -> None:
        """Terminate the child process immediately and release native resources (idempotent)."""
        with self._state.lock:
            if self._state.closed:
                return
            self._state.closed = True
            handle = self._state.handle
        self._finalizer.detach()
        self._native.kill(handle)

    def close(self) -> None:
        """Alias for `kill()` — idempotently closes the session and releases OS resources."""
        self.kill()

    def join(self) -> int:
        """Close stdin, wait for child exit, release resources, and return exit code."""
        with self._state.lock:
            if self._state.closed:
                return self._exit_code if self._exit_code is not None else 0
            self._state.closed = True
            handle = self._state.handle
        self._finalizer.detach()
        code = self._native.join(handle)
        self._exit_code = code
        return code

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def run(
    command: CommandInput,
    *,
    stdin_text: str = "",
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
) -> ProcessResult:
    """Run a command to completion with a guaranteed timeout and full stdout/stderr capture.

    Drains both `stdout` and `stderr` strictly until both streams reach native EOF,
    preventing truncation or pipe deadlocks even on multi-megabyte output.
    """
    deadline = time.monotonic() + (max(timeout_ms, 0) / 1000.0)
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    with Session(command, timeout_ms=timeout_ms, strip_ansi=strip_ansi) as proc:
        writer_thread: Optional[threading.Thread] = None
        if stdin_text:
            def _feed_stdin() -> None:
                try:
                    proc.write(stdin_text)
                except KProcError:
                    pass
                finally:
                    try:
                        proc.close_stdin()
                    except KProcError:
                        pass

            writer_thread = threading.Thread(target=_feed_stdin, daemon=True)
            writer_thread.start()
        else:
            proc.close_stdin()

        out_eof = False
        err_eof = False

        try:
            while not (out_eof and err_eof):
                rem_ms = int((deadline - time.monotonic()) * 1000.0)
                if rem_ms <= 0:
                    proc.kill()
                    raise KProcTimeoutError(f"Command timed out after {timeout_ms} ms")

                progress = False

                if not out_eof:
                    wait_ms = rem_ms if err_eof else min(rem_ms, 15)
                    chunk, status = proc._read_available_with_status(wait_ms)
                    if chunk:
                        out_chunks.append(chunk)
                        progress = True
                    if status == STATUS_EOF:
                        out_eof = True
                        progress = True
                    elif status == STATUS_OK:
                        # Drain any immediately queued stdout chunks without waiting.
                        while True:
                            more, st2 = proc._read_available_with_status(0)
                            if more:
                                out_chunks.append(more)
                            if st2 == STATUS_EOF:
                                out_eof = True
                                break
                            if st2 != STATUS_OK:
                                break
                    elif status == STATUS_ERROR:
                        out_eof = True

                if not err_eof:
                    rem_ms = int((deadline - time.monotonic()) * 1000.0)
                    if rem_ms <= 0:
                        proc.kill()
                        raise KProcTimeoutError(f"Command timed out after {timeout_ms} ms")
                    wait_ms = rem_ms if out_eof else (0 if progress else min(rem_ms, 15))
                    err_chunk, err_status = proc._read_err_available_with_status(wait_ms)
                    if err_chunk:
                        err_chunks.append(err_chunk)
                    if err_status == STATUS_EOF:
                        err_eof = True
                    elif err_status == STATUS_OK:
                        while True:
                            more_err, est2 = proc._read_err_available_with_status(0)
                            if more_err:
                                err_chunks.append(more_err)
                            if est2 == STATUS_EOF:
                                err_eof = True
                                break
                            if est2 != STATUS_OK:
                                break
                    elif err_status == STATUS_ERROR:
                        err_eof = True

            code = proc.join()
        finally:
            if writer_thread is not None:
                writer_thread.join(timeout=1.0)

    return ProcessResult(
        exit_code=code,
        stdout="".join(out_chunks),
        stderr="".join(err_chunks),
    )
