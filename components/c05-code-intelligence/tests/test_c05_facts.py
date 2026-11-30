"""Facts unit tests: Java calls, field accesses, and embedded SQL."""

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
_JAVA = _FIXTURES / "sample-java" / "com" / "example" / "shop"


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
        _document(str(path.relative_to(_FIXTURES / "sample-java")), path.read_text())
        for path in sorted(_JAVA.rglob("*.java"))
    ]


def _by_name(calls: list[CallEdge], name: str) -> list[CallEdge]:
    return [call for call in calls if call.callee_name == name]


def test_fixture_project_counts() -> None:
    """The shop corpus yields 17 calls, 18 accesses, and no SQL."""
    scope = _scope()
    documents = _project_documents()
    symbols = []
    for document in documents:
        symbols.extend(parse_source(scope, document.path, document.text).symbols)
    result = resolve_facts(documents, symbols, scope)
    assert len(result.calls) == 17
    assert len(result.field_accesses) == 18
    assert result.db_operations == []


_SQL_CLASS = """package com.example.shop.store;

public class Queries {
    public static final String LATEST = "update latest status";
    public static final String BEST = "select the best option";
    public String real(String id) {
        return "update shop set status = ? where id = " + id;
    }
}
"""


def test_prose_starting_with_sql_keywords_is_not_sql() -> None:
    """Log-like strings never become table edges, however they begin."""
    _, _, operations = _resolve([("Queries.java", _SQL_CLASS)])
    assert [operation.table_ref.table_name for operation in operations] == ["shop"]


def test_interface_receiver_resolves_partial_to_interface() -> None:
    """Dynamic dispatch through ProductRepository stays PARTIAL on the interface."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (save,) = _by_name(calls, "store.save")
    assert save.status is OutcomeStatus.PARTIAL
    assert save.callee is not None
    assert save.callee.qualified_name == "com.example.shop.store.ProductRepository#save"


def test_concrete_receiver_resolves() -> None:
    """A call on a corpus class pins its method; the caller is Main#main."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (total,) = _by_name(calls, "coffee.total")
    assert total.status is OutcomeStatus.RESOLVED
    assert total.callee is not None
    assert total.callee.qualified_name == "com.example.shop.model.Product#total"
    assert total.caller.qualified_name == "com.example.shop.Main#main"
    assert total.caller.path == "com/example/shop/Main.java"


def test_chained_receivers_stay_unresolved_with_display_names() -> None:
    """Inline construction and qualified chains never resolve, but name themselves."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    assert _by_name(calls, "new PricingService(0.2).withTax")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "System.out.println")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "ProductStatus.IN_STOCK.isBuyable")[0].status is OutcomeStatus.UNRESOLVED


def test_default_constructor_has_no_symbol_to_resolve() -> None:
    """Undeclared default constructors resolve UNRESOLVED; explicit ones resolve."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (default,) = _by_name(calls, "new InMemoryProductRepository")
    assert default.status is OutcomeStatus.UNRESOLVED
    assert default.callee is None
    (explicit,) = [call for call in calls if call.callee_name == "new Product" and call.line == 12]
    assert explicit.status is OutcomeStatus.RESOLVED


def test_nested_type_constructor_resolves() -> None:
    """Simple names find the single nested type with that name in the corpus."""
    calls, _, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    (builder,) = _by_name(calls, "new Builder")
    assert builder.status is OutcomeStatus.RESOLVED
    assert builder.callee is not None
    assert builder.callee.qualified_name == "com.example.shop.model.Product.Builder#Builder"


def test_field_writes_and_reads() -> None:
    """Constructor writes flag W; method reads resolve; params never emit."""
    _, accesses, _ = _resolve([(doc.path, doc.text) for doc in _project_documents()])
    writes = {(access.name, access.line) for access in accesses if access.write}
    assert ("taxRate", 7) in writes
    assert ("status", 11) in writes
    reads = {(access.name, access.line) for access in accesses if not access.write}
    assert ("taxRate", 11) in reads
    assert ("rows", 14) in reads
    assert ("rows", 19) in reads
    assert ("rows", 24) in reads
    assert all(access.name != "IN_STOCK" for access in accesses)
    assert all(access.name != "quantity" for access in accesses)


def test_service_implements_port_and_skips_unknown_suffixes() -> None:
    """The builder exposes facts; non-Java documents contribute nothing."""
    _, facts, _, _, _, _ = build_code_intelligence_services()
    assert isinstance(facts, CodeFactsPort)
    request = CodeFactsRequest(
        scope=_scope(),
        documents=[_document("notes.txt", "store.save(coffee)")],
    )
    result = facts.resolve(request)
    assert result.calls == [] and result.field_accesses == [] and result.db_operations == []


_BASE = """package shop;
public class Base {
    protected int seed;
    public Base(int seed) { this.seed = seed; }
    public static String staticOf(String s) { return s; }
    public String ping() { return "pong"; }
}
"""

_HELPER = """package shop;
public class Helper {
    public static void helper() {}
    public String fetch(String key) { return key; }
    public Helper make() { return new Helper(); }
}
"""

_DELEGATION = """package shop;
import static shop.Helper.helper;
public class A extends Base {
    private int count;
    public A() { this(0); }
    public A(int seed) { super(seed); count = seed; }
    public void run(String count) {
        helper();
        Base.staticOf(count);
        go(1);
        go(1, 2);
        String out = ((Helper) make()).fetch(count);
    }
    public int go(int x) { return count + x; }
    public int go(int x, int y) { return count + x + y; }
}
"""


def _delegation_corpus() -> list[tuple[str, str]]:
    return [("Base.java", _BASE), ("Helper.java", _HELPER), ("A.java", _DELEGATION)]


