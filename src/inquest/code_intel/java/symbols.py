"""Java symbol extraction. Scope stacks with dotted nesting.

Java qualified names use dots for nested types and ``#`` for members
(``pkg.Outer.Inner#field``). Import symbols take the normalized statement as
their name, prefixed by the file's package so identical imports in different
files stay distinct.

Deliberately skipped, with reasons:
- Python decorators do not apply here; Java annotations on declarations are
  span contributors only and never emit symbols of their own.
"""

from __future__ import annotations

from tree_sitter import Node

from inquest.code_intel.model import SymbolKind
from inquest.code_intel.symbols import _emit, _statement_text, _text, _Walker


def prepare(walker: _Walker, path: str, data: bytes, root: Node) -> None:
    """Prime the walker's package from the file's package declaration."""
    _ = path
    walker.package = _package(data, root)


def visit(walker: _Walker, node: Node, depth: int) -> None:
    """Walk one Java subtree, pushing nested types onto the scope stack."""
    kind = _JAVA_TYPE_KINDS.get(node.type)
    if kind is not None:
        name = _type_name(walker.data, node)
        if name is None:
            pass
        else:
            prefix = _prefix(walker)
            qualified = f"{prefix}.{name}" if prefix else name
            _emit(walker, node, node, name, qualified, kind)
            walker.stack.append((name, "class"))
            if depth < walker.max_depth:
                for child in node.children:
                    visit(walker, child, depth + 1)
            walker.stack.pop()
        if name is None and depth < walker.max_depth:
            for child in node.children:
                visit(walker, child, depth + 1)
        return
    if node.type in ("method_declaration", "constructor_declaration"):
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            name = _text(walker.data, name_node)
            prefix = _prefix(walker)
            qualified = f"{prefix}#{name}" if prefix else name
            parameters = node.child_by_field_name("parameters")
            discriminator = (
                _statement_text(walker.data, parameters) if parameters is not None else ""
            )
            _emit(walker, node, node, name, qualified, SymbolKind.METHOD, discriminator)
        if depth < walker.max_depth:
            for child in node.children:
                visit(walker, child, depth + 1)
        return
    if node.type == "field_declaration":
        for child in node.children:
            if child.type == "variable_declarator":
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _text(walker.data, name_node)
                prefix = _prefix(walker)
                qualified = f"{prefix}#{name}" if prefix else name
                _emit(walker, child, child, name, qualified, SymbolKind.FIELD)
        if depth < walker.max_depth:
            for child in node.children:
                visit(walker, child, depth + 1)
        return
    if node.type == "import_declaration":
        statement = _statement_text(walker.data, node)
        qualified = f"{walker.package}.{statement}" if walker.package else statement
        _emit(walker, node, node, statement, qualified, SymbolKind.IMPORT)
        return
    if depth < walker.max_depth:
        for child in node.children:
            visit(walker, child, depth + 1)


def _prefix(walker: _Walker) -> str:
    parts = [walker.package] if walker.package else []
    parts.extend(name for name, _ in walker.stack)
    return ".".join(part for part in parts if part)


def _package(data: bytes, root: Node) -> str:
    for child in root.children:
        if child.type == "package_declaration":
            for sub in child.children:
                if sub.type in ("scoped_identifier", "identifier"):
                    return _text(data, sub)
    return ""


_JAVA_TYPE_KINDS: dict[str, SymbolKind] = {
    "class_declaration": SymbolKind.CLASS,
    "interface_declaration": SymbolKind.INTERFACE,
    "enum_declaration": SymbolKind.ENUM,
}


def _type_name(data: bytes, node: Node) -> str | None:
    name = node.child_by_field_name("name")
    return _text(data, name) if name is not None else None
