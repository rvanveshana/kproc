# kproc Use Cases & Advantages

## Why Teams Switch to `kproc`

1. **One Codebase for Windows, Linux, and macOS**: Automate interactive shells, REPLs, and CLI tools with identical behavior across Windows developer laptops, Linux Docker containers, and macOS machines—without maintaining separate `pexpect` and `wexpect` branches.
2. **Zero External Dependencies**: Uses only Python's standard `ctypes` module and ships platform-tagged native wheels (`py3-none-win_amd64`, `py3-none-manylinux_2_17_x86_64`).
3. **Immune to Hung Builds & Pipe Deadlocks**: Independent `stdout`/`stderr` reader threads, strict millisecond deadlines, and Windows Job Object process-tree cleanup keep CI jobs and background workers deterministic.
4. **Clean Logs & International Text**: Incremental UTF-8 decoding prevents mojibake on split Kannada, CJK, or emoji output, while streaming CSI + OSC ANSI stripping produces clean transcripts and reliable regex matches.
5. **Safe Concurrency in `asyncio`**: `AsyncSession` protects shared sessions with dedicated read/write `asyncio.Lock` guards while running dozens of child processes concurrently inside one event loop.

## Concrete Use Cases

### AI Coding Agents & Autonomous Tool Runners
Drive interactive compilers, linters, debuggers, git commands, and language REPLs with strict per-step timeouts, live streaming callbacks (`on_output` / `on_error`), stripped ANSI output, and full audit transcripts (`session.transcript`).

```python
import sys
from kproc import Session, KProcTimeoutError

logs = []
with Session(
    [sys.executable, "-u", "-i"],
    timeout_ms=5000,
    strip_ansi=True,
    on_output=logs.append,
) as agent_repl:
    agent_repl.write_line("print('step=1 ok')")
    match = agent_repl.expect(r"step=(\d+) ok", timeout_ms=2000)
    assert match.group(1) == "1"
    agent_repl.close_stdin()
    agent_repl.join()
```

### Interactive CLI, REPL & Database Client Testing
Wait directly for prompts (`>>> `, `sqlite> `, `Password:`) without trailing newlines using zero-polling `read_until`, or race success and failure patterns with `expect_any`.

### Cross-Platform CI Test Harnesses & High-Volume Build Capture
Run noisy build tools that emit hundreds of kilobytes to both `stdout` and `stderr` simultaneously via `run()`, guaranteed to drain both streams completely without pipe deadlocks or silent truncation.

### Parallel `asyncio` Worker Orchestration
Launch and coordinate multiple interactive worker processes concurrently with `asyncio.gather` and `AsyncSession` without blocking the Python event loop.
