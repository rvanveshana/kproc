"""Asyncio-native interactive process session with lock-protected concurrent I/O."""

from __future__ import annotations

import asyncio
from typing import Callable, Optional, Pattern, Sequence, Tuple, Union

from .session import CommandInput, ExpectMatch, Session


class AsyncSession:
    """Asyncio wrapper around kproc.Session for concurrent interactive workflows.

    Serializes concurrent reads (`_read_lock`) and concurrent writes (`_write_lock`)
    with `asyncio.Lock` so multiple tasks sharing one session can never interleave
    `expect`/`read_line` buffer state or partial `write` calls, while still allowing
    writes while a read awaits and immediate unblocking on `kill()` / `close()`.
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
        return self._session.transcript

    @property
    def exit_code(self) -> Optional[int]:
        return self._session.exit_code

    @property
    def last_status(self) -> int:
        return self._session.last_status

    async def write(self, text: str) -> None:
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.write, text)

    async def write_line(self, line: str) -> None:
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.write_line, line)

    async def read_line(self, timeout_ms: Optional[int] = None) -> str:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_line, timeout_ms)

    async def read_available(self, timeout_ms: Optional[int] = None) -> str:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_available, timeout_ms)

    async def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_until, marker, timeout_ms)

    async def expect(
        self, pattern: Union[str, Pattern[str]], timeout_ms: Optional[int] = None
    ) -> ExpectMatch:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect, pattern, timeout_ms)

    async def expect_regex(
        self, pattern: Union[str, Pattern[str]], timeout_ms: Optional[int] = None
    ) -> ExpectMatch:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect_regex, pattern, timeout_ms)

    async def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.expect_any, patterns, timeout_ms)

    async def read_err_line(self, timeout_ms: Optional[int] = None) -> str:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_err_line, timeout_ms)

    async def read_err_available(self, timeout_ms: Optional[int] = None) -> str:
        async with self._get_read_lock():
            return await asyncio.to_thread(self._session.read_err_available, timeout_ms)

    def is_alive(self) -> bool:
        return self._session.is_alive()

    async def close_stdin(self) -> None:
        async with self._get_write_lock():
            await asyncio.to_thread(self._session.close_stdin)

    async def kill(self) -> None:
        # Never block kill() on _read_lock so kill() can immediately wake blocked readers.
        await asyncio.to_thread(self._session.kill)

    async def close(self) -> None:
        """Alias for `kill()` — idempotently closes the session."""
        await self.kill()

    async def join(self) -> int:
        return await asyncio.to_thread(self._session.join)

    async def __aenter__(self) -> "AsyncSession":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()
