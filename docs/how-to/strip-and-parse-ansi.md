# How to strip and parse ANSI output

Clean color codes, cursor escapes, OSC window titles, and terminal hyperlinks from process output using strip_ansi=True, strip_ansi(), and AnsiStripper.

Modern CLI tools emit ANSI/ECMA-48 escape sequences for colors, bold text, cursor positioning, window titles, and clickable OSC 8 hyperlinks. Left in the stream, these invisible bytes break exact `read_until()` markers and complicate `expect()` regular expressions—especially when an escape sequence is split across two OS pipe reads.

## Strip ANSI automatically in `Session`, `AsyncSession`, and `run`

Pass `strip_ansi=True` when constructing a `Session`, `AsyncSession`, or calling `run()`:

```python
import sys
from kproc import Session, run

# Interactive session with streaming ANSI stripping
with Session(
    [sys.executable, "-u", "-i"],
    timeout_ms=4000,
    strip_ansi=True,
) as proc:
    proc.write_line("print('\\x1b]0;Build\\x07\\x1b[1;32mBUILD_OK\\x1b[0m')")
    assert proc.read_line(timeout_ms=2000) == "BUILD_OK"
    assert proc.transcript == "BUILD_OK"
    proc.close_stdin()
    assert proc.join() == 0

# One-shot run() strips both stdout and stderr
res = run(
    [
        sys.executable,
        "-u",
        "-c",
        "import sys; print('\\x1b[32mOK\\x1b[0m'); sys.stderr.write('\\x1b[31mERR\\x1b[0m\\n')",
    ],
    strip_ansi=True,
)
assert res.stdout.strip() == "OK"
assert res.stderr.strip() == "ERR"
```

When `strip_ansi=True` is enabled on a `Session`:

- Both `stdout` and `stderr` are fed through independent `AnsiStripper` instances.
- Stripping happens *after* incremental UTF-8 decoding and *before* text is appended to `proc.transcript`, passed to `on_output` / `on_error`, or matched by `read_line()`, `read_until()`, and `expect()`.
- Escape sequences split across arbitrary pipe reads (for example `\x1b[3` in chunk 1 and `2mOK` in chunk 2) are reassembled and stripped cleanly before matching.

## Keep raw output while matching clean text

If you need to preserve colors in logs or forward raw terminal bytes to a UI, leave `strip_ansi=False` on the session and call `strip_ansi()` only when parsing:

```python
import sys
from kproc import Session, strip_ansi

raw_chunks: list[str] = []
with Session(
    [sys.executable, "-u", "-c", "print('\\x1b[33mWARN\\x1b[0m count=12')"],
    strip_ansi=False,
    on_output=raw_chunks.append,
) as proc:
    raw_line = proc.read_line(timeout_ms=2000)
    clean_line = strip_ansi(raw_line)
    assert "\x1b[33m" in raw_line
    assert clean_line == "WARN count=12"
    assert proc.join() == 0
```

## Use `AnsiStripper` directly for custom chunked streams

If you read raw chunks from `read_available()`, a socket, or a log file and want chunk-boundary-safe stripping, instantiate `AnsiStripper` directly:

```python
from kproc import AnsiStripper

stripper = AnsiStripper()
chunks = [
    "Hello \x1b[3",
    "2mWorld\x1b]0;My ",
    "Title\x07!\x1b]8;;https://example",
    ".com\x1b\\Docs\x1b]8;;\x1b",
    "\\ Done",
]

cleaned = "".join(stripper.feed(chunk) for chunk in chunks)
# Always flush with final=True at EOF
cleaned += stripper.feed("", final=True)
assert cleaned == "Hello World!Docs Done"
```

Call `stripper.reset()` if you reuse the same `AnsiStripper` instance for a new unrelated stream.

## Supported ANSI/ECMA-48 sequence families

Both `strip_ansi()` and `AnsiStripper` remove the following sequence families:

| Family | Wire format | Examples |
| :--- | :--- | :--- |
| **CSI** | `ESC [ <params> <intermediates> <final>` | Colors/styles (`\x1b[1;31m`), cursor moves (`\x1b[2A`), cursor hide/show (`\x1b[?25h`), line erase (`\x1b[2K`). |
| **OSC** | `ESC ] ... BEL` or `ESC ] ... ESC \` | Window titles (`\x1b]0;Title\x07`), OSC 8 hyperlinks (`\x1b]8;;https://...\x1b\\`), shell integration markers. |
| **DCS / SOS / PM / APC** | `ESC (P\|X\|^\|_) ... ESC \` | Device control strings, application program commands. |
| **nF** | `ESC <intermediates>+ <final>` | Character-set selection such as `\x1b(B`. |
| **2-byte Fe/Fp/Fs** | `ESC <single byte>` | Terminal reset, keypad modes, reverse index. |

### Guard against malformed unterminated sequences

If a broken tool writes an OSC or DCS prefix (`\x1b]0;...`) without ever emitting its terminator (`\x07` or `\x1b\\`), `AnsiStripper` caps its pending buffer at **4096 characters** (`_MAX_PENDING_BYTES`). Once a pending incomplete tail exceeds 4096 characters, it is emitted verbatim so memory cannot grow unbounded.

## Performance note on `read_until` with `strip_ansi=True`

When `strip_ansi=False` (and the Python buffer and UTF-8 decoder have no pending bytes), `Session.read_until()` takes the direct native `kproc_read_until` fast path inside the shared library. When `strip_ansi=True`, `read_until()` switches to the streaming condition-variable path so each incoming chunk is decoded and ANSI-stripped before checking for `marker`. Both paths use zero-polling OS condition-variable waits.

## Related guides

- [How to automate REPLs and prompts](automate-repls-and-prompts.md)
- [Exceptions and ANSI reference](../reference/exceptions-and-ansi.md)
- [Session API reference](../reference/session-api.md)
- [Documentation home](../../README.md)
