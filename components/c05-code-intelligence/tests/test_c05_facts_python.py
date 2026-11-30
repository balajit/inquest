"""Python facts unit tests: calls, self-attribute accesses, and embedded SQL."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel import (
    CallEdge,
    CodeFactsDocument,
    CodeFactsPort,
    CodeFactsRequest,
    DbOperation,
    DbOperationRef,
    FieldAccess,
    OutcomeStatus,
    RevisionScope,
    build_code_intelligence_services,
    parse_source,
    resolve_facts,
)

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"
_SHOP = _FIXTURES / "sample-python"


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def _document(path: str, text: str) -> CodeFactsDocument:
    return CodeFactsDocument(path=path, text=text)


def _resolve(
    files: list[tuple[str, str]], datasource_id: str = "default"
) -> tuple[list[CallEdge], list[FieldAccess], list[DbOperationRef]]:
    scope = _scope()
    symbols = []
    for path, text in files:
        symbols.extend(parse_source(scope, path, text).symbols)
    documents = [_document(path, text) for path, text in files]
    result = resolve_facts(documents, symbols, scope, datasource_id)
    return result.calls, result.field_accesses, result.db_operations


def _project_documents() -> list[CodeFactsDocument]:
    return [
        _document(str(path.relative_to(_SHOP)), path.read_text())
        for path in sorted(_SHOP.rglob("*.py"))
    ]


def _by_name(calls: list[CallEdge], name: str) -> list[CallEdge]:
    return [call for call in calls if call.callee_name == name]


def test_fixture_project_counts() -> None:
    """The shop corpus yields 26 calls, 18 accesses, and no SQL."""
    scope = _scope()
    documents = _project_documents()
    symbols = []
    for document in documents:
        symbols.extend(parse_source(scope, document.path, document.text).symbols)
    result = resolve_facts(documents, symbols, scope)
    assert len(result.calls) == 26
    assert len(result.field_accesses) == 18
    assert result.db_operations == []


def test_cross_module_calls_resolve() -> None:
    """Imported functions and classes resolve across files; same-module too."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (load_catalog,) = _by_name(calls, "load_catalog")
    assert load_catalog.status is OutcomeStatus.RESOLVED
    assert load_catalog.callee is not None
    assert load_catalog.callee.qualified_name == "shop.store.load_catalog"
    (checkout,) = _by_name(calls, "checkout")
    assert checkout.status is OutcomeStatus.RESOLVED
    (ctor,) = [call for call in calls if call.callee_name == "Product" and call.line == 35]
    assert ctor.status is OutcomeStatus.RESOLVED
    assert ctor.callee is not None
    assert ctor.callee.qualified_name == "shop.models.Product"
    (pricing,) = _by_name(calls, "PricingService")
    assert pricing.status is OutcomeStatus.RESOLVED


def test_annotated_receivers_resolve() -> None:
    """Annotated locals and params carry their types into receivers."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (find,) = _by_name(calls, "store.find")
    assert find.status is OutcomeStatus.RESOLVED
    assert find.callee is not None
    assert find.callee.qualified_name == "shop.store.ProductStore.find"
    assert find.caller.qualified_name == "shop.service.checkout"
    assert find.caller.path == "shop/service.py"
    (total,) = _by_name(calls, "product.total")
    assert total.status is OutcomeStatus.RESOLVED


def test_chained_receivers_stay_unresolved() -> None:
    """Inline construction and qualified chains never resolve, but name themselves."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert _by_name(calls, "PricingService().with_tax")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "product.status.is_buyable")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "json.loads(raw).items")[0].status is OutcomeStatus.UNRESOLVED


def test_self_fields_and_declared_annotations() -> None:
    """Self-assigned writes flag W; annotation-declared reads resolve."""
    _, accesses, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    writes = {(access.name, access.line) for access in accesses if access.write}
    assert ("tax_rate", 11) in writes
    assert ("_rows", 12) in writes
    reads = {(access.name, access.line) for access in accesses if not access.write}
    assert ("tax_rate", 15) in reads
    assert ("_rows", 16) in reads
    assert ("sku", 16) in reads
    assert ("price_cents", 30) in reads
    assert ("status", 28) in reads
    for access in accesses:
        if access.name in ("tax_rate", "_rows", "sku", "price_cents", "status"):
            if access.status is OutcomeStatus.RESOLVED:
                assert access.field is not None


