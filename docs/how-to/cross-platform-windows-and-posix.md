# How to write cross-platform code for Windows and POSIX

Handle OS pipes vs. PTYs, Windows Job Objects, POSIX signal exit codes, argv quoting, and UTF-8 encoding across Windows, Linux, and macOS.

Unlike `pexpect` (which depends on Unix `pty` and `select`), `kproc` uses the same native piped stdio architecture on Windows, Linux, and macOS. Most scripts run unmodified on all three platforms, but a few OS-level details are worth understanding before deploying to mixed CI runners.

## Piped stdio (not ConPTY or Unix PTY)

`kproc` spawns every child directly with `stdin`, `stdout`, and `stderr` connected to standard OS pipes—it does **not** allocate a Windows ConPTY or a Unix pseudo-terminal (`pty`).

Practical consequences:

- **Independent `stdout` and `stderr`**: Because pipes are separate descriptors, `stderr` warnings never corrupt `stdout` prompts or regex matches, and separate native reader threads prevent pipe deadlocks on every OS.
- **No TTY-only side effects**: Programs do not echo `stdin` back onto `stdout`, and there is no terminal width wrapping or ConPTY cursor-repositioning noise.
- **Child libc / runtime buffering**: Many runtimes switch `stdout` from line-buffered to block-buffered (4–8 KiB) when `isatty(1)` is false. If a child stays silent until exit, disable buffering in the child command:
  - Python: pass `-u` (`[sys.executable, "-u", "script.py"]`) or flush explicitly (`sys.stdout.flush()`).
  - POSIX C/CLI tools: wrap with `stdbuf -oL` when available.
  - Interactive programs that refuse to run without a TTY (for example `ssh` password prompts reading `/dev/tty`, or full-screen `curses` TUIs) require a real PTY/ConPTY rather than piped stdio.

## Pass commands as argv lists, not shell strings

Always pass a sequence (`list` / `tuple`) of arguments whenever a command includes filesystem paths, spaces, or quotes:

```python
import sys
from kproc import run

# Recommended: exact argv preserved on Windows, Linux, and macOS
res = run([sys.executable, "-u", "-c", "import sys; print(sys.argv[1:])", "hello world", 'a"b', ""])
assert res.ok
```

Why lists are safer than strings:

- `kproc` encodes sequences using its `\x1f`-prefixed exact-argv protocol (`"\x1f" + "\x1f".join(parts)`). Even a 1-element executable path containing spaces—such as `["C:\\Program Files\\My Tool\\tool.exe"]`—is never split on whitespace.
- String inputs are parsed in Python with `shlex.split(command, posix=(os.name != "nt"))` (and outer quotes stripped on Windows), which behaves differently for backslashes on Windows (`nt`) vs. POSIX.
- `kproc` never invokes `cmd.exe /c` or `/bin/sh -c` implicitly. If you genuinely need shell features (pipes, globs, environment expansion), invoke the shell explicitly:
  - POSIX: `["/bin/sh", "-c", "echo $HOME"]`
  - Windows: `["cmd.exe", "/c", "echo %USERPROFILE%"]` or `["powershell", "-NoProfile", "-Command", "..."]`

Arguments containing embedded NUL (`\x00`) or ASCII Unit Separator (`\x1f`) raise `ValueError` before spawn.

## Process termination, process trees, and exit codes

Termination and exit status follow each platform's OS semantics:

| Behavior | Windows | Linux / macOS (POSIX) |
| :--- | :--- | :--- |
| **Process tree cleanup on `kill()`** | Child is attached to an anonymous Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. `kill()` calls `TerminateJobObject` + `CloseHandle` and `child.kill()`, terminating grandchildren as well. | `kill()` terminates the child process via the native runtime (`child.kill()`). |
| **Exit code on normal exit** | Non-negative process exit code (`0`, `1`, `42`, ...). | Non-negative exit code (`0..255`). |
| **Exit code on signal termination** | Windows exit code returned by the OS. | Negative signal number (`-signal`, e.g., `-9` for `SIGKILL`, `-15` for `SIGTERM`). |
| **`is_alive()` check** | Calls `GetExitCodeProcess` and checks for `STILL_ACTIVE` (`259`). | Returns `True` while the handle is open and not both `stdout` and `stderr` have reached EOF. |

Keep the POSIX `is_alive()` nuance in mind: if a POSIX child closes both `stdout` and `stderr` early while continuing to compute in the background, `is_alive()` may return `False` before `join()` reaps the process. Always call `join()` (or `kill()`) to complete process teardown.

## Line endings and UTF-8 encoding

- **UTF-8 everywhere**: `kproc` encodes `stdin` writes as UTF-8 and decodes `stdout`/`stderr` incrementally using `codecs.getincrementaldecoder("utf-8")("replace")`. Multi-byte characters (Kannada, CJK, emoji) split across two OS pipe writes reassemble cleanly with zero mojibake.
- **Windows Python children**: On older Windows locales, Python child processes may default `stdout` to a legacy code page (like `cp1252`). When spawning Python children on Windows that print non-ASCII text, pass `-X utf8` or configure `PYTHONUTF8=1` in the environment, or write UTF-8 bytes directly.
- **CR/LF normalization**: `read_line()` and `read_err_line()` automatically strip trailing `\r\n` and `\n`. In `expect()` regular expressions, use `\r?\n` when matching across line endings on Windows.

## Native binary resolution and `KPROC_LIB`

At import/first-session time, `kproc` searches for the native shared library in this order:

1. `KPROC_LIB` environment variable (exact file path).
2. `KPROC_LIB_PATH` environment variable (legacy alias).
3. Bundled package directories (`kproc/bin/` and `kproc/_bin/`) checking:
   - Windows: `kproc-windows-<arch>.dll`, then `kproc.dll`
   - macOS: `libkproc-macos-<arch>.dylib`, then `libkproc.dylib`
   - Linux: `libkproc-linux-<arch>.so`, then `libkproc.so`
   (where `<arch>` normalizes `amd64`/`x86_64`/`x64` -> `x86_64` and `arm64`/`aarch64` -> `aarch64`).
4. System loader fallback via `ctypes.util.find_library("kproc")`.

Prebuilt PyPI wheels bundle the native binary for `win_amd64` and `manylinux_2_17_x86_64` under `kproc/bin/`. On macOS or Linux ARM64, build the shared library from source with `scripts/build_native.sh` (or point `KPROC_LIB` to your compiled binary).

## Related guides

- [Architecture and native bridge](../topics/architecture-and-native-bridge.md)
- [How to handle timeouts and EOF](handle-timeouts-and-eof.md)
- [Session API reference](../reference/session-api.md)
- [Documentation home](../../README.md)
