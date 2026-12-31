# kproc

**Fast, zero-dependency, cross-platform interactive OS process & console control for Python — with reliable millisecond timeouts, direct prompt waiting (`read_until`), regex `expect`, separate `stderr` streaming, and `asyncio` support.**

**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com/) · **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) · **License:** MIT

---

## Why `kproc`? The Real Problems with Python `subprocess` & `pexpect`

Anyone who has automated interactive CLI tools, REPLs, shells, database clients, SSH sessions, AI coding agents, or long-running background workers in Python has hit the same wall with the standard library:

1. **No reliable per-read timeout in `subprocess.Popen`**:
   - `proc.stdout.readline()` blocks forever if the child stalls or prints a prompt without a trailing newline (e.g. `>>> `, `Password:`, `$ `).
   - `proc.communicate(timeout=...)` only works for one-shot commands — you cannot send a second command after reading the first response.
2. **Classic `stdout` / `stderr` pipe deadlocks**:
   - Reading `stdout` while a child fills the OS `stderr` pipe buffer silently freezes both processes.
3. **`pexpect` does not work natively on Windows**:
   - `pexpect` relies on Unix `pty`/`select`, forcing Windows teams into fragile forks (`wexpect`) or completely separate OS code paths.
4. **Polling loops waste CPU and add latency**:
   - Workarounds using non-blocking sockets or `time.sleep(0.05)` loops add jitter, burn CPU, and still break on Windows pipes.
5. **Boilerplate everywhere**:
   - Every team ends up rewriting ANSI escape stripping, regex output matching, session transcripts, `asyncio` wrappers, and cleanup guards to avoid leaked child processes.

---

## How `kproc` Solves Every Single One

`kproc` is backed by a **native KiranaLang-compiled engine** (`kproc.dll` / `libkproc.so`) bundled directly inside the wheel. Every spawned process gets **dedicated native `stdout` and `stderr` background reader threads**, a **zero-shift head-cursor buffer**, and **OS condition-variable wakeups**:

- **True millisecond timeouts on Windows, Linux, and macOS** — `read_line`, `read_available`, `read_until`, `read_err_line`, `expect`, and `expect_any` never hang.
- **Zero-polling prompt matching (`read_until`)** — wakes up on the exact byte a prompt marker arrives.
- **Zero pipe deadlocks** — `stdout` and `stderr` are drained concurrently on separate native threads.
- **Zero Python dependencies** — uses Python's built-in `ctypes`; no C compiler, no `cffi`, no external runtime required. One wheel works across Python 3.9–3.13+.
- **First-class `asyncio` (`AsyncSession`)**, regex `expect` / `expect_any`, ANSI stripping, live callbacks, and full transcripts out of the box.

### Comparison: `kproc` vs. `subprocess.Popen` vs. `pexpect`

| Feature | `kproc` | `subprocess.Popen` | `pexpect` |
| :--- | :---: | :---: | :---: |
| **Native Windows + Linux + macOS** | **Yes** | Yes | Unix only |
| **Reliable per-read millisecond timeout** | **Yes (native condvar)** | No (blocks forever) | Unix only |
| **Direct prompt waiting (`read_until`)** | **Yes (zero polling)** | No | Polling / select |
| **Regex `expect` & `expect_any`** | **Yes** | No | Yes |
| **Separate non-deadlocking `stderr` stream** | **Yes (dedicated thread)** | Deadlock-prone | Merged by default |
| **Built-in `asyncio` support (`AsyncSession`)** | **Yes** | Manual | Limited |
| **Built-in ANSI stripping & transcripts** | **Yes** | No | No |
| **External Python dependencies** | **0** | 0 | `ptyprocess` |

---

## Installation

```bash
pip install kproc
```

No compiler, no external dependencies, and no extra setup required — prebuilt native libraries for Windows and Linux are bundled inside the package.

---

## Quick Start

### 1. Interactive Session (`read_line`, `read_until`, `expect`, `close_stdin`)

```python
from kproc import Session

with Session("python -u -i", timeout_ms=5000) as p:
    p.write_line("print(21 * 2)")
    assert p.read_line() == "42"

    # Wait directly for a prompt without a trailing newline (zero polling!)
    p.write_line("import sys; sys.stdout.write('READY>'); sys.stdout.flush()")
    out = p.read_until("READY>", timeout_ms=2000)
    assert out.endswith("READY>")

    # Regex expect with capture groups
    p.write_line("print('status=OK code=200')")
    match = p.expect(r"code=(\d+)", timeout_ms=2000)
    print(match.group(1))  # "200"

    # Clean EOF & exit status
    p.close_stdin()
    assert p.join() == 0
```

### 2. Matching Multiple Outcomes (`expect_any`)

```python
from kproc import Session

with Session("python -u -i", timeout_ms=4000) as p:
    p.write_line("print('DONE_SUCCESS')")
    idx, match = p.expect_any([r"ERROR_(\w+)", r"DONE_(\w+)"], timeout_ms=2000)
    print(idx, match.group(1))  # 1, "SUCCESS"
    p.close_stdin()
    p.join()
```

### 3. Separate `stderr` Streaming

```python
from kproc import Session

with Session(["python", "-u", "-c", "import sys; sys.stderr.write('WARN_1\\n'); sys.stderr.flush()"]) as p:
    print(p.read_err_line(timeout_ms=2000))  # "WARN_1"
    p.join()
```

### 4. Reliable Timeouts (Never Hang!)

