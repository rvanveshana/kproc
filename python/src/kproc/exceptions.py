"""Exception hierarchy for ``kproc`` process, timeout, EOF, and lifecycle errors.

All exceptions inherit from :exc:`KProcError`. In addition,
:exc:`KProcTimeoutError` inherits from Python's built-in :exc:`TimeoutError`,
and :exc:`KProcEOFError` inherits from Python's built-in :exc:`EOFError`, so
callers can catch either ``kproc``-specific or standard-library exception types.

Hierarchy::

    Exception
    ├── KProcError
    │   ├── KProcSpawnError
    │   ├── KProcTimeoutError (also inherits from TimeoutError)
    │   ├── KProcEOFError     (also inherits from EOFError)
    │   └── KProcClosedError
"""


class KProcError(Exception):
    """Base exception for all errors raised by ``kproc``.

    Also raised directly when the native shared library cannot be located or
    loaded, when a required C-ABI symbol (such as ``kirana_proc_last_status``)
    is missing, or when the native runtime reports ``STATUS_ERROR`` (``-1``).

    Examples:
        Catch any ``kproc`` failure in a single handler::

            from kproc import KProcError, Session

            try:
                with Session(["my-cli"]) as proc:
                    proc.read_until(">", timeout_ms=2000)
            except KProcError as exc:
                print(f"Process interaction failed: {exc}")
    """


class KProcSpawnError(KProcError):
    """Raised when the native runtime cannot launch the requested child process.

    Common causes include a missing executable, an executable not on ``PATH``,
    insufficient execute permissions, or an invalid command path.

    Note:
        Invalid command arguments (such as empty command strings or arguments
        containing embedded ``\\x00`` or ``\\x1f`` characters) raise
        :exc:`ValueError` during argv encoding before spawning is attempted.

    Examples:
        Handle a missing CLI binary gracefully::

            from kproc import KProcSpawnError, Session

            try:
                Session(["nonexistent-binary-12345"])
            except KProcSpawnError as exc:
                print(f"Could not start tool: {exc}")
    """


class KProcTimeoutError(KProcError, TimeoutError):
    """Raised when a read, expect, or ``run()`` call exceeds its millisecond deadline.

    Inherits from both :exc:`KProcError` and Python's built-in
    :exc:`TimeoutError`.

    When raised by :meth:`Session.read_line`, :meth:`Session.read_until`,
    :meth:`Session.expect`, :meth:`Session.expect_any`, or
    :meth:`Session.read_err_line`, the child process remains alive and any
    unread bytes stay buffered so the caller can retry, inspect
    :attr:`Session.transcript`, send a recovery command, or call
    :meth:`Session.kill`.

    When raised by :func:`kproc.run`, the child process has already been killed.

    Examples:
        Recover from a slow prompt without killing the session::

            import sys
            from kproc import KProcTimeoutError, Session

            with Session([sys.executable, "-u", "-i"]) as proc:
                try:
                    proc.read_line(timeout_ms=150)
                except KProcTimeoutError:
                    assert proc.is_alive()
                    proc.write_line("print('recovered')")
                    assert proc.read_line(timeout_ms=2000) == "recovered"

        Catch with the standard-library ``TimeoutError``::

            import sys
            from kproc import run

            try:
                run([sys.executable, "-c", "import time; time.sleep(5)"], timeout_ms=150)
            except TimeoutError:
                print("Command exceeded 150 ms deadline")
    """


class KProcEOFError(KProcError, EOFError):
    """Raised when a child stream closes (EOF) before an operation completes.

    Inherits from both :exc:`KProcError` and Python's built-in :exc:`EOFError`.

    Raised in three main situations:
    1. :meth:`Session.read_line` or :meth:`Session.read_err_line` reaches stream
       EOF with no remaining buffered text.
    2. :meth:`Session.read_until`, :meth:`Session.expect`, or
       :meth:`Session.expect_any` reaches stdout EOF before seeing the marker
       or matching a pattern (the exception message includes any partial buffer
       captured before EOF).
    3. :meth:`Session.write` or :meth:`Session.write_line` attempts to write to
       a closed or broken child ``stdin`` pipe.

    Examples:
        Read lines until clean EOF::

            import sys
            from kproc import KProcEOFError, Session

            with Session([sys.executable, "-u", "-c", "print('a'); print('b')"]) as proc:
                lines = []
                while True:
                    try:
                        lines.append(proc.read_line(timeout_ms=2000))
                    except KProcEOFError:
                        break
                assert lines == ["a", "b"]
                assert proc.join() == 0

        Handle unexpected early exit while waiting for a prompt::

            import sys
            from kproc import KProcEOFError, Session

            with Session([sys.executable, "-u", "-c", "print('fatal error')"]) as proc:
                try:
                    proc.read_until("READY>", timeout_ms=2000)
                except KProcEOFError as exc:
                    print("Process exited early:", exc)
    """


class KProcClosedError(KProcError):
    """Raised when I/O is attempted on a :class:`Session` or :class:`AsyncSession` that is already closed.

    A session becomes closed after :meth:`Session.kill`, :meth:`Session.close`,
    :meth:`Session.join`, or exiting a ``with`` / ``async with`` block.

    Note:
        :meth:`Session.is_alive` returns ``False`` on a closed session without
        raising, and :meth:`Session.kill`, :meth:`Session.close`, and
        :meth:`Session.join` are idempotent.

    Examples:
        Attempting to write after ``kill()`` raises ``KProcClosedError``::

            import sys
            from kproc import KProcClosedError, Session

            proc = Session([sys.executable, "-u", "-i"])
            proc.kill()
            try:
                proc.write_line("print(1)")
            except KProcClosedError:
                print("Session was already closed")
    """
