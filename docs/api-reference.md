# kproc API Reference

Complete reference for the `kproc` Python API (`Session`, `AsyncSession`, `run`, ANSI helpers, exceptions, and native status codes).

```python
from kproc import (
    Session,
    AsyncSession,
    ExpectMatch,
    ProcessResult,
    AnsiStripper,
    run,
    strip_ansi,
    STATUS_OK,
    STATUS_TIMEOUT,
    STATUS_EOF,
    STATUS_ERROR,
    KProcError,
    KProcSpawnError,
    KProcTimeoutError,
    KProcEOFError,
    KProcClosedError,
)
```

---

## `Session` (Synchronous Interactive Process)

### Constructor

```python
Session(
    command: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
    *,
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
    on_output: Callable[[str], None] | None = None,
    on_error: Callable[[str], None] | None = None,
)
```

- **`command`**: Command string (parsed with `shlex.split`) or exact `argv` sequence (recommended whenever arguments contain spaces, quotes, or Windows paths). Arguments containing embedded `\x00` or `\x1f` raise `ValueError`.
- **`timeout_ms`**: Default millisecond deadline for blocking read/expect calls (default `5000`).
- **`strip_ansi`**: When `True`, strips ANSI CSI, OSC, DCS/APC, and 2-byte escape sequences incrementally across chunk boundaries on both `stdout` and `stderr`.
- **`on_output` / `on_error`**: Optional callbacks invoked with decoded (and optionally ANSI-stripped) text chunks as they arrive.

Raises `KProcSpawnError` if the executable cannot be launched. Always use `with Session(...) as p:` for deterministic cleanup; a `weakref.finalize` safety net also terminates unclosed sessions on garbage collection.

### Properties

| Property | Type | Description |
| :--- | :--- | :--- |
| `transcript` | `str` | Concatenated `stdout` text read from this session so far. |
| `exit_code` | `int \| None` | Process exit code after `join()`, or `None` if still running or killed. |
| `last_status` | `int` | Native status of the most recent read (`STATUS_OK=0`, `STATUS_TIMEOUT=1`, `STATUS_EOF=2`, `STATUS_ERROR=-1`). |

### Methods

- **`write(text: str) -> None`** — Write UTF-8 text to child `stdin` and flush immediately. Raises `KProcEOFError` if `stdin` is closed or `KProcClosedError` if the session is closed.
- **`write_line(line: str) -> None`** — Write `line + "\n"` to child `stdin` and flush immediately.
- **`close_stdin() -> None`** — Close child `stdin` to signal EOF without killing the child or blocking.
- **`read_line(timeout_ms: int | None = None) -> str`** — Read the next `stdout` line with trailing `\r\n` removed. Returns `""` for a genuine empty line, raises `KProcTimeoutError` on timeout, or raises `KProcEOFError` at EOF.
- **`read_available(timeout_ms: int | None = None) -> str`** — Wait up to `timeout_ms` for any available `stdout` bytes (even without a newline) and return decoded text (or `""` on timeout/EOF; inspect `last_status` to distinguish).
- **`read_until(marker: str, timeout_ms: int | None = None) -> str`** — Block with zero polling until exact substring `marker` appears on `stdout`. Returns text up to and including `marker`; raises `KProcTimeoutError` or `KProcEOFError`.
- **`expect(pattern: str | re.Pattern[str], timeout_ms: int | None = None) -> ExpectMatch`** — Wait until regex `pattern` matches `stdout`. Raises `KProcTimeoutError` or `KProcEOFError`.
- **`expect_regex(pattern, timeout_ms=None) -> ExpectMatch`** — Explicit alias for `expect()`.
- **`expect_any(patterns: Sequence[str | re.Pattern[str]], timeout_ms: int | None = None) -> tuple[int, ExpectMatch]`** — Wait until the first regex in `patterns` matches `stdout`, returning `(winning_index, ExpectMatch)`.
- **`read_err_line(timeout_ms: int | None = None) -> str`** — Read the next line from the independent `stderr` stream. Raises `KProcTimeoutError` or `KProcEOFError`.
- **`read_err_available(timeout_ms: int | None = None) -> str`** — Read currently buffered `stderr` output.
- **`is_alive() -> bool`** — Non-blocking check returning `True` while the child process is still running.
- **`join() -> int`** — Close `stdin`, wait for process exit, release native resources, and return the exit code. Calling `join()` again returns the cached exit code.
- **`kill() -> None` / `close() -> None`** — Idempotently terminate the child process (and its Windows Job Object process tree) and release native handles.

