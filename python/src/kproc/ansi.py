"""ANSI escape sequence stripping utilities."""

import re

_ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI/OSC/escape color & control sequences from text."""
    return _ANSI_RE.sub("", text)
