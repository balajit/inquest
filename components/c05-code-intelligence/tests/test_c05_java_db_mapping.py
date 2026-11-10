"""Java mapping tests: declarations bind, dynamics stay explicit unknowns."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.db_mapping import DbMappingKind
from inquest.code_intel.java.db_mapping import (
    JavaDbMappingDocument,
    JavaDbMappingRequest,
    extract_java_mappings,
)

_ENTITY = """package shop;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.Table;

@Entity
@Table(name = "orders")
public class Order {
    @Column(name = "order_id")
    private Long orderId;

    @JoinColumn(name = "customer_id")
    private Customer customer;
}
"""

_BARE_ENTITY = """package shop;

import jakarta.persistence.Entity;

@Entity
public class Ledger {
    private Long id;
}
"""

_REPOSITORIES = """package shop;

import org.springframework.data.jpa.repository.JpaRepository;

public interface OrderRepository extends JpaRepository<Order, Long> {
}

public interface GhostRepository extends JpaRepository<Ghost, Long> {
}
"""

_TEMPLATE = """package shop;

import org.springframework.jdbc.core.JdbcTemplate;

public class OrderDao {
    private final JdbcTemplate jdbc;

    public OrderDao(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public int count() {
        return jdbc.queryForObject("SELECT count(*) FROM orders", Integer.class);
    }

    public int countDynamic(String fragment) {
        return jdbc.queryForObject("SELECT count(*) FROM " + fragment, Integer.class);
    }
}
"""

_MANAGER = """package shop;

import jakarta.persistence.EntityManager;

public class OrderLookup {
    private final EntityManager entities;

    public OrderLookup(EntityManager entities) {
        this.entities = entities;
    }

    public Object find(Long id) {
        return entities.createQuery("SELECT o FROM Order o WHERE o.id = :id").getSingleResult();
    }
}
"""

_MAPPER_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "mapper.dtd">
<mapper namespace="shop.OrderMapper">
  <select id="findById" resultType="shop.Order">
    SELECT order_id, status FROM order_item WHERE order_id = #{id}
  </select>
</mapper>
"""

_PERSISTENCE_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<persistence>
  <persistence-unit name="shop-unit">
  </persistence-unit>
</persistence>
"""

_MIGRATION_SQL = "CREATE TABLE audit_log (id BIGINT PRIMARY KEY);\n"


def _extract(files: dict[str, str]):
    request = JavaDbMappingRequest(
        documents=[JavaDbMappingDocument(path=path, text=text) for path, text in files.items()]
    )
    return extract_java_mappings(request)


def test_entity_table_and_columns_bind() -> None:
    """Explicit @Table plus @Column/@JoinColumn names bind with provenance."""
    result = _extract({"model/Order.java": _ENTITY})
    by_kind = {(item.kind, item.table, item.column) for item in result.findings}
    assert (DbMappingKind.ENTITY_TABLE, "orders", "") in by_kind
    assert (DbMappingKind.ENTITY_COLUMN, "orders", "order_id") in by_kind
    assert (DbMappingKind.JOIN_COLUMN, "orders", "customer_id") in by_kind
    assert result.unknown_tables == []
    assert all(item.path == "model/Order.java" and (item.line or 0) > 0 for item in result.findings)


def test_bare_entity_uses_class_name() -> None:
    """@Entity without @Table binds the JPA default: the entity name.

