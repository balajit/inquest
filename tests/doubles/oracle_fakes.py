"""Oracle reflection fakes. Inspector plus connection doubles, no live backend."""

from __future__ import annotations

from collections.abc import Mapping


class ScriptedInspector:
    """Fake SQLAlchemy inspector. Serves canned reflection per (kind, schema, name)."""

    def __init__(
        self,
        *,
        schemas: list[str] | None = None,
        tables: dict[str, list[str]] | None = None,
        views: dict[str, list[str]] | None = None,
        columns: dict[tuple[str, str], list[Mapping[str, object]]] | None = None,
        pk: dict[tuple[str, str], list[str]] | None = None,
        fks: dict[tuple[str, str], list[Mapping[str, object]]] | None = None,
        fail_on: tuple[str, ...] = (),
    ) -> None:
        self._schemas = schemas or []
        self._tables = tables or {}
        self._views = views or {}
        self._columns = columns or {}
        self._pk = pk or {}
        self._fks = fks or {}
        self._fail_on = fail_on

    def _guard(self, what: str) -> None:
        if what in self._fail_on:
            raise RuntimeError(f"fake {what} failure")

    def get_schema_names(self) -> list[str]:
        """Visible schemas."""
        return list(self._schemas)

    def get_table_names(self, schema: str | None = None, **_: object) -> list[str]:
        """Tables in one schema."""
        self._guard("tables")
        return list(self._tables.get(schema or "", []))

    def get_view_names(self, schema: str | None = None, **_: object) -> list[str]:
        """Views in one schema."""
        self._guard("views")
        return list(self._views.get(schema or "", []))

    def get_columns(self, name: str, schema: str | None = None, **_: object) -> list[object]:
        """Column dicts in inspector shape."""
        self._guard("columns")
        return list(self._columns.get((schema or "", name), []))

    def get_pk_constraint(
        self, name: str, schema: str | None = None, **_: object
    ) -> dict[str, list[str]]:
        """PK dict in inspector shape."""
        self._guard("pk")
        return {"constrained_columns": list(self._pk.get((schema or "", name), []))}

    def get_foreign_keys(self, name: str, schema: str | None = None, **_: object) -> list[object]:
        """FK dicts in inspector shape."""
        self._guard("fks")
        return list(self._fks.get((schema or "", name), []))


class ScriptedResult:
    """Canned execute result: rows for fetchall, value for scalar."""

    def __init__(self, rows: list[tuple[object, ...]] | None = None, value: object = None) -> None:
        self._rows = rows or []
        self._value = value

    def fetchall(self) -> list[tuple[object, ...]]:
        """Return the canned rows."""
        return list(self._rows)

    def scalar(self) -> object:
        """Return the canned scalar."""
        return self._value


class ScriptedConnection:
    """Fake sync connection. Matches text(sql) calls by substring script."""

    def __init__(self, script: list[tuple[str, ScriptedResult]] | None = None) -> None:
        self._script = script or []
        self.calls: list[str] = []
        # Driver-level knob for _try_call_timeout tests.
        self.call_timeout: int | None = None
        self.driver_connection: ScriptedConnection = self

    def execute(self, statement: object, parameters: object = None) -> ScriptedResult:
        """Serve the first script entry whose needle appears in the SQL text."""
        _ = parameters
        sql = str(statement)
        self.calls.append(sql)
        for needle, result in self._script:
            if needle in sql:
                return result
        raise AssertionError(f"unexpected SQL in fake connection: {sql}")


__all__ = ["ScriptedConnection", "ScriptedInspector", "ScriptedResult"]
