# kproc

Zero-dependency, cross-platform interactive OS process and console control for Python—with millisecond OS condition-variable timeouts, zero-polling `read_until`, regex `expect`, non-deadlocking `stderr` streaming, UTF-8/ANSI safety, and `asyncio` support.

**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com/) · **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) · **License:** MIT

---

## Highlights

- **Cross-platform parity** — identical piped stdio behavior on Windows, Linux, and macOS (unlike Unix-only `pexpect`).
- **True millisecond timeouts** — native OS condition-variable wakeups with zero polling in `read_line`, `read_until`, `expect`, `expect_any`, and `AsyncSession`.
- **Deterministic status codes** — distinguishes blank lines (`""`), timeouts (`KProcTimeoutError`), and end-of-stream (`KProcEOFError`) without guesswork.
- **No pipe deadlocks** — dedicated native `stdout` and `stderr` reader threads drain streams concurrently even past multi-megabyte outputs.
- **Safe streaming decoding** — incremental UTF-8 decoding (safe for Kannada, CJK, and emoji split across chunks) and streaming CSI + OSC ANSI escape stripping.
- **Exact `argv` preservation** — handles 1-arg paths with spaces (`C:\Program Files\...\tool.exe`), embedded quotes, and empty arguments cleanly.
- **Leak-free cleanup** — context managers, `weakref.finalize`, atomic refcounted native handles, and Windows Job Objects prevent orphaned processes.
- **Zero Python dependencies** — uses only Python's standard `ctypes`.

## Installation

```bash
pip install kproc
```

## Quick start

### One-shot execution (`run`)

```python
import sys
from kproc import run

res = run([sys.executable, "-u", "-i"], stdin_text="print(7 * 6)\n", timeout_ms=4000)
print(res.ok, res.exit_code, res.stdout.strip())  # True 0 42
```

### Interactive session (`Session`)

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=5000, strip_ansi=True) as proc:
    proc.write_line("print(21 * 2)")
    assert proc.read_line() == "42"

    proc.write_line("import sys; sys.stdout.write('READY>'); sys.stdout.flush()")
    out = proc.read_until("READY>", timeout_ms=2000)
    assert out.endswith("READY>")

    proc.write_line("print('status=OK code=200')")
    match = proc.expect(r"code=(\d+)", timeout_ms=2000)
    print(match.group(1))  # "200"

    proc.close_stdin()
    assert proc.join() == 0
```

### Async interactive session (`AsyncSession`)

```python
import asyncio
import sys
from kproc import AsyncSession

async def worker(n: int) -> int:
    async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
        await proc.write_line(f"print({n} * 10)")
        line = await proc.read_line(timeout_ms=2000)
        await proc.close_stdin()
        await proc.join()
        return int(line.strip())

async def main():
    print(await asyncio.gather(worker(3), worker(7)))  # [30, 70]

asyncio.run(main())
```

## Documentation

- **Tutorials:** [Interactive CLI automation](https://github.com/rvanveshana/kproc/blob/main/docs/tutorials/01-interactive-cli-automation.md) · [Async process orchestration](https://github.com/rvanveshana/kproc/blob/main/docs/tutorials/02-async-process-orchestration.md)
- **How-to guides:** [Timeouts & EOF](https://github.com/rvanveshana/kproc/blob/main/docs/how-to/handle-timeouts-and-eof.md) · [REPLs & prompts](https://github.com/rvanveshana/kproc/blob/main/docs/how-to/automate-repls-and-prompts.md) · [ANSI stripping](https://github.com/rvanveshana/kproc/blob/main/docs/how-to/strip-and-parse-ansi.md) · [Windows & POSIX](https://github.com/rvanveshana/kproc/blob/main/docs/how-to/cross-platform-windows-and-posix.md)
- **Topics:** [Architecture & native bridge](https://github.com/rvanveshana/kproc/blob/main/docs/topics/architecture-and-native-bridge.md)
- **Reference:** [Session API](https://github.com/rvanveshana/kproc/blob/main/docs/reference/session-api.md) · [AsyncSession API](https://github.com/rvanveshana/kproc/blob/main/docs/reference/async-session-api.md) · [Exceptions & ANSI](https://github.com/rvanveshana/kproc/blob/main/docs/reference/exceptions-and-ansi.md)
- **Repository:** https://github.com/rvanveshana/kproc
- **KiranaLang:** https://rvanveshana.github.io/kiranalang/
- **Sponsor:** [RV Anveshana](https://rvanveshana.com/)
