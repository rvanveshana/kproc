"""Exceptions raised by kproc."""


class KProcError(Exception):
    """Base exception for all kproc errors."""


class KProcSpawnError(KProcError):
    """Raised when a child process cannot be spawned."""


class KProcTimeoutError(KProcError, TimeoutError):
    """Raised when a read or expect operation exceeds its millisecond deadline."""


class KProcEOFError(KProcError, EOFError):
    """Raised when the child stream reaches EOF before matching."""


class KProcClosedError(KProcError):
    """Raised when operating on an already-closed Session."""
