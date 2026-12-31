# kproc

**Zero-dependency, cross-platform interactive OS process & console control for Python — with true millisecond timeouts, zero-polling prompt waiting (`read_until`), regex `expect`, non-deadlocking `stderr` streaming, UTF-8/ANSI safety, and `asyncio` support.**

**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com/) · **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) · **License:** MIT

---

## Why `kproc` Exists

Automating interactive CLI tools, REPLs, shells, database clients, test harnesses, or AI coding agents in Python usually runs straight into the sharp edges of `subprocess.Popen` and `pexpect`:

- **`subprocess.Popen` has no per-read timeout**: `stdout.readline()` blocks forever when a child stalls or prints a prompt without a trailing newline (`>>> `, `sqlite> `, `Password:`). `communicate(timeout=...)` only works for one-shot commands.
- **`stdout` / `stderr` pipe deadlocks**: Reading `stdout` while a child fills the OS `stderr` buffer silently hangs both processes.
- **`pexpect` is Unix-only**: Relying on `pty` and `select` forces Windows users onto fragile forks or separate OS code paths.
- **Polling loops add latency and burn CPU**: `time.sleep(0.05)` loops introduce jitter, waste CPU, and still miss edge cases around EOF vs. timeout vs. empty lines.
- **Subtle stream corruption**: Naive chunk decoding corrupts multi-byte UTF-8 characters (like Kannada, CJK, or emoji) split across reads, and naive ANSI regexes miss OSC sequences (window titles, OSC 8 hyperlinks) or split escape codes.

`kproc` solves all of these with a **native KiranaLang-compiled shared library** (`kproc.dll` / `libkproc.so` / `libkproc.dylib`) loaded via Python's built-in `ctypes`:

- **True OS condition-variable timeouts** on Windows, Linux, and macOS — zero busy-polling in `read_line`, `read_until`, `expect`, and `AsyncSession`.
- **Deterministic status codes (`kirana_proc_last_status`)** — cleanly distinguishes an empty line `""` (`STATUS_OK`) from timeout (`KProcTimeoutError`) and end-of-stream (`KProcEOFError`).
- **Dedicated native `stdout` and `stderr` reader threads** — eliminates pipe deadlocks even under multi-megabyte concurrent output.
- **Exact `argv` preservation** — uses an ASCII Unit Separator (`\x1f`) protocol so single-argument executables with spaces (`C:\Program Files\...\tool.exe`), embedded quotes, and empty arguments are never mis-split.
- **Safe process-tree & GC hygiene** — Windows Job Objects (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), atomic refcounted handles, context managers (`with` / `async with`), and `weakref.finalize` cleanup prevent leaked handles and orphaned child trees.
- **Incremental UTF-8 & streaming CSI + OSC ANSI stripping** — safe even when multi-byte characters or escape codes are split across pipe reads.
- **Zero Python dependencies** — platform-tagged wheels (`py3-none-win_amd64`, `py3-none-manylinux_2_17_x86_64`) work across Python 3.9–3.13+.

### Comparison: `kproc` vs. `subprocess.Popen` vs. `pexpect`

| Capability | `kproc` | `subprocess.Popen` | `pexpect` |
| :--- | :---: | :---: | :---: |
| **Native Windows + Linux + macOS** | **Yes** | Yes | Unix only |
| **Per-read millisecond timeout (OS condvar)** | **Yes** | No | Unix only |
| **Zero-polling prompt wait (`read_until`)** | **Yes** | No | Polling / select |
| **Regex `expect` & `expect_any`** | **Yes** | No | Yes |
| **Separate non-deadlocking `stderr` stream** | **Yes (dedicated thread)** | Deadlock-prone | Merged by default |
| **Lock-safe `asyncio` (`AsyncSession`)** | **Yes (`asyncio.Lock`)** | Manual | Limited |
| **Streaming UTF-8 & CSI/OSC ANSI stripping** | **Yes** | No | No |
| **External Python dependencies** | **0** | 0 | `ptyprocess` |

---

## Installation

```bash
pip install kproc
```

Prebuilt platform wheels are published for Windows (`win_amd64`) and Linux (`manylinux_2_17_x86_64`). No C compiler or external Python dependencies are required.

---

## Practical Examples

### 1. One-Shot Command Execution (`run`)

`run()` drains both `stdout` and `stderr` to EOF without truncation or pipe deadlocks, enforces a hard millisecond deadline, and kills hung children automatically:

```python
import sys
from kproc import run, KProcTimeoutError

res = run(
    [sys.executable, "-u", "-i"],
    stdin_text="print(7 * 6)\n",
    timeout_ms=4000,
)
print(res.ok, res.exit_code, res.stdout.strip())  # True 0 42

try:
    run([sys.executable, "-c", "import time; time.sleep(30)"], timeout_ms=200)
except KProcTimeoutError:
    print("Hung child terminated cleanly after 200 ms")
```

