# Session API reference

Complete reference for kproc.Session, one-shot kproc.run(), ExpectMatch, ProcessResult, and the native C-ABI exports in src/kproc.krn.

```python
from kproc import (
    Session,
    ExpectMatch,
    ProcessResult,
    run,
    STATUS_OK,
    STATUS_TIMEOUT,
    STATUS_EOF,
    STATUS_ERROR,
)
```

## `Session`

Synchronous interactive child process controller. Supports the context-manager protocol (`with Session(...) as proc:`) and automatic GC cleanup via `weakref.finalize`.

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

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `command` | `CommandInput` | *(required)* | Executable path, shell-style string (parsed with `shlex.split`), or exact argv sequence (recommended). |
| `timeout_ms` | `int` | `5000` | Default millisecond deadline used when read/expect methods receive `timeout_ms=None`. |
| `strip_ansi` | `bool` | `False` | Enable incremental CSI, OSC, DCS/APC, nF, and 2-byte ANSI stripping on both `stdout` and `stderr`. |
| `on_output` | `Callable[[str], None] \| None` | `None` | Invoked with each non-empty decoded (and optionally ANSI-stripped) `stdout` chunk as it is read. |
| `on_error` | `Callable[[str], None] \| None` | `None` | Invoked with each non-empty decoded (and optionally ANSI-stripped) `stderr` chunk as it is read. |

**Raises:**

- `ValueError`: `command` is empty/whitespace-only, or an argument contains `\x00` or `\x1f`.
- `KProcSpawnError`: The OS failed to launch the child process.
- `KProcError`: The native `kproc` shared library could not be found or loaded.

### Properties

| Property | Type | Description |
| :--- | :--- | :--- |
| `transcript` | `str` | Concatenated decoded `stdout` text read from this session so far (ANSI-stripped if `strip_ansi=True`). Does not include `stderr`. |
| `exit_code` | `int \| None` | Child exit code after `join()`, or `None` while running or after `kill()` without `join()`. Negative signal number on POSIX signal termination. |
| `last_status` | `int` | Native status from the most recent read: `STATUS_OK` (`0`), `STATUS_TIMEOUT` (`1`), `STATUS_EOF` (`2`), or `STATUS_ERROR` (`-1`). |

### Writing to `stdin`

#### `write(text: str) -> None`

Write raw UTF-8 `text` to child `stdin` and flush immediately (no trailing newline appended).

- **Raises:** `KProcClosedError` if session is closed; `KProcEOFError` if `stdin` pipe is closed or broken.

#### `write_line(line: str) -> None`

Write `line + "\n"` as UTF-8 to child `stdin` and flush immediately.

- **Raises:** `KProcClosedError` if session is closed; `KProcEOFError` if `stdin` pipe is closed or broken.

#### `close_stdin() -> None`

Close child `stdin` to signal EOF without terminating or waiting for the child. Safe to call repeatedly on an open session.

- **Raises:** `KProcClosedError` if session is closed.

### Reading `stdout`

#### `read_line(timeout_ms: int | None = None) -> str`

Read the next line from `stdout` with trailing `\r` and `\n` removed.

- Returns `""` with `last_status == STATUS_OK` for a genuine empty line.
- On EOF with remaining unterminated buffered bytes, returns those bytes first; the next call raises `KProcEOFError`.
- **Raises:** `KProcClosedError`, `KProcTimeoutError`, `KProcEOFError`, `KProcError`.

#### `read_available(timeout_ms: int | None = None) -> str`

Return any currently buffered `stdout` text immediately, or wait up to `timeout_ms` for at least one decoded character or EOF. Pass `timeout_ms=0` for a non-blocking drain.

- Does **not** raise on timeout or EOF; returns `""` and sets `last_status` to `STATUS_TIMEOUT` or `STATUS_EOF`.
- **Raises:** `KProcClosedError`.

#### `read_until(marker: str, timeout_ms: int | None = None) -> str`

Block with zero polling until exact substring `marker` appears in `stdout`. Returns all text up to and including `marker`, leaving subsequent bytes in the buffer.

- **Raises:** `ValueError` if `marker == ""`; `KProcClosedError`, `KProcTimeoutError`, `KProcEOFError`, `KProcError`.

#### `expect(pattern: str | re.Pattern[str], timeout_ms: int | None = None) -> ExpectMatch`

Wait until regex `pattern` matches `stdout` via `re.search`, consuming text up to the match end and retaining trailing bytes in the buffer.

- **Returns:** `ExpectMatch`.
- **Raises:** `KProcClosedError`, `KProcTimeoutError`, `KProcEOFError`, `KProcError`.

#### `expect_regex(pattern: str | re.Pattern[str], timeout_ms: int | None = None) -> ExpectMatch`

Explicit alias for `expect(pattern, timeout_ms=timeout_ms)`.

#### `expect_any(patterns: Sequence[str | re.Pattern[str]], timeout_ms: int | None = None) -> tuple[int, ExpectMatch]`

Wait until any regex in `patterns` matches `stdout`. Evaluates patterns in sequence order against the buffer; returns `(winning_index, ExpectMatch)`.

- **Raises:** `ValueError` if `patterns` is empty; `KProcClosedError`, `KProcTimeoutError`, `KProcEOFError`, `KProcError`.

### Reading `stderr`

#### `read_err_line(timeout_ms: int | None = None) -> str`

Read the next line from the independent native `stderr` stream with trailing `\r` and `\n` removed.

- **Raises:** `KProcClosedError`, `KProcTimeoutError`, `KProcEOFError`, `KProcError`.