def test_unknown_receivers_stay_unresolved() -> None:
    """Dict methods, comprehension variables, and untyped args never resolve."""
    calls, accesses, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert _by_name(calls, "self._rows.get")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "parser.add_argument")[0].status is OutcomeStatus.UNRESOLVED
    (status,) = [a for a in accesses if a.name == "status" and a.line == 24]
    assert status.status is OutcomeStatus.UNRESOLVED


def test_bare_names_never_emit() -> None:
    """Python has no implicit self: bare names are locals, never field edges."""
    _, accesses, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert all(access.name != "store" for access in accesses)
    assert all(access.name != "product" for access in accesses)
    assert all(access.name != "args" for access in accesses)


def test_method_names_in_call_position_are_not_accesses() -> None:
    """The call edge covers a method name; no duplicate field access emits."""
    _, accesses, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert all(
        access.name
        not in (
            "find",
            "total",
            "save",
            "add_argument",
            "parse_args",
            "get",
            "values",
            "items",
            "dumps",
            "loads",
            "is_buyable",
            "with_tax",
            "checkout",
            "load_catalog",
        )
        for access in accesses
    )


def test_module_level_statements_are_skipped() -> None:
    """Module bodies have no caller, so main() and SystemExit leave no edges."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert _by_name(calls, "main") == []
    assert _by_name(calls, "SystemExit") == []


def test_service_implements_port_for_python() -> None:
    """The builder exposes facts; non-Python documents contribute nothing."""
    _, facts, _, _, _, _ = build_code_intelligence_services()
    assert isinstance(facts, CodeFactsPort)
    request = CodeFactsRequest(
        scope=_scope(),
        documents=[_document("notes.txt", "store.save(coffee)")],
    )
    result = facts.resolve(request)
    assert result.calls == [] and result.field_accesses == [] and result.db_operations == []


_BASE = """class Base:
    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.count = 0
    def ping(self) -> str:
        return "pong"
    @staticmethod
    def make(name: str) -> str:
        return name
"""


_CHILD = """from pkg.base import Base
from pkg.helper import help as assist
from pkg import util
import external
class Child(Base):
    def __init__(self, seed: int) -> None:
        super().__init__(seed)
        self.extra = assist(str(seed))
    def run(self) -> str:
        self.count += 1
        del self.extra
        return Base.make(self.ping())
"""


def test_super_and_inherited_members_are_partial() -> None:
    """super() pins the ancestor as PARTIAL; inherited members resolve PARTIAL."""
    calls, accesses, _ = _resolve([("pkg/base.py", _BASE), ("pkg/child.py", _CHILD)])
    (up,) = _by_name(calls, "super().__init__")
    assert up.status is OutcomeStatus.PARTIAL
    assert up.callee is not None
    assert up.callee.qualified_name == "pkg.base.Base.__init__"
    (ping,) = _by_name(calls, "self.ping")
    assert ping.status is OutcomeStatus.PARTIAL
    writes = {a.line for a in accesses if a.name == "count" and a.write}
    assert writes == {4, 10}
    assert all(
        a.status is OutcomeStatus.RESOLVED for a in accesses if a.name == "count" and a.write
    )


def test_import_aliases_and_modules() -> None:
    """Aliased imports resolve; module receivers stay UNRESOLVED without field noise."""
    calls, accesses, _ = _resolve([("pkg/base.py", _BASE), ("pkg/child.py", _CHILD)])
    (assist,) = _by_name(calls, "assist")
    assert assist.status is OutcomeStatus.UNRESOLVED
    (make,) = _by_name(calls, "Base.make")
    assert make.status is OutcomeStatus.RESOLVED
    assert all(a.name != "make" for a in accesses)


def test_scopes_do_not_leak() -> None:
    """Comprehension and lambda bindings stay in their copied scope."""
    calls, accesses, _ = _resolve(
        [
            (
                "scoped.py",
                """def compute(items: list[int]) -> None:
    total = sum([x * 2 for x in items if x])
    fn = lambda y: y + 1
    use(x)
    use(y)
""",
            )
        ]
    )
    assert _by_name(calls, "sum")[0].status is OutcomeStatus.UNRESOLVED
    assert all(a.name != "x" for a in accesses)
    assert all(a.name != "y" for a in accesses)


def test_try_with_delete_and_walrus() -> None:
    """With-targets and except names bind silent; del on a field is a write."""
    calls, accesses, _ = _resolve(
        [
            (
                "flow.py",
                """class Store:
    def run(self, raw: str) -> None:
        self.temp = 1
        with open(raw) as fh:
            data = fh.read()
        try:
            value = int(data)
        except ValueError as e:
            del self.temp
            raise RuntimeError(str(e))
        if (count := len(data)) > 0:
            print(count)
