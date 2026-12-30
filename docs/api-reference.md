# kproc API Reference

## `Session` (Synchronous Interactive Process)

```python
from kproc import Session, KProcError, KProcTimeoutError, KProcEOFError
```

### Constructor
`Session(cmd, *, cwd=None, env=None, timeout_ms=30000, strip_ansi=False, on_output=None, on_error=None)`
- `cmd`: Command string or argument sequence (`list[str]`).
- `timeout_ms`: Default millisecond timeout for blocking read methods.
- `strip_ansi`: Strip ANSI CSI color/cursor escape codes automatically.
- `on_output` / `on_error`: Optional streaming callbacks invoked as chunks arrive.

### Methods & Properties
- `write(text)` / `write_line(text)` — Write UTF-8 text (with or without newline) to child `stdin`.
- `close_stdin()` — Close child `stdin` cleanly to signal EOF.
- `read_line(timeout_ms=None) -> str` — Read next line from `stdout` or raise `KProcTimeoutError` / `KProcEOFError`.
- `read_available(timeout_ms=None) -> str` — Read all currently buffered `stdout` bytes.
- `read_until(marker, timeout_ms=None) -> str` — Wait zero-polling until `marker` appears on `stdout` (no newline required).
- `expect(pattern, timeout_ms=None) -> re.Match` — Wait until regex `pattern` matches `stdout`.
- `expect_any(patterns, timeout_ms=None) -> tuple[int, re.Match]` — Race multiple regexes and return `(winning_index, match)`.
- `read_err_line(timeout_ms=None) -> str` — Read next line from independent `stderr` stream.
- `join(timeout_ms=None) -> int` — Wait for exit and return integer exit code.
- `terminate()` / `kill()` — Request graceful shutdown or force-kill child process.
- `transcript -> str` — Full recorded session output.

## `AsyncSession` (`asyncio` Support)

Drop-in `async with AsyncSession(...) as p:` mirror of `Session` where every read, write, `expect`, and `join` awaits cleanly without blocking the Python event loop.

## One-Shot `run(...)`

```python
from kproc import run
res = run(["python", "-c", "print('ok')"], timeout_ms=5000)
print(res.exit_code, res.stdout, res.stderr)
```
