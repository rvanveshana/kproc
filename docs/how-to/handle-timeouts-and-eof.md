# How to handle timeouts and EOF

Configure millisecond deadlines, distinguish KProcTimeoutError from KProcEOFError and empty lines, and recover partial output safely in kproc.

In naive pipe wrappers, an empty string `""` from a read call is ambiguous: it could mean a blank line, a read timeout, or stream EOF. `kproc` removes that ambiguity by pairing every native read with `kirana_proc_last_status()`, exposed on `Session` and `AsyncSession` as `last_status`.

## Understand the four native status codes

Every read updates `session.last_status` to one of four constants exported from `kproc`:

| Constant | Value | Meaning |
| :--- | :---: | :--- |
| `STATUS_OK` | `0` | Read succeeded (including a genuine empty line `""`). |
| `STATUS_TIMEOUT` | `1` | Millisecond deadline elapsed before matching data arrived. |
| `STATUS_EOF` | `2` | The child closed the pipe (or exited) and no buffered data remains. |
| `STATUS_ERROR` | `-1` | Invalid or already-closed native handle. |

## Distinguish blank lines, timeouts, and EOF in `read_line()`

`read_line()` translates native status codes directly into Python return values and exceptions:

- `STATUS_OK` -> returns the line with `\r` and `\n` stripped (a blank line `"\n"` returns `""` cleanly without raising).
- `STATUS_TIMEOUT` -> raises `KProcTimeoutError` (also a subclass of built-in `TimeoutError`).
- `STATUS_EOF` -> flushes any remaining unterminated bytes first; once empty, raises `KProcEOFError` (also a subclass of built-in `EOFError`).

```python
import sys
from kproc import (
    KProcEOFError,
    STATUS_EOF,
    STATUS_OK,
    Session,
)

script = "import sys; sys.stdout.write('first\\n\\nthird\\n'); sys.stdout.flush()"
with Session([sys.executable, "-u", "-c", script], timeout_ms=4000) as proc:
    assert proc.read_line(timeout_ms=2000) == "first"
    assert proc.last_status == STATUS_OK

    # Genuine empty line returns "" with STATUS_OK, not KProcEOFError
    assert proc.read_line(timeout_ms=2000) == ""
    assert proc.last_status == STATUS_OK

    assert proc.read_line(timeout_ms=2000) == "third"

    try:
        proc.read_line(timeout_ms=2000)
    except KProcEOFError:
        assert proc.last_status == STATUS_EOF

    assert proc.join() == 0
```

## Recover from a timeout without losing buffered output

When `read_line()`, `read_until()`, `expect()`, or `expect_any()` raises `KProcTimeoutError`, **the child process stays alive** and **unmatched bytes remain in the buffer**. You can send another command, retry with a longer timeout, or drain what has arrived so far:

```python
import sys
from kproc import KProcTimeoutError, STATUS_TIMEOUT, Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    proc.write_line("import sys; sys.stdout.write('partial_banner'); sys.stdout.flush()")

    try:
        proc.expect(r"READY>", timeout_ms=150)
    except KProcTimeoutError as exc:
        assert proc.last_status == STATUS_TIMEOUT
        assert proc.is_alive()
        # The exception message includes the current buffer for debugging
        print("Timed out waiting:", exc)

        # Drain whatever arrived before the timeout
        partial = proc.read_available(timeout_ms=0)
        print("Recovered partial buffer:", repr(partial))

    # Session is still usable
    proc.write_line("print('RECOVERED')")
    assert proc.read_line(timeout_ms=2000) == "RECOVERED"
    proc.close_stdin()
    assert proc.join() == 0
```

Note one subtle difference on `read_until()`:

- If `read_until()` takes the **native fast path** (empty Python buffer, `strip_ansi=False`, clean UTF-8 decoder state) and times out, any partial bytes stay in the **native** stdout buffer and are immediately available to a follow-up `read_available(timeout_ms=0)` or `read_line()`.
- If `read_until()` or `expect()` uses the **streaming path**, partial decoded bytes stay in `proc._buffer` (and are already recorded in `proc.transcript`) and are returned by a follow-up `read_available(timeout_ms=0)`.

