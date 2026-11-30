"""Python static fact resolution. One file walk; calls, fields, embedded SQL.

Receivers resolve through annotations, constructor-call inference, and the
file's imports plus its module. Anything else — chained receivers, values
built inline, names outside the corpus — resolves UNRESOLVED with its display
name rather than a guess. Constructors resolve to the class symbol itself:
Python has no constructor declarations to point at. Multiply defined names
take the last definition, matching rebinding semantics.

Python differences from the Java resolver, with reasons:
- bare names never emit accesses: Python has no implicit ``self``, so a bare
  name is a local, a global, or a module member — never a field read.
- annotation-declared fields (dataclass attributes, ``x: T``) carry zero-key
  refs: the qualified name is the identity, and no span exists to hash.
- module-level statements are skipped: calls there have no function caller,
  and the model mints no module symbols to attribute them to.
- decorators are skipped wholesale: their calls run at definition time,
  under no function caller. Default values attribute to the defined function.
- comprehension and lambda scopes copy locals instead of leaking: Python
  scopes them, so the walk does too.
- ``super()`` calls resolve PARTIAL through the first resolvable base class;
  multiple inheritance beyond the first base stays UNRESOLVED.
- star imports contribute no names: without ``__all__`` knowledge any name
  could come from anywhere, so every such call stays UNRESOLVED.
- match-case bindings are not tracked: later uses of a bound name resolve
  unknown rather than silent, an honest degradation for a rare shape.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tree_sitter import Node, Tree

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
    ref: SymbolRef | None = None
    methods: dict[str, list[CodeSymbol]] = field(default_factory=dict)
    superclass: str | None = None


@dataclass
class _FileCtx:
    path: str
    data: bytes
    order: int
    module: str
    known_modules: set[str] = field(default_factory=set)
    singles: dict[str, tuple[str, str]] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)
    type_stack: list[str] = field(default_factory=list)
    callers: dict[tuple[str, int], SymbolRef] = field(default_factory=dict)
    type_refs: dict[str, SymbolRef] = field(default_factory=dict)
    field_types: dict[tuple[str, str], str] = field(default_factory=dict)
    declared_fields: set[tuple[str, str]] = field(default_factory=set)


@dataclass
class _FuncCtx:
    caller: SymbolRef
    owner: str
    locals: dict[str, str | None] = field(default_factory=dict)
    globals: set[str] = field(default_factory=set)
    function_scope: bool = True

    def child_scope(self) -> _FuncCtx:
        """Copied scope for comprehensions and lambdas. No write-back."""
        return _FuncCtx(
            caller=self.caller,
            owner=self.owner,
            locals=dict(self.locals),
            globals=set(self.globals),
            function_scope=self.function_scope,
        )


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

_SKIP_SUBTREE = frozenset({"import_statement", "import_from_statement", "decorator"})

_SELF_NAMES = frozenset({"self", "cls"})


def resolve_python(
    files: list[tuple[str, str]],
    symbols: list[CodeSymbol],
    scope: RevisionScope,
    datasource_id: str = "default",
) -> tuple[list[CallEdge], list[FieldAccess], list[DbOperationRef]]:
    """Resolve calls, field accesses, and embedded SQL over Python files.

    Files are (path, text) in walk order; only symbols from those paths feed
    the index. Output is file order, then line order, then discovery order.
    """
    types, functions = _index_types(symbols)
    callers: dict[tuple[str, str, int], SymbolRef] = {}
    type_refs: dict[tuple[str, str], SymbolRef] = {}
    for symbol in symbols:
        if symbol.kind in (SymbolKind.FUNCTION, SymbolKind.METHOD):
            callers[(symbol.path, symbol.ref.qualified_name, symbol.start_line)] = symbol.ref
        elif symbol.kind in (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM):
            type_refs[(symbol.path, symbol.ref.qualified_name)] = symbol.ref
    known_modules = {_module_of(path) for path, _ in files}
    outcome = _Outcome()
    prepared: list[tuple[_FileCtx, Node, Tree]] = []
    for order, (path, text) in enumerate(files):
        data = text.encode("utf-8")
        # Fresh parser per file and the tree travels with its nodes: roots
        # borrow from the tree, and dropping it is use-after-free.
        tree = get_parser(LanguageName.PYTHON).parse(data)
        root = tree.root_node
        file_ctx = _FileCtx(path=path, data=data, order=order, module=_module_of(path))
        file_ctx.known_modules = known_modules
        _collect_imports(data, root, file_ctx)
        _collect_members(data, root, file_ctx, types)
        prepared.append((file_ctx, root, tree))
    # Field declarations are corpus-global: a read in one file resolves a
    # field declared in another. Types resolve at collection, when the
    # defining file's imports are in scope.
    merged_declared: set[tuple[str, str]] = set()
    merged_types: dict[tuple[str, str], str] = {}
    for file_ctx, _, _ in prepared:
        merged_declared.update(file_ctx.declared_fields)
        merged_types.update(file_ctx.field_types)
    for file_ctx, root, _ in prepared:
        file_ctx.declared_fields = set(merged_declared)
        file_ctx.field_types = dict(merged_types)
        for (symbol_path, qualified, start_line), ref in callers.items():
            if symbol_path == file_ctx.path:
                file_ctx.callers[(qualified, start_line)] = ref
        for (symbol_path, qualified), ref in type_refs.items():
            if symbol_path == file_ctx.path:
                file_ctx.type_refs[qualified] = ref
        _visit(
            file_ctx.data,
            root,
            file_ctx,
            None,
            types,
            functions,
            scope,
            datasource_id,
            outcome,
        )
    outcome.calls.sort(key=lambda item: (item[0], item[1], item[2]))
    outcome.accesses.sort(key=lambda item: (item[0], item[1], item[2]))
    outcome.operations.sort(key=lambda item: (item[0], item[1], item[2]))
    return (
        [edge for _, _, _, edge in outcome.calls],
        [access for _, _, _, access in outcome.accesses],
        [operation for _, _, _, operation in outcome.operations],
    )


def _module_of(path: str) -> str:
    """Dotted module for a repo-relative path. Matches symbol extraction."""
    stem = path[: -len(".py")] if path.endswith(".py") else path
    stem = stem[2:] if stem.startswith("./") else stem
    parts = [part for part in stem.split("/") if part]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _index_types(
    symbols: list[CodeSymbol],
) -> tuple[dict[str, _TypeInfo], dict[str, CodeSymbol]]:
    """Group methods under types; module functions index separately.

    Last definition wins in both maps, matching rebinding semantics.
    """
    types: dict[str, _TypeInfo] = {}
    for symbol in symbols:
        if symbol.kind in (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM):
            info = types.setdefault(
                symbol.ref.qualified_name,
                _TypeInfo(qualified=symbol.ref.qualified_name, kind=symbol.kind),
            )
            info.ref = symbol.ref
    functions: dict[str, CodeSymbol] = {}
    for symbol in symbols:
        if symbol.kind is SymbolKind.FUNCTION:
            functions[symbol.ref.qualified_name] = symbol
        elif symbol.kind is SymbolKind.METHOD:
            # Python method symbols join with dots, unlike Java's hash:
            # shop.store.ProductStore.save lives under shop.store.ProductStore.
            owner, _, name = symbol.ref.qualified_name.rpartition(".")
            owner_info = types.get(owner)
            if owner_info is not None:
                owner_info.methods.setdefault(name, []).append(symbol)
    for info in types.values():
        for entries in info.methods.values():
            entries.sort(key=lambda entry: entry.start_line)
    return types, functions


def _collect_imports(data: bytes, root: Node, file_ctx: _FileCtx) -> None:
    """Split from-imports, plain imports, and stars. Aliases bind the alias."""

    def dotted(node: Node) -> str:
        return _flat(data, node).replace(" ", "")

    for child in root.children:
        if child.type == "import_statement":
            target = child.child_by_field_name("name")
            if target is None:
                continue
            if target.type == "aliased_import":
                name_node = target.child_by_field_name("name")
                alias_node = target.child_by_field_name("alias")
                if name_node is not None and alias_node is not None:
                    file_ctx.modules[_text(data, alias_node)] = dotted(name_node)
            elif target.type == "dotted_name":
                raw = dotted(target)
                file_ctx.modules.setdefault(raw.split(".", 1)[0], raw)
            continue
        if child.type != "import_from_statement":
            continue
        module_node: Node | None = None
        names: list[Node] = []
        for sub in child.children:
            if sub.type in ("dotted_name", "relative_import") and module_node is None:
                module_node = sub
            elif sub.is_named:
                names.append(sub)
        if module_node is None:
            continue
        module = _import_module(file_ctx.module, module_node, data)
        for name_node in names:
            if name_node.type == "wildcard_import":
                if module not in file_ctx.stars:
                    file_ctx.stars.append(module)
            elif name_node.type == "aliased_import":
                original = name_node.child_by_field_name("name")
                alias = name_node.child_by_field_name("alias")
                if original is not None and alias is not None:
                    file_ctx.singles[_text(data, alias)] = (module, dotted(original))
            elif name_node.type == "dotted_name":
                raw = dotted(name_node)
                file_ctx.singles.setdefault(raw.rsplit(".", 1)[-1], (module, raw))


def _import_module(current: str, node: Node, data: bytes) -> str:
    """Resolve an absolute or relative import to its dotted module."""
    if node.type == "dotted_name":
        return _flat(data, node).replace(" ", "")
    text = _flat(data, node)
    level = len(text) - len(text.lstrip("."))
    rest = text.lstrip(".")
    package = current.rpartition(".")[0]
    for _ in range(level - 1):
        package = package.rpartition(".")[0]
    if package and rest:
        return f"{package}.{rest}"
    return rest or package


def _collect_members(
    data: bytes,
    root: Node,
    file_ctx: _FileCtx,
    types: dict[str, _TypeInfo],
) -> None:
    """Pre-walk: superclass links, class-level and self-assigned fields."""

    def qualified(stack: list[str]) -> str:
        if file_ctx.module:
            return ".".join([file_ctx.module, *stack])
        return ".".join(stack)

    def visit_body(node: Node, owner: str) -> None:
        for child in node.children:
            if child.type == "decorated_definition":
                for sub in child.children:
                    if sub.type == "class_definition":
                        visit_type(sub, owner)
            elif child.type == "class_definition":
                visit_type(child, owner)
            elif child.type in ("assignment", "augmented_assignment"):
                _record_class_field(data, child, file_ctx, owner, types)
            elif child.type == "function_definition":
                _scan_self_fields(data, child, file_ctx, owner, types)
            elif child.type not in ("import_statement", "import_from_statement"):
                visit_body(child, owner)

    def visit_type(node: Node, parent_owner: str) -> None:
        _ = parent_owner
        name_node = node.child_by_field_name("name")
        name = _text(data, name_node) if name_node is not None else ""
        stack = list(file_ctx.type_stack)
        head = qualified(stack)
        owner = f"{head}.{name}" if head else name
        bases: list[str] = []
        for child in node.children:
            if child.type == "argument_list":
                for base in child.children:
                    if base.is_named:
                        bases.append(_flat(data, base))
        info = types.get(owner)
        if info is not None:
            for raw in bases:
                resolved = _resolve_type_name(file_ctx, raw, types)
                if resolved is not None:
                    info.superclass = resolved
                    break
        body = node.child_by_field_name("body")
        if body is not None:
            file_ctx.type_stack.append(name)
            visit_body(body, owner)
            file_ctx.type_stack.pop()

    for child in root.children:
        if child.type == "class_definition":
            visit_type(child, "")
        elif child.type == "decorated_definition":
            for sub in child.children:
                if sub.type == "class_definition":
                    visit_type(sub, "")


def _scan_self_fields(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    owner: str,
    types: dict[str, _TypeInfo],
) -> None:
    """Record self/cls attribute assignments as declared fields of the owner.

    Only the method's own body is scanned; nested definitions own their
    scope, matching the walk's treatment of nested functions. Types resolve
    now, when the defining file's imports are in scope.
    """
    target = node
    if node.type == "decorated_definition":
        definitions = [child for child in node.children if child.type == "function_definition"]
        if not definitions:
            return
        target = definitions[0]
    body = target.child_by_field_name("body")
    if body is not None:
        _scan_block(data, body, file_ctx, owner, types)


def _scan_block(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    owner: str,
    types: dict[str, _TypeInfo],
) -> None:
    """Record self-rooted assignments, stopping at nested definitions."""
    if node.type in ("class_definition", "function_definition", "decorated_definition", "lambda"):
        return
    if node.type in ("assignment", "augmented_assignment"):
        left = node.child_by_field_name("left")
        if left is not None:
            _record_self_target(data, left, file_ctx, owner, types)
    for child in node.children:
        _scan_block(data, child, file_ctx, owner, types)


def _record_self_target(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    owner: str,
    types: dict[str, _TypeInfo],
) -> None:
    """Record one self-rooted write target with its resolved type, if any."""
    if node.type == "attribute":
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute")
        if (
            obj is not None
            and attr is not None
            and obj.type == "identifier"
            and _text(data, obj) in _SELF_NAMES
        ):
            name = _text(data, attr)
            file_ctx.declared_fields.add((owner, name))
            parent = node.parent
            annotation: Node | None = None
            if parent is not None and parent.type == "assignment":
                annotation = parent.child_by_field_name("type")
            raw = _flat(data, annotation) if annotation is not None else ""
            file_ctx.field_types[(owner, name)] = _resolve_type_name(file_ctx, raw, types) or ""
    elif node.type in ("tuple", "pattern_list", "tuple_pattern", "list_pattern"):
        for child in node.children:
            if child.is_named:
                _record_self_target(data, child, file_ctx, owner, types)


def _record_class_field(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    owner: str,
    types: dict[str, _TypeInfo],
) -> None:
    """Record a class-level name as a declared field with its resolved type."""
    left = node.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return
    name = _text(data, left)
    file_ctx.declared_fields.add((owner, name))
    annotation = node.child_by_field_name("type")
    raw = _flat(data, annotation) if annotation is not None else ""
    file_ctx.field_types[(owner, name)] = _resolve_type_name(file_ctx, raw, types) or ""


def _normalize_type(raw: str) -> str:
    """Strip generics and None-unions down to a single bare name."""
    cleaned = raw.split("<", 1)[0].strip()
    cleaned = cleaned.split("[", 1)[0].strip()
    parts = [part.strip() for part in re.split(r"\|", cleaned) if part.strip()]
    parts = [part for part in parts if part != "None"]
    if len(parts) != 1:
        return ""
    return parts[0]


def _resolve_type_name(file_ctx: _FileCtx, raw: str, types: dict[str, _TypeInfo]) -> str | None:
    """Resolve a type as written to its qualified name, or None."""
    cleaned = _normalize_type(raw)
    if not cleaned or cleaned in ("None", "Any", "object"):
        return None
    if "." in cleaned:
        head, _, _ = cleaned.partition(".")
        if head in file_ctx.modules:
            return None
        if cleaned in types:
            return cleaned
        cleaned = cleaned.rsplit(".", 1)[-1]
    for bound, (module, original) in file_ctx.singles.items():
        if bound == cleaned:
            candidate = f"{module}.{original.rsplit('.', 1)[-1]}"
            if candidate in types:
                return candidate
            if module in file_ctx.known_modules:
                return None
            return candidate
    if file_ctx.module:
        candidate = f"{file_ctx.module}.{cleaned}"
        if candidate in types:
            return candidate
    nested = sorted(name for name in types if name == cleaned or name.endswith(f".{cleaned}"))
    if len(nested) == 1:
        return nested[0]
    return None


def _type_caller(file_ctx: _FileCtx, owner: str, scope: RevisionScope) -> SymbolRef:
    """Caller identity for class-level statements: the enclosing type.

    Falls back to a zero content key when the type symbol is absent; the
    edge still records the true qualified name rather than vanishing.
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


