"""C05 Spring named datasources: beans, JNDI pairing, TNS hosts. Synthetic only."""

from __future__ import annotations

from inquest.code_intel.resources import HostEndpoint
from inquest.code_intel.spring.datasources import extract_named_datasources


def _write(root, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_jndi_pairs_with_same_id_bean(tmp_path) -> None:
    """A lookup paired to its bean reads the bean's driver and URL."""
    _write(
        tmp_path,
        "ledger.tas.resources.xml",
        "<beans>"
        '<jee:jndi-lookup id="ledger.tas.DataSource" jndi-name="acme.ledger.DataSource"/>'
        '<bean id="ledger.tas.DataSource"'
        ' class="org.springframework.jdbc.datasource.DriverManagerDataSource">'
        '<property name="driverClassName" value="oracle.jdbc.driver.OracleDriver"/>'
        '<property name="url" value="jdbc:oracle:thin:@db.internal:1521/LEDGER"/>'
        "</bean></beans>",
    )
    (found,) = extract_named_datasources(tmp_path)
    assert found.name == "acme.ledger.DataSource"
    assert found.kind == "oracle"
    assert found.hosts == (HostEndpoint(host="db.internal", port="1521"),)
    assert found.database == "LEDGER"


def test_commented_lookups_never_mine(tmp_path) -> None:
    """Commented-out wiring is documentation, not a datasource."""
    _write(
        tmp_path,
        "notes.xml",
        "<beans><!-- "
        '<jee:jndi-lookup id="x.DataSource" jndi-name="acme.x.DataSource"/>'
        " --></beans>",
    )
    assert extract_named_datasources(tmp_path) == ()


def test_tns_list_keeps_every_host(tmp_path) -> None:
    """Failover descriptors land with all hosts and flags."""
    _write(
        tmp_path,
        "recon.properties",
        "recon.datasource.url=jdbc:oracle:thin:@"
        "(DESCRIPTION_LIST=(FAILOVER=on)"
        "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db-a.internal)(PORT=1555))"
        "(CONNECT_DATA=(SERVICE_NAME=RECON_APP)))"
        "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db-b.internal)(PORT=1555))"
        "(CONNECT_DATA=(SERVICE_NAME=RECON_APP))))\n",
    )
    (found,) = extract_named_datasources(tmp_path)
    assert found.name == "recon.datasource.url"
    assert found.hosts == (
        HostEndpoint(host="db-a.internal", port="1555", protocol="TCP"),
        HostEndpoint(host="db-b.internal", port="1555", protocol="TCP"),
    )
    assert found.database == "RECON_APP"
    assert found.failover is True
    assert found.load_balance is False


def test_unpaired_beans_mine_by_own_id(tmp_path) -> None:
    """Beans without lookups still propose under their own id."""
    _write(
        tmp_path,
        "pool.xml",
        '<beans><bean id="shopPool" class="com.zaxxer.hikari.HikariDataSource">'
        '<property name="driverClassName" value="org.postgresql.Driver"/>'
        "</bean></beans>",
    )
    (found,) = extract_named_datasources(tmp_path)
    assert (found.name, found.kind, found.hosts) == ("shopPool", "postgresql", ())
