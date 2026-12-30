# kproc Use Cases & Advantages

## Key Advantages

1. **True Windows + Linux + macOS Parity**: Write one interactive automation script that works identically on Windows developer laptops, Linux Docker containers, and macOS CI runners—unlike `pexpect`.
2. **Zero External Dependencies**: Ships prebuilt native shared libraries inside the PyPI wheel (`pip install kproc`) and uses only Python's standard `ctypes`.
3. **Immune to Pipe Deadlocks & Hung Builds**: Separate `stdout`/`stderr` reader threads plus strict millisecond timeouts keep long-running agents and CI tests deterministic.
4. **Powered by KiranaLang Native AOT**: Demonstrates KiranaLang's ability to compile high-performance, embeddable C-ABI libraries directly consumable by the Python ecosystem.

## Ideal Use Cases

- **AI Coding Agents & Autonomous Tool Runners**: Safely execute interactive shells, test suites, git commands, and language REPLs with strict timeouts, ANSI stripping, and complete session transcripts.
- **Interactive CLI & Database Client Testing**: Automate prompts (`Password:`, `>>> `, `sqlite> `) using `read_until` and `expect_any`.
- **Parallel `asyncio` Build & Worker Orchestration**: Drive dozens of concurrent child processes inside one Python `asyncio` event loop via `AsyncSession`.