#### `read_err_available(timeout_ms: int | None = None) -> str`

Read currently buffered `stderr` output (even without a newline). Returns `""` on timeout or EOF without raising; inspect `last_status` to distinguish outcomes.

- **Raises:** `KProcClosedError`.

### Lifecycle and cleanup

#### `is_alive() -> bool`

Non-blocking check returning `True` while the child process is active, or `False` once closed, killed, joined, or exited. Never raises `KProcClosedError`.

#### `join() -> int`

Close `stdin`, wait for both reader threads and OS child exit, release native resources, cache `exit_code`, and return it. Idempotent: repeat calls return the cached `exit_code` (or `0` if previously killed).

#### `kill() -> None`

Forcefully terminate the child process (and its Windows Job Object tree on Windows), wake any blocked readers, and release native resources. Idempotent.

#### `close() -> None`

Alias for `kill()`. Invoked automatically by `Session.__exit__`.

---

## `run()`

One-shot helper that runs a command to completion under a single wall-clock millisecond deadline.

```python
run(
    command: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
    *,
    stdin_text: str = "",
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
) -> ProcessResult
```

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `command` | `CommandInput` | *(required)* | Executable path, command string, or argv sequence. |
| `stdin_text` | `str` | `""` | Optional UTF-8 text fed on a daemon helper thread before closing `stdin`. |
| `timeout_ms` | `int` | `5000` | Hard wall-clock deadline in milliseconds for the entire run. |
| `strip_ansi` | `bool` | `False` | Strip ANSI escape sequences from captured `stdout` and `stderr`. |

**Behavior:** Drains both `stdout` and `stderr` strictly until both reach `STATUS_EOF` (preventing pipe deadlocks or truncation on multi-megabyte output), then joins the child. If `timeout_ms` expires, kills the child process tree immediately and raises `KProcTimeoutError`.

**Returns:** `ProcessResult`.

---

## Data types

### `ExpectMatch`

Frozen dataclass returned by `expect()`, `expect_regex()`, and `expect_any()`.

| Member | Type | Description |
| :--- | :--- | :--- |
| `pattern` | `str` | Source regex pattern string that matched. |
| `before` | `str` | `stdout` text consumed immediately prior to the match. |
| `matched` | `str` | Exact substring matched (`group(0)`). |
| `groups` | `tuple[str \| None, ...]` | Tuple of captured regex subgroups (`re.Match.groups()`). |
| `group(index: int = 0)` | `str \| None` | Returns `matched` for `0`, or 1-indexed capture group (`groups[index - 1]`). Raises `IndexError` if out of range. |

### `ProcessResult`

Frozen dataclass returned by `run()`.

| Member | Type | Description |
| :--- | :--- | :--- |
| `exit_code` | `int` | Child process exit status (negative signal number on POSIX signal termination). |
| `stdout` | `str` | Complete captured `stdout` text. |
| `stderr` | `str` | Complete captured `stderr` text. |
| `ok` *(property)* | `bool` | `True` if `exit_code == 0`, else `False`. |

---

## Native C-ABI exports (`src/kproc.krn`)

When calling the compiled shared library (`kproc.dll` / `libkproc.so` / `libkproc.dylib`) directly from C, Zig, Rust, or KiranaLang, the exported symbols are:

| Export | Signature | Return value |
| :--- | :--- | :--- |
| `kproc_start` | `(cmd: const char*) -> int64` | Non-negative handle or `-1`. |
| `kproc_write` | `(h: int64, text: const char*) -> int64` | `0` on success or `-1`. |
| `kproc_write_line` | `(h: int64, line: const char*) -> int64` | `0` on success or `-1`. |
| `kproc_read_line` | `(h: int64, timeout_ms: int64) -> void*` | Heap C-string (free with `kirana_free_str`). |
| `kproc_read_available` | `(h: int64, timeout_ms: int64) -> void*` | Heap C-string (free with `kirana_free_str`). |
| `kproc_read_until` | `(h: int64, marker: const char*, timeout_ms: int64) -> void*` | Heap C-string (free with `kirana_free_str`). |
| `kproc_read_err_line` | `(h: int64, timeout_ms: int64) -> void*` | Heap C-string (free with `kirana_free_str`). |
| `kproc_read_err_available` | `(h: int64, timeout_ms: int64) -> void*` | Heap C-string (free with `kirana_free_str`). |
| `kproc_is_alive` | `(h: int64) -> bool` | `true` while active, else `false`. |
| `kproc_close_stdin` | `(h: int64) -> int64` | `0` on success or `-1`. |
| `kproc_kill` | `(h: int64) -> int64` | `0` on success or `-1`. |
| `kproc_join` | `(h: int64) -> int64` | Exit code (or `-signal`), or `-1` on error. |
| `kirana_proc_last_status` | `(h: int64) -> int64` | `0` (OK), `1` (TIMEOUT), `2` (EOF), `-1` (ERROR). |
| `kirana_free_str` | `(ptr: void*) -> void` | Frees strings returned by `kproc_read_*`. |

## Environment variables

- `KPROC_LIB`: Explicit path to `kproc.dll`, `libkproc.so`, or `libkproc.dylib`. Raises `KProcError` if set to a path that does not exist.
- `KPROC_LIB_PATH`: Legacy alias checked if `KPROC_LIB` is unset.

## Related references

- [AsyncSession API reference](async-session-api.md)
- [Exceptions and ANSI reference](exceptions-and-ansi.md)
- [Documentation home](../../README.md)