```python
from kproc import Session, KProcTimeoutError

with Session("python -u -i") as p:
    try:
        p.read_until("NEVER_ARRIVES", timeout_ms=150)
    except KProcTimeoutError:
        print("Timed out cleanly in ~150ms!")
```

### 5. ANSI Stripping, Live Callbacks & Session Transcripts

```python
from kproc import Session

chunks = []
with Session("python -u -i", strip_ansi=True, on_output=chunks.append) as p:
    p.write_line("print('\\x1b[32mBUILD_OK\\x1b[0m')")
    print(p.read_line(timeout_ms=2000))  # "BUILD_OK"
    print(p.transcript)                  # Full recorded output
    p.close_stdin()
    p.join()
```

### 6. Concurrent `asyncio` Interactive Sessions (`AsyncSession`)

```python
import asyncio
from kproc import AsyncSession

async def worker(n: int) -> int:
    async with AsyncSession("python -u -i", timeout_ms=4000) as p:
        await p.write_line(f"print({n} * 10)")
        line = await p.read_line(timeout_ms=2000)
        await p.close_stdin()
        await p.join()
        return int(line.strip())

async def main():
    print(await asyncio.gather(worker(3), worker(7)))  # [30, 70]

asyncio.run(main())
```

### 7. One-Shot Command Execution (`run`)

```python
from kproc import run

res = run(["python", "-u", "-i"], stdin_text="print(7 * 6)\n", timeout_ms=4000)
print(res.ok, res.exit_code, res.stdout.strip())  # True 0 42
```

---

## Documentation

| Guide | Topics Covered |
| :--- | :--- |
| [Architecture & Native Engine](docs/architecture.md) | Dedicated `stdout`/`stderr` reader threads, zero-shift head-cursor buffer, OS condvar wakeups |
| [Complete API Reference](docs/api-reference.md) | `Session`, `AsyncSession`, `run`, `expect` / `expect_any`, ANSI stripping & transcripts |
| [Use Cases & Advantages](docs/use-cases-and-advantages.md) | AI coding agents, interactive CLI/REPL/SSH automation, Windows + Linux CI harnesses |

---

## API Reference

| Symbol | Description |
| :--- | :--- |
| `Session(command, timeout_ms=5000, strip_ansi=False, on_output=None, on_error=None)` | Synchronous interactive process session (context manager) |
| `AsyncSession(...)` | `asyncio`-compatible interactive process session (`async with`) |
| `p.write(text)` / `p.write_line(line)` | Write and flush immediately to child `stdin` |
| `p.read_line(timeout_ms=...)` | Read next `stdout` line (strips `\r\n`) or raise `KProcTimeoutError` |
| `p.read_available(timeout_ms=...)` | Read currently buffered `stdout` (even without `\n`) |
| `p.read_until(marker, timeout_ms=...)` | Native zero-polling wait until exact `marker` appears |
| `p.expect(pattern, timeout_ms=...)` | Regex match returning `ExpectMatch` (`before`, `matched`, `group(i)`) |
| `p.expect_any(patterns, timeout_ms=...)` | Match first of multiple regexes, returning `(index, ExpectMatch)` |
| `p.read_err_line(timeout_ms=...)` / `p.read_err_available(timeout_ms=...)` | Read child `stderr` independently |
| `p.is_alive()` | Non-blocking check whether child process is still running |
| `p.close_stdin()` | Send EOF to child `stdin` without killing or blocking |
| `p.kill()` / `p.join()` | Terminate immediately or wait for clean exit code |
| `run(command, stdin_text="", timeout_ms=5000, strip_ansi=False)` | One-shot execution returning `ProcessResult(exit_code, ok, stdout, stderr)` |
| `strip_ansi(text)` | Strip ANSI escape sequences from text |

---

## Built with KiranaLang

`kproc`'s native cross-platform engine is written in pure **[KiranaLang](https://rvanveshana.github.io/kiranalang/)** ([src/kproc.krn](src/kproc.krn)) and compiled directly to native `.dll`/`.so`/`.dylib` libraries using `kirana build --shared` — zero C code required:

```powershell
./scripts/build_native.ps1 -AllTargets
```

- **KiranaLang Documentation:** https://rvanveshana.github.io/kiranalang/
- **KiranaLang GitHub Repository:** https://github.com/rvanveshana/kiranalang
- **KiranaLang Browser WASM Playground:** https://rvanveshana.github.io/kiranalang/playground/

## Author, Sponsor & License

- **Author:** Ravikirana Byadarahalli
- **Sponsor:** [RV Anveshana](https://rvanveshana.com/)
- **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) ([GitHub](https://github.com/rvanveshana/kiranalang))
- **License:** [MIT](LICENSE)
---

## Sponsors & Support

**kproc** is free, open-source software maintained independently by **Ravikirana Byadarahalli**. Sponsors receive visible logo, name, and link credit across our documentation sites, repository READMEs, and releases.

| Tier | Sponsors | How to Sponsor |
| :--- | :--- | :--- |
| **Founding & Platinum** | **[RV Anveshana](https://rvanveshana.com)** — *Open-Source Systems & AI Research* | [Contact RV Anveshana](https://rvanveshana.com/contact/) *(corporate sponsorship, invoices & priority support)* |
| **Gold & Community Backers** | *Your name or company logo here!* | [Support via Razorpay (UPI / Card)](https://razorpay.me/@ravikiranabyadarahalli) |

## Contributing

Contributions of every kind — bug fixes, new features, tests, benchmarks, documentation improvements, and examples — are warmly welcomed! See **[CONTRIBUTING.md](CONTRIBUTING.md)** to get started, or support the project for free by starring the repository and sharing your feedback.