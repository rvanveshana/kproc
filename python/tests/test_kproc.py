"""Comprehensive unit, blocking-timeout, deadlock, and edge-case test suite for kproc."""

import asyncio
import sys
import time
import unittest

from kproc import (
    AsyncSession,
    KProcClosedError,
    KProcEOFError,
    KProcSpawnError,
    KProcTimeoutError,
    Session,
    run,
    strip_ansi,
)


class TestKProcSync(unittest.TestCase):
    def test_interactive_read_line_and_read_until(self) -> None:
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            self.assertTrue(p.is_alive())
            p.write_line("print(21 * 2)")
            self.assertEqual(p.read_line(), "42")

            p.write_line("import sys; sys.stdout.write('PROMPT>'); sys.stdout.flush()")
            got = p.read_until("PROMPT>", timeout_ms=3000)
            self.assertTrue(got.endswith("PROMPT>"))

            p.close_stdin()
            code = p.join()
            self.assertEqual(code, 0)
            self.assertFalse(p.is_alive())

    def test_expect_regex_and_expect_any(self) -> None:
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            p.write_line("print('status=OK code=200')")
            m = p.expect(r"code=(\d+)", timeout_ms=3000)
            self.assertEqual(m.group(0), "code=200")
            self.assertEqual(m.group(1), "200")
            self.assertIn("status=OK", m.before)

            p.write_line("print('DONE_NOW')")
            idx, m2 = p.expect_any([r"ERROR_\d+", r"DONE_(\w+)"], timeout_ms=3000)
            self.assertEqual(idx, 1)
            self.assertEqual(m2.group(1), "NOW")

            p.close_stdin()
            self.assertEqual(p.join(), 0)

    def test_stderr_streaming(self) -> None:
        with Session(
            [
                sys.executable,
                "-u",
                "-c",
                "import sys; sys.stderr.write('ERR_LINE_1\\nERR_LINE_2\\n'); sys.stderr.flush()",
            ],
            timeout_ms=4000,
        ) as p:
            self.assertEqual(p.read_err_line(timeout_ms=3000), "ERR_LINE_1")
            self.assertEqual(p.read_err_line(timeout_ms=3000), "ERR_LINE_2")
            self.assertEqual(p.join(), 0)

    def test_blocking_read_line_timeout_and_recovery(self) -> None:
        """Child blocks without output, read_line times out promptly, then succeeds when data arrives."""
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            t0 = time.monotonic()
            with self.assertRaises(KProcTimeoutError):
                p.read_line(timeout_ms=150)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertGreaterEqual(elapsed_ms, 100.0)
            self.assertLess(elapsed_ms, 1500.0)

            # Session must still be alive and responsive after timeout!
            self.assertTrue(p.is_alive())
            p.write_line("print('RECOVERED')")
            self.assertEqual(p.read_line(timeout_ms=2000), "RECOVERED")
            p.close_stdin()
            self.assertEqual(p.join(), 0)

    def test_blocking_read_until_timeout_and_closed_error(self) -> None:
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            t0 = time.monotonic()
            with self.assertRaises(KProcTimeoutError):
                p.read_until("NEVER_ARRIVES", timeout_ms=150)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertGreaterEqual(elapsed_ms, 100.0)
            self.assertLess(elapsed_ms, 1500.0)

            p.kill()
            with self.assertRaises(KProcClosedError):
                p.write_line("print(1)")

    def test_blocking_expect_timeout(self) -> None:
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            p.write_line("print('hello_only')")
            t0 = time.monotonic()
            with self.assertRaises(KProcTimeoutError):
                p.expect(r"MISSING_PATTERN_\d+", timeout_ms=180)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertGreaterEqual(elapsed_ms, 120.0)
            self.assertLess(elapsed_ms, 1500.0)
            p.kill()

    def test_blocking_one_shot_run_timeout_kills_hung_child(self) -> None:
        t0 = time.monotonic()
        with self.assertRaises(KProcTimeoutError):
            run(
                [sys.executable, "-u", "-c", "import time; time.sleep(10)"],
                timeout_ms=200,
            )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertGreaterEqual(elapsed_ms, 150.0)
        self.assertLess(elapsed_ms, 2000.0)

    def test_eof_before_marker_and_expect(self) -> None:
        with Session(
            [sys.executable, "-u", "-c", "print('short_output')"], timeout_ms=4000
        ) as p:
            with self.assertRaises(KProcEOFError):
                p.read_until("MISSING_MARKER>", timeout_ms=2000)

        with Session(
            [sys.executable, "-u", "-c", "print('only_this')"], timeout_ms=4000
        ) as p:
            with self.assertRaises(KProcEOFError):
                p.expect(r"NEVER_MATCHES", timeout_ms=2000)

    def test_nonzero_exit_code(self) -> None:
        res = run([sys.executable, "-u", "-c", "import sys; sys.exit(42)"], timeout_ms=4000)
        self.assertFalse(res.ok)
        self.assertEqual(res.exit_code, 42)

    def test_heavy_concurrent_stdout_and_stderr_no_deadlock(self) -> None:
        """Write 400 lines to stdout and 400 lines to stderr simultaneously (no pipe deadlock)."""
        script = (
            "import sys\n"
            "for i in range(400):\n"
            "    sys.stdout.write(f'OUT_{i}\\n')\n"
            "    sys.stderr.write(f'ERR_{i}\\n')\n"
            "sys.stdout.flush(); sys.stderr.flush()\n"
        )
        res = run([sys.executable, "-u", "-c", script], timeout_ms=6000)
        self.assertTrue(res.ok)
        self.assertIn("OUT_0", res.stdout)
        self.assertIn("OUT_399", res.stdout)
        self.assertIn("ERR_0", res.stderr)
        self.assertIn("ERR_399", res.stderr)

    def test_invalid_command_raises_spawn_error(self) -> None:
        with self.assertRaises(KProcSpawnError):
            Session(["definitely_nonexistent_binary_xyz_98765"])

    def test_context_manager_kills_hung_child_on_exception(self) -> None:
        holder: list[Session] = []
        with self.assertRaises(RuntimeError):
            with Session([sys.executable, "-u", "-c", "import time; time.sleep(10)"]) as p:
                holder.append(p)
                self.assertTrue(p.is_alive())
                raise RuntimeError("boom")
        self.assertFalse(holder[0].is_alive())

    def test_transcript_callbacks_and_ansi_stripping(self) -> None:
        seen: list[str] = []
        with Session(
            [sys.executable, "-u", "-i"],
            timeout_ms=4000,
            strip_ansi=True,
            on_output=seen.append,
        ) as p:
            p.write_line("print('\\x1b[32mGREEN_OK\\x1b[0m')")
            line = p.read_line(timeout_ms=3000)
            self.assertEqual(line, "GREEN_OK")
            self.assertIn("GREEN_OK", p.transcript)
            self.assertTrue(any("GREEN_OK" in s for s in seen))
            p.close_stdin()
            p.join()

    def test_strip_ansi_helper(self) -> None:
        self.assertEqual(strip_ansi("\x1b[1;31mError\x1b[0m: ok"), "Error: ok")

    def test_one_shot_run(self) -> None:
        res = run([sys.executable, "-u", "-i"], stdin_text="print(7 * 6)\n", timeout_ms=4000)
        self.assertTrue(res.ok)
        self.assertEqual(res.exit_code, 0)
        self.assertIn("42", res.stdout)


class TestKProcAsync(unittest.TestCase):
    def test_async_session_concurrent_and_timeout(self) -> None:
        async def worker(val: int) -> int:
            async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
                await p.write_line(f"print({val} * 10)")
                line = await p.read_line(timeout_ms=3000)
                await p.close_stdin()
                await p.join()
                return int(line.strip())

        async def timeout_worker() -> bool:
            async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
                try:
                    await p.read_line(timeout_ms=120)
                    return False
                except KProcTimeoutError:
                    return True

        async def run_all():
            r1, r2, timed_out = await asyncio.gather(worker(3), worker(7), timeout_worker())
            return r1, r2, timed_out

        r1, r2, timed_out = asyncio.run(run_all())
        self.assertEqual((r1, r2), (30, 70))
        self.assertTrue(timed_out)


if __name__ == "__main__":
    unittest.main()
