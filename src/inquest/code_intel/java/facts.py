"""Java static fact extraction. One file walk; calls, fields, embedded SQL.

Receivers resolve through declared types: locals and parameters carry their
declared type, fields carry theirs, and both resolve through the file's
imports plus its package. Anything else — chained receivers, values built
inline, types outside the corpus — resolves UNRESOLVED with its display name
rather than a guess. Overloads resolve to the earliest declaration as
PARTIAL; interface receivers resolve to the interface method as PARTIAL
because dynamic dispatch may land on an implementation.

Skipped, with reasons:
- annotation subtrees: metadata, never a read of the named value.
- package and import statements: declarations, not accesses.
- enum constants and other type-qualified names (``ProductStatus.IN_STOCK``):
  no instance field is touched, so no access is emitted.
- concatenated SQL with non-literal parts: only literal-only ``+`` folds.
- inheritance beyond the superclass chain: members found on an ancestor
  resolve PARTIAL; anything further out is UNRESOLVED, not guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tree_sitter import Node

from inquest.code_intel.facts import CallEdge, FieldAccess
from inquest.code_intel.grammars import LanguageName, get_parser
from inquest.code_intel.model import (
    CodeSymbol,
    DbOperation,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolKind,
    SymbolRef,
    TableRef,
)


def _text(data: bytes, node: Node) -> str:
    """Decode a node strictly from the raw source bytes."""
    return data[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _flat(data: bytes, node: Node) -> str:
    """Collapse whitespace so display names stay formatting-stable."""
    return " ".join(_text(data, node).split())


def _line(node: Node) -> int:
    """One-based call/access line."""
    return node.start_point.row + 1


@dataclass
class _TypeInfo:
    qualified: str
    kind: SymbolKind
    methods: dict[str, list[CodeSymbol]] = field(default_factory=dict)
    fields: dict[str, list[CodeSymbol]] = field(default_factory=dict)
    superclass: str | None = None


@dataclass
class _FileCtx:
    path: str
    data: bytes
    order: int
    package: str
    singles: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)
    static_singles: dict[str, str] = field(default_factory=dict)
    static_stars: list[str] = field(default_factory=list)
    type_stack: list[str] = field(default_factory=list)
    callers: dict[tuple[str, int], SymbolRef] = field(default_factory=dict)
    type_refs: dict[str, SymbolRef] = field(default_factory=dict)
    field_types: dict[tuple[str, str], str] = field(default_factory=dict)


@dataclass
class _MethodCtx:
    caller: SymbolRef
    owner: str
    locals: dict[str, str | None] = field(default_factory=dict)


@dataclass
class _Outcome:
    calls: list[tuple[int, int, int, CallEdge]] = field(default_factory=list)
    accesses: list[tuple[int, int, int, FieldAccess]] = field(default_factory=list)
    operations: list[tuple[int, int, int, DbOperationRef]] = field(default_factory=list)
    seq: int = 0


_SQL_START = re.compile(r"^\s*\(?\s*(select|insert|update|delete)\b", re.IGNORECASE)
_SQL_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_INTO = re.compile(r"\binto\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_UPDATE = re.compile(
    r"^\s*\(?\s*update\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE
)
_SQL_JOIN = re.compile(r"\bjoin\b", re.IGNORECASE)
_SQL_SET = re.compile(r"\bset\b", re.IGNORECASE)

_PRIMITIVES = frozenset(
    {"void", "boolean", "byte", "short", "int", "long", "char", "float", "double"}
)

_SKIP_SUBTREE = frozenset(
    {
        "import_declaration",
        "package_declaration",
        "marker_annotation",
        "annotation",
        "modifiers",
    }
)

_SKIP_BARE_PARENTS = frozenset({"break_statement", "continue_statement", "labeled_statement"})


def resolve_java(
    files: list[tuple[str, str]],
    symbols: list[CodeSymbol],
    scope: RevisionScope,
    datasource_id: str = "default",
) -> tuple[list[CallEdge], list[FieldAccess], list[DbOperationRef]]:
    """Resolve calls, field accesses, and embedded SQL over Java files.

    Files are (path, text) in walk order; only symbols from those paths feed
    the index. Output is file order, then line order, then discovery order.
    """
    types = _index_types(symbols)
    callers: dict[tuple[str, str, int], SymbolRef] = {}
    type_refs: dict[tuple[str, str], SymbolRef] = {}
    for symbol in symbols:
        if symbol.kind is SymbolKind.METHOD:
            callers[(symbol.path, symbol.ref.qualified_name, symbol.start_line)] = symbol.ref
        elif symbol.kind in (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM):
            type_refs[(symbol.path, symbol.ref.qualified_name)] = symbol.ref
    outcome = _Outcome()
    for order, (path, text) in enumerate(files):
        data = text.encode("utf-8")
        # Fresh parser per file plus a held tree: nodes borrow from it, and
        # dropping the temporary is use-after-free (intermittent segfaults).
        tree = get_parser(LanguageName.JAVA).parse(data)
        root = tree.root_node
        file_ctx = _FileCtx(path=path, data=data, order=order, package=_package(data, root))
        for (symbol_path, qualified, start_line), ref in callers.items():
            if symbol_path == path:
                file_ctx.callers[(qualified, start_line)] = ref
        for (symbol_path, qualified), ref in type_refs.items():
            if symbol_path == path:
                file_ctx.type_refs[qualified] = ref
        _collect_imports(data, root, file_ctx)
        _collect_members(data, root, file_ctx, types)
        _visit(data, root, file_ctx, None, types, scope, datasource_id, outcome)
    outcome.calls.sort(key=lambda item: (item[0], item[1], item[2]))
    outcome.accesses.sort(key=lambda item: (item[0], item[1], item[2]))
    outcome.operations.sort(key=lambda item: (item[0], item[1], item[2]))
    return (
        [edge for _, _, _, edge in outcome.calls],
        [access for _, _, _, access in outcome.accesses],
        [operation for _, _, _, operation in outcome.operations],
    )


def _index_types(symbols: list[CodeSymbol]) -> dict[str, _TypeInfo]:
    """Group method and field symbols under their owning type."""
    types: dict[str, _TypeInfo] = {}
    for symbol in symbols:
        if symbol.kind in (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM):
            types.setdefault(
                symbol.ref.qualified_name,
                _TypeInfo(qualified=symbol.ref.qualified_name, kind=symbol.kind),
            )
    for symbol in symbols:
        if symbol.kind not in (SymbolKind.METHOD, SymbolKind.FIELD):
            continue
        owner, _, name = symbol.ref.qualified_name.rpartition("#")
        info = types.get(owner)
        if info is None:
            continue
        bucket = info.methods if symbol.kind is SymbolKind.METHOD else info.fields
        bucket.setdefault(name, []).append(symbol)
    for info in types.values():
        for bucket in (info.methods, info.fields):
            for entries in bucket.values():
                entries.sort(key=lambda entry: entry.start_line)
    return types


def _package(data: bytes, root: Node) -> str:
    """Read the file's package, or empty when default-packaged."""
    for child in root.children:
        if child.type != "package_declaration":
            continue
        for sub in child.children:
            if sub.type in ("scoped_identifier", "identifier"):
                return _text(data, sub)
    return ""


