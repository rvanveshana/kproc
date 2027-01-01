# Architecture and native bridge

How kproc bridges Python via ctypes to its KiranaLang C-ABI engine, dedicated reader threads, OS condition variables, and memory model.

`kproc` splits responsibilities cleanly between two layers:

1. **Native C-ABI engine (`src/kproc.krn` + KiranaLang AOT process runtime)**: owns OS process spawning, Windows Job Objects, background `stdout`/`stderr` reader threads, bounded stream buffers, monotonic condition-variable waits, and atomic refcounted handles.
2. **Python wrapper (`python/src/kproc/`)**: owns exact-argv encoding, C-ABI string lifetime management, incremental UTF-8 decoding, streaming ANSI stripping, regex matching (`expect`), transcripts/callbacks, context-manager/GC cleanup, and `asyncio` lock serialization.

## System overview

```mermaid
flowchart LR
    User["Python caller (Session / AsyncSession / run)"] --> PyBuf["Incremental UTF-8 + AnsiStripper + Regex buffer"]
    PyBuf --> Bridge["ctypes bridge (_native.py)"]
    Bridge --> Exports["kproc.dll / libkproc.so / libkproc.dylib (src/kproc.krn)"]
    Exports --> OutThread["stdout reader thread (4 KiB chunks)"]
    Exports --> ErrThread["stderr reader thread (4 KiB chunks)"]
    OutThread --> OutBuf["out_buf (StreamBuf, 4 MiB cap) + OS Condvar"]
    ErrThread --> ErrBuf["err_buf (StreamBuf, 4 MiB cap) + OS Condvar"]
    OutBuf --> Child["OS Child Process (pipes + Win Job Object)"]
    ErrBuf --> Child
```

## The C-ABI surface (`src/kproc.krn`)

`src/kproc.krn` is a thin, pure KiranaLang wrapper around `kirana.process` compiled with `kirana build --shared src/kproc.krn` (`-OReleaseFast -mcpu=baseline`). It exports twelve `kproc_*` symbols:

- Lifecycle: `kproc_start(cmd) -> i64`, `kproc_is_alive(h) -> bool`, `kproc_close_stdin(h) -> i64`, `kproc_kill(h) -> i64`, `kproc_join(h) -> i64`
- Writing: `kproc_write(h, text) -> i64`, `kproc_write_line(h, line) -> i64`
- Reading `stdout`: `kproc_read_line(h, timeout_ms) -> ptr`, `kproc_read_available(h, timeout_ms) -> ptr`, `kproc_read_until(h, marker, timeout_ms) -> ptr`
- Reading `stderr`: `kproc_read_err_line(h, timeout_ms) -> ptr`, `kproc_read_err_available(h, timeout_ms) -> ptr`

In addition, KiranaLang's AOT runtime automatically exports two supporting C-ABI symbols required by `_native.py`:

- `kirana_proc_last_status(h: i64) -> i64`: returns the atomic status recorded by the most recent read on handle `h` (`0` = `STATUS_OK`, `1` = `STATUS_TIMEOUT`, `2` = `STATUS_EOF`, `-1` = `STATUS_ERROR`).
- `kirana_free_str(ptr: void*) -> void`: frees heap-allocated return strings.

When `_NativeKProc` loads the shared library, it verifies that `kirana_proc_last_status` is exported and raises `KProcError` immediately if an incompatible binary is loaded.

## Dedicated reader threads and zero-shift `StreamBuf`

Every spawned `AotProc` launches two native OS threads immediately after process creation:

- `out_thread` continuously reads `child.stdout` in 4096-byte chunks into `out_buf`.
- `err_thread` continuously reads `child.stderr` in 4096-byte chunks into `err_buf`.

Whenever either thread appends bytes or observes EOF, it acquires the process mutex, updates the buffer, and calls `changed.broadcast()` on the OS condition variable.

Why this eliminates two classic Python bugs:

1. **Zero pipe deadlocks**: Even if the caller only reads `stdout` while the child dumps megabytes to `stderr` (or vice versa), the dedicated `err_thread` drains the kernel pipe continuously.
2. **Zero busy-polling**: `read_line`, `read_available`, `read_until`, `read_err_line`, and `read_err_available` compute a monotonic nanosecond deadline (`Clock.now(.awake)`) and call `changed.waitTimeout(...)`. Idle CPU stays at 0%, and wakeups occur the microsecond matching bytes arrive.

