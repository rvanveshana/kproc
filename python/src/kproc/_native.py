"""Zero-dependency ctypes bindings to the KiranaLang-compiled kproc native library."""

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
    """Encode a command string or argv sequence using the `\\x1f`-prefixed exact-argv protocol.

    Always prefixes the encoded string with ASCII Unit Separator (`\\x1f`) so even a
    1-argument executable path containing spaces (e.g. `["C:\\\\Program Files\\\\tool.exe"]`)
    is passed verbatim without whitespace splitting by the native runtime.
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
        """Return last read status for handle: 0=OK, 1=TIMEOUT, 2=EOF, -1=ERROR."""
        return int(self._lib.kirana_proc_last_status(handle))

    def start(self, cmd: str) -> int:
        return int(self._lib.kproc_start(cmd.encode("utf-8")))

    def write(self, handle: int, text: str) -> int:
        return int(self._lib.kproc_write(handle, text.encode("utf-8")))

    def write_line(self, handle: int, line: str) -> int:
        return int(self._lib.kproc_write_line(handle, line.encode("utf-8")))

    def read_line_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        raw = self._take_bytes(self._lib.kproc_read_line(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_available_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        raw = self._take_bytes(self._lib.kproc_read_available(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_until_bytes(self, handle: int, marker: bytes, timeout_ms: int) -> Tuple[bytes, int]:
        raw = self._take_bytes(self._lib.kproc_read_until(handle, marker, timeout_ms))
        return raw, self.last_status(handle)

    def read_err_line_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        raw = self._take_bytes(self._lib.kproc_read_err_line(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_err_available_bytes(self, handle: int, timeout_ms: int) -> Tuple[bytes, int]:
        raw = self._take_bytes(self._lib.kproc_read_err_available(handle, timeout_ms))
        return raw, self.last_status(handle)

    def read_line(self, handle: int, timeout_ms: int) -> str:
        raw, _ = self.read_line_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_available(self, handle: int, timeout_ms: int) -> str:
        raw, _ = self.read_available_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_until(self, handle: int, marker: str, timeout_ms: int) -> str:
        raw, _ = self.read_until_bytes(handle, marker.encode("utf-8"), timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_err_line(self, handle: int, timeout_ms: int) -> str:
        raw, _ = self.read_err_line_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def read_err_available(self, handle: int, timeout_ms: int) -> str:
        raw, _ = self.read_err_available_bytes(handle, timeout_ms)
        return raw.decode("utf-8", errors="replace")

    def is_alive(self, handle: int) -> bool:
        return bool(self._lib.kproc_is_alive(handle))

    def close_stdin(self, handle: int) -> int:
        return int(self._lib.kproc_close_stdin(handle))

    def kill(self, handle: int) -> int:
        return int(self._lib.kproc_kill(handle))

    def join(self, handle: int) -> int:
        return int(self._lib.kproc_join(handle))


def get_native() -> _NativeKProc:
    global _LIB_INSTANCE
    if _LIB_INSTANCE is None:
        _LIB_INSTANCE = _NativeKProc(_resolve_library_path())
    return _LIB_INSTANCE