---

## `AsyncSession` (`asyncio` Support)

```python
async with AsyncSession(
    command,
    *,
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
    on_output=None,
    on_error=None,
) as p:
    await p.write_line("print('hello')")
    line = await p.read_line(timeout_ms=2000)
    await p.close_stdin()
    code = await p.join()
```

`AsyncSession` mirrors every `Session` method (`write`, `write_line`, `close_stdin`, `read_line`, `read_available`, `read_until`, `expect`, `expect_regex`, `expect_any`, `read_err_line`, `read_err_available`, `join`, `kill`, `close`) as an `async` coroutine backed by `asyncio.to_thread` and native OS condition variables (zero polling).

Concurrency guarantees:
- Concurrent read/expect calls on the same `AsyncSession` are serialized via an internal read `asyncio.Lock` so tasks cannot interleave buffer state.
- Concurrent write calls are serialized via a separate write `asyncio.Lock`, allowing a coroutine to call `await p.write_line(...)` while another coroutine is awaiting `await p.expect(...)`.
- `await p.kill()` / `await p.close()` bypasses the read lock so cancellation immediately unblocks waiting readers.

---

## One-Shot `run(...)`

```python
run(
    command: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
    *,
    stdin_text: str = "",
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
) -> ProcessResult
```

Executes `command` to completion, feeds `stdin_text` on a helper thread (preventing large-stdin deadlocks), drains both `stdout` and `stderr` until native `STATUS_EOF` (preventing >64KB truncation or deadlocks), and returns `ProcessResult(exit_code, stdout, stderr)` with boolean property `.ok` (`exit_code == 0`). Raises `KProcTimeoutError` and terminates the child if `timeout_ms` is exceeded.

---

## Data Types, ANSI Utilities & Exceptions

### `ExpectMatch`
- `pattern: str` — Matched regex pattern string.
- `before: str` — Text preceding the match.
- `matched: str` — Exact substring matched (`group(0)`).
- `groups: tuple[str | None, ...]` — Captured regex subgroups.
- `group(index: int = 0) -> str | None` — Access `matched` (`0`) or 1-indexed capture group.

### `strip_ansi(text: str) -> str` & `AnsiStripper`
- `strip_ansi(text)` removes CSI color/cursor codes (`\x1b[...m`), OSC sequences (`\x1b]...\x07` and `\x1b]...\x1b\\`), DCS/APC strings, and 2-byte escapes.
- `AnsiStripper().feed(chunk, final=False)` buffers incomplete trailing escape prefixes across chunk boundaries so split sequences never leak into output.

### Exceptions & Native Status Codes
- `KProcError` — Base exception class.
  - `KProcSpawnError(KProcError)` — Executable failed to spawn.
  - `KProcTimeoutError(KProcError, TimeoutError)` — Millisecond timeout elapsed (`STATUS_TIMEOUT == 1`).
  - `KProcEOFError(KProcError, EOFError)` — Pipe closed before matching (`STATUS_EOF == 2`).
  - `KProcClosedError(KProcError)` — Operation attempted after `close()` / `kill()` / `join()`.

### Environment Variables
- `KPROC_LIB` (or legacy `KPROC_LIB_PATH`): Absolute path to a custom `kproc.dll`, `libkproc.so`, or `libkproc.dylib` shared library.
