"""Zero-dependency ctypes bindings to the KiranaLang-compiled kproc native library."""

from __future__ import annotations

import ctypes
import os
import platform
from pathlib import Path
from typing import Optional

from .exceptions import KProcError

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
    override = os.environ.get("KPROC_LIB_PATH")
    if override:
        p = Path(override)
        if p.is_file():
            return p
        raise KProcError(f"KPROC_LIB_PATH does not exist: {p}")

    bin_dir = Path(__file__).resolve().parent / "bin"
    for name in _candidate_library_names():
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate

    checked = ", ".join(str(bin_dir / n) for n in _candidate_library_names())
    raise KProcError(
        f"Native kproc library not found (checked: {checked}). "
        "Run scripts/build_native.ps1 or set KPROC_LIB_PATH."
    )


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

        self._lib = lib

    def _take_str(self, ptr: Optional[int]) -> str:
        if not ptr:
            return ""
        try:
            return ctypes.string_at(ptr).decode("utf-8", errors="replace")
        finally:
            self._lib.kirana_free_str(ptr)

    def start(self, cmd: str) -> int:
        return int(self._lib.kproc_start(cmd.encode("utf-8")))

    def write(self, handle: int, text: str) -> int:
        return int(self._lib.kproc_write(handle, text.encode("utf-8")))

    def write_line(self, handle: int, line: str) -> int:
        return int(self._lib.kproc_write_line(handle, line.encode("utf-8")))

    def read_line(self, handle: int, timeout_ms: int) -> str:
        return self._take_str(self._lib.kproc_read_line(handle, timeout_ms))

    def read_available(self, handle: int, timeout_ms: int) -> str:
        return self._take_str(self._lib.kproc_read_available(handle, timeout_ms))

    def read_until(self, handle: int, marker: str, timeout_ms: int) -> str:
        return self._take_str(
            self._lib.kproc_read_until(handle, marker.encode("utf-8"), timeout_ms)
        )

    def read_err_line(self, handle: int, timeout_ms: int) -> str:
        return self._take_str(self._lib.kproc_read_err_line(handle, timeout_ms))

    def read_err_available(self, handle: int, timeout_ms: int) -> str:
        return self._take_str(self._lib.kproc_read_err_available(handle, timeout_ms))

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
