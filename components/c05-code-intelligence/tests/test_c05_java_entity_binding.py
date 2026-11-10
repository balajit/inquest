"""Entity binding tests: JPA findings fold into rankable hubs.

Synthetic estate only (acme/*): annotations, orm.xml, and hbm.xml declare
tables the DDL catalog never saw, and the binding synthesizes hubs the
linker ranks. Quoted identifiers bypass physical naming; custom strategies
stay explicit unknown, never guessed.
"""

from __future__ import annotations

from inquest.code_intel.java.db_mapping import (
    JavaDbMappingDocument,
    JavaDbMappingRequest,
    extract_java_mappings,
)
from inquest.code_intel.java.entity_binding import (
    EntityBindingRequest,
    bind_entity_tables,
    detect_naming,
)
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.resources import CodeConfigDocument
from inquest.code_intel.tables import CodeTableLinkRequest, link_tables

_ORDER = """package acme.shop;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.ManyToOne;
import jakarta.persistence.Table;

@Entity
@Table(name = "orders", schema = "shop")
public class Order {
    @Id
    @Column(name = "order_id")
    private Long id;

    @Column
    private String status;

    @ManyToOne
    @JoinColumn(name = "customer_id", referencedColumnName = "customer_id")
    private Customer customer;
}
"""

_CUSTOMER = """package acme.shop;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;

@Entity
@Table(name = "customers")
public class Customer {
    @Id
    @Column(name = "customer_id")
    private Long id;
}
"""

_BARE_CAMEL = """package acme.shop;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class SalesChannel {
    @Id
    private Long id;
}
"""

_JOIN = """package acme.shop;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.JoinTable;
import jakarta.persistence.ManyToMany;
import jakarta.persistence.Table;
import java.util.List;

@Entity
@Table(name = "orders")
public class Order {
    @Id
    private Long id;

    @ManyToMany
    @JoinTable(
        name = "order_item",
        joinColumns = @JoinColumn(name = "order_id"),
        inverseJoinColumns = @JoinColumn(name = "item_id")
    )
    private List<Item> items;
}

@Entity
@Table(name = "items")
public class Item {
    @Id
    private Long id;
}
"""

_SECONDARY = """package acme.shop;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.SecondaryTable;
import jakarta.persistence.Table;

@Entity
@Table(name = "orders")
@SecondaryTable(name = "order_audit")
public class Order {
    @Id
    private Long id;
}
"""

_MAPPED_SUPER = """package acme.shop;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.MappedSuperclass;

@MappedSuperclass
public class BaseEntity {
    @Id
    private Long id;
}

@Entity
public class Ledger extends BaseEntity {
}
"""

_ORM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<entity-mappings xmlns="http://xmlns.jcp.org/xml/ns/persistence/orm" version="2.2">
  <entity class="acme.shop.Order">
    <table name="orders" schema="shop"/>
    <attributes>
      <id name="id"><column name="order_id"/></id>
      <basic name="status"><column name="status"/></basic>
      <many-to-one name="customer" target-entity="acme.shop.Customer">
        <join-column name="customer_id" referenced-column-name="customer_id"/>
      </many-to-one>
    </attributes>
  </entity>
</entity-mappings>
"""

_HBM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hibernate-mapping>
  <class name="acme.shop.Customer" table="customers">
    <id name="id"><column name="customer_id"/></id>
    <property name="name"><column name="full_name"/></property>
  </class>
</hibernate-mapping>
"""

_SPRING_PROPS = (
    "spring.application.name=shop\n"
    "spring.jpa.hibernate.naming.physical-strategy="
    "org.hibernate.boot.model.naming.CamelCaseToUnderscoresNamingStrategy\n"
)


def _bind(files: dict[str, str], datasource_id: str = "shop", configs: tuple[str, ...] = ()):
    request = JavaDbMappingRequest(
        documents=[JavaDbMappingDocument(path=path, text=text) for path, text in files.items()]
    )
    findings = extract_java_mappings(request)
    return bind_entity_tables(
        EntityBindingRequest(
            findings=list(findings.findings),
            configs=[
                CodeConfigDocument(path=f"cfg-{index}.properties", text=text)
                for index, text in enumerate(configs)
            ],
            datasource_id=datasource_id,
        )
    ), findings


def test_entity_columns_and_pk_bind() -> None:
    """Explicit @Table/@Column/@Id plus association FK fold into one hub."""
    result, _ = _bind({"acme/shop/Order.java": _ORDER, "acme/shop/Customer.java": _CUSTOMER})
    assert result.unknowns == []
    hubs = {schema.table_ref.table_name: schema for schema in result.tables}
    assert set(hubs) == {"orders", "customers"}
    orders = hubs["orders"]
    assert orders.schema_name == "shop"
    assert orders.primary_key == ("order_id",)
    assert {column.name for column in orders.columns} >= {"order_id", "status", "customer_id"}
    assert [(list(edge.columns), edge.ref_table) for edge in orders.foreign_keys] == [
        (["customer_id"], "customers")
    ]


