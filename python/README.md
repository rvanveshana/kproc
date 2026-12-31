# kproc

**Zero-dependency, cross-platform interactive OS process & console control for Python — with true millisecond timeouts, zero-polling prompt waiting (`read_until`), regex `expect`, non-deadlocking `stderr` streaming, UTF-8/ANSI safety, and `asyncio` support.**

**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com/) · **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) · **License:** MIT

---

## Highlights

- **Cross-platform parity** — works identically on Windows, Linux, and macOS (unlike Unix-only `pexpect`).
- **True millisecond timeouts** — native OS condition-variable wakeups with zero polling in `read_line`, `read_until`, `expect`, `expect_any`, and `AsyncSession`.
- **Deterministic status codes** — distinguishes blank lines (`""`), timeouts (`KProcTimeoutError`), and end-of-stream (`KProcEOFError`) without guesswork.
- **No pipe deadlocks** — dedicated native `stdout` and `stderr` reader threads drain streams concurrently even past multi-megabyte outputs.
- **Safe streaming decoding** — incremental UTF-8 decoder (safe for Kannada, CJK, and emoji split across chunks) and streaming CSI + OSC ANSI escape stripping.
- **Exact `argv` preservation** — handles 1-arg paths with spaces (`C:\Program Files\...\tool.exe`), embedded quotes, and empty arguments cleanly.
- **Leak-free cleanup** — context managers, `weakref.finalize`, atomic refcounted native handles, and Windows Job Objects prevent orphaned processes.
- **Zero Python dependencies** — uses only Python's standard `ctypes`.

## Installation

```bash
pip install kproc
```

## Quick Start

### One-Shot Execution (`run`)

```python
import sys
from kproc import run

res = run([sys.executable, "-u", "-i"], stdin_text="print(7 * 6)\n", timeout_ms=4000)
print(res.ok, res.exit_code, res.stdout.strip())  # True 0 42
```

### Interactive Session (`Session`)

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=5000, strip_ansi=True) as p:
    p.write_line("print(21 * 2)")
    assert p.read_line() == "42"

    p.write_line("import sys; sys.stdout.write('READY>'); sys.stdout.flush()")
    out = p.read_until("READY>", timeout_ms=2000)
    assert out.endswith("READY>")

    p.write_line("print('status=OK code=200')")
    match = p.expect(r"code=(\d+)", timeout_ms=2000)
    print(match.group(1))  # "200"

    p.close_stdin()
    assert p.join() == 0
```

### Async Interactive Session (`AsyncSession`)

```python
import asyncio
import sys
from kproc import AsyncSession

async def worker(n: int) -> int:
    async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
        await p.write_line(f"print({n} * 10)")
        line = await p.read_line(timeout_ms=2000)
        await p.close_stdin()
        await p.join()
        return int(line.strip())

async def main():
    print(await asyncio.gather(worker(3), worker(7)))  # [30, 70]

asyncio.run(main())
```

## Links

- **Repository & Full Docs:** https://github.com/rvanveshana/kproc
- **KiranaLang:** https://rvanveshana.github.io/kiranalang/
- **Sponsor:** [RV Anveshana](https://rvanveshana.com/)