In both cases, no output is dropped on timeout.

## Inspect partial output on unexpected EOF

When a child crashes or exits before emitting an expected prompt, `read_until()` and `expect()` raise `KProcEOFError` with the captured partial buffer included in the error message. You can also read `proc.transcript` for every byte of `stdout` seen during the session, and check `read_err_available()` for diagnostic messages on `stderr`:

```python
import sys
from kproc import KProcEOFError, Session

script = (
    "import sys\n"
    "sys.stdout.write('booting...\\n')\n"
    "sys.stderr.write('FATAL: missing config\\n')\n"
    "sys.exit(1)\n"
)

with Session([sys.executable, "-u", "-c", script], timeout_ms=4000) as proc:
    try:
        proc.read_until("READY>", timeout_ms=2000)
    except KProcEOFError as exc:
        err_output = proc.read_err_available(timeout_ms=500)
        code = proc.join()
        print("Early exit:", exc)
        print("Full stdout transcript:", repr(proc.transcript))
        print("Stderr:", repr(err_output))
        print("Exit code:", code)
```

## Stream with `read_available()` using `last_status`

Unlike `read_line()`, `read_available()` and `read_err_available()` **never raise** on timeout or EOF—they return `""`. Always check `proc.last_status` when looping over `read_available()`:

```python
import sys
from kproc import STATUS_EOF, STATUS_TIMEOUT, Session

with Session([sys.executable, "-u", "-c", "print('chunked')"], timeout_ms=4000) as proc:
    chunks: list[str] = []
    while True:
        chunk = proc.read_available(timeout_ms=200)
        if chunk:
            chunks.append(chunk)
        if proc.last_status == STATUS_EOF:
            break
        if proc.last_status == STATUS_TIMEOUT:
            # Child paused without closing stdout; decide whether to keep waiting or kill()
            continue

    print("Collected:", "".join(chunks).strip())
    assert proc.join() == 0
```

Passing `timeout_ms=0` performs a non-blocking drain: it returns immediately with any buffered bytes (`STATUS_OK`), `""` with `STATUS_TIMEOUT` if nothing is ready, or `""` with `STATUS_EOF` if the pipe is closed.

## Enforce a hard total deadline with `run()`

`Session` timeouts apply per call (`read_line`, `expect`, etc.). If you need a single wall-clock ceiling across an entire non-interactive command—including both `stdout` and `stderr` drainage—use `run(command, timeout_ms=...)`:

```python
import sys
from kproc import KProcTimeoutError, run

try:
    run([sys.executable, "-u", "-c", "import time; time.sleep(30)"], timeout_ms=200)
except KProcTimeoutError:
    print("Hung child was killed automatically after 200 ms")
```

Unlike `Session` timeouts, `run()` automatically calls `proc.kill()` before raising `KProcTimeoutError`.

## Watch out for `join()` on hung processes

`Session.join()` closes `stdin`, joins both native reader threads, and waits for the child process to exit **without a timeout**. If a child ignores `stdin` EOF (for example, a server loop waiting for a signal or `quit` command), call `read_line()` / `read_until()` with a deadline first, and fall back to `kill()` if it fails to shut down:

```python
import sys
from kproc import KProcEOFError, KProcTimeoutError, Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    proc.write_line("exit()")
    proc.close_stdin()
    try:
        # Wait briefly for stdout EOF before blocking in join()
        proc.read_line(timeout_ms=1000)
    except KProcEOFError:
        code = proc.join()
        print("Clean exit:", code)
    except KProcTimeoutError:
        proc.kill()
        print("Forced kill after shutdown timeout")
```

## Related guides

- [How to automate REPLs and prompts](automate-repls-and-prompts.md)
- [Exceptions and ANSI reference](../reference/exceptions-and-ansi.md)
- [Session API reference](../reference/session-api.md)
- [Documentation home](../../README.md)