def test_bare_entity_uses_naming_chain() -> None:
    """No @Table: the Hibernate default keeps the class name; Spring snakes it."""
    plain, _ = _bind({"acme/shop/SalesChannel.java": _BARE_CAMEL})
    assert [schema.table_ref.table_name for schema in plain.tables] == ["SalesChannel"]
    assert plain.naming.physical == "identity"
    assert plain.naming.evidence == "hibernate defaults"
    spring, _ = _bind({"acme/shop/SalesChannel.java": _BARE_CAMEL}, configs=(_SPRING_PROPS,))
    assert [schema.table_ref.table_name for schema in spring.tables] == ["sales_channel"]
    assert spring.naming.physical == "spring"


def test_catalog_gates_hubs() -> None:
    """A hub naming another catalog never binds into this datasource."""
    files = {
        "acme/shop/Order.java": _ORDER.replace(
            '@Table(name = "orders", schema = "shop")',
            '@Table(name = "orders", schema = "shop", catalog = "other")',
        )
    }
    result, _ = _bind(files)
    assert result.tables == []


def test_join_table_synthesizes_link_hub() -> None:
    """@JoinTable with both sides folds a link hub joined to each side."""
    result, _ = _bind({"acme/shop/Order.java": _JOIN})
    assert result.unknowns == []
    hubs = {schema.table_ref.table_name: schema for schema in result.tables}
    assert set(hubs) == {"orders", "items", "order_item"}
    link = hubs["order_item"]
    assert len(link.foreign_keys) == 2
    assert sorted(edge.ref_table for edge in link.foreign_keys) == ["items", "orders"]


def test_secondary_table_hub_joins_primary() -> None:
    """@SecondaryTable folds a hub joined to the primary on the PK."""
    result, _ = _bind({"acme/shop/Order.java": _SECONDARY})
    hubs = {schema.table_ref.table_name: schema for schema in result.tables}
    assert set(hubs) == {"orders", "order_audit"}
    secondary = hubs["order_audit"]
    assert [(list(edge.columns), edge.ref_table) for edge in secondary.foreign_keys] == [
        (["id"], "orders")
    ]


def test_mapped_superclass_yields_no_hub() -> None:
    """Mapped superclasses declare no table; the concrete entity still binds."""
    result, _ = _bind({"acme/shop/Base.java": _MAPPED_SUPER})
    assert [schema.table_ref.table_name for schema in result.tables] == ["Ledger"]


def test_orm_and_hbm_descriptors_bind() -> None:
    """orm.xml and hbm.xml mappings fold hubs with FK edges."""
    result, _ = _bind({"acme/shop/orm.xml": _ORM_XML, "acme/shop/Customer.hbm.xml": _HBM_XML})
    assert result.unknowns == []
    hubs = {schema.table_ref.table_name: schema for schema in result.tables}
    assert set(hubs) == {"orders", "customers"}
    assert hubs["orders"].schema_name == "shop"
    assert hubs["orders"].primary_key == ("order_id",)
    assert [edge.ref_table for edge in hubs["orders"].foreign_keys] == ["customers"]
    assert {column.name for column in hubs["customers"].columns} >= {
        "customer_id",
        "full_name",
    }


def test_custom_naming_strategy_stays_unknown() -> None:
    """A custom strategy class keeps defaults and names itself explicitly."""
    configs = ("hibernate.physical_naming_strategy=com.acme.CustomNaming\n",)
    chain, unknowns = detect_naming(
        [CodeConfigDocument(path="acme/app.properties", text=configs[0])]
    )
    assert chain.physical == "identity"
    assert unknowns == ["custom-naming:com.acme.CustomNaming"]


def test_synthesized_hubs_rank_without_ddl() -> None:
    """DDL-less estate: synthesized hubs rank on call fan-in, DDL wins ties."""
    result, _ = _bind({"acme/shop/Order.java": _ORDER, "acme/shop/Customer.java": _CUSTOMER})
    scope = RevisionScope(repo_ref="acme/shop", revision="rev-1")
    linked = link_tables(
        CodeTableLinkRequest(
            scope=scope,
            operations=[],
            datasource_id="shop",
            bindings=list(result.tables),
        )
    )
    assert sorted(schema.table_ref.table_name for schema in linked.tables) == [
        "customers",
        "orders",
    ]
    assert linked.unlinked_tables == []
