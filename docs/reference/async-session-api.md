# AsyncSession API reference

Complete reference for kproc.AsyncSession, its async context-manager lifecycle, read/write asyncio.Lock concurrency guarantees, and every async method.

```python
from kproc import AsyncSession
```

`AsyncSession` wraps a `kproc.Session` for `asyncio` applications, delegating blocking native calls to `asyncio.to_thread` while protecting shared sessions with separate read and write locks.

## Constructor

```python
AsyncSession(
    command: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
    *,
    timeout_ms: int = 5000,
    strip_ansi: bool = False,
    on_output: Callable[[str], None] | None = None,
    on_error: Callable[[str], None] | None = None,
)
```

Parameters and exceptions match [`Session.__init__`](session-api.md#constructor).

- The underlying native child process is spawned immediately during `__init__`.
- Internal `asyncio.Lock` objects (`_read_lock`, `_write_lock`) are initialized lazily on first `await`, so constructing `AsyncSession` outside a running event loop is safe.
- `on_output` and `on_error` run on the `asyncio.to_thread` worker thread. Use `loop.call_soon_threadsafe(...)` if they interact with event-loop objects such as `asyncio.Queue`.

## Concurrency and locking model

`AsyncSession` maintains two independent `asyncio.Lock` instances:

| Lock | Protected methods | Effect |
| :--- | :--- | :--- |
| `_read_lock` | `read_line`, `read_available`, `read_until`, `expect`, `expect_regex`, `expect_any`, `read_err_line`, `read_err_available` | Serializes concurrent readers on one session so tasks never interleave internal buffer state. |
| `_write_lock` | `write`, `write_line`, `close_stdin` | Serializes concurrent writers so payloads do not interleave, while allowing writes to run concurrently with an active read/expect. |
| *(unlocked)* | `kill`, `close`, `join`, `is_alive` | `kill()` / `close()` intentionally bypass `_read_lock` so cancellation wakes blocked readers immediately via the native condition variable. |

## Async context-manager lifecycle

```python
async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    await proc.write_line("print('ok')")
    line = await proc.read_line(timeout_ms=2000)
    await proc.close_stdin()
    code = await proc.join()
```

- `__aenter__()` returns `self`.
- `__aexit__(exc_type, exc, tb)` awaits `self.close()` (`await self.kill()`), guaranteeing the child process tree and native handles are cleaned up even when an exception or task cancellation aborts the block. If `await proc.join()` already ran, `close()` is an idempotent no-op.

## Properties

All properties are synchronous and mirror [`Session`](session-api.md#properties):

| Property | Type | Description |
| :--- | :--- | :--- |
| `transcript` | `str` | Concatenated decoded `stdout` text read so far. |
| `exit_code` | `int \| None` | Cached exit code after `await join()`, or `None` while running or killed. |
| `last_status` | `int` | Native status of the most recent read (`STATUS_OK`, `STATUS_TIMEOUT`, `STATUS_EOF`, `STATUS_ERROR`). |

## Methods

### Synchronous method

#### `is_alive() -> bool`

Non-blocking synchronous check returning `True` while the child process is active, or `False` once closed, killed, joined, or exited. Do **not** `await` this method.

### Write coroutines (guarded by `_write_lock`)

#### `async write(text: str) -> None`

Write raw UTF-8 `text` to child `stdin` and flush immediately. Raises `KProcClosedError` or `KProcEOFError`.

#### `async write_line(line: str) -> None`

Write `line + "\n"` as UTF-8 to child `stdin` and flush immediately. Raises `KProcClosedError` or `KProcEOFError`.

#### `async close_stdin() -> None`

Close child `stdin` to signal EOF without killing or joining. Raises `KProcClosedError`.

### Read coroutines (guarded by `_read_lock`)

#### `async read_line(timeout_ms: int | None = None) -> str`

Await the next `stdout` line with CR/LF stripped. Returns `""` on a genuine blank line; raises `KProcTimeoutError`, `KProcEOFError`, `KProcClosedError`, or `KProcError`.

#### `async read_available(timeout_ms: int | None = None) -> str`

Await any available `stdout` chunk without requiring a newline. Returns `""` on timeout or EOF without raising; inspect `last_status`. Raises `KProcClosedError`.

#### `async read_until(marker: str, timeout_ms: int | None = None) -> str`

Await exact substring `marker` on `stdout` using zero-polling native waits. Returns text up to and including `marker`. Raises `ValueError` (empty marker), `KProcTimeoutError`, `KProcEOFError`, `KProcClosedError`, or `KProcError`.

#### `async expect(pattern: str | re.Pattern[str], timeout_ms: int | None = None) -> ExpectMatch`

Await a regex match on `stdout` and return `ExpectMatch`. Raises `KProcTimeoutError`, `KProcEOFError`, `KProcClosedError`, or `KProcError`.

#### `async expect_regex(pattern: str | re.Pattern[str], timeout_ms: int | None = None) -> ExpectMatch`

Explicit alias for `await expect(pattern, timeout_ms=timeout_ms)`.

#### `async expect_any(patterns: Sequence[str | re.Pattern[str]], timeout_ms: int | None = None) -> tuple[int, ExpectMatch]`

Await the first matching regex in `patterns` (evaluated in list order) and return `(winning_index, ExpectMatch)`. Raises `ValueError` (empty `patterns`), `KProcTimeoutError`, `KProcEOFError`, `KProcClosedError`, or `KProcError`.

#### `async read_err_line(timeout_ms: int | None = None) -> str`

Await the next line from `stderr` with CR/LF stripped. Raises `KProcTimeoutError`, `KProcEOFError`, `KProcClosedError`, or `KProcError`.

#### `async read_err_available(timeout_ms: int | None = None) -> str`

Await currently buffered `stderr` output. Returns `""` on timeout or EOF without raising; inspect `last_status`. Raises `KProcClosedError`.

### Lifecycle coroutines (unlocked)

#### `async kill() -> None`

Terminate the child process tree immediately and release native resources without waiting on `_read_lock`. Idempotent.

#### `async close() -> None`

Alias for `await kill()`. Idempotent.

#### `async join() -> int`

Close `stdin`, wait for child exit on a worker thread, release native resources, and return the numeric exit code. Idempotent: repeat calls return the cached `exit_code` (or `0` if previously killed).

## Related references

- [Tutorial 2: Async process orchestration](../tutorials/02-async-process-orchestration.md)
- [Session API reference](session-api.md)
- [Exceptions and ANSI reference](exceptions-and-ansi.md)
- [Documentation home](../../README.md)
