# Tutorial 1: Interactive CLI automation

Build a step-by-step interactive CLI controller in Python using kproc Session, write_line, read_line, read_until, expect, and safe teardown.

In this tutorial you will build a small Python script that launches an interactive Python interpreter as a child process, sends commands over `stdin`, waits for prompts that do not end with a newline, extracts structured values with regex `expect`, inspects `stderr`, and shuts the process down cleanly.

Every command in this walkthrough runs identically on Windows, Linux, and macOS using only `kproc` and Python's standard library.

## Prerequisites

- Python 3.9 or newer.
- `kproc` installed (`pip install kproc`), or built locally from source via `scripts/build_native.ps1` / `scripts/build_native.sh` with `PYTHONPATH=python/src`.

Verify your installation before starting:

```bash
python -c "import kproc; print(kproc.__version__)"
```

Expected output:

```text
0.1.3
```

## Step 1: Run a one-shot command first

Before driving a long-lived interactive process, verify the native runtime with `run()`. It launches a command, feeds optional `stdin_text`, drains both `stdout` and `stderr` to EOF, and enforces a millisecond timeout.

Create a file named `tutorial_cli.py`:

```python
import sys
from kproc import run

res = run(
    [sys.executable, "-u", "-c", "import sys; print('hello ' + sys.stdin.read().strip())"],
    stdin_text="kproc\n",
    timeout_ms=3000,
)
print("ok:", res.ok)
print("exit_code:", res.exit_code)
print("stdout:", res.stdout.strip())
```

Run it:

```bash
python tutorial_cli.py
```

Expected output:

```text
ok: True
exit_code: 0
stdout: hello kproc
```

Notice we passed `[sys.executable, "-u", "-c", ...]` as a list rather than a shell string. Passing an explicit list preserves spaces in `sys.executable` (for example `C:\Program Files\Python313\python.exe`) via kproc's `\x1f` exact-argv protocol, and `-u` disables Python's block buffering on piped `stdout`.

## Step 2: Open an interactive `Session`

One-shot `run()` closes `stdin` immediately after sending `stdin_text`. For multi-turn conversations with a REPL, shell, database client, or debugger, use `Session` inside a `with` block.

Replace `tutorial_cli.py` with:

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    print("alive:", proc.is_alive())

    proc.write_line("x = 21")
    proc.write_line("print(x * 2)")
    answer = proc.read_line()
    print("answer:", answer)

    proc.close_stdin()
    exit_code = proc.join()
    print("exit_code:", exit_code)
    print("alive after join:", proc.is_alive())
```

Run it:

```bash
python tutorial_cli.py
```

Expected output:

```text
alive: True
answer: 42
exit_code: 0
alive after join: False
```

What happened here:

1. `Session(...)` spawned `python -u -i` with piped `stdin`, `stdout`, and `stderr`, and started two native reader threads in the background.
2. `write_line()` sent each statement followed by `\n` and flushed immediately.
3. `read_line()` waited on a native OS condition variable until a `\n` arrived, then returned `"42"` with CR/LF stripped.
4. `close_stdin()` sent EOF to the child interpreter so it exited cleanly, and `join()` collected exit code `0`.
5. Even if an exception occurs inside the `with` block, `Session.__exit__` calls `close()` (`kill()`) to terminate the child process tree and release native handles.

## Step 3: Wait for a prompt without a trailing newline

Many CLI tools emit prompts like `>>> `, `sqlite> `, or `READY>` without a newline. Calling `read_line()` on such a prompt would time out waiting for `\n`. Use `read_until()` instead.

Update `tutorial_cli.py`:

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    proc.write_line("import sys; sys.stdout.write('APP_READY> '); sys.stdout.flush()")
    banner = proc.read_until("APP_READY> ", timeout_ms=2000)
    print("captured:", repr(banner))

    proc.write_line("print('after prompt')")
    print("next line:", proc.read_line(timeout_ms=2000))

    proc.close_stdin()
    assert proc.join() == 0
```

Run it:

```bash
python tutorial_cli.py
```

Expected output:

```text
captured: 'APP_READY> '
next line: after prompt
```

`read_until()` stops as soon as the exact substring `"APP_READY> "` arrives and leaves any trailing bytes in the internal buffer for the next read.

## Step 4: Match dynamic output with `expect` and `expect_any`

When output contains dynamic values (ports, job IDs, timestamps) or can branch into multiple outcomes (success vs. error), use `expect()` or `expect_any()`.

Update `tutorial_cli.py`:

```python
import sys
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    proc.write_line("print('service started port=8080 status=OK')")
    match = proc.expect(r"port=(\d+)\s+status=(\w+)", timeout_ms=2000)
    print("before:", repr(match.before))
    print("port:", match.group(1), "status:", match.group(2))

    proc.write_line("print('DEPLOY_DONE version=2.4')")
    idx, outcome = proc.expect_any(
        [r"DEPLOY_ERROR: (.+)", r"DEPLOY_DONE version=([0-9.]+)"],
        timeout_ms=2000,
    )
    if idx == 0:
        print("failed:", outcome.group(1))
    else:
        print("deployed version:", outcome.group(1))

    proc.close_stdin()
    assert proc.join() == 0
```

Run it:

```bash
python tutorial_cli.py
```

Expected output:

```text
before: 'service started '
port: 8080 status: OK
deployed version: 2.4
```

`expect()` returns an `ExpectMatch` object exposing `.before`, `.matched`, `.groups`, and `.group(n)`. `expect_any()` returns `(winning_index, match)`, testing patterns in the order you supply them.

## Step 5: Read `stderr`, stream callbacks, and inspect the transcript

`kproc` drains `stderr` on its own native reader thread, so warnings written to `stderr` never mix into `stdout` matches and never deadlock the child pipe. You can also attach `on_output` / `on_error` callbacks and inspect `proc.transcript` for a full audit log of `stdout`.

Update `tutorial_cli.py`:

```python
import sys
from kproc import Session

stdout_events = []
stderr_events = []

with Session(
    [sys.executable, "-u", "-i"],
    timeout_ms=4000,
    strip_ansi=True,
    on_output=stdout_events.append,
    on_error=stderr_events.append,
) as proc:
    proc.write_line("print('\\x1b[32mSTEP_1_OK\\x1b[0m')")
    proc.write_line("import sys; sys.stderr.write('WARN: cache miss\\n'); sys.stderr.flush()")

    line = proc.read_line(timeout_ms=2000)
    warn = proc.read_err_line(timeout_ms=2000)

    print("stdout line:", line)
    print("stderr line:", warn)
    print("transcript:", repr(proc.transcript))
    print("callbacks fired:", len(stdout_events) > 0, len(stderr_events) > 0)

    proc.close_stdin()
    assert proc.join() == 0
```

Run it:

```bash
python tutorial_cli.py
```

Expected output:

```text
stdout line: STEP_1_OK
stderr line: WARN: cache miss
transcript: 'STEP_1_OK'
callbacks fired: True True
```

Notice that `strip_ansi=True` removed the green color codes before `read_line()`, `on_output`, and `proc.transcript` saw the text, and `read_err_line()` read the `stderr` warning independently.

## Next steps

- Ready to run multiple interactive sessions in parallel? Continue with [Tutorial 2: Async process orchestration](02-async-process-orchestration.md).
- Need reliable recovery from hung tools and early exits? Read [How to handle timeouts and EOF](../how-to/handle-timeouts-and-eof.md).
- Look up every method and default on `Session` in the [Session API reference](../reference/session-api.md).
- Return to the [documentation home](../../README.md).