def _collect_imports(data: bytes, root: Node, file_ctx: _FileCtx) -> None:
    """Split explicit and star imports; static imports tracked separately."""
    for child in root.children:
        if child.type != "import_declaration":
            continue
        statement = _flat(data, child)
        static = statement.startswith("import static ")
        target = statement.removeprefix("import static ").removeprefix("import ")
        target = target.rstrip(";").strip()
        if target.endswith(".*"):
            package = target[: -len(".*")]
            if static:
                if package not in file_ctx.static_stars:
                    file_ctx.static_stars.append(package)
            elif package not in file_ctx.stars:
                file_ctx.stars.append(package)
            continue
        simple = target.rsplit(".", 1)[-1]
        if static:
            file_ctx.static_singles.setdefault(simple, target.rsplit(".", 1)[0])
        else:
            file_ctx.singles.setdefault(simple, target)


_TYPE_DECLARATIONS = frozenset({"class_declaration", "interface_declaration", "enum_declaration"})


def _collect_members(
    data: bytes, root: Node, file_ctx: _FileCtx, types: dict[str, _TypeInfo]
) -> None:
    """Pre-walk: superclass links and field declared types per owning type."""

    def prefix(stack: list[str]) -> str:
        if file_ctx.package:
            return ".".join([file_ctx.package, *stack])
        return ".".join(stack)

    def visit_type(node: Node, stack: list[str]) -> None:
        name_node = node.child_by_field_name("name")
        name = _text(data, name_node) if name_node is not None else ""
        head = prefix(stack)
        qualified = f"{head}.{name}" if head else name
        info = types.get(qualified)
        for child in node.children:
            if child.type == "superclass":
                raw = _flat(data, child).removeprefix("extends ").strip()
                if info is not None:
                    resolved = _resolve_type_name(file_ctx, raw, types)
                    if resolved is not None:
                        info.superclass = resolved
            elif child.type == "field_declaration":
                _record_field(data, child, file_ctx, qualified)
            elif child.type == "class_body":
                for member in child.children:
                    if member.type in _TYPE_DECLARATIONS:
                        visit_type(member, [*stack, name])

    for child in root.children:
        if child.type in _TYPE_DECLARATIONS:
            visit_type(child, [])


