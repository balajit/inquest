"""Python mapping tests: declarations bind, dynamics stay explicit unknowns."""

from __future__ import annotations

from inquest.code_intel.db_mapping import DbMappingKind
from inquest.code_intel.python.db_mapping import (
    PythonDbMappingDocument,
    PythonDbMappingRequest,
    extract_python_mappings,
)

MODEL = """from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Order(Base):
    __tablename__ = "orders"

    order_id = Column("order_id", Integer, primary_key=True)
    status = Column(String(32))


class Ledger(Base):
    id = Column(Integer, primary_key=True)
"""

DJANGO_MODEL = """from django.db import models


class Shipment(models.Model):
    tracking_id = models.CharField(max_length=64)

    class Meta:
        db_table = "shipments"
"""

MANAGERS = """from django.db import connection


def open_orders():
    return Order.objects.raw("SELECT order_id FROM orders WHERE status = 'open'")


def dynamic_orders(fragment):
    return Order.objects.raw("SELECT * FROM " + fragment)


def count_shipments():
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM shipments")
        return cursor.fetchone()
"""

ENGINE = """from sqlalchemy import create_engine

engine = create_engine("postgresql://app:secret@db:5432/shop")
"""

SETTINGS = """DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "shop",
    }
}
"""

MIGRATION = '''"""add audit log."""


def upgrade():
    op.create_table("audit_log")
'''


def _extract(files: dict[str, str]):
    request = PythonDbMappingRequest(
        documents=[PythonDbMappingDocument(path=path, text=text) for path, text in files.items()]
    )
    return extract_python_mappings(request)


def test_sqlalchemy_model_binds() -> None:
    """Explicit __tablename__ plus columns bind with provenance."""
    result = _extract({"shop/models.py": MODEL})
    tables = [item for item in result.findings if item.kind is DbMappingKind.MODEL_TABLE]
    assert [(item.symbol, item.table) for item in tables] == [("Order", "orders")]
    columns = {item.column for item in result.findings if item.kind is DbMappingKind.MODEL_COLUMN}
    assert {"order_id", "status", "id"} <= columns
    assert "Ledger" in result.unknown_tables


def test_django_meta_binds() -> None:
    """Meta.db_table binds the enclosing model."""
    result = _extract({"shop/models.py": DJANGO_MODEL})
    assert [(item.symbol, item.table) for item in result.findings] == [("Shipment", "shipments")]
    assert result.unknown_tables == []


def test_managers_need_literal_shape() -> None:
    """Literal .raw and cursor SQL bind; concatenated SQL names the function."""
    result = _extract({"shop/queries.py": MANAGERS})
    manager = [item for item in result.findings if item.kind is DbMappingKind.MANAGER_QUERY]
    assert [(item.table, item.symbol) for item in manager] == [("orders", "open_orders")]
    raw = [item for item in result.findings if item.kind is DbMappingKind.RAW_SQL]
    assert [(item.table, item.symbol) for item in raw] == [("shipments", "count_shipments")]
    assert "dynamic_orders" in result.unknown_tables


def test_engine_and_settings_signal_kinds() -> None:
    """Engine URLs and settings blocks signal the datasource kind."""
    result = _extract({"shop/db.py": ENGINE, "shop/settings.py": SETTINGS})
    kinds = {item.kind for item in result.findings}
    assert kinds == {DbMappingKind.ENGINE_URL, DbMappingKind.SETTINGS_DATABASE}
    assert result.unknown_tables == []


def test_migration_paths_are_gaps() -> None:
    """Migration files record the path as unknown, never a parsed table."""
    result = _extract({"alembic/versions/abc123_audit.py": MIGRATION})
    assert result.unknown_tables == ["alembic/versions/abc123_audit.py"]
    assert [item.kind for item in result.findings] == [DbMappingKind.MIGRATION_TABLE]


def test_oversized_documents_skip_quietly() -> None:
    """A giant file never errors; it simply contributes nothing."""
    result = _extract({"shop/big.py": "x" * 200001})
    assert result.findings == [] and result.unknown_tables == []


def test_extraction_is_deterministic() -> None:
    """Same corpus twice yields byte-equal findings and unknowns."""
    files = {"shop/models.py": MODEL, "shop/queries.py": MANAGERS}
    first = _extract(files)
    second = _extract(files)
    assert first == second


def test_fixture_project_sweep() -> None:
    """Real variations fold into one proposal: owned tables plus explicit gaps."""
    from pathlib import Path

    from inquest.code_intel import build_proposal

    root = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05" / "sample-python-db"
    files = {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.py"))
        if path.is_file()
    }
    assert len(files) == 7
    result = _extract(files)
    kinds = {item.kind for item in result.findings}
    assert kinds == {
        DbMappingKind.MODEL_TABLE,
        DbMappingKind.MODEL_COLUMN,
        DbMappingKind.MANAGER_QUERY,
        DbMappingKind.RAW_SQL,
        DbMappingKind.ENGINE_URL,
        DbMappingKind.SETTINGS_DATABASE,
        DbMappingKind.MIGRATION_TABLE,
    }
    proposal = build_proposal(
        "sample-python-db", result.findings, unknown_tables=result.unknown_tables
    )
    assert proposal.owned_tables == ("orders", "shipments")
    assert proposal.candidate_terms == ("id", "order_id", "orders", "shipments", "status")
    assert "Ledger" in proposal.unknown_tables
    assert "dynamic_orders" in proposal.unknown_tables
    assert "storedb/alembic/versions/abc123_audit.py" in proposal.unknown_tables
