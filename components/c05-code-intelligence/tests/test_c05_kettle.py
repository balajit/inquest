"""C05 Kettle connections: names and hosts, never credentials."""

from __future__ import annotations

from inquest.code_intel.kettle import parse_kettle_connections


def test_shared_connections_parsed(tmp_path) -> None:
    """Name, type, server, and database land; credentials never read."""
    (tmp_path / "load.ktr").write_text(
        "<transformation><connection>"
        "<name>billing-db</name><type>Oracle</type>"
        "<server>db.internal</server><database>bill</database>"
        "<username>u</username><password>s3cret</password>"
        "</connection></transformation>",
        encoding="utf-8",
    )
    (connection,) = parse_kettle_connections(tmp_path)
    assert connection.name == "billing-db"
    assert connection.type == "Oracle"
    assert connection.server == "db.internal"
    assert connection.database == "bill"
    assert connection.source_path == "load.ktr"


def test_nameless_connections_skipped_and_invalid_ignored(tmp_path) -> None:
    """Blank names never become connections; bad XML never raises."""
    (tmp_path / "empty.kjb").write_text(
        "<job><connection><name>  </name></connection></job>", encoding="utf-8"
    )
    (tmp_path / "broken.ktr").write_text("<transformation><oops", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not a job", encoding="utf-8")
    assert parse_kettle_connections(tmp_path) == ()
