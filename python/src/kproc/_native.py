"""Zero-dependency ``ctypes`` bindings to the KiranaLang-compiled ``kproc`` shared library.

This internal module handles:

1. **Shared library discovery** (:func:`_resolve_library_path`):
   Searches ``KPROC_LIB`` / ``KPROC_LIB_PATH`` environment overrides first,
   then platform-specific binaries inside ``kproc/bin/`` and ``kproc/_bin/``,
   and finally falls back to ``ctypes.util.find_library("kproc")``.
2. **Exact-argv encoding** (:func:`encode_argv`):
   Serializes command inputs using the ``\\x1f``-prefixed ASCII Unit Separator
   protocol expected by ``aot_proc_rt.zig``, preserving spaces, quotes, and
   empty arguments verbatim.
3. **C-ABI memory safety** (:class:`_NativeKProc`):
   Declares every string-returning C export with ``restype = ctypes.c_void_p``,
   copies bytes via ``ctypes.string_at``, and unconditionally frees the native
   length-prefixed buffer via ``kirana_free_str(ptr)`` in a ``try/finally`` block.

Status constants exported by ``kirana_proc_last_status(handle)``:
    - ``STATUS_OK = 0``: Read succeeded (includes genuine empty lines).
    - ``STATUS_TIMEOUT = 1``: Millisecond deadline elapsed before data matched.
    - ``STATUS_EOF = 2``: Pipe reached end-of-stream.
    - ``STATUS_ERROR = -1``: Invalid or closed native handle.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import shlex
from pathlib import Path
from typing import Optional, Sequence, Tuple, Union

from .exceptions import KProcError

# Exact status codes exported by `kirana_proc_last_status(handle)` in `aot_proc_rt.zig`.
STATUS_OK = 0
STATUS_TIMEOUT = 1
STATUS_EOF = 2
STATUS_ERROR = -1

_UNIT_SEP = "\x1f"
_LIB_INSTANCE: Optional["_NativeKProc"] = None


def _candidate_library_names() -> list[str]:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x86_64"
    elif machine in ("arm64", "aarch64"):
        arch = "aarch64"
    else:
        arch = machine

    if system == "windows":
        return [f"kproc-windows-{arch}.dll", "kproc.dll"]
    if system == "darwin":
        return [f"libkproc-macos-{arch}.dylib", "libkproc.dylib"]
    return [f"libkproc-linux-{arch}.so", "libkproc.so"]


def _resolve_library_path() -> Path:
    for env_name in ("KPROC_LIB", "KPROC_LIB_PATH"):
        override = os.environ.get(env_name)
        if override:
            p = Path(override)
            if p.is_file():
                return p
            raise KProcError(f"{env_name} does not exist: {p}")

    pkg_dir = Path(__file__).resolve().parent
    names = _candidate_library_names()
    checked: list[str] = []
    for subdir in ("bin", "_bin"):
        bin_dir = pkg_dir / subdir
        for name in names:
            candidate = bin_dir / name
            checked.append(str(candidate))
            if candidate.is_file():
                return candidate

    found = ctypes.util.find_library("kproc")
    if found:
        return Path(found)

    raise KProcError(
        f"Native kproc library not found (checked: {', '.join(checked)}). "
        "Build it with scripts/build_native.ps1 (Windows) or scripts/build_native.sh (Linux/macOS), "
        "or set the KPROC_LIB environment variable."
    )


def encode_argv(command: Union[str, os.PathLike[str], Sequence[Union[str, os.PathLike[str]]]]) -> str:
    """Encode a command string, path, or argv sequence into the ``\\x1f``-prefixed protocol.

    Always prefixes the encoded payload with ASCII Unit Separator (``\\x1f``)
    so the native KiranaLang runtime splits arguments strictly on ``\\x1f``
    rather than whitespace. This guarantees that even a single-element command
    containing spaces (such as ``["C:\\\\Program Files\\\\tool.exe"]``), empty
    string arguments, or embedded quotes survive intact without shell parsing.

    String inputs are split with ``shlex.split(command, posix=(os.name != "nt"))``
    (stripping outer quotes on Windows). Passing an explicit sequence of
    arguments is recommended whenever arguments contain paths or special syntax.

    Args:
        command: Executable path, shell-style command string, or sequence of
            ``str`` / ``os.PathLike[str]`` arguments.

    Returns:
        A string of the form ``"\\x1f" + "\\x1f".join(parts)`` ready to pass to
        ``kproc_start``.

    Raises:
        ValueError: If ``command`` is empty/whitespace-only, or if any argument
            contains an embedded NUL byte (``\\x00``) or unit separator
            (``\\x1f``).

    Examples:
        Encode a single executable path containing spaces::

            >>> encode_argv(["C:\\\\Program Files\\\\My Tool\\\\tool.exe"])
            '\\x1fC:\\\\Program Files\\\\My Tool\\\\tool.exe'

        Preserve empty arguments and embedded quotes::

            >>> encode_argv(["prog", "", 'say "hi"'])
            '\\x1fprog\\x1f\\x1fsay "hi"'

        Reject embedded NUL bytes or unit separators::

            >>> encode_argv(["python", "bad\\x00arg"])
            Traceback (most recent call last):
                ...
            ValueError: command argument 1 contains an embedded NUL (\\x00) byte
    """
    if isinstance(command, os.PathLike):
        parts = [os.fspath(command)]
    elif isinstance(command, str):
        if not command.strip():
            raise ValueError("command must be non-empty")
        raw_parts = shlex.split(command, posix=(os.name != "nt"))
        if os.name == "nt":
            parts = [
                p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p
                for p in raw_parts
            ]
        else:
            parts = raw_parts
    else:
        parts = [os.fspath(p) if isinstance(p, os.PathLike) else str(p) for p in command]

    if not parts:
        raise ValueError("command must be non-empty")

    for idx, part in enumerate(parts):
        if "\x00" in part:
            raise ValueError(f"command argument {idx} contains an embedded NUL (\\x00) byte")
        if _UNIT_SEP in part:
            raise ValueError(
                f"command argument {idx} contains an embedded unit separator (\\x1f) character"
            )

    return _UNIT_SEP + _UNIT_SEP.join(parts)


class _NativeKProc:
    """Thin ``ctypes.CDLL`` facade over the compiled KiranaLang ``kproc`` library.

    Configures exact C-ABI ``argtypes`` and ``restype`` declarations for all
    twelve ``kproc_*`` functions plus ``kirana_free_str`` and
    ``kirana_proc_last_status``.

    Args:
        lib_path: Filesystem path to the compiled ``.dll``, ``.so``, or ``.dylib``.

    Raises:
        KProcError: If the loaded shared library does not export
            ``kirana_proc_last_status``.
        OSError: If ``ctypes.CDLL`` cannot load the binary (e.g. architecture
            mismatch or missing system dependency).
    """

    def __init__(self, lib_path: Path) -> None:
        self.lib_path = lib_path
        lib = ctypes.CDLL(str(lib_path))

        lib.kproc_start.argtypes = [ctypes.c_char_p]
        lib.kproc_start.restype = ctypes.c_int64

        lib.kproc_write.argtypes = [ctypes.c_int64, ctypes.c_char_p]
        lib.kproc_write.restype = ctypes.c_int64

        lib.kproc_write_line.argtypes = [ctypes.c_int64, ctypes.c_char_p]
        lib.kproc_write_line.restype = ctypes.c_int64

        lib.kproc_read_line.argtypes = [ctypes.c_int64, ctypes.c_int64]
        lib.kproc_read_line.restype = ctypes.c_void_p

        lib.kproc_read_available.argtypes = [ctypes.c_int64, ctypes.c_int64]
        lib.kproc_read_available.restype = ctypes.c_void_p

        lib.kproc_read_until.argtypes = [ctypes.c_int64, ctypes.c_char_p, ctypes.c_int64]
        lib.kproc_read_until.restype = ctypes.c_void_p

        lib.kproc_read_err_line.argtypes = [ctypes.c_int64, ctypes.c_int64]
        lib.kproc_read_err_line.restype = ctypes.c_void_p

        lib.kproc_read_err_available.argtypes = [ctypes.c_int64, ctypes.c_int64]
        lib.kproc_read_err_available.restype = ctypes.c_void_p

        lib.kproc_is_alive.argtypes = [ctypes.c_int64]
        lib.kproc_is_alive.restype = ctypes.c_bool

        lib.kproc_close_stdin.argtypes = [ctypes.c_int64]
        lib.kproc_close_stdin.restype = ctypes.c_int64

        lib.kproc_kill.argtypes = [ctypes.c_int64]
        lib.kproc_kill.restype = ctypes.c_int64

        lib.kproc_join.argtypes = [ctypes.c_int64]
        lib.kproc_join.restype = ctypes.c_int64

        lib.kirana_free_str.argtypes = [ctypes.c_void_p]
        lib.kirana_free_str.restype = None

        if not hasattr(lib, "kirana_proc_last_status"):
            raise KProcError(
                f"Native library {lib_path} does not export 'kirana_proc_last_status'. "
                "Please rebuild it with the latest KiranaLang compiler."
            )
        lib.kirana_proc_last_status.argtypes = [ctypes.c_int64]
        lib.kirana_proc_last_status.restype = ctypes.c_int64

        self._lib = lib

    def _take_bytes(self, ptr: Optional[int]) -> bytes:
        if not ptr:
            return b""
        try:
            return ctypes.string_at(ptr)
        finally:
            self._lib.kirana_free_str(ptr)

    def last_status(self, handle: int) -> int:
        """Return the last native read status recorded for ``handle``.

        Args:
            handle: Native process handle returned by :meth:`start`.

        Returns:
            ``STATUS_OK`` (``0``), ``STATUS_TIMEOUT`` (``1``), ``STATUS_EOF``
            (``2``), or ``STATUS_ERROR`` (``-1``).
        """
        return int(self._lib.kirana_proc_last_status(handle))

    def start(self, cmd: str) -> int:
        """Spawn a child process from an encoded command string and return its handle."""
        return int(self._lib.kproc_start(cmd.encode("utf-8")))

    def write(self, handle: int, text: str) -> int:
        """Write UTF-8 ``text`` to child ``stdin`` and flush; returns ``0`` or ``-1``."""
        return int(self._lib.kproc_write(handle, text.encode("utf-8")))

    def write_line(self, handle: int, line: str) -> int:
        """Write UTF-8 ``line`` + ``\\n`` to child ``stdin`` and flush; returns ``0`` or ``-1``."""
        return int(self._lib.kproc_write_line(handle, line.encode("utf-8")))

    def read_line_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        """Read one raw ``stdout`` line (CR/LF stripped) and return ``(raw_bytes, status)``."""
        raw = self._take_bytes(self._lib.kproc_read_line(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_available_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        """Read available raw ``stdout`` bytes within ``timeout_ms`` and return ``(raw_bytes, status)``."""
        raw = self._take_bytes(self._lib.kproc_read_available(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_until_bytes(self, handle: int, marker: bytes, timeout_ms: int) -> Tuple[bytes, int]:
        """Read raw ``stdout`` bytes until ``marker`` matches and return ``(raw_bytes, status)``."""
        raw = self._take_bytes(self._lib.kproc_read_until(handle, marker, timeout_ms))
        return raw, self.last_status(handle)

    def read_err_line_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        """Read one raw ``stderr`` line (CR/LF stripped) and return ``(raw_bytes, status)``."""
        raw = self._take_bytes(self._lib.kproc_read_err_line(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_err_available_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        """Read available raw ``stderr`` bytes within ``timeout_ms`` and return ``(raw_bytes, status)``."""
        raw = self._take_bytes(self._lib.kproc_read_err_available(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_line(self, handle: int, timeout_ms: int) -> str:
        """Read and UTF-8 decode one ``stdout`` line (replacement on invalid bytes)."""
        raw, _ = self.read_line_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_available(self, handle: int, timeout_ms: int) -> str:
        """Read and UTF-8 decode available ``stdout`` bytes (replacement on invalid bytes)."""
        raw, _ = self.read_available_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_until(self, handle: int, marker: str, timeout_ms: int) -> str:
        """Read and UTF-8 decode ``stdout`` up to and including ``marker``."""
        raw, _ = self.read_until_bytes(handle, marker.encode("utf-8"), timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_err_line(self, handle: int, timeout_ms: int) -> str:
        """Read and UTF-8 decode one ``stderr`` line (replacement on invalid bytes)."""
        raw, _ = self.read_err_line_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_err_available(self, handle: int, timeout_ms: int) -> str:
        """Read and UTF-8 decode available ``stderr`` bytes (replacement on invalid bytes)."""
        raw, _ = self.read_err_available_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def is_alive(self, handle: int) -> bool:
        """Return ``True`` if the native child process is still active."""
        return bool(self._lib.kproc_is_alive(handle))

    def close_stdin(self, handle: int) -> int:
        """Close the child ``stdin`` pipe without terminating the child."""
        return int(self._lib.kproc_close_stdin(handle))

    def kill(self, handle: int) -> int:
        """Terminate the child process tree and release ``handle``."""
        return int(self._lib.kproc_kill(handle))

    def join(self, handle: int) -> int:
        """Close ``stdin``, wait for child exit, release ``handle``, and return exit code."""
        return int(self._lib.kproc_join(handle))


def get_native() -> _NativeKProc:
    """Return the process-wide cached :class:`_NativeKProc` singleton.

    Resolves and loads the native ``kproc`` shared library on first call.

    Returns:
        The initialized :class:`_NativeKProc` bridge instance.

    Raises:
        KProcError: If the shared library cannot be found, if ``KPROC_LIB`` /
            ``KPROC_LIB_PATH`` points to a missing file, or if the library does
            not export ``kirana_proc_last_status``.

    Examples:
        Inspect which native binary ``kproc`` loaded::

            from kproc._native import get_native

            native = get_native()
            print(native.lib_path)
    """
    global _LIB_INSTANCE
    if _LIB_INSTANCE is None:
        _LIB_INSTANCE = _NativeKProc(_resolve_library_path())
    return _LIB_INSTANCE
