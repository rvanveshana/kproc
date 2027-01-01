"""High-level synchronous interactive :class:`Session` and one-shot :func:`run` API.

This module implements:
    - :class:`Session`: Stateful interactive child process controller with
      millisecond OS condition-variable timeouts, incremental UTF-8 decoding,
      streaming CSI + OSC ANSI stripping, regex matching, separate ``stderr``
      reads, callbacks, transcripts, context-manager cleanup, and GC
      finalization via ``weakref.finalize``.
    - :func:`run`: One-shot command runner that feeds optional ``stdin_text``
      on a helper thread and drains both ``stdout`` and ``stderr`` to EOF under
      a hard millisecond deadline.
    - :class:`ExpectMatch` and :class:`ProcessResult`: Immutable result records.
"""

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
    """Immutable regex match returned by :meth:`Session.expect`, :meth:`Session.expect_regex`, and :meth:`Session.expect_any`.

    Attributes:
        pattern: Source pattern string of the regular expression that matched.
        before: All ``stdout`` text consumed immediately prior to the match.
        matched: Exact substring matched by the regular expression (group ``0``).
        groups: Tuple of captured subgroup strings (or ``None`` for unmatched
            optional groups), corresponding to ``re.Match.groups()``.

    Examples:
        Extract captured groups and text preceding a match::

            import sys
            from kproc import Session

            with Session([sys.executable, "-u", "-c", "print('boot ok; port=8080')"]) as p:
                m = p.expect(r"port=(\\d+)", timeout_ms=2000)
                assert m.before == "boot ok; "
                assert m.matched == "port=8080"
                assert m.group(1) == "8080"
    """

    pattern: str
    before: str
    matched: str
    groups: Tuple[Optional[str], ...] = ()

    def group(self, index: int = 0) -> Optional[str]:
        """Return the whole match (``index=0``) or a 1-indexed capture group.

        Args:
            index: ``0`` for :attr:`matched`, or ``1..len(groups)`` for a
                parenthesized capture group.

        Returns:
            The matched substring, or ``None`` if an optional capture group did
            not participate in the match.

        Raises:
            IndexError: If ``index`` is outside ``0..len(self.groups)``.

        Examples:
            >>> m = ExpectMatch(pattern=r"id=(\\d+)(?:-(\\w+))?", before="", matched="id=42", groups=("42", None))
            >>> m.group(0)
            'id=42'
            >>> m.group(1)
            '42'
            >>> m.group(2) is None
            True
        """
        if index == 0:
            return self.matched
        return self.groups[index - 1]


