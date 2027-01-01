# kproc Architecture & Native Concurrency Engine

`kproc` eliminates the blocking-read hangs, `stdout`/`stderr` pipe deadlocks, Windows `pexpect` gaps, and polling jitter of traditional Python process wrappers by delegating OS process lifecycle and pipe I/O to a **native KiranaLang-compiled C-ABI library** (`kproc.dll` / `libkproc.so` / `libkproc.dylib`) loaded via Python's built-in `ctypes`.

## 1. Layered Architecture

```mermaid
flowchart LR
    Py["Python API (Session / AsyncSession / run)"] --> Dec["Incremental UTF-8 + Streaming ANSI Stripper"]
    Dec --> CTypes["Zero-Dep ctypes Bridge (_native.py)"]
    CTypes --> Native["KiranaLang AOT Shared Library (src/kproc.krn)"]
    Native --> OutThr["Dedicated stdout Reader Thread"]
    Native --> ErrThr["Dedicated stderr Reader Thread"]
    OutThr --> OutBuf["Zero-Shift StreamBuf + OS Condvar"]
    ErrThr --> ErrBuf["Independent stderr StreamBuf + OS Condvar"]
    OutBuf --> Child["Child Process (Windows Job Object / POSIX Process)"]
    ErrBuf --> Child
```

## 2. Native Runtime Guarantees

1. **Dedicated Native Reader Threads**: Every spawned process gets two OS threads—one continuously draining `stdout` and one continuously draining `stderr` into bounded ring-like `StreamBuf` queues. A child writing megabytes to `stderr` can never fill the kernel pipe and stall `stdout`.
2. **OS Condition-Variable Wakeups (Zero Polling)**: `read_line`, `read_available`, `read_until`, `expect`, and `expect_any` sleep directly on an OS condition variable with a monotonic nanosecond deadline. The instant matching bytes or EOF arrive, the thread wakes immediately at 0% idle CPU.
3. **Deterministic Native Status (`kirana_proc_last_status`)**: Every native read atomically records `0` (`STATUS_OK`), `1` (`STATUS_TIMEOUT`), `2` (`STATUS_EOF`), or `-1` (`STATUS_ERROR`). Python never guesses between a blank line, a timeout, and EOF.
4. **Atomic Refcounted Handles & Safe C-ABI Strings**:
   - Process table entries use atomic reference counts (`ref_count`) and a `closing` flag so concurrent `kill()` / `read_*()` calls cannot trigger use-after-free.
   - Returned C strings use a length-prefixed allocation freed unconditionally via `kirana_free_str(ptr)` in `try/finally` blocks inside `_native.py` (`restype = ctypes.c_void_p`).
5. **Windows Job Object Containment**: On Windows, every spawned child is attached to an anonymous Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. Calling `kill()`, exiting a `with Session` block, or terminating the parent process cleans up the entire child process tree with zero orphaned grandchildren.
6. **Exact `\x1f`-Prefixed `argv` Protocol**: `_native.py` encodes command lists as `"\x1f" + "\x1f".join(argv)`. The native runtime recognizes the leading ASCII Unit Separator (`0x1F`) and preserves every argument verbatim—including 1-element executable paths containing spaces (`C:\Program Files\...\tool.exe`), embedded quotes, and empty strings—while rejecting `\x00` and `\x1f` with `ValueError`.
7. **Streaming UTF-8 & ANSI Integrity**: Python wraps raw native bytes with `codecs.getincrementaldecoder("utf-8")("replace")` and `AnsiStripper`, ensuring multi-byte Unicode characters (such as Kannada, CJK, or emoji) and CSI/OSC escape sequences split across pipe reads are reassembled cleanly before reaching user code or regex matchers.
8. **Platform-Tagged Wheels**: `python/setup.py` marks the distribution as native (`Root-Is-Purelib: false`) and tags wheels as `py3-none-<platform>` (`win_amd64`, `manylinux_2_17_x86_64`), ensuring pip always installs the matching OS/architecture binary while remaining compatible across Python 3.9–3.13+.