### 2. Interactive REPL & Prompt Waiting (`Session`, `read_until`, `expect`)

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=5000) as p:
    p.write_line("print(21 * 2)")
    assert p.read_line() == "42"

    # Wait directly for a prompt without a trailing newline (zero polling)
    p.write_line("import sys; sys.stdout.write('READY>'); sys.stdout.flush()")
    banner = p.read_until("READY>", timeout_ms=2000)
    assert banner.endswith("READY>")

    # Regex matching with capture groups
    p.write_line("print('status=OK code=200')")
    match = p.expect(r"code=(\d+)", timeout_ms=2000)
    print(match.group(1))  # "200"

    # Race multiple outcomes at once
    p.write_line("print('DONE_SUCCESS')")
    idx, m2 = p.expect_any([r"ERROR_(\w+)", r"DONE_(\w+)"], timeout_ms=2000)
    print(idx, m2.group(1))  # 1, "SUCCESS"

    p.close_stdin()
    assert p.join() == 0
```

### 3. Timeout vs. EOF vs. Blank Lines

`kproc` inspects native `kirana_proc_last_status()` on every read, so you never have to guess what an empty string means:

```python
import sys
from kproc import Session, KProcEOFError, KProcTimeoutError

with Session([sys.executable, "-u", "-c", "print('a\\n\\nb')"]) as p:
    assert p.read_line(timeout_ms=2000) == "a"
    assert p.read_line(timeout_ms=2000) == ""   # genuine empty line, NOT EOF
    assert p.read_line(timeout_ms=2000) == "b"
    try:
        p.read_line(timeout_ms=2000)
    except KProcEOFError:
        print("Clean EOF reached")
    p.join()

with Session([sys.executable, "-u", "-i"]) as p:
    try:
        p.read_line(timeout_ms=150)
    except KProcTimeoutError:
        print("Timed out cleanly; session is still alive:", p.is_alive())
```

### 4. Streaming ANSI (CSI + OSC) Stripping, Callbacks & Transcripts

```python
import sys
from kproc import Session, strip_ansi

seen = []
with Session(
    [sys.executable, "-u", "-i"],
    timeout_ms=4000,
    strip_ansi=True,
    on_output=seen.append,
) as p:
    p.write_line("print('\\x1b]0;Build\\x07\\x1b[32mBUILD_OK\\x1b[0m')")
    assert p.read_line(timeout_ms=2000) == "BUILD_OK"
    print("Transcript:", p.transcript)
    p.close_stdin()
    p.join()

# Standalone helper strips both CSI color codes and OSC titles/hyperlinks:
assert strip_ansi("\x1b]8;;https://example.com\x1b\\docs\x1b]8;;\x1b\\") == "docs"
```

### 5. Concurrent `asyncio` Sessions (`AsyncSession`)

`AsyncSession` uses separate `asyncio.Lock` instances for reads and writes so concurrent tasks sharing a session never corrupt buffers, while writes can still wake an awaiting `expect()` or `read_line()`:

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
    results = await asyncio.gather(worker(3), worker(7), worker(11))
    print(results)  # [30, 70, 110]

asyncio.run(main())
```

---

## Building from Source (Windows, Linux, macOS)

Compiled native binaries are **not** committed to git. To build locally from pure KiranaLang source ([src/kproc.krn](src/kproc.krn)), install the [KiranaLang](https://github.com/rvanveshana/kiranalang) compiler and run the platform build script:

### Windows (PowerShell)

```powershell
# Build python/src/kproc/bin/kproc.dll using kirana on PATH (or pass -KiranaExe)
.\scripts\build_native.ps1

# Run KiranaLang + Python tests
kirana test
cd python
$env:PYTHONPATH = "src"
pytest -v
```

### Linux & macOS (Bash)

```bash
# Build python/src/kproc/bin/libkproc-linux-<arch>.so or libkproc-macos-<arch>.dylib
chmod +x scripts/build_native.sh
./scripts/build_native.sh

# Run KiranaLang + Python tests
kirana test
cd python
PYTHONPATH=src pytest -v
```

You can also point `kproc` at any custom shared library location via the `KPROC_LIB` environment variable (e.g. `KPROC_LIB=/opt/lib/libkproc.so`).

---

## Documentation

| Guide | Topics Covered |
| :--- | :--- |
| [Complete API Reference](docs/api-reference.md) | `Session`, `AsyncSession`, `run`, `expect` / `expect_regex` / `expect_any`, `AnsiStripper`, exceptions & status codes |
| [Architecture & Native Engine](docs/architecture.md) | KiranaLang AOT engine, refcounted handles, Windows Job Objects, condvar wakeups, `\x1f` exact-argv protocol |
| [Use Cases & Advantages](docs/use-cases-and-advantages.md) | AI coding agents, interactive CLI/REPL testing, Windows + Linux CI harnesses |

---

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

Contributions — bug fixes, tests, platform improvements, and documentation — are warmly welcomed. See **[CONTRIBUTING.md](CONTRIBUTING.md)** to get started.
