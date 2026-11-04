"""Line splitting matching git, IDE, and tree-sitter row counting."""

from __future__ import annotations


def split_lines(source: str) -> list[str]:
    """Split on LF only, stripping one trailing CR per line.

    splitlines() would also split on vertical tabs and unicode separators,
    which git and tree-sitter do not count as line breaks.
    """
    return [line[:-1] if line.endswith("\r") else line for line in source.split("\n")]


def count_lines(source: str) -> int:
    """Number of 1-indexed rows split_lines would produce."""
    return len(split_lines(source))