def _record_field(data: bytes, node: Node, file_ctx: _FileCtx, owner: str) -> None:
    """Record each declared field's raw type text under its owner."""
    type_node = node.child_by_field_name("type")
    raw = _flat(data, type_node) if type_node is not None else ""
    for child in node.children:
        if child.type != "variable_declarator":
            continue
        name_node = child.child_by_field_name("name")
        if name_node is None:
            continue
        file_ctx.field_types[(owner, _text(data, name_node))] = raw


def _normalize_type(raw: str) -> str:
    """Strip generics, arrays, and varargs down to the raw type text."""
    cleaned = raw.split("<", 1)[0].strip()
    cleaned = cleaned.removesuffix("...").strip()
    while cleaned.endswith("[]"):
        cleaned = cleaned[: -len("[]")].strip()
    cleaned = re.sub(r"^@[\w.]+(\([^)]*\))?\s*", "", cleaned)
    return cleaned


def _resolve_type_name(file_ctx: _FileCtx, raw: str, types: dict[str, _TypeInfo]) -> str | None:
    """Resolve a type as written to its qualified name, or None."""
    cleaned = _normalize_type(raw)
    if not cleaned or cleaned in _PRIMITIVES or cleaned in ("var", "?"):
        return None
    if "." in cleaned:
        if cleaned in types:
            return cleaned
        cleaned = cleaned.rsplit(".", 1)[-1]
    if cleaned in file_ctx.singles:
        return file_ctx.singles[cleaned]
    if file_ctx.package:
        candidate = f"{file_ctx.package}.{cleaned}"
        if candidate in types:
            return candidate
    matches = sorted(
        name for name in (f"{star}.{cleaned}" for star in file_ctx.stars) if name in types
    )
    if matches:
        return matches[0]
    nested = sorted(name for name in types if name == cleaned or name.endswith(f".{cleaned}"))
    if len(nested) == 1:
        return nested[0]
    return None


def _type_caller(file_ctx: _FileCtx, owner: str, scope: RevisionScope) -> SymbolRef:
    """Caller identity for initializer blocks: the enclosing type's own ref.

    Falls back to a zero content key when the type symbol is absent, which
    only happens when error nodes dropped the declaration; the edge still
    records the true qualified name rather than vanishing.
    """
    ref = file_ctx.type_refs.get(owner)
    if ref is not None:
        return ref
    return SymbolRef(
        scope=scope,
        path=file_ctx.path,
        qualified_name=owner,
        kind=SymbolKind.CLASS,
    )


