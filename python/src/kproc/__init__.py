"""kproc — High-performance interactive process & console control powered by KiranaLang."""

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

__version__ = "0.1.2"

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