@dataclass(frozen=True)
class ProcessResult:
    """Immutable result returned by one-shot :func:`run`.

    Attributes:
        exit_code: Numeric exit status returned by the child process. On POSIX,
            termination by a signal is reported as ``-signal_number`` (for
            example ``-9`` for ``SIGKILL``).
        stdout: Complete captured ``stdout`` text (ANSI-stripped if
            ``strip_ansi=True`` was passed to :func:`run`).
        stderr: Complete captured ``stderr`` text (ANSI-stripped if
            ``strip_ansi=True`` was passed to :func:`run`).

    Examples:
        Inspect exit status and captured streams::

            import sys
            from kproc import run

            res = run([sys.executable, "-c", "import sys; print('ok'); sys.exit(0)"])
            assert res.ok
            assert res.exit_code == 0
            assert res.stdout.strip() == "ok"
            assert res.stderr == ""
    """

    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        """Return ``True`` when :attr:`exit_code` is ``0``, ``False`` otherwise."""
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

    Spawns a child process directly (no shell) with piped ``stdin``, ``stdout``,
    and ``stderr`` drained by dedicated native reader threads. Every blocking
    read waits on an OS condition variable with a monotonic millisecond
    deadline, avoiding busy-polling and ``stdout``/``stderr`` pipe deadlocks.

    Use ``Session`` as a context manager (``with Session(...) as proc:``) so
    the child process and native handles are always released on block exit or
    exceptions. A ``weakref.finalize`` safety net also kills leaked handles on
    garbage collection.

    Note:
        ``Session`` is not designed for concurrent reads from multiple threads
        without external synchronization. For concurrent ``asyncio`` tasks
        sharing one process, use :class:`kproc.AsyncSession`.

    Examples:
        Drive an interactive Python REPL with ``write_line``, ``read_line``, and ``read_until``::

            import sys
            from kproc import Session

            with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
                proc.write_line("print(21 * 2)")
                assert proc.read_line() == "42"

                proc.write_line("import sys; sys.stdout.write('READY>'); sys.stdout.flush()")
                banner = proc.read_until("READY>", timeout_ms=2000)
                assert banner.endswith("READY>")

                proc.close_stdin()
                assert proc.join() == 0

        Capture live logs with ANSI stripping and callbacks::

            import sys
            from kproc import Session

            seen = []
            with Session(
                [sys.executable, "-u", "-c", "print('\\x1b[32mPASS\\x1b[0m')"],
                strip_ansi=True,
                on_output=seen.append,
            ) as proc:
                assert proc.read_line(timeout_ms=2000) == "PASS"
                assert proc.join() == 0
            assert "PASS" in "".join(seen)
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
        """Spawn a new interactive child process session.

        Args:
            command: Command to launch. Pass a sequence of arguments (e.g.
                ``[sys.executable, "-u", "-i"]``) whenever arguments contain
                spaces, quotes, or Windows paths. Strings are parsed via
                ``shlex.split`` and encoded with the ``\\x1f`` exact-argv
                protocol.
            timeout_ms: Default millisecond deadline used when read or expect
                methods are called with ``timeout_ms=None``. Defaults to ``5000``.
            strip_ansi: When ``True``, incrementally strips ANSI CSI, OSC,
                DCS/APC, nF, and 2-byte escape sequences from both ``stdout``
                and ``stderr`` before buffering, matching, callbacks, or
                transcript recording. Defaults to ``False``.
            on_output: Optional callback invoked with each decoded (and
                optionally ANSI-stripped) non-empty ``stdout`` chunk as it is
                read.
            on_error: Optional callback invoked with each decoded (and
                optionally ANSI-stripped) non-empty ``stderr`` chunk as it is
                read.

        Raises:
            ValueError: If ``command`` is empty or any argument contains
                embedded ``\\x00`` or ``\\x1f`` characters.
            KProcSpawnError: If the OS fails to start the child executable.
            KProcError: If the native ``kproc`` shared library cannot be loaded.

        Examples:
            Launch with a custom default timeout and ANSI stripping::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"], timeout_ms=2500, strip_ansi=True) as proc:
                    assert proc.is_alive()

            Handle spawn failures cleanly::

                from kproc import KProcSpawnError, Session

                try:
                    Session(["missing_executable_xyz"])
                except KProcSpawnError as exc:
                    print("Spawn failed:", exc)
        """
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
        """All decoded ``stdout`` text read from this session so far.

        Reflects ANSI stripping when ``strip_ansi=True`` was enabled. Includes
        text already read from the native pipe even if an ``expect`` or
        ``read_until`` call later timed out or raised ``KProcEOFError``. Does
        not include ``stderr`` output.
        """
        return "".join(self._transcript_parts)

    @property
    def exit_code(self) -> Optional[int]:
        """Child exit code after :meth:`join`, or ``None`` if still running or killed.

        On POSIX platforms, a child terminated by a signal produces a negative
        signal number (e.g. ``-15`` for ``SIGTERM``).
        """
        return self._exit_code

    @property
    def last_status(self) -> int:
        """Native status code from the most recent read operation.

        One of:
            - ``STATUS_OK`` (``0``)
            - ``STATUS_TIMEOUT`` (``1``)
            - ``STATUS_EOF`` (``2``)
            - ``STATUS_ERROR`` (``-1``)

        Particularly useful after :meth:`read_available` or
        :meth:`read_err_available`, which return ``""`` on both timeout and EOF
        without raising.
        """
        return self._last_status

    def write(self, text: str) -> None:
        """Write raw UTF-8 ``text`` to child ``stdin`` and flush immediately.

        Unlike :meth:`write_line`, does not append a newline character.

        Args:
            text: UTF-8 string to send to child ``stdin``.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcEOFError: If child ``stdin`` was closed via :meth:`close_stdin`
                or the child process closed its input pipe.

        Examples:
            Send multi-line input and close ``stdin`` to trigger EOF processing::

                import sys
                from kproc import Session

                cmd = [sys.executable, "-u", "-c", "import sys; print(sys.stdin.read().upper())"]
                with Session(cmd) as proc:
                    proc.write("hello ")
                    proc.write("world")
                    proc.close_stdin()
                    assert proc.read_line(timeout_ms=2000) == "HELLO WORLD"
                    assert proc.join() == 0

            Handle writing after ``close_stdin()``::

                import sys
                from kproc import KProcEOFError, Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.close_stdin()
                    try:
                        proc.write("too late")
                    except KProcEOFError:
                        pass
        """
        self._ensure_open()
        if self._native.write(self._handle, text) < 0:
            raise KProcEOFError("Failed to write to child stdin (pipe closed)")

    def write_line(self, line: str) -> None:
        """Write ``line + "\\n"`` as UTF-8 to child ``stdin`` and flush immediately.

        Args:
            line: Line content without a trailing newline character.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcEOFError: If child ``stdin`` is closed or broken.

        Examples:
            Evaluate expressions in an interactive Python interpreter::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.write_line("a = 10")
                    proc.write_line("print(a + 5)")
                    assert proc.read_line(timeout_ms=2000) == "15"
                    proc.close_stdin()
                    assert proc.join() == 0

            Send an empty line to accept a prompt default::

                import sys
                from kproc import Session

                script = "val = input() or 'default'; print(val)"
                with Session([sys.executable, "-u", "-c", script]) as proc:
                    proc.write_line("")
                    assert proc.read_line(timeout_ms=2000) == "default"
                    assert proc.join() == 0
        """
        self._ensure_open()
        if self._native.write_line(self._handle, line) < 0:
            raise KProcEOFError("Failed to write line to child stdin (pipe closed)")

    def read_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from child ``stdout`` with trailing CR/LF stripped.

        Returns ``""`` with ``last_status == STATUS_OK`` when the child emits a
        genuine blank line (``"\\n"`` or ``"\\r\\n"``). If EOF is reached while
        trailing unterminated bytes remain, those bytes are returned first, and
        the subsequent call raises :exc:`KProcEOFError`.

        Args:
            timeout_ms: Maximum time to wait in milliseconds, or ``None`` to
                use the session's default ``timeout_ms``.

        Returns:
            Decoded line without trailing ``\\r`` or ``\\n``.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before a full line
                arrives. The session remains alive and usable.
            KProcEOFError: If ``stdout`` reaches EOF with no remaining buffered
                text.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Distinguish blank lines from EOF deterministically::

                import sys
                from kproc import KProcEOFError, STATUS_EOF, STATUS_OK, Session

                with Session([sys.executable, "-u", "-c", "print('a\\n\\nb')"]) as proc:
                    assert proc.read_line() == "a"
                    assert proc.read_line() == ""
                    assert proc.last_status == STATUS_OK
                    assert proc.read_line() == "b"
                    try:
                        proc.read_line()
                    except KProcEOFError:
                        assert proc.last_status == STATUS_EOF
                    proc.join()

            Time out on a silent child, then recover with new input::

                import sys
                from kproc import KProcTimeoutError, Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    try:
                        proc.read_line(timeout_ms=100)
                    except KProcTimeoutError:
                        pass
                    proc.write_line("print('still alive')")
                    assert proc.read_line(timeout_ms=2000) == "still alive"
                    proc.close_stdin()
                    proc.join()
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
        """Read any currently available ``stdout`` output without requiring a newline.

        Returns immediately if buffered text is already waiting. Otherwise
        blocks on the native condition variable up to ``timeout_ms`` until at
        least one decoded character is produced or EOF is reached.

        Unlike :meth:`read_line`, this method returns ``""`` instead of raising
        on timeout or EOF. Inspect :attr:`last_status` (``STATUS_OK``,
        ``STATUS_TIMEOUT``, or ``STATUS_EOF``) to distinguish the outcome.

        Args:
            timeout_ms: Maximum wait in milliseconds (pass ``0`` for a
                non-blocking drain), or ``None`` for the session default.

        Returns:
            Decoded ``stdout`` chunk, or ``""`` if no data arrived before the
            deadline or EOF was reached.

        Raises:
            KProcClosedError: If the session has already been closed.

        Examples:
            Stream chunks until deterministic ``STATUS_EOF``::

                import sys
                from kproc import STATUS_EOF, Session

                with Session([sys.executable, "-u", "-c", "print('hello')"]) as proc:
                    parts = []
                    while True:
                        chunk = proc.read_available(timeout_ms=1000)
                        if chunk:
                            parts.append(chunk)
                        if proc.last_status == STATUS_EOF:
                            break
                    assert "".join(parts).strip() == "hello"
                    proc.join()

            Non-blocking peek with ``timeout_ms=0``::

                import sys
                from kproc import STATUS_TIMEOUT, Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    chunk = proc.read_available(timeout_ms=0)
                    assert chunk == ""
                    assert proc.last_status == STATUS_TIMEOUT
        """
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        text, _ = self._read_available_with_status(ms)
        return text

    def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        """Block with zero polling until exact substring ``marker`` appears on ``stdout``.

        Consumes and returns all ``stdout`` text up to and including the first
        occurrence of ``marker``, preserving any trailing bytes in the session
        buffer for subsequent reads.

        Uses the direct native ``kproc_read_until`` fast path when the Python
        buffer is empty, ``strip_ansi`` is ``False``, and the incremental UTF-8
        decoder has no pending partial bytes; otherwise streams through the
        native condition-variable wait loop.

        Args:
            marker: Non-empty literal substring to wait for (e.g. ``">>> "`` or
                ``"sqlite> "``).
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            All ``stdout`` output up to and including ``marker``.

        Raises:
            ValueError: If ``marker`` is empty (``""``).
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before ``marker``
                appears. Buffered bytes remain intact for follow-up reads.
            KProcEOFError: If ``stdout`` reaches EOF before ``marker`` appears
                (the exception message includes the partial text captured).
            KProcError: If the native read reports ``STATUS_ERROR``.

        Examples:
            Wait for a prompt emitted without a trailing newline::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.write_line("import sys; sys.stdout.write('db> '); sys.stdout.flush()")
                    out = proc.read_until("db> ", timeout_ms=2000)
                    assert out.endswith("db> ")
                    proc.close_stdin()
                    proc.join()

            Handle EOF before marker arrives::

                import sys
                from kproc import KProcEOFError, Session

                with Session([sys.executable, "-u", "-c", "print('boot failed')"]) as proc:
                    try:
                        proc.read_until("READY>", timeout_ms=2000)
                    except KProcEOFError as exc:
                        assert "boot failed" in str(exc)
        """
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
        """Wait until regular expression ``pattern`` matches ``stdout``.

        Searches accumulated ``stdout`` using ``re.search`` as chunks arrive
        from the native condition-variable wait loop. Consumes everything up to
        the end of the match and retains any subsequent bytes in the buffer.

        Args:
            pattern: Regular expression string or pre-compiled ``re.Pattern``.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            An :class:`ExpectMatch` containing ``before``, ``matched``, and any
            captured ``groups``.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses without a match. The
                exception message includes the buffered text seen so far.
            KProcEOFError: If ``stdout`` reaches EOF without matching.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Extract structured fields with regex capture groups::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.write_line("print('status=OK code=200')")
                    match = proc.expect(r"status=(\\w+) code=(\\d+)", timeout_ms=2000)
                    assert match.group(1) == "OK"
                    assert match.group(2) == "200"
                    proc.close_stdin()
                    proc.join()

            Use a pre-compiled pattern with ``re.IGNORECASE``::

                import re, sys
                from kproc import Session

                pat = re.compile(r"ready on port (\\d+)", re.IGNORECASE)
                with Session([sys.executable, "-u", "-c", "print('READY ON PORT 9000')"]) as proc:
                    match = proc.expect(pat, timeout_ms=2000)
                    assert match.group(1) == "9000"
        """
        _, match = self.expect_any([pattern], timeout_ms=timeout_ms)
        return match

    def expect_regex(
        self,
        pattern: Union[str, Pattern[str]],
        timeout_ms: Optional[int] = None,
    ) -> ExpectMatch:
        """Explicit alias for :meth:`expect`.

        Args:
            pattern: Regular expression string or pre-compiled ``re.Pattern``.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            An :class:`ExpectMatch` describing the first match.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses without a match.
            KProcEOFError: If ``stdout`` reaches EOF without matching.
        """
        return self.expect(pattern, timeout_ms=timeout_ms)

    def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        """Wait until any regular expression in ``patterns`` matches ``stdout``.

        Patterns are tested in list order against the accumulated buffer after
        each chunk arrives, so the lowest-indexed matching pattern wins when
        multiple patterns match the same buffered text.

        Args:
            patterns: Non-empty sequence of regex strings or pre-compiled
                ``re.Pattern`` objects.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            A ``(index, match)`` tuple where ``index`` is the 0-based position
            of the winning pattern in ``patterns`` and ``match`` is the
            corresponding :class:`ExpectMatch`.

        Raises:
            ValueError: If ``patterns`` is empty.
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before any pattern
                matches.
            KProcEOFError: If ``stdout`` reaches EOF before any pattern matches.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Branch on success vs. error output from an interactive command::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.write_line("print('DONE_DEPLOY')")
                    idx, match = proc.expect_any(
                        [r"ERROR_(\\w+)", r"DONE_(\\w+)"],
                        timeout_ms=2000,
                    )
                    assert idx == 1
                    assert match.group(1) == "DEPLOY"
                    proc.close_stdin()
                    proc.join()

            Handle timeout while retaining unconsumed buffer output::

                import sys
                from kproc import KProcTimeoutError, Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    proc.write_line("print('warming up...')")
                    try:
                        proc.expect_any([r"READY", r"FATAL"], timeout_ms=150)
                    except KProcTimeoutError as exc:
                        assert "warming up..." in str(exc)
        """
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
        """Read the next line from child ``stderr`` with trailing CR/LF stripped.

        Drains the independent native ``stderr`` buffer populated by its own
        reader thread, so reading ``stderr`` never deadlocks against heavy
        ``stdout`` output. Invokes ``on_error`` (when configured) and applies
        ANSI stripping if ``strip_ansi=True``.

        Args:
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            Decoded ``stderr`` line without trailing ``\\r`` or ``\\n``.

        Raises:
            KProcClosedError: If the session has already been closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before a ``stderr``
                line arrives.
            KProcEOFError: If ``stderr`` reaches EOF with no remaining text.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Read structured warnings from ``stderr`` until EOF::

                import sys
                from kproc import KProcEOFError, Session

                script = "import sys; sys.stderr.write('WARN_1\\nWARN_2\\n'); sys.stderr.flush()"
                with Session([sys.executable, "-u", "-c", script]) as proc:
                    assert proc.read_err_line(timeout_ms=2000) == "WARN_1"
                    assert proc.read_err_line(timeout_ms=2000) == "WARN_2"
                    try:
                        proc.read_err_line(timeout_ms=2000)
                    except KProcEOFError:
                        pass
                    assert proc.join() == 0
        """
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
        """Read currently buffered child ``stderr`` output without requiring a newline.

        Like :meth:`read_available`, returns ``""`` on timeout or EOF instead
        of raising; inspect :attr:`last_status` to distinguish ``STATUS_TIMEOUT``
        from ``STATUS_EOF``.

        Args:
            timeout_ms: Maximum wait in milliseconds (``0`` for non-blocking
                poll), or ``None`` for the session default.

        Returns:
            Decoded ``stderr`` chunk, or ``""`` on timeout or EOF.

        Raises:
            KProcClosedError: If the session has already been closed.

        Examples:
            Non-blocking check for diagnostic errors::

                import sys
                from kproc import Session

                script = "import sys; sys.stderr.write('partial err'); sys.stderr.flush()"
                with Session([sys.executable, "-u", "-c", script]) as proc:
                    err = proc.read_err_available(timeout_ms=2000)
                    assert err == "partial err"
                    proc.join()
        """
        self._ensure_open()
        ms = self._default_timeout_ms if timeout_ms is None else timeout_ms
        text, _ = self._read_err_available_with_status(ms)
        return text

    def is_alive(self) -> bool:
        """Check whether the child process is still running without blocking.

        Always returns ``False`` after :meth:`kill`, :meth:`close`, or
        :meth:`join`. On Windows, queries ``GetExitCodeProcess`` for
        ``STILL_ACTIVE``; on POSIX, reports ``True`` until both stdio pipes
        observe EOF or the handle is closed.

        Returns:
            ``True`` while the child process is active, ``False`` otherwise.

        Examples:
            Verify liveness before and after ``join()``::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-i"]) as proc:
                    assert proc.is_alive()
                    proc.close_stdin()
                    proc.join()
                    assert not proc.is_alive()
        """
        if self._state.closed:
            return False
        return self._native.is_alive(self._handle)

    def close_stdin(self) -> None:
        """Close the child ``stdin`` pipe to signal EOF without killing or joining.

        Use this when the child reads until ``stdin`` closes before producing
        its final output, allowing you to drain ``stdout``/``stderr`` before
        calling :meth:`join`. Calling ``close_stdin()`` more than once on an
        open session is safe.

        Raises:
            KProcClosedError: If the session has already been closed.

        Examples:
            Feed input to a stdin-to-stdout filter and read the result::

                import sys
                from kproc import Session

                cmd = [sys.executable, "-u", "-c", "import sys; print(len(sys.stdin.read()))"]
                with Session(cmd) as proc:
                    proc.write("abcde")
                    proc.close_stdin()
                    assert proc.read_line(timeout_ms=2000) == "5"
                    assert proc.join() == 0
        """
        self._ensure_open()
        self._native.close_stdin(self._handle)

    def kill(self) -> None:
        """Forcefully terminate the child process and release native resources.

        Idempotent: calling ``kill()`` on an already-closed or joined session
        is a no-op. On Windows, terminates the entire Windows Job Object
        process tree via ``TerminateJobObject``. Also wakes any blocked readers
        on the native condition variable.

        Note:
            After ``kill()``, :attr:`exit_code` remains ``None`` (unless
            :meth:`join` had already completed earlier), and any further read
            or write raises :exc:`KProcClosedError`.

        Examples:
            Abort a hung process immediately::

                import sys
                from kproc import KProcTimeoutError, Session

                with Session([sys.executable, "-u", "-c", "import time; time.sleep(30)"]) as proc:
                    try:
                        proc.read_line(timeout_ms=100)
                    except KProcTimeoutError:
                        proc.kill()
                    assert not proc.is_alive()
        """
        with self._state.lock:
            if self._state.closed:
                return
            self._state.closed = True
            handle = self._state.handle
        self._finalizer.detach()
        self._native.kill(handle)

    def close(self) -> None:
        """Idempotently close the session by calling :meth:`kill`.

        Invoked automatically when exiting a ``with Session(...)`` block.
        """
        self.kill()

    def join(self) -> int:
        """Close ``stdin``, wait for child exit, release resources, and return exit code.

        Idempotent: subsequent calls return the cached :attr:`exit_code` (or
        ``0`` if the session was previously killed without joining).

        Returns:
            Numeric exit status of the child process (or ``-signal_number`` if
            terminated by a POSIX signal).

        Note:
            ``join()`` blocks until both reader threads observe EOF and the
            child exits. If a child may ignore ``stdin`` EOF and hang, enforce
            a deadline with ``read_*`` / ``expect`` first and call :meth:`kill`
            on timeout.

        Examples:
            Wait for a clean exit and inspect ``exit_code``::

                import sys
                from kproc import Session

                with Session([sys.executable, "-u", "-c", "import sys; sys.exit(7)"]) as proc:
                    code = proc.join()
                    assert code == 7
                    assert proc.exit_code == 7
                    assert proc.join() == 7  # idempotent
        """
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
        """Enter the context manager and return ``self``."""
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        """Exit the context manager, calling :meth:`close` to guarantee cleanup."""
        self.close()