def _visit(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx | None,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk one subtree. Declarations set context; bodies emit facts."""
    node_type = node.type
    if node_type in ("class_declaration", "interface_declaration", "enum_declaration"):
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            file_ctx.type_stack.append(_text(data, name_node))
        for child in node.children:
            _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        if name_node is not None:
            file_ctx.type_stack.pop()
        return
    if node_type in ("method_declaration", "constructor_declaration"):
        _visit_method(data, node, file_ctx, types, scope, datasource_id, outcome)
        return
    if node_type == "static_initializer":
        owner = _owner_name(file_ctx)
        caller = _type_caller(file_ctx, owner, scope)
        child_method = _MethodCtx(caller=caller, owner=owner, locals={})
        body = next((c for c in node.children if c.type == "block"), None)
        if body is not None:
            _visit_block(data, body, file_ctx, child_method, types, scope, datasource_id, outcome)
        return
    if node_type == "field_declaration":
        owner = _owner_name(file_ctx)
        caller = _type_caller(file_ctx, owner, scope)
        child_method = _MethodCtx(caller=caller, owner=owner, locals={})
        for child in node.children:
            if child.type == "variable_declarator":
                value = child.child_by_field_name("value")
                if value is not None:
                    _visit(
                        data, value, file_ctx, child_method, types, scope, datasource_id, outcome
                    )
        return
    if method is None:
        for child in node.children:
            _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type in _SKIP_SUBTREE:
        return
    if node_type in ("method_invocation", "object_creation_expression", "method_reference"):
        _visit_call(data, node, file_ctx, method, types, scope, outcome)
        if node_type == "object_creation_expression":
            arguments = next((c for c in node.children if c.type == "argument_list"), None)
            if arguments is not None:
                _visit(data, arguments, file_ctx, method, types, scope, datasource_id, outcome)
        elif node_type == "method_reference":
            named = [c for c in node.children if c.is_named]
            skip = (named[-1].start_byte, named[-1].end_byte) if named else None
            for child in node.children:
                if skip is not None and (child.start_byte, child.end_byte) == skip:
                    continue
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        else:
            for child in node.children:
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "explicit_constructor_invocation":
        _visit_ctor_call(data, node, file_ctx, method, types, scope, outcome)
        for child in node.children:
            _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "field_access":
        _visit_field_access(data, node, file_ctx, method, types, scope, outcome, write=False)
        obj = node.child_by_field_name("object")
        if obj is not None:
            _visit(data, obj, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "assignment_expression":
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is not None:
            _visit_write_target(data, left, file_ctx, method, types, scope, datasource_id, outcome)
        if right is not None:
            _visit(data, right, file_ctx, method, types, scope, datasource_id, outcome)
        seen = set()
        for span in (left, right):
            if span is not None:
                seen.add((span.start_byte, span.end_byte))
        for child in node.children:
            if (child.start_byte, child.end_byte) not in seen:
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "update_expression":
        for child in node.children:
            if child.is_named:
                _visit_write_target(
                    data, child, file_ctx, method, types, scope, datasource_id, outcome
                )
            else:
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "identifier":
        _visit_bare_identifier(data, node, file_ctx, method, types, scope, outcome, write=False)
        return
    if node_type in ("string_literal", "text_block"):
        _visit_sql(data, node, file_ctx, method, scope, datasource_id, outcome)
        return
    if node_type == "binary_expression":
        folded = _static_string(data, node)
        if folded is not None and _SQL_START.match(folded):
            _emit_sql(folded, node, file_ctx, method, scope, datasource_id, outcome)
            return
        for child in node.children:
            _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "local_variable_declaration":
        _register_declarators(data, node, file_ctx, method, types)
        for child in node.children:
            if child.type == "variable_declarator":
                value = child.child_by_field_name("value")
                if value is not None:
                    _visit(data, value, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "enhanced_for_statement":
        _register_for_var(data, node, file_ctx, method, types)
        value = node.child_by_field_name("value")
        body = node.child_by_field_name("body")
        if value is not None:
            _visit(data, value, file_ctx, method, types, scope, datasource_id, outcome)
        if body is not None:
            _visit(data, body, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "try_with_resources_statement":
        for child in node.children:
            if child.type == "resource_specification":
                for resource in child.children:
                    if resource.type == "resource":
                        _register_resource(data, resource, file_ctx, method, types)
                        value = resource.child_by_field_name("value")
                        if value is not None:
                            _visit(
                                data, value, file_ctx, method, types, scope, datasource_id, outcome
                            )
            else:
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "catch_clause":
        for child in node.children:
            if child.type == "catch_formal_parameter":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    method.locals.setdefault(_text(data, name_node), None)
            else:
                _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node_type == "lambda_expression":
        saved = dict(method.locals)
        for child in node.children:
            if child.type == "inferred_parameters":
                for param in child.children:
                    if param.is_named:
                        saved[_text(data, param)] = None
            elif child.type == "formal_parameters":
                for param in child.children:
                    if param.type == "formal_parameter":
                        _register_param(data, param, file_ctx, saved, types)
        method.locals = saved
        body = node.child_by_field_name("body")
        if body is not None:
            _visit(data, body, file_ctx, method, types, scope, datasource_id, outcome)
        return
    for child in node.children:
        _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)


def _owner_name(file_ctx: _FileCtx) -> str:
    """Qualified name of the innermost enclosing type."""
    if file_ctx.package and file_ctx.type_stack:
        return f"{file_ctx.package}." + ".".join(file_ctx.type_stack)
    if file_ctx.type_stack:
        return ".".join(file_ctx.type_stack)
    return file_ctx.package


def _visit_method(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Open a method context with parameter types, then walk the body."""
    owner = _owner_name(file_ctx)
    name_node = node.child_by_field_name("name")
    name = _text(data, name_node) if name_node is not None else ""
    qualified = f"{owner}#{name}" if owner else name
    caller = file_ctx.callers.get((qualified, node.start_point.row + 1))
    if caller is None:
        caller = SymbolRef(
            scope=scope,
            path=file_ctx.path,
            qualified_name=qualified,
            kind=SymbolKind.METHOD,
        )
    method = _MethodCtx(caller=caller, owner=owner, locals={})
    parameters = node.child_by_field_name("parameters")
    if parameters is not None:
        for param in parameters.children:
            if param.type == "formal_parameter":
                _register_param(data, param, file_ctx, method.locals, types)
    body = node.child_by_field_name("body")
    if body is not None:
        _visit_block(data, body, file_ctx, method, types, scope, datasource_id, outcome)


def _visit_block(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk a block with the ambient method context."""
    for child in node.children:
        _visit(data, child, file_ctx, method, types, scope, datasource_id, outcome)


def _register_param(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    locals_map: dict[str, str | None],
    types: dict[str, _TypeInfo],
) -> None:
    """Record one parameter's declared type, unresolved when outside corpus."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    if name_node is None:
        return
    raw = _flat(data, type_node) if type_node is not None else ""
    locals_map[_text(data, name_node)] = _resolve_type_name(file_ctx, raw, types)


def _register_declarators(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
) -> None:
    """Record local variable types, including for-loop initializers."""
    type_node = node.child_by_field_name("type")
    raw = _flat(data, type_node) if type_node is not None else ""
    resolved = _resolve_type_name(file_ctx, raw, types)
    for child in node.children:
        if child.type != "variable_declarator":
            continue
        name_node = child.child_by_field_name("name")
        if name_node is not None:
            method.locals[_text(data, name_node)] = resolved


def _register_for_var(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
) -> None:
    """Record an enhanced-for loop variable's declared type."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    if name_node is None:
        return
    raw = _flat(data, type_node) if type_node is not None else ""
    method.locals[_text(data, name_node)] = _resolve_type_name(file_ctx, raw, types)


def _register_resource(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
) -> None:
    """Record a try-with-resources variable's declared type."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    if name_node is None:
        return
    raw = _flat(data, type_node) if type_node is not None else ""
    method.locals[_text(data, name_node)] = _resolve_type_name(file_ctx, raw, types)


def _emit_call(
    file_ctx: _FileCtx,
    node: Node,
    caller: SymbolRef,
    callee: SymbolRef | None,
    callee_name: str,
    status: OutcomeStatus,
    outcome: _Outcome,
) -> None:
    """Record one call edge with its walk position."""
    outcome.seq += 1
    outcome.calls.append(
        (
            file_ctx.order,
            _line(node),
            outcome.seq,
            CallEdge(
                caller=caller,
                callee=callee,
                callee_name=callee_name,
                line=_line(node),
                status=status,
            ),
        )
    )


def _emit_unresolved(
    file_ctx: _FileCtx,
    node: Node,
    method: _MethodCtx,
    display: str,
    outcome: _Outcome,
) -> None:
    """Record one UNRESOLVED call edge with its display name."""
    _emit_call(file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome)


def _emit_access(
    file_ctx: _FileCtx,
    node: Node,
    accessor: SymbolRef,
    accessed: SymbolRef | None,
    name: str,
    status: OutcomeStatus,
    write: bool,
    outcome: _Outcome,
) -> None:
    """Record one field access with its walk position."""
    outcome.seq += 1
    outcome.accesses.append(
        (
            file_ctx.order,
            _line(node),
            outcome.seq,
            FieldAccess(
                accessor=accessor,
                field=accessed,
                name=name,
                line=_line(node),
                write=write,
                status=status,
            ),
        )
    )


def _emit_operation(
    file_ctx: _FileCtx,
    node: Node,
    symbol_ref: SymbolRef,
    table: str,
    operation: DbOperation,
    confidence: OutcomeStatus,
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Record one code-to-table edge with its walk position."""
    _ = scope
    outcome.seq += 1
    outcome.operations.append(
        (
            file_ctx.order,
            _line(node),
            outcome.seq,
            DbOperationRef(
                symbol_ref=symbol_ref,
                table_ref=TableRef(datasource_id=datasource_id, table_name=table),
                operation=operation,
                confidence=confidence,
            ),
        )
    )


def _find_method(
    types: dict[str, _TypeInfo], qualified: str, name: str
) -> tuple[SymbolRef | None, OutcomeStatus]:
    """Look up a method through the superclass chain.

    Own-type single match resolves; overloads take the earliest declaration
    as PARTIAL; interface members and inherited members resolve PARTIAL
    because the runtime target may differ from the static one.
    """
    seen: set[str] = set()
    current: str | None = qualified
    depth = 0
    while current is not None and current not in seen:
        seen.add(current)
        info = types.get(current)
        if info is None:
            return None, OutcomeStatus.UNRESOLVED
        candidates = info.methods.get(name, [])
        if candidates:
            if depth > 0 or info.kind is SymbolKind.INTERFACE:
                return candidates[0].ref, OutcomeStatus.PARTIAL
            if len(candidates) > 1:
                return candidates[0].ref, OutcomeStatus.PARTIAL
            return candidates[0].ref, OutcomeStatus.RESOLVED
        current = info.superclass
        depth += 1
    return None, OutcomeStatus.UNRESOLVED


def _find_field(
    types: dict[str, _TypeInfo], qualified: str, name: str
) -> tuple[SymbolRef | None, OutcomeStatus]:
    """Look up a field through the superclass chain, PARTIAL when inherited."""
    seen: set[str] = set()
    current: str | None = qualified
    depth = 0
    while current is not None and current not in seen:
        seen.add(current)
        info = types.get(current)
        if info is None:
            return None, OutcomeStatus.UNRESOLVED
        candidates = info.fields.get(name, [])
        if candidates:
            if depth > 0:
                return candidates[0].ref, OutcomeStatus.PARTIAL
            return candidates[0].ref, OutcomeStatus.RESOLVED
        current = info.superclass
        depth += 1
    return None, OutcomeStatus.UNRESOLVED


def _field_declared_type(
    file_ctx: _FileCtx, owner: str, name: str, types: dict[str, _TypeInfo]
) -> str | None:
    """Declared type of a field, following the superclass chain."""
    seen: set[str] = set()
    current: str | None = owner
    while current is not None and current not in seen:
        seen.add(current)
        raw = file_ctx.field_types.get((current, name))
        if raw:
            return _resolve_type_name(file_ctx, raw, types)
        info = types.get(current)
        current = info.superclass if info is not None else None
    return None


def _resolve_receiver_type(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
) -> str | None:
    """Resolve a receiver expression to its qualified type, or None.

    Returns None for unknown names, unresolvable expressions, and bare
    identifiers that name a type rather than a value.
    """
    if node.type == "this":
        return method.owner
    if node.type == "identifier":
        name = _text(data, node)
        if name in method.locals:
            return method.locals[name]
        raw = file_ctx.field_types.get((method.owner, name))
        if raw:
            return _resolve_type_name(file_ctx, raw, types)
        if _resolve_type_name(file_ctx, name, types) is not None:
            return None
        return None
    if node.type == "cast_expression":
        for child in node.children:
            if child.type in (
                "type_identifier",
                "scoped_type_identifier",
                "generic_type",
                "array_type",
            ):
                return _resolve_type_name(file_ctx, _flat(data, child), types)
        return None
    if node.type == "parenthesized_expression":
        for child in node.children:
            if child.is_named:
                return _resolve_receiver_type(data, child, file_ctx, method, types)
        return None
    if node.type == "field_access":
        obj = node.child_by_field_name("object")
        field_node = node.child_by_field_name("field")
        if obj is None or field_node is None:
            return None
        obj_type = _resolve_receiver_type(data, obj, file_ctx, method, types)
        if obj_type is None:
            return None
        return _field_declared_type(file_ctx, obj_type, _text(data, field_node), types)
    return None


def _visit_call(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    outcome: _Outcome,
) -> None:
    """Resolve one call site: receiver type, then method, then certainty."""
    _ = scope
    if node.type == "object_creation_expression":
        type_node = node.child_by_field_name("type")
        raw = _flat(data, type_node) if type_node is not None else ""
        simple = _normalize_type(raw).rsplit(".", 1)[-1]
        resolved = _resolve_type_name(file_ctx, raw, types)
        display = f"new {simple}" if simple else "new"
        if resolved is not None:
            ref, _ = _find_method(types, resolved, simple)
            if ref is not None:
                _emit_call(
                    file_ctx, node, method.caller, ref, display, OutcomeStatus.RESOLVED, outcome
                )
                return
        _emit_call(file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome)
        return
    if node.type == "method_reference":
        named = [c for c in node.children if c.is_named]
        display = _flat(data, node)
        if len(named) >= 2:
            target, method_name_node = named[0], named[-1]
            name = _text(data, method_name_node)
            target_type: str | None = None
            if target.type == "this":
                target_type = method.owner
            elif target.type == "identifier":
                target_name = _text(data, target)
                if target_name in method.locals:
                    target_type = method.locals[target_name]
                else:
                    target_type = _resolve_type_name(file_ctx, target_name, types)
            if target_type is not None:
                ref, status = _find_method(types, target_type, name)
                _emit_call(file_ctx, node, method.caller, ref, display, status, outcome)
                return
        _emit_call(file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome)
        return
    name_node = node.child_by_field_name("name")
    object_node = node.child_by_field_name("object")
    name = _text(data, name_node) if name_node is not None else ""
    if object_node is None:
        ref, status = _find_method(types, method.owner, name)
        if ref is None and name in file_ctx.static_singles:
            ref, status = _find_method(types, file_ctx.static_singles[name], name)
        if ref is None:
            for star in file_ctx.static_stars:
                candidate, candidate_status = _find_method(types, star, name)
                if candidate is not None:
                    ref, status = candidate, candidate_status
                    break
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            name,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    effective = object_node
    while effective.type == "parenthesized_expression":
        inner = [child for child in effective.children if child.is_named]
        if len(inner) != 1:
            break
        effective = inner[0]
    if effective.type == "this" and effective is not object_node:
        paren_type = method.owner
        display = f"{_flat(data, object_node)}.{name}"
        ref, status = _find_method(types, paren_type, name)
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if object_node.type == "this":
        ref, status = _find_method(types, method.owner, name)
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            f"this.{name}",
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if effective.type == "identifier" and effective is not object_node:
        target_type = _resolve_receiver_type(data, effective, file_ctx, method, types)
        display = f"{_flat(data, object_node)}.{name}"
        if target_type is None:
            _emit_call(
                file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome
            )
            return
        ref, status = _find_method(types, target_type, name)
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if object_node.type == "identifier":
        target_name = _text(data, object_node)
        display = f"{target_name}.{name}"
        if target_name in method.locals:
            target_type = method.locals[target_name]
        elif (method.owner, target_name) in file_ctx.field_types or _field_declared_type(
            file_ctx, method.owner, target_name, types
        ) is not None:
            target_type = _field_declared_type(file_ctx, method.owner, target_name, types)
        else:
            target_type = _resolve_type_name(file_ctx, target_name, types)
        if target_type is None:
            _emit_call(
                file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome
            )
            return
        ref, status = _find_method(types, target_type, name)
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if effective.type == "cast_expression":
        target_type = _resolve_receiver_type(data, effective, file_ctx, method, types)
        display = f"{_flat(data, object_node)}.{name}"
        if target_type is None:
            _emit_call(
                file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome
            )
            return
        ref, status = _find_method(types, target_type, name)
        _emit_call(
            file_ctx,
            node,
            method.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    display_chained = f"{_flat(data, object_node)}.{name}"
    _emit_call(
        file_ctx, node, method.caller, None, display_chained, OutcomeStatus.UNRESOLVED, outcome
    )


def _visit_ctor_call(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    outcome: _Outcome,
) -> None:
    """Resolve an explicit this(...) or super(...) constructor call."""
    _ = scope
    text = _flat(data, node)
    delegating = text.startswith("this(")
    info = types.get(method.owner)
    simple = method.owner.rsplit(".", 1)[-1] if info is not None else ""
    display = "this(...)" if delegating else "super(...)"
    if delegating and info is not None:
        candidates = info.methods.get(simple, [])
        if candidates:
            status = OutcomeStatus.RESOLVED if len(candidates) == 1 else OutcomeStatus.PARTIAL
            _emit_call(file_ctx, node, method.caller, candidates[0].ref, display, status, outcome)
            return
    if not delegating and info is not None and info.superclass is not None:
        parent = types.get(info.superclass)
        if parent is not None:
            parent_simple = parent.qualified.rsplit(".", 1)[-1]
            candidates = parent.methods.get(parent_simple, [])
            if candidates:
                _emit_call(
                    file_ctx,
                    node,
                    method.caller,
                    candidates[0].ref,
                    display,
                    OutcomeStatus.PARTIAL,
                    outcome,
                )
                return
    _emit_call(file_ctx, node, method.caller, None, display, OutcomeStatus.UNRESOLVED, outcome)


def _visit_field_access(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    outcome: _Outcome,
    write: bool,
) -> None:
    """Resolve one field_access node to its declaring type."""
    _ = scope
    obj = node.child_by_field_name("object")
    field_node = node.child_by_field_name("field")
    if obj is None or field_node is None:
        return
    name = _text(data, field_node)
    if obj.type == "this":
        ref, status = _find_field(types, method.owner, name)
        _emit_access(
            file_ctx,
            node,
            method.caller,
            ref,
            name,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            write,
            outcome,
        )
        return
    if obj.type == "identifier":
        target_name = _text(data, obj)
        if target_name in method.locals:
            target_type = method.locals[target_name]
        elif _field_declared_type(file_ctx, method.owner, target_name, types) is not None:
            target_type = _field_declared_type(file_ctx, method.owner, target_name, types)
        else:
            target_type = _resolve_type_name(file_ctx, target_name, types)
            if target_type is not None:
                ref, status = _find_field(types, target_type, name)
                if ref is None:
                    return
                _emit_access(file_ctx, node, method.caller, ref, name, status, write, outcome)
                return
        if target_type is None:
            _emit_access(
                file_ctx, node, method.caller, None, name, OutcomeStatus.UNRESOLVED, write, outcome
            )
            return
        ref, status = _find_field(types, target_type, name)
        _emit_access(
            file_ctx,
            node,
            method.caller,
            ref,
            name,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            write,
            outcome,
        )
        return
    sub_type = _resolve_receiver_type(data, obj, file_ctx, method, types)
    if sub_type is not None:
        ref, status = _find_field(types, sub_type, name)
        if ref is not None:
            _emit_access(file_ctx, node, method.caller, ref, name, status, write, outcome)


def _visit_bare_identifier(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    outcome: _Outcome,
    write: bool,
) -> None:
    """Resolve a bare name to a field when no local shadows it."""
    _ = scope
    parent = node.parent
    if parent is not None:
        if parent.type in _SKIP_BARE_PARENTS:
            return
        name_field = parent.child_by_field_name("name")
        if name_field is not None and (
            name_field.start_byte,
            name_field.end_byte,
        ) == (node.start_byte, node.end_byte):
            return
    name = _text(data, node)
    if name in ("this", "super", "true", "false", "null"):
        return
    if name in method.locals:
        return
    if _resolve_type_name(file_ctx, name, types) is not None:
        return
    ref, status = _find_field(types, method.owner, name)
    if ref is None:
        if write:
            _emit_access(
                file_ctx, node, method.caller, None, name, OutcomeStatus.UNRESOLVED, write, outcome
            )
        return
    _emit_access(file_ctx, node, method.caller, ref, name, status, write, outcome)


def _visit_write_target(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx | None,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk an assignment left side, marking field writes."""
    if method is None:
        _visit(data, node, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node.type == "field_access":
        _visit_field_access(data, node, file_ctx, method, types, scope, outcome, write=True)
        obj = node.child_by_field_name("object")
        if obj is not None:
            _visit(data, obj, file_ctx, method, types, scope, datasource_id, outcome)
        return
    if node.type == "identifier":
        _visit_bare_identifier(data, node, file_ctx, method, types, scope, outcome, write=True)
        return
    _visit(data, node, file_ctx, method, types, scope, datasource_id, outcome)


def _visit_sql(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Emit a DbOperationRef when a literal holds static SQL."""
    value = _literal_text(data, node)
    if value is None or not _SQL_START.match(value):
        return
    _emit_sql(value, node, file_ctx, method, scope, datasource_id, outcome)


def _literal_text(data: bytes, node: Node) -> str | None:
    """Inner text of one string literal, or None for anything else."""
    if node.type == "string_literal":
        raw = _text(data, node)
        if len(raw) >= 6 and raw.startswith('"""') and raw.endswith('"""'):
            return raw[3:-3]
        if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
            return raw[1:-1]
        return None
    if node.type == "text_block":
        raw = _text(data, node)
        if raw.startswith('"""'):
            raw = raw[len('"""') :]
        if raw.endswith('"""'):
            raw = raw[: -len('"""')]
        return raw
    return None


def _static_string(data: bytes, node: Node) -> str | None:
    """Fold literal-only strings; anything dynamic yields None."""
    literal = _literal_text(data, node)
    if literal is not None:
        return literal
    if node.type == "parenthesized_expression":
        for child in node.children:
            if child.is_named:
                return _static_string(data, child)
        return None
    if node.type == "binary_expression":
        children = [c for c in node.children if c.is_named]
        operator = next((c for c in node.children if not c.is_named), None)
        if operator is None or _text(data, operator) != "+":
            return None
        if len(children) != 2:
            return None
        left = _static_string(data, children[0])
        right = _static_string(data, children[1])
        if left is None or right is None:
            return None
        return left + right
    return None


def _emit_sql(
    value: str,
    node: Node,
    file_ctx: _FileCtx,
    method: _MethodCtx,
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Parse one static SQL string into a table edge with certainty."""
    keyword = _SQL_START.match(value)
    if keyword is None:
        return
    operation = DbOperation(keyword.group(1).upper())
    tables: list[str] = []
    if operation is DbOperation.INSERT:
        match = _SQL_INTO.search(value)
        if match is not None:
            tables.append(match.group(1))
    elif operation is DbOperation.UPDATE:
        match = _SQL_UPDATE.match(value)
        if match is not None and _SQL_SET.search(value, match.end()):
            tables.append(match.group(1))
    else:
        tables.extend(match.group(1) for match in _SQL_FROM.finditer(value))
    if not tables:
        return
    confidence = OutcomeStatus.RESOLVED
    if len(set(tables)) > 1 or _SQL_JOIN.search(value):
        confidence = OutcomeStatus.PARTIAL
    _emit_operation(
        file_ctx,
        node,
        method.caller,
        tables[0],
        operation,
        confidence,
        scope,
        datasource_id,
        outcome,
    )


__all__ = ["resolve_java"]
