# Exceptions, status codes, and ANSI reference

Complete reference for kproc exception hierarchy, native read status constants, strip_ansi(), and the incremental AnsiStripper class.

```python
from kproc import (
    KProcError,
    KProcSpawnError,
    KProcTimeoutError,
    KProcEOFError,
    KProcClosedError,
    STATUS_OK,
    STATUS_TIMEOUT,
    STATUS_EOF,
    STATUS_ERROR,
    strip_ansi,
    AnsiStripper,
)
```

## Exception hierarchy

All `kproc` exceptions derive from `KProcError`. Two subclasses also inherit from Python's built-in exception types so standard `except TimeoutError:` and `except EOFError:` blocks catch them naturally:

```text
Exception
└── KProcError
    ├── KProcSpawnError
    ├── KProcTimeoutError  (also inherits from TimeoutError)
    ├── KProcEOFError      (also inherits from EOFError)
    └── KProcClosedError
```

### `KProcError(Exception)`

Base class for all `kproc` errors. Raised directly when:

- The native shared library cannot be found, or `KPROC_LIB` / `KPROC_LIB_PATH` points to a non-existent file.
- The loaded shared library does not export `kirana_proc_last_status`.
- A native read reports `STATUS_ERROR` (`-1`), such as an invalid or closed handle.

### `KProcSpawnError(KProcError)`

Raised by `Session(...)`, `AsyncSession(...)`, or `run(...)` when the OS cannot launch the child process (missing binary, not on `PATH`, permission denied).

Note: empty commands or arguments containing `\x00` or `\x1f` raise `ValueError` during `encode_argv()` before spawning is attempted.

### `KProcTimeoutError(KProcError, TimeoutError)`

Raised when a millisecond deadline expires in:

- `Session.read_line`, `Session.read_until`, `Session.expect`, `Session.expect_regex`, `Session.expect_any`, `Session.read_err_line` (and their `AsyncSession` counterparts). The child process remains alive and unread bytes stay buffered.
- `kproc.run()`. The child process is killed before `KProcTimeoutError` is raised.

For `expect()` and `expect_any()`, the exception message includes the current unconsumed buffer (`buffer=...`) to aid debugging.

### `KProcEOFError(KProcError, EOFError)`

Raised when a child stream closes unexpectedly or reaches end-of-stream:

- `read_line` / `read_err_line` at stream EOF with no remaining buffered text.
- `read_until` / `expect` / `expect_regex` / `expect_any` when `stdout` hits EOF before matching (the message includes any partial output captured before EOF).
- `write` / `write_line` when child `stdin` is already closed or broken.

### `KProcClosedError(KProcError)`

Raised when calling read, write, or `close_stdin` on a `Session` or `AsyncSession` after `kill()`, `close()`, `join()`, or exiting a `with` / `async with` block.

`is_alive()` never raises `KProcClosedError` (it returns `False`), and `kill()`, `close()`, and `join()` are idempotent.

---

## Native status constants

Exported from `kproc` and reported by `session.last_status` (backed by `kirana_proc_last_status(handle)`):

| Constant | Value | Meaning |
| :--- | :---: | :--- |
| `STATUS_OK` | `0` | Read succeeded (includes a genuine empty line `""` from `read_line`). |
| `STATUS_TIMEOUT` | `1` | Millisecond deadline elapsed before matching data arrived. |
| `STATUS_EOF` | `2` | Stream reached end-of-file. |
| `STATUS_ERROR` | `-1` | Invalid or closed native handle. |

---

## ANSI utilities

### `strip_ansi(text: str) -> str`

Stateless function that removes all complete ANSI/ECMA-48 escape sequences from `text`.

| Parameter | Type | Description |
| :--- | :--- | :--- |
| `text` | `str` | Input string possibly containing ANSI escape sequences. |

**Returns:** String with ANSI escapes removed, or `text` unchanged on the fast path when `"\x1b" not in text`.

**Matched sequence families:**

- **OSC**: `\x1b] ... (\x07 | \x1b\\)` (window titles, OSC 8 hyperlinks, shell integration).
- **CSI**: `\x1b\[[0-9;?]*[ -/]*[@-~]` (SGR colors/styles, cursor motion, erase, DEC private modes).
- **DCS / SOS / PM / APC**: `\x1b[PX^_] ... \x1b\\`.
- **nF sequences**: `\x1b[ -/]+[@-~]` (for example `\x1b(B`).
- **2-byte Fe/Fp/Fs sequences**: `\x1b[@-OQ-WYZ\\]`.

```python
from kproc import strip_ansi

assert strip_ansi("\x1b[1;31mError\x1b[0m: failed") == "Error: failed"
assert strip_ansi("\x1b]0;Title\x07ready") == "ready"
assert strip_ansi("\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\") == "link"
```

### `AnsiStripper`

Stateful incremental ANSI stripper safe across arbitrary read chunk boundaries. Used internally by `Session` and `AsyncSession` when `strip_ansi=True`.

#### `AnsiStripper()`

Creates a new stripper with an empty pending buffer.

#### `feed(chunk: str, *, final: bool = False) -> str`

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `chunk` | `str` | *(required)* | Next text chunk from the stream (may be `""`). |
| `final` | `bool` | `False` | When `True`, flushes any trailing incomplete escape prefix instead of holding it back. Call with `final=True` at EOF. |

**Returns:** Cleaned text ready for immediate consumption (may be `""` if the chunk only contained escapes or an incomplete prefix).

**Memory bound:** Any pending incomplete escape tail longer than **4096 characters** (`_MAX_PENDING_BYTES`) is emitted verbatim to prevent unbounded buffering on malformed, unterminated OSC/DCS sequences.

#### `reset() -> None`

Clears any buffered partial escape sequence so the instance can be reused on a fresh stream.

```python
from kproc import AnsiStripper

stripper = AnsiStripper()
assert stripper.feed("ok \x1b[3") == "ok "
assert stripper.feed("2mgreen\x1b[0m") == "green"
assert stripper.feed("", final=True) == ""
```

## Related references

- [How to handle timeouts and EOF](../how-to/handle-timeouts-and-eof.md)
- [How to strip and parse ANSI output](../how-to/strip-and-parse-ansi.md)
- [Session API reference](session-api.md)
- [Documentation home](../../README.md)