def test_static_import_and_static_method_calls() -> None:
    """Statically imported names and type-qualified statics resolve RESOLVED."""
    calls, _, _ = _resolve(_delegation_corpus())
    (helper,) = _by_name(calls, "helper")
    assert helper.status is OutcomeStatus.RESOLVED
    assert helper.callee is not None
    assert helper.callee.qualified_name == "shop.Helper#helper"
    (static_of,) = _by_name(calls, "Base.staticOf")
    assert static_of.status is OutcomeStatus.RESOLVED


def test_constructor_delegation_statuses() -> None:
    """this(...) with overloads is PARTIAL; super(...) pins the ancestor as PARTIAL."""
    calls, _, _ = _resolve(_delegation_corpus())
    (delegating,) = _by_name(calls, "this(...)")
    assert delegating.status is OutcomeStatus.PARTIAL
    assert delegating.callee is not None
    assert delegating.callee.qualified_name == "shop.A#A"
    (super_call,) = _by_name(calls, "super(...)")
    assert super_call.status is OutcomeStatus.PARTIAL
    assert super_call.callee is not None
    assert super_call.callee.qualified_name == "shop.Base#Base"


def test_overloads_resolve_partial_to_earliest() -> None:
    """Overloaded go pins the first declaration and marks the ambiguity PARTIAL."""
    calls, _, _ = _resolve(_delegation_corpus())
    goes = _by_name(calls, "go")
    assert len(goes) == 2
    assert all(call.status is OutcomeStatus.PARTIAL for call in goes)
    assert all(call.callee is not None for call in goes)


def test_cast_receiver_resolves_through_the_cast() -> None:
    """A cast gives the receiver a type; the bare call inside stays UNRESOLVED."""
    calls, _, _ = _resolve(_delegation_corpus())
    (fetch,) = _by_name(calls, "((Helper) make()).fetch")
    assert fetch.status is OutcomeStatus.RESOLVED
    assert fetch.callee is not None
    assert fetch.callee.qualified_name == "shop.Helper#fetch"
    (make,) = _by_name(calls, "make")
    assert make.status is OutcomeStatus.UNRESOLVED


def test_param_shadows_field() -> None:
    """run's count parameter shadows the field; go's body reads the field."""
    _, accesses, _ = _resolve(_delegation_corpus())
    shadowed = [access for access in accesses if access.name == "count" and access.line in (9, 12)]
    assert shadowed == []
    field_reads = [
        access
        for access in accesses
        if access.name == "count"
        and not access.write
        and access.field is not None
        and access.field.qualified_name == "shop.A#count"
    ]
    assert {access.line for access in field_reads} == {14, 15}


_WORKER = """package shop;
import java.util.List;
public class Worker {
    private int processed;
    public int work(List<String> items) {
        int done = 0;
        for (String item : items) {
            done += 1;
            log(item);
        }
        try (java.io.InputStream in = open()) {
            read(in);
        } catch (java.io.IOException e) {
            log(e.getMessage());
        }
        Runnable r = () -> log("done");
        r.run();
        processed++;
        return done;
    }
}
"""


def test_loops_resources_lambdas_and_updates() -> None:
    """Scoped variables feed resolution; ++ on a field is a write; catch types stay unknown."""
    calls, accesses, _ = _resolve([("Worker.java", _WORKER)])
    assert _by_name(calls, "log")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "e.getMessage")[0].status is OutcomeStatus.UNRESOLVED
    assert _by_name(calls, "r.run")[0].status is OutcomeStatus.UNRESOLVED
    (processed_write,) = [access for access in accesses if access.name == "processed"]
    assert processed_write.write is True
    assert processed_write.status is OutcomeStatus.RESOLVED
    assert all(access.name != "done" for access in accesses)
    assert all(access.name != "item" for access in accesses)
    assert all(access.name != "in" for access in accesses)


_QUERIES = """package shop;
public class Queries {
    private static final String BASE = "SELECT id FROM product WHERE id = ?";
    public String find() {
        return "SELECT id, sku FROM product WHERE sku = ?";
    }
    public String joined() {
        return "SELECT a FROM t1 JOIN t2 ON t1.id = t2.id";
    }
    public String add() {
        return "INSERT INTO product (sku) VALUES (?)";
    }
    public String rename() {
        return "UPDATE product SET sku = ? WHERE id = ?";
    }
    public String dynamic(String suffix) {
        return "SELECT * FROM " + suffix;
    }
    public String folded() {
        return "SELECT * " + "FROM product";
    }
    public String block() {
        return \"\"\"
            DELETE FROM product WHERE id = ?
            \"\"\";
    }
    public String notSql() { return "hello world"; }
}
"""


def test_static_sql_resolves_with_certainty() -> None:
    """Single-table statements resolve; joins mark PARTIAL; dynamics vanish."""
    _, _, operations = _resolve([("Queries.java", _QUERIES)], datasource_id="shop")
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


def test_sql_in_field_initializer_uses_type_caller() -> None:
    """Literals in initializers attach to the enclosing type symbol."""
    _, _, operations = _resolve([("Queries.java", _QUERIES)], datasource_id="shop")
    assert operations[0].symbol_ref.qualified_name == "shop.Queries"


def test_result_orders_by_file_then_line() -> None:
    """Walk order holds: earlier files first, then earlier lines."""
    a_text = "public class First { public void a() { ping(); } public void b() { ping(); } }"
    b_text = "public class Second { public void z() { ping(); } }"
    calls, _, _ = _resolve([("B.java", b_text), ("A.java", a_text)])
    assert [call.line for call in calls] == [1, 1, 1]
    callers = [call.caller.qualified_name for call in calls]
    assert callers == ["Second#z", "First#a", "First#b"]
