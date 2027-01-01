"""ANSI/ECMA-48 escape sequence stripping utilities for static and streamed text.

Provides both :func:`strip_ansi` for one-shot cleaning of complete strings and
:class:`AnsiStripper` for incremental chunk-by-chunk stripping where escape
sequences may be split across arbitrary pipe read boundaries.

Supported sequence families:
    - **CSI** (``ESC [ ... final``): SGR colors/styles, cursor movement, erase.
    - **OSC** (``ESC ] ... BEL`` or ``ESC ] ... ESC \\``): window titles,
      OSC 8 hyperlinks, terminal shell-integration markers.
    - **DCS / SOS / PM / APC** (``ESC (P|X|^|_) ... ESC \\``): device control
      and application program strings.
    - **nF** (``ESC <intermediate>+ <final>``): character-set designations such
      as ``ESC ( B``.
    - **2-byte Fe/Fp/Fs** (``ESC <single byte>``): reset, keypad modes, etc.
"""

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
    """Remove ANSI CSI, OSC, DCS/APC, nF, and 2-byte escape sequences from ``text``.

    Performs a fast-path check for ``\\x1b`` so plain strings without escape
    codes are returned immediately without invoking the regular expression engine.

    Args:
        text: Input string that may contain ANSI/ECMA-48 terminal escapes.

    Returns:
        A copy of ``text`` with all complete ANSI escape sequences removed, or
        the original string unchanged when no ``\\x1b`` byte is present.

    Note:
        This function is stateless and only removes *complete* escape sequences
        present inside ``text``. When reading incrementally from a stream or
        pipe where an escape sequence may be split across two chunks, use
        :class:`AnsiStripper` (or pass ``strip_ansi=True`` to :class:`Session`).

    Examples:
        Strip SGR color and style codes::

            >>> strip_ansi("\\x1b[1;31mError\\x1b[0m: connection refused")
            'Error: connection refused'

        Strip OSC window titles and OSC 8 terminal hyperlinks::

            >>> strip_ansi("\\x1b]0;Build\\x07\\x1b]8;;https://example.com\\x1b\\\\docs\\x1b]8;;\\x1b\\\\")
            'docs'

        Plain text without escapes passes through untouched::

            >>> strip_ansi("status=OK 200")
            'status=OK 200'
    """
    if "\x1b" not in text:
        return text
    return _ANSI_RE.sub("", text)


class AnsiStripper:
    """Incremental ANSI escape stripper safe across arbitrary read chunk boundaries.

    Maintains a small internal pending buffer for trailing incomplete escape
    prefixes (such as ``\\x1b[3`` at the end of one read followed by ``2m`` at
    the start of the next). Used internally by :class:`kproc.Session` when
    ``strip_ansi=True`` is enabled.

    Note:
        To guard against malformed, unterminated OSC or DCS payloads growing
        without bound, any pending tail exceeding ``4096`` characters is flushed
        verbatim rather than buffered indefinitely.

    Examples:
        Reassemble and strip CSI and OSC sequences split across chunks::

            >>> stripper = AnsiStripper()
            >>> chunks = ["Hello \\x1b[3", "2mWorld\\x1b]0;Title", "\\x07!\\x1b[0m"]
            >>> out = "".join(stripper.feed(c) for c in chunks) + stripper.feed("", final=True)
            >>> out
            'Hello World!'

        Reuse an instance for a new stream after calling ``reset()``::

            >>> stripper = AnsiStripper()
            >>> stripper.feed("partial \\x1b[3")
            'partial '
            >>> stripper.reset()
            >>> stripper.feed("fresh line\\n", final=True)
            'fresh line\\n'
    """

    def __init__(self) -> None:
        """Initialize an empty stripper with no pending escape prefix."""
        self._pending: str = ""

    def feed(self, chunk: str, *, final: bool = False) -> str:
        """Strip complete escape sequences from ``chunk`` and buffer any trailing partial escape.

        Prepends any partial escape prefix saved from the previous call, strips
        all complete sequences, and holds back any incomplete trailing escape
        prefix unless ``final=True`` or the pending tail exceeds 4096 characters.

        Args:
            chunk: Next piece of decoded text from the stream (may be ``""``).
            final: When ``True``, flushes any remaining buffered bytes without
                holding back incomplete trailing prefixes. Pass ``final=True``
                upon reaching stream EOF.

        Returns:
            Cleaned text safe to emit immediately. May be ``""`` if the entire
            chunk consisted of escape sequences or an incomplete escape prefix.

        Examples:
            Stream a colorized prompt across two pipe reads::

                >>> s = AnsiStripper()
                >>> s.feed("\\x1b[32")
                ''
                >>> s.feed("mREADY>\\x1b[0m")
                'READY>'

            Flush a truncated escape at EOF with ``final=True``::

                >>> s = AnsiStripper()
                >>> s.feed("done\\x1b[3")
                'done'
                >>> s.feed("", final=True)
                '\\x1b[3'
        """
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
        """Discard any buffered incomplete escape sequence prefix.

        Examples:
            >>> s = AnsiStripper()
            >>> _ = s.feed("abc\\x1b]")
            >>> s.reset()
            >>> s.feed("clean", final=True)
            'clean'
        """
        self._pending = ""
