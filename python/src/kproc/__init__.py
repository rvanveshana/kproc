"""kproc — High-performance interactive process & console control powered by KiranaLang."""

from .ansi import strip_ansi
from .async_session import AsyncSession
from .exceptions import (
    KProcClosedError,
    KProcEOFError,
    KProcError,
    KProcSpawnError,
    KProcTimeoutError,
)
from .session import ExpectMatch, ProcessResult, Session, run

__version__ = "0.1.1"

__all__ = [
    "__version__",
    "Session",
    "AsyncSession",
    "ExpectMatch",
    "ProcessResult",
    "run",
    "strip_ansi",
    "KProcError",
    "KProcSpawnError",
    "KProcTimeoutError",
    "KProcEOFError",
    "KProcClosedError",
]
