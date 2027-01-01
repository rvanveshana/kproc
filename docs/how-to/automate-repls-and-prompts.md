# How to automate REPLs and prompts

Drive interactive REPLs, shells, and CLI wizards reliably using read_until, regex expect, expect_any multi-pattern branching, and proper line endings.

Interactive programs rarely emit neat newline-delimited JSON. They print prompts without trailing newlines, echo banners, emit multi-line tables, and branch between confirmation questions, error messages, and ready states. This guide shows the idiomatic `kproc` patterns for each case.

## Choose between `read_line`, `read_until`, `expect`, and `expect_any`

| Scenario | Recommended method | Why |
| :--- | :--- | :--- |
| Line-oriented output (`\n` or `\r\n`) | `read_line()` | Strips CR/LF and preserves genuine blank lines (`""`). |
| Fixed literal prompt without newline (`sqlite> `, `>>> `) | `read_until(marker)` | Zero-polling native substring match; fastest path when `strip_ansi=False`. |
| Dynamic output with capture groups (`port=(\d+)`) | `expect(pattern)` / `expect_regex(pattern)` | Runs `re.search` incrementally as chunks arrive; returns `ExpectMatch`. |
| Multiple possible outcomes (prompt vs. error vs. auth) | `expect_any(patterns)` | Races an ordered list of regexes in a single wait; returns `(index, ExpectMatch)`. |

## Synchronize on literal prompts with `read_until`

Whenever a tool prints a known literal prompt, synchronize on it before sending the next command. This keeps request/response turns strictly aligned and prevents stale output from leaking into the next step.

```python
import sys
from kproc import Session

repl_script = """
import sys
while True:
    sys.stdout.write("calc> ")
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        break
    line = line.strip()
    if line == "quit":
        print("bye")
        break
    print(eval(line))
"""

with Session([sys.executable, "-u", "-c", repl_script], timeout_ms=4000) as proc:
    # 1. Wait for initial prompt
    proc.read_until("calc> ", timeout_ms=2000)

    # 2. Send expression and capture everything up to the next prompt
    proc.write_line("6 * 7")
    turn_1 = proc.read_until("calc> ", timeout_ms=2000)
    result_1 = turn_1.removesuffix("calc> ").strip()
    assert result_1 == "42"

    # 3. Send another expression
    proc.write_line("2 ** 10")
    turn_2 = proc.read_until("calc> ", timeout_ms=2000)
    result_2 = turn_2.removesuffix("calc> ").strip()
    assert result_2 == "1024"

    # 4. Exit cleanly
    proc.write_line("quit")
    assert proc.read_line(timeout_ms=2000) == "bye"
    assert proc.join() == 0
```

## Extract structured values with `expect` and `re.Pattern`

`expect()` (and its explicit alias `expect_regex()`) accepts either a raw regex string or a pre-compiled `re.Pattern` object—use `re.compile(..., re.IGNORECASE | re.MULTILINE)` when you need regex flags.

```python
import re
import sys
from kproc import Session

ready_re = re.compile(r"listening on ([\d.]+):(\d+)", re.IGNORECASE)

with Session(
    [sys.executable, "-u", "-c", "print('Server boot\\nLISTENING ON 127.0.0.1:8080\\n')"],
    timeout_ms=4000,
) as proc:
    match = proc.expect(ready_re, timeout_ms=2000)
    host = match.group(1)
    port = int(match.group(2))
    assert (host, port) == ("127.0.0.1", 8080)
    assert "Server boot" in match.before
    assert proc.join() == 0
```

`ExpectMatch` fields:

- `match.before`: all `stdout` text consumed before the match started.
- `match.matched` (or `match.group(0)`): exact text matched by the regex.
- `match.groups`: tuple of capture groups (`match.group(1)` is the first parenthesized group).
- `match.pattern`: the regex pattern string that matched.

Any bytes arriving *after* the match end remain buffered for subsequent reads.

## Branch on multiple outcomes with `expect_any`

Use `expect_any()` when a command can respond in more than one way—for example, prompting for confirmation, reporting an error, or succeeding immediately:

```python
import sys
from kproc import Session

wizard = """
import sys
sys.stdout.write("Overwrite existing file? [y/N]: ")
sys.stdout.flush()
ans = sys.stdin.readline().strip().lower()
if ans == "y":
    print("STATUS: OVERWRITTEN")
else:
    print("STATUS: ABORTED")
"""

with Session([sys.executable, "-u", "-c", wizard], timeout_ms=4000) as proc:
    while True:
        idx, match = proc.expect_any(
            [
                r"Overwrite existing file\? \[y/N\]:\s*",
                r"STATUS: (OVERWRITTEN|ABORTED)",
                r"ERROR: (.+)",
            ],
            timeout_ms=2000,
        )
        if idx == 0:
            proc.write_line("y")
        elif idx == 1:
            print("Final status:", match.group(1))
            break
        elif idx == 2:
            raise RuntimeError(f"Wizard failed: {match.group(1)}")

    assert proc.join() == 0
```

**Ordering matters:** `expect_any()` evaluates patterns in list order against the current buffer. Place more specific patterns before broader fallback patterns so a generic regex does not shadow a specific error pattern when both appear in the same read chunk.

## Use a unique sentinel for noisy shells

Shells and REPLs sometimes print arbitrary output that might accidentally contain characters like `>` or `$`. When you control the commands sent to a shell or REPL, emit a unique sentinel token after each command so `read_until()` or `expect()` can delimit output unambiguously:

```python
import sys
import uuid
from kproc import Session

with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
    token = f"__DONE_{uuid.uuid4().hex}__"
    proc.write_line("for i in range(3): print(f'row {i} > ok')")
    proc.write_line(f"print({token!r})")

    captured = proc.read_until(token, timeout_ms=2000)
    body = captured.removesuffix(token).strip()
    print(body)

    proc.close_stdin()
    assert proc.join() == 0
```

## Handle line endings and `write` vs. `write_line`

- `write_line(text)` appends a single `\n` (`0x0A`) and flushes `stdin`. This works for POSIX tools and standard Windows console/pipe programs (Python, Node.js, `sqlite3`, Git, `cmd.exe`, PowerShell).
- If a specific Windows tool expects explicit `\r\n`, call `proc.write("command\r\n")` instead of `write_line()`.
- On the read side, `read_line()` and `read_err_line()` automatically strip both `\n` and `\r\n`. Inside `expect()` patterns, match `\r?\n` rather than bare `\n` if you anchor across line boundaries on Windows.
- Avoid child block buffering: when spawning Python over pipes, pass `-u` (`[sys.executable, "-u", ...]`) so `stdout` flushes immediately instead of waiting for a 4–8 KiB stdio buffer to fill. See [Cross-platform Windows and POSIX guide](cross-platform-windows-and-posix.md) for more details on pipe buffering.

## Related guides

- [How to handle timeouts and EOF](handle-timeouts-and-eof.md)
- [How to strip and parse ANSI output](strip-and-parse-ansi.md)
- [Session API reference](../reference/session-api.md)
- [Documentation home](../../README.md)
