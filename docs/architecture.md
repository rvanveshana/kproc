# kproc Architecture & Native Concurrency Engine

`kproc` eliminates the classic deadlocks, missing Windows timeouts, and polling jitter of Python's `subprocess` and `pexpect` by delegating OS process management and I/O buffering to a **compiled KiranaLang native engine** (`kproc.dll` / `libkproc.so`) loaded via Python's built-in `ctypes`.

## 1. Layered Architecture

```mermaid
flowchart LR
    Py["Python App (Session / AsyncSession / run)"] --> CTypes["Zero-Dep ctypes Bridge"]
    CTypes --> Native["KiranaLang Native Engine (kproc.dll / libkproc.so)"]
    Native --> OutThr["Dedicated stdout Reader Thread"]
    Native --> ErrThr["Dedicated stderr Reader Thread"]
    OutThr --> Ring["Zero-Shift Head-Cursor Buffer + OS Condvar"]
    ErrThr --> ErrBuf["Independent stderr Queue + OS Condvar"]
    Ring --> Child["Child OS Process (Windows CreateProcess / POSIX fork+exec)"]
    ErrBuf --> Child
```

## 2. Why `kproc` Never Deadlocks or Polls

1. **Dedicated Native Reader Threads**: Every spawned child gets two independent native OS reader threads—one draining `stdout` and one draining `stderr` continuously into memory. A verbose child writing megabytes to `stderr` can never block `stdout` or stall the process.
2. **OS Condition-Variable Wakeups**: Calling `read_until("READY>", timeout_ms=2000)` or `read_line(timeout_ms=500)` puts the caller to sleep on a native OS condition variable with an exact millisecond deadline. The instant the target bytes arrive—even without a trailing newline—the thread wakes with sub-millisecond latency and `0%` polling CPU.
3. **Zero-Shift Head-Cursor Buffer**: Consuming lines or prompt chunks advances a read cursor instead of memmoving remaining bytes on every read, keeping throughput high for long-running builds and streaming logs.
4. **Deterministic Cleanup**: Exiting a `with Session(...)` / `async with AsyncSession(...)` block guarantees pipe closure, process termination, and native thread join so zombie processes and file descriptor leaks cannot accumulate.