def run(
    command: CommandInput,
    *,
    stdin_text: str = "",
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
) -> ProcessResult:
    """Run a command to completion under a hard millisecond deadline, capturing ``stdout`` and ``stderr``.

    Feeds ``stdin_text`` on a daemon helper thread (preventing large-stdin
    deadlocks) and drains both ``stdout`` and ``stderr`` strictly until both
    streams reach native ``STATUS_EOF``, preventing truncation or pipe
    deadlocks even on multi-megabyte concurrent output. If ``timeout_ms`` is
    exceeded, kills the child process tree immediately and raises
    :exc:`KProcTimeoutError`.

    Args:
        command: Executable path, command string, or argv sequence.
        stdin_text: Optional UTF-8 text to feed to child ``stdin`` before
            closing ``stdin``. Defaults to ``""``.
        timeout_ms: Total wall-clock deadline in milliseconds for the entire
            command. Defaults to ``5000``.
        strip_ansi: When ``True``, strips ANSI CSI, OSC, DCS/APC, nF, and
            2-byte escape sequences from both captured ``stdout`` and
            ``stderr``. Defaults to ``False``.

    Returns:
        A :class:`ProcessResult` with ``exit_code``, ``stdout``, ``stderr``,
        and boolean ``ok`` property.

    Raises:
        ValueError: If ``command`` is empty or contains ``\\x00`` / ``\\x1f``.
        KProcSpawnError: If the command cannot be started.
        KProcTimeoutError: If the child does not finish within ``timeout_ms``
            (the child is killed before the exception is raised).

    Examples:
        Run a command with ``stdin_text`` and check ``res.ok``::

            import sys
            from kproc import run

            res = run(
                [sys.executable, "-u", "-i"],
                stdin_text="print(7 * 6)\\n",
                timeout_ms=4000,
            )
            assert res.ok
            assert res.stdout.strip() == "42"

        Capture non-zero exit codes and ANSI-stripped output::

            import sys
            from kproc import run

            script = "import sys; print('\\x1b[31mFAIL\\x1b[0m'); sys.stderr.write('detail\\n'); sys.exit(2)"
            res = run([sys.executable, "-u", "-c", script], strip_ansi=True)
            assert not res.ok
            assert res.exit_code == 2
            assert res.stdout.strip() == "FAIL"
            assert res.stderr.strip() == "detail"

        Terminate a hung process cleanly on timeout::

            import sys
            from kproc import KProcTimeoutError, run

            try:
                run([sys.executable, "-c", "import time; time.sleep(30)"], timeout_ms=150)
            except KProcTimeoutError:
                print("Hung command killed after 150 ms")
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
