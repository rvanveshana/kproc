"""Comprehensive unit and integration test suite for kproc."""

import asyncio
import sys
import unittest

from kproc import (
    AsyncSession,
    KProcClosedError,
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
            [sys.executable, "-u", "-c", "import sys; sys.stderr.write('ERR_LINE_1\\nERR_LINE_2\\n'); sys.stderr.flush()"],
            timeout_ms=4000,
        ) as p:
            self.assertEqual(p.read_err_line(timeout_ms=3000), "ERR_LINE_1")
            self.assertEqual(p.read_err_line(timeout_ms=3000), "ERR_LINE_2")
            self.assertEqual(p.join(), 0)

    def test_timeout_raises_cleanly(self) -> None:
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            with self.assertRaises(KProcTimeoutError):
                p.read_until("NEVER_ARRIVES", timeout_ms=120)
            p.kill()
            with self.assertRaises(KProcClosedError):
                p.write_line("print(1)")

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
    def test_async_session_concurrent(self) -> None:
        async def worker(val: int) -> int:
            async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
                await p.write_line(f"print({val} * 10)")
                line = await p.read_line(timeout_ms=3000)
                await p.close_stdin()
                await p.join()
                return int(line.strip())

        async def run_both() -> list[int]:
            return await asyncio.gather(worker(3), worker(7))

        results = asyncio.run(run_both())
        self.assertEqual(results, [30, 70])


if __name__ == "__main__":
    unittest.main()
