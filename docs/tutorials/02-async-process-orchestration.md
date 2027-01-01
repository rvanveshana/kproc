# Tutorial 2: Async process orchestration

Run multiple interactive child processes concurrently with kproc AsyncSession and asyncio, share sessions safely, and cancel hung workers cleanly.

In [Tutorial 1](01-interactive-cli-automation.md) you drove a single process synchronously with `Session`. When you need to orchestrate several interactive workers at once—such as parallel REPL sandboxes, build runners, or a shared session with concurrent reader and writer tasks—use `AsyncSession`.

`AsyncSession` offloads blocking native waits to `asyncio.to_thread` (where the native runtime sleeps on OS condition variables at 0% idle CPU) and protects shared sessions with independent read and write `asyncio.Lock` guards.

## Prerequisites

- Completion of [Tutorial 1: Interactive CLI automation](01-interactive-cli-automation.md).
- Python 3.9+ with `kproc` installed.

## Step 1: Launch concurrent workers with `asyncio.gather`

Create `tutorial_async.py` to launch three interactive Python sessions concurrently, evaluate a calculation in each, and collect the results:

```python
import asyncio
import sys
from kproc import AsyncSession


async def run_worker(worker_id: int, value: int) -> tuple[int, int]:
    async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
        await proc.write_line(f"print({value} * 10)")
        line = await proc.read_line(timeout_ms=2000)
        await proc.close_stdin()
        code = await proc.join()
        assert code == 0
        return worker_id, int(line.strip())


async def main() -> None:
    results = await asyncio.gather(
        run_worker(1, 3),
        run_worker(2, 7),
        run_worker(3, 11),
    )
    for worker_id, output in results:
        print(f"worker {worker_id}: {output}")


if __name__ == "__main__":
    asyncio.run(main())
```

Run it:

```bash
python tutorial_async.py
```

Expected output:

```text
worker 1: 30
worker 2: 70
worker 3: 110
```

Each `AsyncSession` manages its own native child process. Exiting the `async with` block calls `await proc.close()` (`await proc.kill()`), which is idempotent after `await proc.join()`.

## Step 2: Coordinate a reader task and a writer task on one session

Sometimes one coroutine waits for output (`expect()` or `read_line()`) while a second coroutine decides when to send the next command. `AsyncSession` uses **separate** internal locks:

- `_read_lock` serializes concurrent reads (`read_line`, `read_available`, `read_until`, `expect`, `expect_regex`, `expect_any`, `read_err_line`, `read_err_available`).
- `_write_lock` serializes concurrent writes (`write`, `write_line`, `close_stdin`).

Because the locks are independent, a writer can send input while a reader is already awaiting `expect()`, and two concurrent readers will never corrupt each other's buffer state.

Update `tutorial_async.py`:

```python
import asyncio
import sys
from kproc import AsyncSession


async def main() -> None:
    async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as proc:
        async def delayed_writer() -> None:
            await asyncio.sleep(0.05)
            await proc.write_line("print('LINE_A')")
            await proc.write_line("print('LINE_B')")

        line_1, line_2, _ = await asyncio.gather(
            proc.read_line(timeout_ms=3000),
            proc.read_line(timeout_ms=3000),
            delayed_writer(),
        )
        print("serialized lines:", [line_1, line_2])

        async def trigger_token() -> None:
            await asyncio.sleep(0.05)
            await proc.write_line("print('SESSION_TOKEN=9876')")

        match, _ = await asyncio.gather(
            proc.expect(r"SESSION_TOKEN=(\d+)", timeout_ms=3000),
            trigger_token(),
        )
        print("extracted token:", match.group(1))

        await proc.close_stdin()
        assert await proc.join() == 0


if __name__ == "__main__":
    asyncio.run(main())
```

Run it:

```bash
python tutorial_async.py
```

Expected output:

```text
serialized lines: ['LINE_A', 'LINE_B']
extracted token: 9876
```

## Step 3: Isolate timeouts and abort a hung worker immediately

In an async pipeline, one slow worker should not stall the rest of the batch. `AsyncSession` raises `KProcTimeoutError` per operation when a deadline expires, and `await proc.kill()` intentionally bypasses `_read_lock` so a supervisor task can immediately unblock a stuck reader.

Update `tutorial_async.py`:

```python
import asyncio
import sys
from kproc import AsyncSession, KProcTimeoutError


async def supervised_task(sleep_seconds: float, deadline_ms: int) -> str:
    script = f"import time; time.sleep({sleep_seconds}); print('FINISHED')"
    async with AsyncSession([sys.executable, "-u", "-c", script], timeout_ms=deadline_ms) as proc:
        try:
            line = await proc.read_line(timeout_ms=deadline_ms)
            await proc.join()
            return line
        except KProcTimeoutError:
            await proc.kill()
            return f"TIMED_OUT (alive={proc.is_alive()})"


async def main() -> None:
    fast, slow = await asyncio.gather(
        supervised_task(0.05, 1000),
        supervised_task(10.0, 150),
    )
    print("fast:", fast)
    print("slow:", slow)


if __name__ == "__main__":
    asyncio.run(main())
```

Run it:

```bash
python tutorial_async.py
```

Expected output:

```text
fast: FINISHED
slow: TIMED_OUT (alive=False)
```

Notice `proc.is_alive()` is a **synchronous** method (do not `await` it) because the underlying native check never blocks.

## Step 4: Use callbacks safely with `asyncio`

`AsyncSession` accepts `on_output` and `on_error` callbacks, which run inside the `asyncio.to_thread` worker thread as chunks arrive. If a callback needs to push items onto an `asyncio.Queue` or touch event-loop objects, bridge back to the loop with `loop.call_soon_threadsafe`:

```python
import asyncio
import sys
from kproc import AsyncSession


async def main() -> None:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue()

    def on_chunk(text: str) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, text)

    async with AsyncSession(
        [sys.executable, "-u", "-c", "print('hello'); print('world')"],
        on_output=on_chunk,
    ) as proc:
        assert await proc.read_line(timeout_ms=2000) == "hello"
        assert await proc.read_line(timeout_ms=2000) == "world"
        await proc.join()

    collected = []
    while not queue.empty():
        collected.append(queue.get_nowait())
    print("queued chunks:", collected)


if __name__ == "__main__":
    asyncio.run(main())
```

## Next steps

- Inspect every `AsyncSession` method and locking rule in the [AsyncSession API reference](../reference/async-session-api.md).
- Learn how to distinguish blank lines, timeouts, and EOF in [How to handle timeouts and EOF](../how-to/handle-timeouts-and-eof.md).
- Understand the native reader threads and condition variables underneath `AsyncSession` in [Architecture and native bridge](../topics/architecture-and-native-bridge.md).
- Return to the [documentation home](../../README.md).
