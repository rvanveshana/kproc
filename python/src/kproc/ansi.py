"""ANSI escape sequence stripping utilities (CSI, OSC, DCS/APC, and streaming)."""

from __future__ import annotations

import re

# Complete ANSI/ECMA-48 escape sequence matcher:
# - OSC: ESC ] ... (BEL | ST)  (window titles, OSC 8 hyperlinks, shell integration)
# - CSI: ESC [ params intermediates final  (SGR colors, cursor movement, erase)
# - DCS / SOS / PM / APC: ESC (P|X|^|_) ... ST
# - nF sequences: ESC intermediate+ final (e.g. ESC ( B charset select)
# - 2-byte Fe/Fp/Fs sequences: ESC <single byte excluding [, ], P, X, ^, _>
_ANSI_RE = re.compile(
    r"\x1b\][\s\S]*?(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9;?]*[ -/]*[@-~]"
    r"|\x1b[PX^_][\s\S]*?\x1b\\"
    r"|\x1b[ -/]+[@-~]"
    r"|\x1b[@-OQ-WYZ\\]"
)

# Trailing incomplete escape prefix at the end of a streamed chunk.
_INCOMPLETE_ANSI_RE = re.compile(
    r"(?:"
    r"\x1b$"
    r"|\x1b\[[0-9;?]*[ -/]*$"
    r"|\x1b\][\s\S]*$"
    r"|\x1b[PX^_][\s\S]*$"
    r"|\x1b[ -/]+$"
    r")"
)

_MAX_PENDING_BYTES = 4096


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI, OSC, DCS/APC, and 2-byte escape sequences from text."""
    if "\x1b" not in text:
        return text
    return _ANSI_RE.sub("", text)


class AnsiStripper:
    """Incremental ANSI escape stripper safe across arbitrary read chunk boundaries."""

    def __init__(self) -> None:
        self._pending: str = ""

    def feed(self, chunk: str, *, final: bool = False) -> str:
        """Strip complete escape sequences and buffer any trailing partial escape."""
        if not chunk and not self._pending:
            return ""
        data = self._pending + chunk
        self._pending = ""

        cleaned = strip_ansi(data)
        if final or "\x1b" not in cleaned:
            return cleaned

        m = _INCOMPLETE_ANSI_RE.search(cleaned)
        if m is None:
            return cleaned

        tail = cleaned[m.start() :]
        if len(tail) > _MAX_PENDING_BYTES:
            # Guard against malformed unterminated OSC/DCS sequences growing unbounded.
            return cleaned

        self._pending = tail
        return cleaned[: m.start()]

    def reset(self) -> None:
        """Clear any buffered partial escape sequence."""
        self._pending = ""
