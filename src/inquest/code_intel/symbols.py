"""Symbol extraction. Shared walk scaffolding; languages plug in beside it.

Each language directory exposes two functions with fixed signatures:

- ``prepare(walker, path, data, root)`` primes ``walker.package`` or
  ``walker.module`` from the file header or path.
- ``visit(walker, node, depth)`` walks one subtree, emitting through ``_emit``.

``extract_symbols`` below is the only entry point generic callers use; it
imports the language visitor lazily so the top-level direction stays
language visitor <- generic pipeline, never the reverse at import time.

Deliberately skipped, with reasons:
- anonymous classes and lambdas: no stable name, so no inspectable symbol;
  their bodies are still descended into for nested declarations.
- module-level assignments and expression statements: fact resolvers own
  them, not the symbol table.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tree_sitter import Node

from inquest.code_intel.grammars import LanguageName
from inquest.code_intel.model import (
    CodeSymbol,
    RevisionScope,
    SymbolKind,
    SymbolRef,
)


def _text(data: bytes, node: Node) -> str:
    """Decode a node strictly from the raw source bytes."""
    return data[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _statement_text(data: bytes, node: Node) -> str:
    """Collapse all runs of whitespace so locations stay formatting-stable."""
    return " ".join(_text(data, node).split())


def _lines(node: Node) -> tuple[int, int]:
    """One-based end-inclusive line span."""
    return node.start_point.row + 1, node.end_point.row + 1


@dataclass
class _Walker:
    scope: RevisionScope
    language: LanguageName
    path: str
    data: bytes
    max_depth: int
    package: str = ""
    module: str = ""
    stack: list[tuple[str, str]] = field(default_factory=list)
    symbols: list[CodeSymbol] = field(default_factory=list)
    skipped: int = 0


def extract_symbols(
    language: LanguageName,
    scope: RevisionScope,
    path: str,
    data: bytes,
    root: Node,
    max_depth: int,
) -> tuple[list[CodeSymbol], int]:
    """Walk one parsed file. Returns symbols plus the error-node skip count."""
    walker = _Walker(scope=scope, language=language, path=path, data=data, max_depth=max_depth)
    if language is LanguageName.JAVA:
        # Local import: language visitors import this scaffolding, so the
        # top-level direction stays visitor <- pipeline.
        from inquest.code_intel.java import symbols as java_symbols

        java_symbols.prepare(walker, path, data, root)
        java_symbols.visit(walker, root, 0)
    else:
        from inquest.code_intel.python import symbols as python_symbols

        python_symbols.prepare(walker, path, data, root)
        python_symbols.visit(walker, root, 0)
    return walker.symbols, walker.skipped


def _emit(
    walker: _Walker,
    node: Node,
    span: Node,
    name: str,
    qualified_name: str,
    kind: SymbolKind,
    declaration_discriminator: str = "",
) -> None:
    """Record one symbol, or count it skipped when the node carries errors."""
    if node.has_error:
        walker.skipped += 1
        return
    start, end = _lines(span)
    walker.symbols.append(
        CodeSymbol(
            ref=SymbolRef(
                scope=walker.scope,
                path=walker.path,
                qualified_name=qualified_name,
                kind=kind,
                declaration_discriminator=declaration_discriminator,
            ),
            path=walker.path,
            name=name,
            kind=kind,
            start_line=start,
            end_line=end,
        )
    )