Each `StreamBuf` has a **4 MiB (`4 * 1024 * 1024` bytes)** capacity cap (`max_buffer_bytes`) and uses a head offset instead of shifting memory on every small read. Memory is only compacted when the consumed prefix reaches **64 KiB** (`compact_threshold`) or the buffer empties completely.

## Memory safety across the `ctypes` boundary

Returning heap strings from a C-ABI library to Python via `ctypes` has two classic pitfalls: leaking returned pointers, and corrupting allocator metadata if a payload contains NUL bytes. `kproc` avoids both:

- **Length-prefixed allocations**: The native runtime allocates `[8-byte little-endian usize len][payload bytes...][NUL]` and returns a pointer to the payload. `kirana_free_str(ptr)` steps back 8 bytes, reads the exact original length, and frees the full slice safely regardless of payload content.
- **Guaranteed `try / finally` deallocation**: `_NativeKProc` sets `restype = ctypes.c_void_p` (not `ctypes.c_char_p`, which would convert to `bytes` and discard the raw pointer). `_take_bytes(ptr)` copies the bytes with `ctypes.string_at(ptr)` and unconditionally frees `ptr` via `kirana_free_str(ptr)` in `finally`.

## Handle lifetime, atomic refcounting, and GC hygiene

A child handle can be killed from one thread or coroutine while another thread is blocked inside `read_line` or `expect`. To prevent use-after-free:

- **Native refcounting**: Each entry in `proc_table` holds an `AotProc` with an atomic `ref_count` (`u32`) and `closing` flag (`bool`). Every native call calls `retainProc(handle)` before touching `AotProc` and `releaseProc(proc)` on exit. `kproc_kill` removes the slot from `proc_table`, sets `closing = true`, terminates the process tree, broadcasts the condition variable to wake blocked readers immediately, and drops the table's reference. The struct is only destroyed when the last active call decrements `ref_count` to `0`.
- **Python finalization**: `Session` stores handle state in a minimal `_HandleState` object (with no back-reference to `Session`) guarded by a `threading.Lock`, registered with `weakref.finalize(self, _finalize_handle, self._state)`. Calling `kill()`, `close()`, or `join()` marks the state closed, detaches the finalizer, and releases the native handle idempotently. If a user forgets `with Session(...)`, garbage collection still terminates the child process and releases OS handles.

## Exact `\x1f`-prefixed `argv` protocol

`encode_argv()` in `python/src/kproc/_native.py` serializes every command as `"\x1f" + "\x1f".join(parts)`. When `procStart` in the native runtime sees leading byte `0x1F`, it splits the remainder strictly on `0x1F` without whitespace tokenization or shell interpretation. This preserves single-argument paths containing spaces (`C:\Program Files\...\tool.exe`), embedded quotes, backslashes, and empty string arguments (`""`). Arguments containing `\x00` or `\x1f` are rejected upfront with `ValueError`.

## Streaming UTF-8, ANSI, and `read_until` fast path

In `Session`:

- Raw bytes from `stdout` and `stderr` pass through independent `codecs.getincrementaldecoder("utf-8")("replace")` instances, so multi-byte characters split across pipe chunks never produce replacement characters (`\ufffd`).
- When `strip_ansi=True`, decoded text flows through independent `AnsiStripper` instances that buffer trailing incomplete escape prefixes across chunk boundaries (up to 4096 characters).
- `Session.read_until(marker)` checks whether `self._buffer` is empty, `strip_ansi` is `False`, and the UTF-8 incremental decoder has zero buffered bytes. When all three hold, it calls native `kproc_read_until` directly for a single-call zero-polling wait; otherwise it loops on `read_available_bytes` with the remaining monotonic deadline so buffered/stripped text is searched consistently.

## Platform-tagged wheel packaging

Because `kproc` ships a native shared library (`kproc.dll` / `libkproc-linux-x86_64.so`) loaded via `ctypes` rather than a CPython C-API extension, `python/setup.py` defines a custom `PlatformWheel` command that sets `Root-Is-Purelib: false` and emits tags of the form `py3-none-<platform>` (such as `py3-none-win_amd64` and `py3-none-manylinux_2_17_x86_64`). A single wheel per OS/architecture therefore works across Python 3.9, 3.10, 3.11, 3.12, 3.13, and newer without rebuilding per Python minor version.

## Related guides

- [How to write cross-platform code for Windows and POSIX](../how-to/cross-platform-windows-and-posix.md)
- [Session API reference](../reference/session-api.md)
- [AsyncSession API reference](../reference/async-session-api.md)
- [Documentation home](../../README.md)
