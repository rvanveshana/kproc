"""Asyncio-native interactive process session."""

from __future__ import annotations

import asyncio
from typing import Callable, Optional, Pattern, Sequence, Tuple, Union

from .session import ExpectMatch, Session


class AsyncSession:
    """Asyncio wrapper around kproc.Session for concurrent interactive workflows."""

    def __init__(
        self,
        command: Union[str, Sequence[str]],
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

    @property
    def transcript(self) -> str:
        return self._session.transcript

    @property
    def exit_code(self) -> Optional[int]:
        return self._session.exit_code

    async def write(self, text: str) -> None:
        await asyncio.to_thread(self._session.write, text)

    async def write_line(self, line: str) -> None:
        await asyncio.to_thread(self._session.write_line, line)

    async def read_line(self, timeout_ms: Optional[int] = None) -> str:
        return await asyncio.to_thread(self._session.read_line, timeout_ms)

    async def read_available(self, timeout_ms: Optional[int] = None) -> str:
        return await asyncio.to_thread(self._session.read_available, timeout_ms)

    async def read_until(self, marker: str, timeout_ms: Optional[int] = None) -> str:
        return await asyncio.to_thread(self._session.read_until, marker, timeout_ms)

    async def expect(
        self, pattern: Union[str, Pattern[str]], timeout_ms: Optional[int] = None
    ) -> ExpectMatch:
        return await asyncio.to_thread(self._session.expect, pattern, timeout_ms)

    async def expect_any(
        self,
        patterns: Sequence[Union[str, Pattern[str]]],
        timeout_ms: Optional[int] = None,
    ) -> Tuple[int, ExpectMatch]:
        return await asyncio.to_thread(self._session.expect_any, patterns, timeout_ms)

    async def read_err_line(self, timeout_ms: Optional[int] = None) -> str:
        return await asyncio.to_thread(self._session.read_err_line, timeout_ms)

    async def read_err_available(self, timeout_ms: Optional[int] = None) -> str:
        return await asyncio.to_thread(self._session.read_err_available, timeout_ms)

    def is_alive(self) -> bool:
        return self._session.is_alive()

    async def close_stdin(self) -> None:
        await asyncio.to_thread(self._session.close_stdin)

    async def kill(self) -> None:
        await asyncio.to_thread(self._session.kill)

    async def join(self) -> int:
        return await asyncio.to_thread(self._session.join)

    async def __aenter__(self) -> "AsyncSession":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.kill()
