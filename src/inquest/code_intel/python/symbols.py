"""Python symbol extraction. Module paths with dotted nesting.

Python qualified names are dotted module paths (``pkg.mod.Cls.method``).
Import symbols take the normalized statement as their name, prefixed by the
module so identical imports in different files stay distinct.

Deliberately skipped, with reasons:
- decorators: span contributors only; the decorated definition carries the
  symbol, and decorator nodes never emit one.
"""

from __future__ import annotations

from tree_sitter import Node

from inquest.code_intel.model import SymbolKind
from inquest.code_intel.symbols import _emit, _statement_text, _text, _Walker


def prepare(walker: _Walker, path: str, data: bytes, root: Node) -> None:
    """Prime the walker's module from the file's repo-relative path."""
    _ = (data, root)
    walker.module = _module(path)


def visit(walker: _Walker, node: Node, depth: int) -> None:
    """Walk one Python subtree, pushing classes and functions onto the stack."""
    definition = _definition(node)
    if definition is not None:
        name_node = definition.child_by_field_name("name")
        if name_node is None:
            if depth < walker.max_depth:
                for child in node.children:
                    visit(walker, child, depth + 1)
            return
        name = _text(walker.data, name_node)
        prefix = _prefix(walker)
        qualified = f"{prefix}.{name}" if prefix else name
        if definition.type == "class_definition":
            _emit(walker, definition, node, name, qualified, SymbolKind.CLASS)
            walker.stack.append((name, "class"))
            if depth < walker.max_depth:
                body = definition.child_by_field_name("body")
                if body is not None:
                    visit(walker, body, depth + 1)
            walker.stack.pop()
        else:
            kind = (
                SymbolKind.METHOD
                if walker.stack and walker.stack[-1][1] == "class"
                else SymbolKind.FUNCTION
            )
            parameters = definition.child_by_field_name("parameters")
            discriminator = (
                _statement_text(walker.data, parameters) if parameters is not None else ""
            )
            _emit(walker, definition, node, name, qualified, kind, discriminator)
            walker.stack.append((name, "function"))
            if depth < walker.max_depth:
                body = definition.child_by_field_name("body")
                if body is not None:
                    visit(walker, body, depth + 1)
            walker.stack.pop()
        return
    if node.type in ("import_statement", "import_from_statement"):
        statement = _statement_text(walker.data, node)
        prefix = _prefix(walker)
        qualified = f"{prefix}.{statement}" if prefix else statement
        _emit(walker, node, node, statement, qualified, SymbolKind.IMPORT)
        return
    if depth < walker.max_depth:
        for child in node.children:
            visit(walker, child, depth + 1)


def _module(path: str) -> str:
    stem = path[: -len(".py")] if path.endswith(".py") else path
    stem = stem[2:] if stem.startswith("./") else stem
    parts = [part for part in stem.split("/") if part]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _prefix(walker: _Walker) -> str:
    parts = [walker.module] if walker.module else []
    parts.extend(name for name, _ in walker.stack)
    return ".".join(part for part in parts if part)


def _definition(node: Node) -> Node | None:
    """Unwrap decorated definitions; decorators never emit symbols."""
    if node.type == "decorated_definition":
        for child in node.children:
            if child.type in ("class_definition", "function_definition"):
                return child
        return None
    if node.type in ("class_definition", "function_definition"):
        return node
    return None