def _owner_name(file_ctx: _FileCtx) -> str:
    """Qualified name of the innermost enclosing class, or the module."""
    if file_ctx.module and file_ctx.type_stack:
        return f"{file_ctx.module}." + ".".join(file_ctx.type_stack)
    if file_ctx.type_stack:
        return ".".join(file_ctx.type_stack)
    return file_ctx.module


def _visit(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx | None,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk one subtree. Definitions set context; bodies emit facts."""
    node_type = node.type
    if node_type == "class_definition":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            file_ctx.type_stack.append(_text(data, name_node))
        owner = _owner_name(file_ctx)
        if func is None or not func.function_scope:
            caller = _type_caller(file_ctx, owner, scope)
            class_func = _FuncCtx(caller=caller, owner=owner, function_scope=False)
            body = node.child_by_field_name("body")
            if body is not None:
                _visit_block(
                    data,
                    body,
                    file_ctx,
                    class_func,
                    types,
                    functions,
                    scope,
                    datasource_id,
                    outcome,
                )
        else:
            for child in node.children:
                _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        if name_node is not None:
            file_ctx.type_stack.pop()
        return
    if node_type == "function_definition":
        _visit_function(data, node, file_ctx, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "decorated_definition":
        for child in node.children:
            if child.type != "decorator":
                _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if func is None:
        for child in node.children:
            _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type in _SKIP_SUBTREE:
        return
    if node_type == "call":
        _visit_call(data, node, file_ctx, func, types, functions, scope, outcome)
        for child in node.children:
            _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "attribute":
        parent = node.parent
        function = parent.child_by_field_name("function") if parent is not None else None
        if (
            parent is not None
            and parent.type == "call"
            and function is not None
            and (function.start_byte, function.end_byte) == (node.start_byte, node.end_byte)
        ):
            # Method name in call position: the call edge covers it, so only
            # the receiver is walked here, never emitted as a field read.
            obj = node.child_by_field_name("object")
            if obj is not None:
                _visit(data, obj, file_ctx, func, types, functions, scope, datasource_id, outcome)
            return
        _visit_attribute(data, node, file_ctx, func, types, scope, outcome, write=False)
        obj = node.child_by_field_name("object")
        if obj is not None:
            _visit(data, obj, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type in ("assignment", "augmented_assignment"):
        _visit_assignment(
            data, node, file_ctx, func, types, functions, scope, datasource_id, outcome
        )
        return
    if node_type == "delete_statement":
        for child in node.children:
            if child.is_named:
                _visit_write_target(
                    data, child, file_ctx, func, types, functions, scope, datasource_id, outcome
                )
        return
    if node_type == "identifier":
        return
    if node_type in ("string", "concatenated_string"):
        _visit_sql(data, node, file_ctx, func, scope, datasource_id, outcome)
        for child in node.children:
            if child.type == "interpolation":
                _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "binary_operator":
        folded = _static_string(data, node)
        if folded is not None and _SQL_START.match(folded):
            _emit_sql(folded, node, file_ctx, func, scope, datasource_id, outcome)
            return
    if node_type == "for_statement":
        _visit_for(data, node, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "for_in_clause":
        right = node.child_by_field_name("right")
        if right is not None:
            _visit(data, right, file_ctx, func, types, functions, scope, datasource_id, outcome)
        left = node.child_by_field_name("left")
        if left is not None:
            _bind_target(
                data, left, file_ctx, func, None, types, functions, scope, datasource_id, outcome
            )
        return
    if node_type == "with_statement":
        for child in node.children:
            if child.type == "with_clause":
                for item in child.children:
                    if item.type == "with_item":
                        _visit_with_item(
                            data,
                            item,
                            file_ctx,
                            func,
                            types,
                            functions,
                            scope,
                            datasource_id,
                            outcome,
                        )
                    else:
                        _visit(
                            data,
                            item,
                            file_ctx,
                            func,
                            types,
                            functions,
                            scope,
                            datasource_id,
                            outcome,
                        )
            else:
                _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "except_clause":
        for child in node.children:
            if child.type == "as_pattern":
                for sub in child.children:
                    if sub.type == "as_pattern_target":
                        for target in sub.children:
                            if target.is_named:
                                func.locals.setdefault(_text(data, target), None)
                    elif sub.type not in ("tuple",):
                        _visit(
                            data,
                            sub,
                            file_ctx,
                            func,
                            types,
                            functions,
                            scope,
                            datasource_id,
                            outcome,
                        )
            elif child.type == "block":
                _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type in ("global_statement", "nonlocal_statement"):
        for child in node.children:
            if child.type == "identifier":
                func.globals.add(_text(data, child))
        return
    if node_type == "named_expression":
        _visit_named(data, node, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node_type == "lambda":
        child_func = func.child_scope()
        for child in node.children:
            if child.type == "lambda_parameters":
                for param in child.children:
                    _register_lambda_param(data, param, child_func)
            elif child.is_named:
                _visit(
                    data,
                    child,
                    file_ctx,
                    child_func,
                    types,
                    functions,
                    scope,
                    datasource_id,
                    outcome,
                )
        return
    if node_type in (
        "list_comprehension",
        "set_comprehension",
        "dictionary_comprehension",
        "generator_expression",
    ):
        scoped = func.child_scope()
        for child in node.children:
            _visit(data, child, file_ctx, scoped, types, functions, scope, datasource_id, outcome)
        return
    for child in node.children:
        _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_function(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Open a function context with annotated parameters, then walk the body."""
    _ = functions
    owner = _owner_name(file_ctx)
    name_node = node.child_by_field_name("name")
    name = _text(data, name_node) if name_node is not None else ""
    # Dotted for both methods and functions, matching symbol extraction.
    qualified = f"{owner}.{name}" if owner else name
    method_owner = owner if file_ctx.type_stack else ""
    caller = file_ctx.callers.get((qualified, node.start_point.row + 1))
    if caller is None:
        caller = SymbolRef(
            scope=scope,
            path=file_ctx.path,
            qualified_name=qualified,
            kind=SymbolKind.METHOD if method_owner else SymbolKind.FUNCTION,
        )
    func = _FuncCtx(caller=caller, owner=method_owner)
    parameters = node.child_by_field_name("parameters")
    if parameters is not None:
        for param in parameters.children:
            _register_param(
                data, param, file_ctx, func, types, scope, functions, datasource_id, outcome
            )
    body = node.child_by_field_name("body")
    if body is not None:
        _visit_block(data, body, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_block(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk a block with the ambient function context."""
    for child in node.children:
        _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _register_param(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    functions: dict[str, CodeSymbol],
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Record one parameter's type; default values walk under the function."""
    if node.type == "identifier":
        name = _text(data, node)
        if name in _SELF_NAMES:
            func.locals.setdefault(name, func.owner or None)
        else:
            func.locals.setdefault(name, None)
        return
    if node.type in ("list_splat_parameter", "dictionary_splat_parameter"):
        for child in node.children:
            if child.type == "identifier":
                func.locals.setdefault(_text(data, child), None)
        return
    if node.type not in ("typed_parameter", "default_parameter", "typed_default_parameter"):
        return
    name_node: Node | None = None
    annotation: Node | None = None
    value: Node | None = None
    for child in node.children:
        if child.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            for sub in child.children:
                if sub.type == "identifier" and name_node is None:
                    name_node = sub
        elif child.type == "identifier" and name_node is None:
            name_node = child
        elif child.type == "type" and annotation is None:
            annotation = child
        elif child.is_named and value is None:
            value = child
    if name_node is not None:
        name = _text(data, name_node)
        if name in _SELF_NAMES:
            func.locals[name] = func.owner or None
        else:
            raw = _flat(data, annotation) if annotation is not None else ""
            func.locals[name] = _resolve_type_name(file_ctx, raw, types) if raw else None
    if value is not None:
        _visit(data, value, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _register_lambda_param(data: bytes, node: Node, func: _FuncCtx) -> None:
    """Record one lambda parameter as an unknown-typed local."""
    if node.type == "identifier":
        func.locals[_text(data, node)] = None
    elif node.type == "default_parameter":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            func.locals[_text(data, name_node)] = None
    else:
        for child in node.children:
            if child.type == "identifier":
                func.locals.setdefault(_text(data, child), None)
                break


def _visit_assignment(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Bind assignment targets, then walk the value. Class level skips names."""
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    annotation = node.child_by_field_name("type")
    if left is None:
        if right is not None:
            _visit(data, right, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if not func.function_scope:
        if right is not None:
            _visit(data, right, file_ctx, func, types, functions, scope, datasource_id, outcome)
        if left.type in ("attribute", "subscript"):
            _visit_write_target(
                data, left, file_ctx, func, types, functions, scope, datasource_id, outcome
            )
        return
    raw = _flat(data, annotation) if annotation is not None else ""
    inferred = _resolve_type_name(file_ctx, raw, types) if raw else None
    if inferred is None and right is not None:
        inferred = _infer_type(data, right, file_ctx, func, types)
    _bind_target(
        data, left, file_ctx, func, inferred, types, functions, scope, datasource_id, outcome
    )
    if right is not None:
        _visit(data, right, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _infer_type(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
) -> str | None:
    """Infer a value's type from constructor calls; anything else is unknown."""
    if node.type != "call":
        return None
    function = node.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "identifier":
        return _resolve_bare_type(data, function, file_ctx, func, types)
    if function.type == "attribute":
        obj = function.child_by_field_name("object")
        if obj is not None and obj.type == "identifier":
            return _resolve_bare_type(data, obj, file_ctx, func, types)
    return None


def _resolve_bare_type(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
) -> str | None:
    """Resolve a bare name used as a value to its qualified type, or None."""
    name = _text(data, node)
    if name in func.locals:
        return func.locals[name]
    if name in _SELF_NAMES:
        return func.owner or None
    return _resolve_type_name(file_ctx, name, types)


def _bind_target(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    inferred: str | None,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Bind a plain target, or walk an attribute/subscript target as a write."""
    if node.type == "identifier":
        name = _text(data, node)
        if name in func.globals or name in _SELF_NAMES:
            return
        func.locals[name] = inferred
        return
    if node.type in ("tuple", "pattern_list", "tuple_pattern", "list_pattern"):
        for child in node.children:
            if child.is_named:
                _bind_target(
                    data,
                    child,
                    file_ctx,
                    func,
                    None,
                    types,
                    functions,
                    scope,
                    datasource_id,
                    outcome,
                )
        return
    if node.type == "named_expression":
        _visit_named(data, node, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    _visit_write_target(data, node, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_write_target(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk an assignment left side, marking field writes."""
    if node.type == "attribute":
        _visit_attribute(data, node, file_ctx, func, types, scope, outcome, write=True)
        obj = node.child_by_field_name("object")
        if obj is not None:
            _visit(data, obj, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if node.type == "identifier":
        name = _text(data, node)
        if name in func.locals or name in func.globals or name in _SELF_NAMES:
            return
        if func.function_scope:
            _emit_unknown_access(file_ctx, node, func, name, outcome)
        return
    _visit(data, node, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_for(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Bind a for target as unknown, then walk the iterable and body."""
    named = [child for child in node.children if child.is_named and child.type != "block"]
    body = next((child for child in node.children if child.type == "block"), None)
    if not named:
        if body is not None:
            _visit(data, body, file_ctx, func, types, functions, scope, datasource_id, outcome)
        return
    if len(named) > 1:
        *targets, iterable = named
        _visit(data, iterable, file_ctx, func, types, functions, scope, datasource_id, outcome)
        for target in targets:
            _bind_target(
                data, target, file_ctx, func, None, types, functions, scope, datasource_id, outcome
            )
    else:
        _visit(data, named[0], file_ctx, func, types, functions, scope, datasource_id, outcome)
    if body is not None:
        _visit(data, body, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_with_item(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Walk a with-item value, then bind its target as unknown."""
    for child in node.children:
        if child.type == "as_pattern":
            for sub in child.children:
                if sub.type == "as_pattern_target":
                    for target in sub.children:
                        if target.is_named:
                            _bind_target(
                                data,
                                target,
                                file_ctx,
                                func,
                                None,
                                types,
                                functions,
                                scope,
                                datasource_id,
                                outcome,
                            )
                else:
                    _visit(
                        data, sub, file_ctx, func, types, functions, scope, datasource_id, outcome
                    )
        else:
            _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)


def _visit_named(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Bind a walrus target, then walk its value."""
    children = [child for child in node.children if child.is_named]
    if len(children) >= 2:
        inferred = _infer_type(data, children[1], file_ctx, func, types)
        _bind_target(
            data,
            children[0],
            file_ctx,
            func,
            inferred,
            types,
            functions,
            scope,
            datasource_id,
            outcome,
        )
        _visit(data, children[1], file_ctx, func, types, functions, scope, datasource_id, outcome)
    else:
        for child in children:
            _visit(data, child, file_ctx, func, types, functions, scope, datasource_id, outcome)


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
    func: _FuncCtx,
    display: str,
    outcome: _Outcome,
) -> None:
    """Record one UNRESOLVED call edge with its display name."""
    _emit_call(file_ctx, node, func.caller, None, display, OutcomeStatus.UNRESOLVED, outcome)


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


def _emit_unknown_access(
    file_ctx: _FileCtx,
    node: Node,
    func: _FuncCtx,
    name: str,
    outcome: _Outcome,
) -> None:
    """Record one UNRESOLVED write to a name no scope owns."""
    _emit_access(file_ctx, node, func.caller, None, name, OutcomeStatus.UNRESOLVED, True, outcome)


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


def _field_ref(
    file_ctx: _FileCtx,
    owner: str,
    name: str,
    scope: RevisionScope,
    types: dict[str, _TypeInfo],
) -> tuple[SymbolRef | None, OutcomeStatus]:
    """Identity for a declared field, or UNRESOLVED when never declared.

    Annotation-declared fields without their own symbol span use a natural
    qualified identity, and RESOLVED reports that
    the name is a known field of the type rather than a guess. Field refs
    join with a hash (``Type#name``) while method symbols join with dots,
    so a field can never collide with a same-named method.
    """
    seen: set[str] = set()
    current: str | None = owner
    depth = 0
    while current is not None and current not in seen:
        seen.add(current)
        if (current, name) in file_ctx.declared_fields:
            ref = SymbolRef(
                scope=scope,
                path=file_ctx.path,
                qualified_name=f"{current}#{name}",
                kind=SymbolKind.FIELD,
            )
            if depth > 0:
                return ref, OutcomeStatus.PARTIAL
            return ref, OutcomeStatus.RESOLVED
        info = types.get(current)
        current = info.superclass if info is not None else None
        depth += 1
    return None, OutcomeStatus.UNRESOLVED


def _find_method(
    types: dict[str, _TypeInfo], qualified: str, name: str
) -> tuple[SymbolRef | None, OutcomeStatus]:
    """Look up a method through the first-base chain. Last definition wins.

    Own-type matches resolve; inherited members resolve PARTIAL because the
    runtime target may differ from the static one.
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
            if depth > 0:
                return candidates[-1].ref, OutcomeStatus.PARTIAL
            return candidates[-1].ref, OutcomeStatus.RESOLVED
        current = info.superclass
        depth += 1
    return None, OutcomeStatus.UNRESOLVED


def _visit_call(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
    outcome: _Outcome,
) -> None:
    """Resolve one call site: receiver type, then method, then certainty."""
    function = node.child_by_field_name("function")
    if function is None:
        return
    if function.type == "identifier":
        name = _text(data, function)
        ref, status = _find_bare(file_ctx, func, name, types, functions, scope)
        _emit_call(
            file_ctx,
            node,
            func.caller,
            ref,
            name,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if function.type != "attribute":
        display = f"{_flat(data, function)}(...)"
        _emit_unresolved(file_ctx, node, func, display, outcome)
        return
    obj = function.child_by_field_name("object")
    attr = function.child_by_field_name("attribute")
    if obj is None or attr is None:
        return
    name = _text(data, attr)
    if obj.type == "identifier" and _text(data, obj) in _SELF_NAMES:
        owner = func.owner or None
        display = f"{_text(data, obj)}.{name}"
        if owner is None or not func.function_scope:
            _emit_unresolved(file_ctx, node, func, display, outcome)
            return
        ref, status = _find_method(types, owner, name)
        _emit_call(
            file_ctx,
            node,
            func.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if obj.type == "identifier":
        target_name = _text(data, obj)
        display = f"{target_name}.{name}"
        if target_name in file_ctx.modules:
            _emit_unresolved(file_ctx, node, func, display, outcome)
            return
        target_type = _resolve_receiver_type(data, obj, file_ctx, func, types)
        if target_type is None:
            _emit_unresolved(file_ctx, node, func, display, outcome)
            return
        ref, status = _find_method(types, target_type, name)
        if ref is None and name == target_type.rsplit(".", 1)[-1]:
            nested = f"{target_type}.{name}"
            if nested in types and types[nested].ref is not None:
                ref, status = types[nested].ref, OutcomeStatus.RESOLVED
        _emit_call(
            file_ctx,
            node,
            func.caller,
            ref,
            display,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    if obj.type == "call" and _is_super_call(data, obj):
        owner = func.owner or None
        display = f"{_flat(data, obj)}.{name}"
        info = types.get(owner) if owner is not None else None
        parent = info.superclass if info is not None else None
        if parent is None:
            _emit_unresolved(file_ctx, node, func, display, outcome)
            return
        ref, _ = _find_method(types, parent, name)
        _emit_call(
            file_ctx,
            node,
            func.caller,
            ref,
            display,
            OutcomeStatus.PARTIAL if ref is not None else OutcomeStatus.UNRESOLVED,
            outcome,
        )
        return
    display = f"{_flat(data, obj)}.{name}"
    _emit_unresolved(file_ctx, node, func, display, outcome)


def _is_super_call(data: bytes, node: Node) -> bool:
    """Whether a call node is a bare super(...) invocation."""
    function = node.child_by_field_name("function")
    return (
        function is not None and function.type == "identifier" and _text(data, function) == "super"
    )


def _find_bare(
    file_ctx: _FileCtx,
    func: _FuncCtx,
    name: str,
    types: dict[str, _TypeInfo],
    functions: dict[str, CodeSymbol],
    scope: RevisionScope,
) -> tuple[SymbolRef | None, OutcomeStatus]:
    """Resolve a bare call: module function, imported function, or class ctor."""
    _ = scope
    if name in file_ctx.modules or name == "super":
        return None, OutcomeStatus.UNRESOLVED
    if name in func.locals or name in func.globals:
        return None, OutcomeStatus.UNRESOLVED
    if file_ctx.module:
        candidate = f"{file_ctx.module}.{name}"
        found = functions.get(candidate)
        if found is not None:
            return found.ref, OutcomeStatus.RESOLVED
        info = types.get(candidate)
        if info is not None and info.ref is not None:
            return info.ref, OutcomeStatus.RESOLVED
    if name in file_ctx.singles:
        module, original = file_ctx.singles[name]
        candidate = f"{module}.{original.rsplit('.', 1)[-1]}"
        found = functions.get(candidate)
        if found is not None:
            return found.ref, OutcomeStatus.RESOLVED
        info = types.get(candidate)
        if info is not None and info.ref is not None:
            return info.ref, OutcomeStatus.RESOLVED
    if func.owner:
        method_ref, status = _find_method(types, func.owner, name)
        if method_ref is not None:
            return method_ref, status
    return None, OutcomeStatus.UNRESOLVED


def _resolve_receiver_type(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
) -> str | None:
    """Resolve a value expression to its qualified type, or None."""
    if node.type == "identifier":
        name = _text(data, node)
        if name in func.locals:
            return func.locals[name]
        if name in func.globals:
            return None
        if name in _SELF_NAMES:
            return func.owner or None
        if name in file_ctx.modules:
            return None
        return _resolve_type_name(file_ctx, name, types)
    if node.type == "parenthesized_expression":
        for child in node.children:
            if child.is_named:
                return _resolve_receiver_type(data, child, file_ctx, func, types)
        return None
    if node.type == "attribute":
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute")
        if obj is None or attr is None:
            return None
        obj_type = _resolve_receiver_type(data, obj, file_ctx, func, types)
        if obj_type is None:
            return None
        return _field_declared_type(file_ctx, obj_type, _text(data, attr), types)
    if node.type == "call":
        return _infer_type(data, node, file_ctx, func, types)
    return None


def _field_declared_type(
    file_ctx: _FileCtx,
    owner: str,
    name: str,
    types: dict[str, _TypeInfo],
) -> str | None:
    """Declared type of a field, resolved at collection; None when unknown."""
    _ = types
    if (owner, name) not in file_ctx.declared_fields:
        return None
    return file_ctx.field_types.get((owner, name)) or None


def _visit_attribute(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    types: dict[str, _TypeInfo],
    scope: RevisionScope,
    outcome: _Outcome,
    write: bool,
) -> None:
    """Resolve one attribute node to its declaring class."""
    obj = node.child_by_field_name("object")
    attr = node.child_by_field_name("attribute")
    if obj is None or attr is None:
        return
    name = _text(data, attr)
    if obj.type == "identifier" and _text(data, obj) in _SELF_NAMES:
        owner = func.owner or None
        if owner is None or not func.function_scope:
            return
        ref, status = _field_ref(file_ctx, owner, name, scope, types)
        _emit_access(file_ctx, node, func.caller, ref, name, status, write, outcome)
        return
    if obj.type == "identifier":
        target_name = _text(data, obj)
        if target_name in file_ctx.modules:
            return
        if target_name in func.locals:
            target_type = func.locals[target_name]
        elif target_name in func.globals:
            return
        else:
            target_type = _resolve_type_name(file_ctx, target_name, types)
            if target_type is not None and target_type in types:
                ref, status = _field_ref(file_ctx, target_type, name, scope, types)
                if ref is None:
                    return
                _emit_access(file_ctx, node, func.caller, ref, name, status, write, outcome)
                return
            target_type = None
        if target_type is None:
            _emit_access(
                file_ctx, node, func.caller, None, name, OutcomeStatus.UNRESOLVED, write, outcome
            )
            return
        ref, status = _field_ref(file_ctx, target_type, name, scope, types)
        _emit_access(
            file_ctx,
            node,
            func.caller,
            ref,
            name,
            status if ref is not None else OutcomeStatus.UNRESOLVED,
            write,
            outcome,
        )
        return
    sub_type = _resolve_receiver_type(data, obj, file_ctx, func, types)
    if sub_type is not None:
        ref, status = _field_ref(file_ctx, sub_type, name, scope, types)
        if ref is not None:
            _emit_access(file_ctx, node, func.caller, ref, name, status, write, outcome)


def _visit_sql(
    data: bytes,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
    scope: RevisionScope,
    datasource_id: str,
    outcome: _Outcome,
) -> None:
    """Emit a DbOperationRef when a literal holds static SQL."""
    value = _static_string(data, node)
    if value is None or not _SQL_START.match(value):
        return
    _emit_sql(value, node, file_ctx, func, scope, datasource_id, outcome)


def _static_string(data: bytes, node: Node) -> str | None:
    """Fold literal-only strings; anything dynamic yields None."""
    if node.type == "string":
        parts: list[str] = []
        for child in node.children:
            if child.type == "interpolation":
                return None
            if child.type == "string_content":
                parts.append(_text(data, child))
        return "".join(parts)
    if node.type == "concatenated_string":
        folded: list[str] = []
        for child in node.children:
            part = _static_string(data, child)
            if part is None:
                return None
            folded.append(part)
        return "".join(folded)
    if node.type == "parenthesized_expression":
        for child in node.children:
            if child.is_named:
                return _static_string(data, child)
        return None
    if node.type == "binary_operator":
        operator = next((c for c in node.children if not c.is_named), None)
        if operator is None or _text(data, operator) != "+":
            return None
        named = [c for c in node.children if c.is_named]
        if len(named) != 2:
            return None
        left = _static_string(data, named[0])
        right = _static_string(data, named[1])
        if left is None or right is None:
            return None
        return left + right
    return None


def _emit_sql(
    value: str,
    node: Node,
    file_ctx: _FileCtx,
    func: _FuncCtx,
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
        if match is not None:
            tables.append(match.group(1))
    else:
        tables.extend(match.group(1) for match in _SQL_FROM.finditer(value))
    if not tables:
        return
    confidence = OutcomeStatus.RESOLVED
    if len(set(tables)) > 1 or _SQL_JOIN.search(value):
        confidence = OutcomeStatus.PARTIAL
    _emit_operation(
        file_ctx, node, func.caller, tables[0], operation, confidence, scope, datasource_id, outcome
    )


__all__ = ["resolve_python"]