""",
            )
        ]
    )
    writes = {a.line for a in accesses if a.name == "temp" and a.write}
    assert writes == {3, 9}
    assert all(a.status is OutcomeStatus.RESOLVED for a in accesses if a.name == "temp" and a.write)
    assert _by_name(calls, "fh.read")[0].status is OutcomeStatus.UNRESOLVED
    assert all(a.name != "e" for a in accesses)
    assert all(a.name != "count" for a in accesses)


def test_decorators_skipped_defaults_attributed() -> None:
    """Decorator calls never emit; default values attribute to the function."""
    calls, _, _ = _resolve(
        [
            (
                "deco.py",
                """def deco(fn):
    return fn
@deco
def handler(x: int = make_default()) -> int:
    return x
""",
            )
        ]
    )
    assert _by_name(calls, "deco") == []
    (default,) = _by_name(calls, "make_default")
    assert default.status is OutcomeStatus.UNRESOLVED
    assert default.caller.qualified_name == "deco.handler"


def test_global_and_shadowing() -> None:
    """Globals stay silent; a local shadows a same-named module function."""
    calls, accesses, _ = _resolve(
        [
            (
                "g.py",
                """def load() -> int:
    return 1
count = 0
def main() -> None:
    global count
    count = 1
    load()
def shadow() -> None:
    load = 2
    load()
""",
            )
        ]
    )
    (resolved,) = [c for c in calls if c.caller.qualified_name == "g.main"]
    assert resolved.status is OutcomeStatus.RESOLVED
    assert resolved.callee is not None
    (shadowed,) = [c for c in calls if c.caller.qualified_name == "g.shadow"]
    assert shadowed.status is OutcomeStatus.UNRESOLVED
    assert all(a.name != "count" for a in accesses)


_QUERIES = """class Queries:
    BASE = "SELECT id FROM product WHERE id = ?"
    def find(self) -> str:
        return "SELECT id, sku FROM product WHERE sku = ?"
    def joined(self) -> str:
        return "SELECT a FROM t1 JOIN t2 ON t1.id = t2.id"
    def add(self) -> str:
        return "INSERT INTO product (sku) VALUES (?)"
    def rename(self) -> str:
        return "UPDATE product SET sku = ? WHERE id = ?"
    def dynamic(self, suffix: str) -> str:
        return "SELECT * FROM " + suffix
    def folded(self) -> str:
        return "SELECT * " + "FROM product"
    def block(self) -> str:
        return \"\"\"
            DELETE FROM product WHERE id = ?
            \"\"\"
    def fstring(self, table: str) -> str:
        return f"SELECT * FROM {table}"
    def not_sql(self) -> str:
        return "hello world"
"""


def test_static_sql_resolves_with_certainty() -> None:
    """Single-table statements resolve; joins mark PARTIAL; dynamics vanish."""
    _, _, operations = _resolve([("queries.py", _QUERIES)], datasource_id="shop")
    ops_by_operation: dict[DbOperation, list[DbOperationRef]] = {}
    for op in operations:
        ops_by_operation.setdefault(op.operation, []).append(op)
    assert [
        (op.table_ref.table_name, op.confidence) for op in ops_by_operation[DbOperation.SELECT]
    ] == [
        ("product", OutcomeStatus.RESOLVED),
        ("product", OutcomeStatus.RESOLVED),
        ("t1", OutcomeStatus.PARTIAL),
        ("product", OutcomeStatus.RESOLVED),
    ]
    (insert,) = ops_by_operation[DbOperation.INSERT]
    assert (insert.table_ref.table_name, insert.confidence) == ("product", OutcomeStatus.RESOLVED)
    (update,) = ops_by_operation[DbOperation.UPDATE]
    assert (update.table_ref.table_name, update.confidence) == ("product", OutcomeStatus.RESOLVED)
    (delete,) = ops_by_operation[DbOperation.DELETE]
    assert (delete.table_ref.table_name, delete.confidence) == ("product", OutcomeStatus.RESOLVED)
    assert len(operations) == 7
    assert all(op.table_ref.datasource_id == "shop" for op in operations)


def test_sql_in_class_body_uses_type_caller() -> None:
    """Literals in class bodies attach to the enclosing type symbol."""
    _, _, operations = _resolve([("queries.py", _QUERIES)], datasource_id="shop")
    assert operations[0].symbol_ref.qualified_name == "queries.Queries"
