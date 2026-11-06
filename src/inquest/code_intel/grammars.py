"""Grammar loading. Generic registry; language bindings live in lang dirs.

Adding a language means a new directory with grammar.py (a load function),
symbols.py (prepare plus visit), and facts.py (a resolve function), plus a
LanguageName entry and suffix entries below. Generic modules never import
tree-sitter backend packages directly; loaders run lazily so importing the
registry stays side-effect free.
"""

from __future__ import annotations

from enum import StrEnum
from functools import cache

from tree_sitter import Language, Parser


class LanguageName(StrEnum):
    """Closed language vocabulary. Parsing covers Java and Python."""

    PYTHON = "python"
    JAVA = "java"


_SUFFIXES: dict[str, LanguageName] = {".py": LanguageName.PYTHON, ".java": LanguageName.JAVA}


class UnsupportedLanguageError(ValueError):
    """No grammar for the path suffix. Callers route elsewhere."""

    def __init__(self, path: str) -> None:
        super().__init__(f"unsupported language for path: {path}")
        self.path = path


@cache
def get_language(name: LanguageName) -> Language:
    """Load and cache one grammar. Import-time binding, thread-safe read."""
    if name == LanguageName.PYTHON:
        from inquest.code_intel.python.grammar import load_python_language

        return load_python_language()
    from inquest.code_intel.java.grammar import load_java_language

    return load_java_language()


def language_for_path(path: str) -> LanguageName:
    """Route a repo-relative path to its grammar or raise."""
    suffix = "." + path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    language = _SUFFIXES.get(suffix)
    if language is None:
        raise UnsupportedLanguageError(path)
    return language


def get_parser(name: LanguageName) -> Parser:
    """One fresh parser per call. Languages stay cached; parsers never share.

    Reusing a single tree-sitter Parser across parses segfaults the process
    after dozens of files (no Python exception, exit 139), so every parse
    takes its own Parser. Callers must also hold the returned tree for the
    whole walk: nodes borrow from it.
    """
    return Parser(get_language(name))
