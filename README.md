# kproc

Zero-dependency, cross-platform interactive OS process and console control for Python—with millisecond OS condition-variable timeouts, zero-polling `read_until`, regex `expect`, non-deadlocking `stderr` streaming, UTF-8/ANSI safety, and `asyncio` support.

**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com/) · **Powered by:** [KiranaLang](https://rvanveshana.github.io/kiranalang/) · **License:** [MIT](LICENSE)

---

## First steps

`kproc` replaces fragile `subprocess.Popen` polling loops and Unix-only `pexpect` scripts with a native KiranaLang-compiled shared library (`kproc.dll`, `libkproc.so`, `libkproc.dylib`) loaded via Python's built-in `ctypes`:

- **Cross-platform parity**: Identical piped stdio behavior on Windows, Linux, and macOS with zero external Python dependencies (`py3-none-win_amd64`, `py3-none-manylinux_2_17_x86_64` wheels for Python 3.9–3.13+).
- **Zero-polling millisecond timeouts**: Native OS condition variables wake immediately when output arrives and keep idle CPU at 0%.
- **Deterministic status codes**: `kirana_proc_last_status` separates genuine empty lines (`STATUS_OK`) from timeouts (`KProcTimeoutError`) and end-of-stream (`KProcEOFError`).
- **No pipe deadlocks**: Dedicated native `stdout` and `stderr` reader threads drain streams continuously even across multi-megabyte bursts.
- **Exact `argv` & clean teardown**: `\x1f`-prefixed argv encoding preserves paths with spaces and quotes verbatim; Windows Job Objects (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), context managers, and `weakref.finalize` prevent orphaned child processes.

### Install

```bash
pip install kproc
```

### Quick example

```python
import sys
from kproc import Session, run

# One-shot command with hard millisecond deadline and full stdout/stderr capture
res = run([sys.executable, "-u", "-c", "print(6 * 7)"], timeout_ms=2000)
assert res.ok and res.stdout.strip() == "42"

# Interactive REPL session with prompt waiting and regex extraction
with Session([sys.executable, "-u", "-i"], timeout_ms=4000, strip_ansi=True) as proc:
    proc.write_line("import sys; sys.stdout.write('READY> '); sys.stdout.flush()")
    proc.read_until("READY> ", timeout_ms=2000)

    proc.write_line("print('status=OK code=200')")
    match = proc.expect(r"code=(\d+)", timeout_ms=2000)
    assert match.group(1) == "200"

    proc.close_stdin()
    assert proc.join() == 0
```

---

## Documentation

### Tutorials

Step-by-step hands-on walkthroughs if you are new to `kproc`:

- [Tutorial 1: Interactive CLI automation](docs/tutorials/01-interactive-cli-automation.md) — Spawn a process, send input, wait for prompts without newlines, extract values with `expect`, and capture `stderr`.
- [Tutorial 2: Async process orchestration](docs/tutorials/02-async-process-orchestration.md) — Run concurrent interactive workers with `AsyncSession`, coordinate shared sessions, and abort hung tasks cleanly.

### How-to guides

Practical recipes for real-world automation scenarios:

- [Handle timeouts and EOF](docs/how-to/handle-timeouts-and-eof.md) — Millisecond deadlines, distinguishing empty lines vs. `KProcTimeoutError` vs. `KProcEOFError`, and recovering partial buffers.
- [Automate REPLs and prompts](docs/how-to/automate-repls-and-prompts.md) — `read_until`, regex `expect`, `expect_any` branching, sentinels, and line-ending handling.
- [Strip and parse ANSI output](docs/how-to/strip-and-parse-ansi.md) — `strip_ansi=True`, stateless `strip_ansi()`, and chunk-boundary-safe `AnsiStripper` for CSI, OSC, and hyperlinks.
- [Cross-platform Windows and POSIX](docs/how-to/cross-platform-windows-and-posix.md) — Piped stdio vs. PTY expectations, Windows Job Objects, POSIX signal exit codes, argv quoting, UTF-8, and `KPROC_LIB`.

### Topic guides

Architectural explanations and design trade-offs:

- [Architecture and native bridge](docs/topics/architecture-and-native-bridge.md) — How `_native.py` bridges Python to `src/kproc.krn`, dedicated reader threads, zero-shift `StreamBuf`, atomic refcounted handles, and `py3-none-<platform>` wheels.

### Reference

Complete lookup documentation for every public symbol:

- [Session API reference](docs/reference/session-api.md) — `Session`, `run()`, `ExpectMatch`, `ProcessResult`, native C-ABI exports, and `KPROC_LIB`.
- [AsyncSession API reference](docs/reference/async-session-api.md) — `AsyncSession`, async context-manager lifecycle, and `_read_lock` / `_write_lock` guarantees.
- [Exceptions, status codes, and ANSI reference](docs/reference/exceptions-and-ansi.md) — Exception hierarchy, `STATUS_*` constants, `strip_ansi()`, and `AnsiStripper`.

---

## Building from source

Compiled native binaries are not committed to git. Install the [KiranaLang](https://github.com/rvanveshana/kiranalang) compiler and run the build script for your platform:

### Windows (PowerShell)

```powershell
.\scripts\build_native.ps1
kirana test
cd python
$env:PYTHONPATH = "src"
python -m pytest -v
```

### Linux and macOS (Bash)

```bash
chmod +x scripts/build_native.sh
./scripts/build_native.sh
kirana test
cd python
PYTHONPATH=src python -m pytest -v
```

Set `KPROC_LIB` to point `kproc` at a custom compiled `.dll`, `.so`, or `.dylib` path.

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

Contributions—bug fixes, tests, platform improvements, and documentation—are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) to get started.
