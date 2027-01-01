"""``asyncio``-native interactive process session with lock-protected concurrent I/O.

Wraps :class:`kproc.Session` using ``asyncio.to_thread`` and two lazily
initialized ``asyncio.Lock`` guards (one for reads, one for writes) so multiple
coroutines can safely coordinate reads, writes, and cancellation on a single
interactive child process without blocking the event loop.
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional, Pattern, Sequence, Tuple, Union

from .session import CommandInput, ExpectMatch, Session


class AsyncSession:
    """``asyncio`` wrapper around :class:`kproc.Session` for concurrent interactive workflows.

    Delegates blocking native waits to ``asyncio.to_thread`` (keeping the event
    loop responsive at zero idle CPU) while serializing concurrent reads with
    ``_read_lock`` and concurrent writes with ``_write_lock``. Because read and
    write locks are independent:

    - Two coroutines calling :meth:`read_line` or :meth:`expect` on the same
      session execute sequentially without interleaving buffer state.
    - A writer coroutine can call :meth:`write_line` while another coroutine is
      awaiting :meth:`expect` or :meth:`read_until`.
    - :meth:`kill` and :meth:`close` intentionally bypass ``_read_lock`` so
      cancellation wakes blocked readers immediately.

    Examples:
        Run multiple independent interactive sessions concurrently::

            import asyncio, sys
            from kproc import AsyncSession

            async def compute(val: int) -> int:
                async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
                    await proc.write_line(f"print({val} * 10)")
                    line = await proc.read_line(timeout_ms=2000)
                    await proc.close_stdin()
                    await proc.join()
                    return int(line.strip())

            async def main():
                assert await asyncio.gather(compute(3), compute(7)) == [30, 70]

            asyncio.run(main())

        Coordinate a reader task and a writer task on one shared session::

            import asyncio, sys
            from kproc import AsyncSession

            async def main():
                async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
                    async def trigger():
                        await asyncio.sleep(0.05)
                        await proc.write_line("print('TOKEN=9876')")

                    match, _ = await asyncio.gather(
                        proc.expect(r"TOKEN=(\\d+)", timeout_ms=3000),
                        trigger(),
                    )
                    assert match.group(1) == "9876"

            asyncio.run(main())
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
        """Spawn a new async interactive child process session.

        Spawns the underlying :class:`Session` immediately; internal
        ``asyncio.Lock`` objects are created lazily on first ``await`` so an
        ``AsyncSession`` can be constructed safely before or inside an event
        loop.

        Args:
            command: Executable path, command string, or argv sequence.
            timeout_ms: Default millisecond deadline for awaited read/expect
                calls when ``timeout_ms=None``. Defaults to ``5000``.
            strip_ansi: When ``True``, incrementally strips ANSI CSI, OSC,
                DCS/APC, nF, and 2-byte escapes from ``stdout`` and ``stderr``.
            on_output: Optional synchronous callback invoked from the worker
                thread whenever a non-empty decoded ``stdout`` chunk is read.
            on_error: Optional synchronous callback invoked from the worker
                thread whenever a non-empty decoded ``stderr`` chunk is read.

        Raises:
            ValueError: If ``command`` is empty or contains ``\\x00`` / ``\\x1f``.
            KProcSpawnError: If the OS fails to start the child executable.
            KProcError: If the native shared library cannot be loaded.

        Note:
            Because ``on_output`` and ``on_error`` execute inside the
            ``asyncio.to_thread`` worker thread, use
            ``loop.call_soon_threadsafe(...)`` if they need to interact with
            event-loop primitives.
        """
        self._session = Session(
            command,
            timeout_ms=timeout_ms,
            strip_ansi=strip_ansi,
            on_output=on_output,
            on_error=on_error,
        )
        self._read_lock: Optional[asyncio.Lock] = None
        self._write_lock: Optional[asyncio.Lock] = None

    def _get_read_lock(self) -> asyncio.Lock:
        if self._read_lock is None:
            self._read_lock = asyncio.Lock()
        return self._read_lock

    def _get_write_lock(self) -> asyncio.Lock:
        if self._write_lock is None:
            self._write_lock = asyncio.Lock()
        return self._write_lock

    @property
    def transcript(self) -> str:
        """All decoded ``stdout`` text read from this session so far."""
        return self._session.transcript

    @property
    def exit_code(self) -> Optional[int]:
        """Process exit code after :meth:`join`, or ``None`` if still running or killed."""
        return self._session.exit_code

    @property
    def last_status(self) -> int:
        """Native status code from the most recent read (``STATUS_OK``, ``STATUS_TIMEOUT``, ``STATUS_EOF``, or ``STATUS_ERROR``)."""
        return self._session.last_status

    async def write(self, text: str) -> None:
        """Write raw UTF-8 ``text`` to child ``stdin`` and flush immediately.

        Serialized with ``_write_lock`` so concurrent writers cannot interleave
        bytes. Does not block on ``_read_lock``.

        Args:
            text: UTF-8 string to write without an automatic newline.

        Raises:
            KProcClosedError: If the session is already closed.
            KProcEOFError: If child ``stdin`` is closed or broken.

        Examples:
            Send raw input and close ``stdin``::

                await proc.write("hello\\n")
                await proc.close_stdin()
        """
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.write, text)

    async def write_line(self, line: str) -> None:
        """Write ``line + "\\n"`` as UTF-8 to child ``stdin`` and flush immediately.

        Serialized with ``_write_lock`` and runnable concurrently with an active
        read or expect call.

        Args:
            line: Line payload without trailing newline.

        Raises:
            KProcClosedError: If the session is already closed.
            KProcEOFError: If child ``stdin`` is closed or broken.

        Examples:
            Send a REPL command::

                await proc.write_line("print(2 + 2)")
                assert await proc.read_line(timeout_ms=2000) == "4"
        """
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.write_line, line)

    async def read_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from child ``stdout`` with trailing CR/LF stripped.

        Serialized with ``_read_lock``. Returns ``""`` on a genuine empty line.

        Args:
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            Decoded ``stdout`` line without trailing ``\\r`` or ``\\n``.

        Raises:
            KProcClosedError: If the session is already closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before a line arrives.
            KProcEOFError: If ``stdout`` reaches EOF with no remaining text.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Await lines sequentially or from multiple gathered coroutines::

                line = await proc.read_line(timeout_ms=2000)
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_line, timeout_ms)

    async def read_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read any currently available ``stdout`` chunk without requiring a newline.

        Serialized with ``_read_lock``. Returns ``""`` on timeout or EOF;
        inspect :attr:`last_status` to distinguish ``STATUS_TIMEOUT`` from
        ``STATUS_EOF``.

        Args:
            timeout_ms: Maximum wait in milliseconds (``0`` for non-blocking
                drain), or ``None`` for the session default.

        Returns:
            Decoded ``stdout`` chunk, or ``""`` on timeout or EOF.

        Raises:
            KProcClosedError: If the session is already closed.
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_available, timeout_ms)

    async def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        """Wait until exact substring ``marker`` appears on ``stdout``.

        Serialized with ``_read_lock`` and backed by zero-polling native
        condition-variable waits.

        Args:
            marker: Non-empty literal substring to wait for.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            Captured ``stdout`` text up to and including ``marker``.

        Raises:
            ValueError: If ``marker`` is empty.
            KProcClosedError: If the session is already closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before ``marker`` appears.
            KProcEOFError: If ``stdout`` reaches EOF before ``marker`` appears.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Wait for a custom prompt asynchronously::

                banner = await proc.read_until("READY>", timeout_ms=3000)
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_until, marker, timeout_ms)

    async def expect(
        self, pattern: Union[str, Pattern[str]], timeout_ms: Optional[int] = None
    ) -> ExpectMatch:
        """Wait until regular expression ``pattern`` matches ``stdout``.

        Serialized with ``_read_lock``.

        Args:
            pattern: Regular expression string or pre-compiled ``re.Pattern``.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            An :class:`ExpectMatch` containing ``before``, ``matched``, and
            captured ``groups``.

        Raises:
            KProcClosedError: If the session is already closed.
            KProcTimeoutError: If ``timeout_ms`` elapses without a match.
            KProcEOFError: If ``stdout`` reaches EOF without matching.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Await a structured token while another task drives ``stdin``::

                match = await proc.expect(r"port=(\\d+)", timeout_ms=3000)
                port = int(match.group(1))
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect, pattern, timeout_ms)

    async def expect_regex(
        self, pattern: Union[str, Pattern[str]], timeout_ms: Optional[int] = None
    ) -> ExpectMatch:
        """Explicit alias for :meth:`expect`.

        Args:
            pattern: Regular expression string or pre-compiled ``re.Pattern``.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            An :class:`ExpectMatch` describing the match.
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect_regex, pattern, timeout_ms)

    async def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        """Wait until any regular expression in ``patterns`` matches ``stdout``.

        Serialized with ``_read_lock``. Patterns are checked in list order, so
        the earliest matching index wins.

        Args:
            patterns: Non-empty sequence of regex strings or compiled patterns.
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            ``(winning_index, match)`` tuple.

        Raises:
            ValueError: If ``patterns`` is empty.
            KProcClosedError: If the session is already closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before any pattern matches.
            KProcEOFError: If ``stdout`` reaches EOF before any pattern matches.
            KProcError: If the native read fails with ``STATUS_ERROR``.

        Examples:
            Branch on success vs. failure output asynchronously::

                idx, match = await proc.expect_any([r"ERROR: (.+)", r"OK: (.+)"], timeout_ms=3000)
                if idx == 0:
                    raise RuntimeError(match.group(1))
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect_any, patterns, timeout_ms)

    async def read_err_line(self, timeout_ms: Optional[int] = None) -> str:
        """Read the next line from child ``stderr`` with trailing CR/LF stripped.

        Serialized with ``_read_lock``.

        Args:
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            Decoded ``stderr`` line without trailing ``\\r`` or ``\\n``.

        Raises:
            KProcClosedError: If the session is already closed.
            KProcTimeoutError: If ``timeout_ms`` elapses before a line arrives.
            KProcEOFError: If ``stderr`` reaches EOF with no remaining text.
            KProcError: If the native read fails with ``STATUS_ERROR``.
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_err_line, timeout_ms)

    async def read_err_available(self, timeout_ms: Optional[int] = None) -> str:
        """Read currently buffered child ``stderr`` output without requiring a newline.

        Serialized with ``_read_lock``. Returns ``""`` on timeout or EOF;
        inspect :attr:`last_status` to distinguish outcomes.

        Args:
            timeout_ms: Maximum wait in milliseconds, or ``None`` for the
                session default.

        Returns:
            Decoded ``stderr`` chunk, or ``""`` on timeout or EOF.

        Raises:
            KProcClosedError: If the session is already closed.
        """
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_err_available, timeout_ms)

    def is_alive(self) -> bool:
        """Non-blocking synchronous check returning ``True`` while the child is running.

        Note:
            This method is synchronous (not ``async``) because the underlying
            native check does not block.
        """
        return self._session.is_alive()

    async def close_stdin(self) -> None:
        """Close child ``stdin`` (send EOF) without killing or blocking on exit.

        Serialized with ``_write_lock``.

        Raises:
            KProcClosedError: If the session is already closed.
        """
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.close_stdin)

    async def kill(self) -> None:
        """Forcefully terminate the child process tree and release resources (idempotent).

        Intentionally does *not* acquire ``_read_lock`` so calling ``kill()``
        from another task or cancellation handler immediately unblocks any
        in-flight ``read_*`` or ``expect*`` call.
        """
        # Never block kill() on _read_lock so kill() can immediately wake blocked readers.
        await asyncio.to_thread(self._session.kill)

    async def close(self) -> None:
        """Idempotently close the session by awaiting :meth:`kill`.

        Invoked automatically when exiting an ``async with AsyncSession(...)``
        block.
        """
        await self.kill()

    async def join(self) -> int:
        """Close ``stdin``, wait for child exit, release resources, and return exit code.

        Idempotent: subsequent calls return the cached :attr:`exit_code` (or
        ``0`` if the session was previously killed).

        Returns:
            Numeric child exit code (or negative signal number on POSIX).
        """
        return await asyncio.to_thread(self._session.join)

    async def __aenter__(self) -> "AsyncSession":
        """Enter the async context manager and return ``self``."""
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        """Exit the async context manager, awaiting :meth:`close` for cleanup."""
        await self.close()
