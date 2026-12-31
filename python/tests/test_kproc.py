"""Comprehensive unit, blocking-timeout, C-ABI safety, UTF-8/ANSI, concurrency, and GC test suite for kproc."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

from kproc import (
    STATUS_EOF,
    STATUS_OK,
    STATUS_TIMEOUT,
    AnsiStripper,
    AsyncSession,
    KProcClosedError,
    KProcEOFError,
    KProcSpawnError,
    KProcTimeoutError,
    Session,
    run,
    strip_ansi,
)
from kproc._native import encode_argv


class TestArgvAndAnsiUnit(unittest.TestCase):
    def test_encode_argv_unit_separator_and_validation(self) -> None:
        encoded = encode_argv(["C:\\Program Files\\My Tool\\tool.exe"])
        self.assertEqual(encoded, "\x1fC:\\Program Files\\My Tool\\tool.exe")

        encoded_multi = encode_argv(["prog", "", "hello world", 'a"b'])
        self.assertEqual(encoded_multi, '\x1fprog\x1f\x1fhello world\x1fa"b')

        with self.assertRaises(ValueError):
            encode_argv("")
        with self.assertRaises(ValueError):
            encode_argv([])
        with self.assertRaises(ValueError):
            encode_argv(["python", "bad\x00arg"])
        with self.assertRaises(ValueError):
            encode_argv(["python", "bad\x1farg"])

    def test_strip_ansi_csi_and_osc(self) -> None:
        self.assertEqual(strip_ansi("\x1b[1;31mError\x1b[0m: ok"), "Error: ok")
        self.assertEqual(strip_ansi("\x1b]0;Window Title\x07ready"), "ready")
        self.assertEqual(
            strip_ansi("\x1b]8;;https://example.com\x1b\\click\x1b]8;;\x1b\\!"),
            "click!",
        )
        self.assertEqual(strip_ansi("\x1b(Bplain\x1b[?25h"), "plain")

    def test_ansi_stripper_split_across_chunks(self) -> None:
        stripper = AnsiStripper()
        chunks = [
            "Hello \x1b[3",
            "2mWorld\x1b]0;My ",
            "Title\x07!\x1b]8;;https://x",
            ".dev\x1b\\Link\x1b]8;;\x1b",
            "\\ Done",
        ]
        out = "".join(stripper.feed(c) for c in chunks) + stripper.feed("", final=True)
        self.assertEqual(out, "Hello World!Link Done")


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

            p.write_line("print('ver=3.14')")
            m_alias = p.expect_regex(r"ver=([0-9.]+)", timeout_ms=3000)
            self.assertEqual(m_alias.group(1), "3.14")

            p.write_line("print('DONE_NOW')")
            idx, m2 = p.expect_any([r"ERROR_\d+", r"DONE_(\w+)"], timeout_ms=3000)
            self.assertEqual(idx, 1)
            self.assertEqual(m2.group(1), "NOW")

            p.close_stdin()
            self.assertEqual(p.join(), 0)

    def test_stderr_streaming_and_eof(self) -> None:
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
            with self.assertRaises(KProcEOFError):
                p.read_err_line(timeout_ms=2000)
            self.assertEqual(p.last_status, STATUS_EOF)
            self.assertEqual(p.join(), 0)

    def test_timeout_vs_eof_and_blank_line_distinction(self) -> None:
        """Native status distinguishes empty line (OK) vs EOF vs Timeout deterministically."""
        script = "import sys; sys.stdout.write('first\\n\\nthird\\n'); sys.stdout.flush()"
        with Session([sys.executable, "-u", "-c", script], timeout_ms=4000) as p:
            self.assertEqual(p.read_line(timeout_ms=2000), "first")
            self.assertEqual(p.last_status, STATUS_OK)

            # Empty line must return "" cleanly, NOT raise KProcEOFError!
            self.assertEqual(p.read_line(timeout_ms=2000), "")
            self.assertEqual(p.last_status, STATUS_OK)

            self.assertEqual(p.read_line(timeout_ms=2000), "third")
            self.assertEqual(p.last_status, STATUS_OK)

            # Subsequent read must hit deterministic EOF.
            with self.assertRaises(KProcEOFError):
                p.read_line(timeout_ms=2000)
            self.assertEqual(p.last_status, STATUS_EOF)
            self.assertEqual(p.join(), 0)

    def test_blocking_read_line_timeout_and_recovery(self) -> None:
        """Child blocks without output, read_line times out promptly, then succeeds when data arrives."""
        with Session([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
            t0 = time.monotonic()
            with self.assertRaises(KProcTimeoutError):
                p.read_line(timeout_ms=150)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertEqual(p.last_status, STATUS_TIMEOUT)
            self.assertGreaterEqual(elapsed_ms, 100.0)
            self.assertLess(elapsed_ms, 1500.0)

            # Session must still be alive and responsive after timeout.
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

    def test_single_arg_executable_path_with_spaces(self) -> None:
        """1-element argv containing spaces in the executable path must not be whitespace-split."""
        with tempfile.TemporaryDirectory(prefix="kproc dir with spaces ") as tmp:
            if os.name == "nt":
                src_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "hostname.exe"
                if not src_exe.is_file():
                    self.skipTest("hostname.exe not found in System32")
                target = Path(tmp) / "my host tool.exe"
                shutil.copy2(src_exe, target)
                res = run([str(target)], timeout_ms=4000)
                self.assertTrue(res.ok)
                self.assertTrue(len(res.stdout.strip()) > 0)
            else:
                target = Path(tmp) / "my tool script"
                target.write_text("#!/bin/sh\necho SPACE_PATH_OK\n", encoding="utf-8")
                target.chmod(target.stat().st_mode | stat.S_IEXEC)
                res = run([str(target)], timeout_ms=4000)
                self.assertTrue(res.ok)
                self.assertEqual(res.stdout.strip(), "SPACE_PATH_OK")

    def test_embedded_quotes_and_special_chars_in_argv(self) -> None:
        """Special characters, quotes, backslashes, and empty args survive argv round-trip."""
        expected = [
            "hello world",
            'say "quoted"',
            "single 'quote'",
            r"C:\path\with\backslashes",
            "",
            "semi;colon|pipe&amp$var%ENV%",
        ]
        script = "import sys, json; print(json.dumps(sys.argv[1:]))"
        res = run([sys.executable, "-u", "-c", script, *expected], timeout_ms=4000)
        self.assertTrue(res.ok, msg=res.stderr)
        self.assertEqual(json.loads(res.stdout.strip()), expected)

    def test_large_stdout_and_stderr_over_128kb_no_truncation(self) -> None:
        """Drain >256KB stdout and >128KB stderr completely without deadlock or truncation."""
        script = (
            "import sys\n"
            "for i in range(4096):\n"
            "    sys.stdout.write(f'OUT_{i:04d}_' + 'A' * 54 + '\\n')\n"
            "    if i % 2 == 0:\n"
            "        sys.stderr.write(f'ERR_{i:04d}_' + 'B' * 54 + '\\n')\n"
            "sys.stdout.flush(); sys.stderr.flush()\n"
        )
        res = run([sys.executable, "-u", "-c", script], timeout_ms=10000)
        self.assertTrue(res.ok)
        out_lines = res.stdout.splitlines()
        err_lines = res.stderr.splitlines()
        self.assertEqual(len(out_lines), 4096)
        self.assertEqual(len(err_lines), 2048)
        self.assertGreaterEqual(len(res.stdout), 256 * 1024)
        self.assertGreaterEqual(len(res.stderr), 128 * 1024)
        self.assertTrue(out_lines[0].startswith("OUT_0000_"))
        self.assertTrue(out_lines[-1].startswith("OUT_4095_"))
        self.assertTrue(err_lines[0].startswith("ERR_0000_"))
        self.assertTrue(err_lines[-1].startswith("ERR_4094_"))

    def test_utf8_kannada_and_split_multibyte_chunks(self) -> None:
        """Multi-byte UTF-8 (Kannada/emoji) split across pipe writes decodes without mojibake."""
        # 'ಕನ್ನಡ' = 3 bytes per char; intentionally split the first character across two writes.
        script = (
            "import sys, time\n"
            "data = 'ಕನ್ನಡ_🚀_OK\\n'.encode('utf-8')\n"
            "sys.stdout.buffer.write(data[:2])\n"
            "sys.stdout.buffer.flush()\n"
            "time.sleep(0.06)\n"
            "sys.stdout.buffer.write(data[2:])\n"
            "sys.stdout.buffer.flush()\n"
        )
        with Session([sys.executable, "-u", "-c", script], timeout_ms=4000) as p:
            chunks: list[str] = []
            while True:
                chunk = p.read_available(timeout_ms=1500)
                if chunk:
                    chunks.append(chunk)
                if p.last_status == STATUS_EOF:
                    break
            combined = "".join(chunks).strip()
            self.assertEqual(combined, "ಕನ್ನಡ_🚀_OK")
            self.assertNotIn("\ufffd", combined)
            self.assertEqual(p.join(), 0)

    def test_split_ansi_csi_and_osc_in_live_session(self) -> None:
        """CSI and OSC escape sequences split across reads are stripped cleanly."""
        script = (
            "import sys, time\n"
            "sys.stdout.write('\\x1b[3')\n"
            "sys.stdout.flush()\n"
            "time.sleep(0.04)\n"
            "sys.stdout.write('2mOK_\\x1b]0;Win')\n"
            "sys.stdout.flush()\n"
            "time.sleep(0.04)\n"
            "sys.stdout.write('Title\\x07DONE\\x1b[0m\\n')\n"
            "sys.stdout.flush()\n"
        )
        with Session([sys.executable, "-u", "-c", script], timeout_ms=4000, strip_ansi=True) as p:
            out = p.read_until("DONE", timeout_ms=3000)
            self.assertEqual(out, "OK_DONE")
            self.assertEqual(p.join(), 0)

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

    def test_weakref_finalize_and_idempotent_close(self) -> None:
        # 1. Double close / kill / join idempotency
        p = Session([sys.executable, "-u", "-c", "print('hi')"], timeout_ms=4000)
        self.assertEqual(p.read_line(), "hi")
        self.assertEqual(p.join(), 0)
        self.assertEqual(p.join(), 0)
        p.close()
        p.close()
        p.kill()

        # 2. GC finalizer kills leaked session and closes native handle
        leaked = Session(
            [sys.executable, "-u", "-c", "import time; print('STARTED'); time.sleep(30)"],
            timeout_ms=4000,
        )
        self.assertEqual(leaked.read_line(), "STARTED")
        state = leaked._state
        self.assertFalse(state.closed)
        del leaked
        gc.collect()
        self.assertTrue(state.closed)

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

    def test_one_shot_run_and_session_parity(self) -> None:
        script = (
            "import sys\n"
            "data = sys.stdin.read().strip()\n"
            "sys.stdout.write(f'\\x1b[32mECHO:{data}\\x1b[0m\\n')\n"
            "sys.stderr.write('WARN:parity\\n')\n"
            "sys.exit(3)\n"
        )
        cmd = [sys.executable, "-u", "-c", script]
        res = run(cmd, stdin_text="hello_parity\n", timeout_ms=4000, strip_ansi=True)
        self.assertEqual(res.exit_code, 3)
        self.assertFalse(res.ok)
        self.assertEqual(res.stdout.strip(), "ECHO:hello_parity")
        self.assertEqual(res.stderr.strip(), "WARN:parity")

        with Session(cmd, timeout_ms=4000, strip_ansi=True) as p:
            p.write("hello_parity\n")
            p.close_stdin()
            out_line = p.read_line(timeout_ms=3000)
            err_line = p.read_err_line(timeout_ms=3000)
            code = p.join()
        self.assertEqual(code, res.exit_code)
        self.assertEqual(out_line, res.stdout.strip())
        self.assertEqual(err_line, res.stderr.strip())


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
            return await asyncio.gather(worker(3), worker(7), timeout_worker())

        r1, r2, timed_out = asyncio.run(run_all())
        self.assertEqual((r1, r2), (30, 70))
        self.assertTrue(timed_out)

    def test_async_session_lock_protected_shared_session(self) -> None:
        """Concurrent reads on one AsyncSession serialize cleanly while writes proceed concurrently."""
        async def scenario() -> tuple[list[str], str]:
            async with AsyncSession([sys.executable, "-u", "-i"], timeout_ms=4000) as p:
                # Start two concurrent read_line tasks on the same session while a writer sends 2 lines.
                async def delayed_writer() -> None:
                    await asyncio.sleep(0.05)
                    await p.write_line("print('LINE_A')")
                    await p.write_line("print('LINE_B')")

                r_a, r_b, _ = await asyncio.gather(
                    p.read_line(timeout_ms=3000),
                    p.read_line(timeout_ms=3000),
                    delayed_writer(),
                )

                # Concurrently await expect() while another coroutine triggers the expected output.
                async def trigger_expect() -> None:
                    await asyncio.sleep(0.05)
                    await p.write_line("print('TOKEN=9876')")

                match, _ = await asyncio.gather(
                    p.expect(r"TOKEN=(\d+)", timeout_ms=3000),
                    trigger_expect(),
                )

                await p.close_stdin()
                await p.join()
                await p.close()  # idempotent
                return [r_a, r_b], str(match.group(1))

        lines, token = asyncio.run(scenario())
        self.assertEqual(lines, ["LINE_A", "LINE_B"])
        self.assertEqual(token, "9876")


if __name__ == "__main__":
    unittest.main()