    Bare persistent fields emit implicit columns resolved later by the
    naming chain, so the table finding is joined by an empty-column one.
    """
    result = _extract({"model/Ledger.java": _BARE_ENTITY})
    assert [(item.kind, item.table, item.column) for item in result.findings] == [
        (DbMappingKind.ENTITY_TABLE, "Ledger", ""),
        (DbMappingKind.ENTITY_COLUMN, "Ledger", ""),
    ]


def test_repositories_resolve_through_entity_map() -> None:
    """Known entities resolve; invented ones land in unknowns, never guessed."""
    result = _extract({"model/Order.java": _ENTITY, "repo/OrderRepository.java": _REPOSITORIES})
    resolved = [item for item in result.findings if item.kind is DbMappingKind.REPOSITORY_TABLE]
    assert [(item.symbol, item.table) for item in resolved] == [("OrderRepository", "orders")]
    assert "GhostRepository" in result.unknown_tables


def test_template_sql_needs_literal_shape() -> None:
    """Literal SELECT binds; concatenated SQL names the method as unknown."""
    result = _extract({"dao/OrderDao.java": _TEMPLATE})
    shaped = [item for item in result.findings if item.kind is DbMappingKind.TEMPLATE_SQL]
    assert [(item.table, item.symbol) for item in shaped] == [("orders", "OrderDao.count")]
    assert "OrderDao.countDynamic" in result.unknown_tables


def test_manager_query_binds() -> None:
    """EntityManager literal queries bind their named table."""
    result = _extract({"dao/OrderLookup.java": _MANAGER})
    assert [(item.kind, item.table) for item in result.findings if item.table == "Order"] == [
        (DbMappingKind.MANAGER_QUERY, "Order")
    ]


def test_mapper_xml_and_persistence_unit() -> None:
    """Mapper statements carry namespace.id; units name the unit."""
    result = _extract(
        {"mapper/OrderMapper.xml": _MAPPER_XML, "META-INF/persistence.xml": _PERSISTENCE_XML}
    )
    statements = [item for item in result.findings if item.kind is DbMappingKind.MAPPER_STATEMENT]
    assert [(item.symbol, item.table) for item in statements] == [
        ("shop.OrderMapper.findById", "order_item")
    ]
    units = [item for item in result.findings if item.kind is DbMappingKind.PERSISTENCE_UNIT]
    assert [item.symbol for item in units] == ["shop-unit"]


def test_migration_paths_are_gaps() -> None:
    """Migration files record the path as unknown, never a parsed table."""
    result = _extract({"db/migration/V3__audit.sql": _MIGRATION_SQL})
    assert result.unknown_tables == ["db/migration/V3__audit.sql"]
    assert [item.kind for item in result.findings] == [DbMappingKind.MIGRATION_TABLE]


def test_oversized_documents_skip_quietly() -> None:
    """A giant file never errors; it simply contributes nothing."""
    result = _extract({"model/Big.java": "x" * 200001})
    assert result.findings == [] and result.unknown_tables == []


def test_extraction_is_deterministic() -> None:
    """Same corpus twice yields byte-equal findings and unknowns."""
    files = {"model/Order.java": _ENTITY, "dao/OrderDao.java": _TEMPLATE}
    first = _extract(files)
    second = _extract(files)
    assert first == second


def _fixture_documents() -> dict[str, str]:
    """Every variation file under the sample Java database project."""
    root = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05" / "sample-java-db"
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in (".java", ".xml", ".sql", ".properties"):
            files[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return files


def test_fixture_project_sweep() -> None:
    """Real variations fold into one proposal: owned tables plus explicit gaps."""
    from inquest.code_intel import build_proposal, parse_ddl
    from inquest.code_intel.resources import detect_datasources, parse_properties

    files = _fixture_documents()
    assert len(files) == 10
    result = _extract(files)
    kinds = [kind for kind in {item.kind for item in result.findings}]
    assert DbMappingKind.PERSISTENCE_UNIT in kinds
    assert DbMappingKind.MAPPER_STATEMENT in kinds
    ddl_tables = [
        table.table_ref.table_name for table in parse_ddl(files["db/migration/V3__audit.sql"])
    ]
    pairs = [(key, value) for key, value, _ in parse_properties(files["application.properties"])]
    detected, unrecognized = detect_datasources(pairs)
    proposal = build_proposal(
        "sample-java-db",
        result.findings,
        datasource_kinds=[finding.kind for finding in detected],
        datasource_keys=[finding.key for finding in detected],
        ddl_tables=ddl_tables,
        unknown_tables=result.unknown_tables,
    )
    assert unrecognized == ()
    assert proposal.datasource_kinds == ("postgresql",)
    assert proposal.owned_tables == ("Customer", "Order", "audit_log", "order_line", "orders")
    assert "UnknownRepository" in proposal.unknown_tables
    assert "OrderDao.countBy" in proposal.unknown_tables
    assert "db/migration/V3__audit.sql" in proposal.unknown_tables
    assert {"order_id", "status", "customer_id"} <= set(proposal.candidate_terms)
