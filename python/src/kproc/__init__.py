"""Cross-platform interactive OS process and console control powered by KiranaLang.

``kproc`` wraps a KiranaLang-compiled C-ABI shared library (``kproc.dll``,
``libkproc.so``, or ``libkproc.dylib``) using only Python's standard ``ctypes``
module. It provides deterministic millisecond timeouts via OS condition
variables, separate non-deadlocking ``stdout`` and ``stderr`` reader threads,
incremental UTF-8 decoding, streaming ANSI stripping, and lock-protected
``asyncio`` sessions.

Public exports:
    Sessions & execution:
        - :class:`Session`: Synchronous interactive child process controller.
        - :class:`AsyncSession`: ``asyncio`` wrapper with separate read/write locks.
        - :func:`run`: One-shot helper that drains ``stdout``/``stderr`` to EOF.
    Data types:
        - :class:`ExpectMatch`: Match payload returned by ``expect`` methods.
        - :class:`ProcessResult`: Completed process output and exit code from ``run``.
    ANSI utilities:
        - :func:`strip_ansi`: Stateless ANSI CSI/OSC/DCS/2-byte escape remover.
        - :class:`AnsiStripper`: Incremental stripper safe across chunk boundaries.
    Native read status constants:
        - ``STATUS_OK`` (``0``), ``STATUS_TIMEOUT`` (``1``),
          ``STATUS_EOF`` (``2``), ``STATUS_ERROR`` (``-1``).
    Exceptions:
        - :exc:`KProcError`, :exc:`KProcSpawnError`, :exc:`KProcTimeoutError`,
          :exc:`KProcEOFError`, :exc:`KProcClosedError`.

Examples:
    One-shot execution with a strict timeout::

        >>> import sys
        >>> from kproc import run
        >>> res = run([sys.executable, "-c", "print('hello')"], timeout_ms=2000)
        >>> (res.ok, res.stdout.strip())
        (True, 'hello')

    Interactive REPL session::

        >>> import sys
        >>> from kproc import Session
        >>> with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
        ...     proc.write_line("print(6 * 7)")
        ...     ans = proc.read_line()
        ...     proc.close_stdin()
        ...     code = proc.join()
        >>> (ans, code)
        ('42', 0)
"""

from ._native import STATUS_EOF, STATUS_ERROR, STATUS_OK, STATUS_TIMEOUT
from .ansi import AnsiStripper, strip_ansi
from .async_session import AsyncSession
from .exceptions import (
    KProcClosedError,
    KProcEOFError,
    KProcError,
    KProcSpawnError,
    KProcTimeoutError,
)
from .session import ExpectMatch, ProcessResult, Session, run

__version__ = "0.1.3"

__all__ = [
    "__version__",
    "Session",
    "AsyncSession",
    "ExpectMatch",
    "ProcessResult",
    "AnsiStripper",
    "run",
    "strip_ansi",
    "STATUS_OK",
    "STATUS_TIMEOUT",
    "STATUS_EOF",
    "STATUS_ERROR",
    "KProcError",
    "KProcSpawnError",
    "KProcTimeoutError",
    "KProcEOFError",
    "KProcClosedError",
]
