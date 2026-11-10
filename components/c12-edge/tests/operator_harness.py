"""C12 operator routes: hierarchy, authz, and session contracts over fakes."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

import anyio.from_thread
import pytest
from aiolimiter import AsyncLimiter
from fastapi.testclient import TestClient
from pydantic import SecretStr

from inquest.code_intel.search import CodeSearchService
from inquest.edge.app import create_app
from inquest.edge.deps import EdgeServices
from inquest.edge.enforcement import SESSION_COOKIE
from inquest.edge.operator_deps import BffServices, OperatorServices
from inquest.evidence.gateway import InMemoryEvidenceGateway
from inquest.operator.auth import LocalCredential, mint_session
from inquest.operator.credentials import DatabaseCredentialError
from inquest.operator.github import GitHubError, GitHubIdentity, GitHubOrg, GitHubRepo
from inquest.operator.model import Operator, Tenant
from inquest.operator.sso import JwksCache
from inquest.registry.model import RepositoryDetails
from inquest.runtime.db import InMemoryCatalogStore
from inquest.runtime.logs import InMemoryLogSearchService
from inquest.runtime.services import build_database_catalog_service
from tests.doubles import AllowAllGrants
from tests.doubles.operator_ports import (
    FakeApplications,
    FakeCandidates,
    FakeCredentials,
    FakeDatasourceCatalog,
    FakeMemberships,
    FakeOperators,
    FakeOperatorSecrets,
    FakeRegistry,
    FakeSignup,
    FakeTenants,
    FakeUsers,
)

_SHOP = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05" / "sample-python"

_TEST_SECRET = b"operator-test-secret-0123456789abcdef"

_SHARED_PORTAL_CM: contextlib.AbstractContextManager[anyio.from_thread.BlockingPortal] | None = None
_SHARED_PORTAL: anyio.from_thread.BlockingPortal | None = None
"""Process-shared portal. One loop for the suite, so detached run workers
survive across requests the way they do on a persistent server loop.

Bare TestClient builds one portal (one loop, one thread) per request and
tears it down when the response body is read; any worker still in flight
is cancelled by Runner shutdown. That races every detached-task test by
construction. Sharing one portal keeps request isolation (each request
still gets its own cancel scope and task-group child) while the loop —
like production uvicorn — outlives any single request.
"""


def _shared_portal() -> anyio.from_thread.BlockingPortal:
    """Lazily start the suite portal. The CM handle is retained module-global:
    dropping it would GeneratorExit the portal thread. The daemon thread
    dies with the process; no per-test teardown needed."""
    global _SHARED_PORTAL, _SHARED_PORTAL_CM
    if _SHARED_PORTAL is None:
        _SHARED_PORTAL_CM = anyio.from_thread.start_blocking_portal()
        _SHARED_PORTAL = _SHARED_PORTAL_CM.__enter__()
    assert _SHARED_PORTAL is not None
    return _SHARED_PORTAL


@contextlib.contextmanager
def _shared_portal_factory() -> Iterator[anyio.from_thread.BlockingPortal]:
    """Portal factory that lends the shared portal without closing it."""
    yield _shared_portal()


def _bff(operator: OperatorServices) -> BffServices:
    """Auth bundle over the same fakes; SSO stays disabled in route tests."""
    return BffServices(
        operators=operator.operators,
        tenants=operator.tenants,
        users=operator.users,
        memberships=operator.memberships,
        signup=FakeSignup(operator.operators),
        operator_secrets=operator.operator_secrets,
        session_secret=_TEST_SECRET,
        session_ttl_s=3600,
        ticket_ttl_s=600,
        jwks=JwksCache(),
        limiter=AsyncLimiter(60, 60),
    )


def _client(
    operator: OperatorServices | None = None, tenant_id: str = "Apple-billing"
) -> TestClient:
    """Edge app with fakes; operator omitted means the 503 path.

    Authenticated variants carry a root session cookie, so the tests prove
    route-level enforcement instead of tripping the middleware.
    """
    services = EdgeServices(
        code_search=CodeSearchService(),
        log_search=InMemoryLogSearchService(),
        catalog=build_database_catalog_service(AllowAllGrants(), InMemoryCatalogStore()),
        evidence=InMemoryEvidenceGateway(AllowAllGrants()),
        checkout_root=_SHOP,
    )
    if operator is None:
        return TestClient(create_app(services), raise_server_exceptions=False)
    client = TestClient(
        create_app(services, operator, _bff(operator)), raise_server_exceptions=False
    )
    # Share one portal for the suite: detached run workers outlive any
    # single request the way they do on a persistent server loop.
    client._transport.portal_factory = _shared_portal_factory  # type: ignore[attr-defined]
    client.cookies.set(
        SESSION_COOKIE,
        mint_session("op-1", tenant_id, "local", _TEST_SECRET, 3600, True),
    )
    return client


def _operator(
    prefix: str = "Apple-", db_supported: bool = True, tenant_id: str = "Apple-billing"
) -> OperatorServices:
    services = OperatorServices(
        operators=FakeOperators(),
        tenants=FakeTenants(),
        users=FakeUsers(),
        memberships=FakeMemberships(),
        applications=FakeApplications(),
        candidates=FakeCandidates(),
        datasources=FakeDatasourceCatalog(),
        credentials=FakeCredentials(db_supported=db_supported),
        registry=FakeRegistry(),
        operator_secrets=FakeOperatorSecrets(),
    )
    services.operators.rows["op-1"] = Operator(id="op-1", tenant_prefix=prefix)
    services.operators.credentials["op-1"] = LocalCredential(salt_hex="salt", hash_hex="hash")
    services.tenants.rows[tenant_id] = Tenant(
        tenant_id=tenant_id, operator_id="op-1", display_name="Billing"
    )
    return services


def _empty() -> OperatorServices:
    """Operator bundle with no rows. Signup is the only route that accepts it."""
    return OperatorServices(
        operators=FakeOperators(),
        tenants=FakeTenants(),
        users=FakeUsers(),
        memberships=FakeMemberships(),
        applications=FakeApplications(),
        candidates=FakeCandidates(),
        datasources=FakeDatasourceCatalog(),
        credentials=FakeCredentials(),
        registry=FakeRegistry(),
        operator_secrets=FakeOperatorSecrets(),
    )


def _seeded() -> TestClient:
    """Client with op-1 plus its Apple-billing tenant ready for user creation."""
    client = _client(_operator())
    created = client.post(
        "/v1/operator/op-1/tenants",
        json={"entered": "billing", "display_name": "Billing"},
    )
    assert created.status_code == 201, created.text
    return client


def _mkuser(
    client: TestClient,
    user_id: str,
    tenant_id: str = "Apple-billing",
    granter: str = "op-1",
    is_admin: str = "member",
) -> TestClient:
    """Root- or admin-create one user; asserts the write landed."""
    created = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": user_id,
            "tenant_id": tenant_id,
            "granted_by": granter,
            "reason": "seed",
            "is_admin": is_admin,
        },
    )
    assert created.status_code == 201, created.text
    return client


def _signup_payload(operator_id: str = "op-1", admin_id: str = "ada") -> dict[str, object]:
    """Minimal empty-state bootstrap body."""
    return {
        "operator": {"id": operator_id, "tenant_prefix": "Acme-"},
        "tenant": {"entered": "billing"},
        "admin": {"user_id": admin_id, "password": "correct-horse-12"},
    }


def _signup_payload(operator_id: str = "op-1") -> dict[str, object]:
    """Minimal root-only bootstrap body."""
    return {
        "operator": {"id": operator_id, "tenant_prefix": "Acme-"},
        "password": "correct-horse-12",
    }


def _operator_session(client: TestClient, user_id: str = "op-1") -> TestClient:
    """Overwrite the jar cookie with an operator-scoped root session."""
    client.cookies.set(
        SESSION_COOKIE,
        mint_session(user_id, None, "local", _TEST_SECRET, 3600, True, "operator"),
    )
    return client


def _tenant_client(
    client: TestClient, user_id: str, tenant_id: str = "Apple-billing"
) -> TestClient:
    """Same app, acting as a non-root tenant member."""
    return TestClient(
        client.app,
        cookies={
            SESSION_COOKIE: mint_session(user_id, tenant_id, "local", _TEST_SECRET, 3600, False)
        },
    )


def _candidate_client(
    repos: dict[str, tuple[str, ...]] | None = None,
    ids: dict[str, str] | None = None,
) -> TestClient:
    """Root client with provider and clone doubles wired."""
    github = FakeGitHub(
        orgs=("acme", "globex"),
        repos=repos
        if repos is not None
        else {"acme": ("acme/shop", "acme/ledger"), "globex": ("globex/pay",)},
        ids=ids or {},
    )
    return _cloned(_githubed(_seeded(), github), FakeClone())


def _candidate_app(
    client: TestClient,
    orgs: list[str] | None = None,
    credential: str = "github",
) -> dict[str, object]:
    """One application with a stored credential, ready to enumerate."""
    _credentialed(client)
    body: dict[str, object] = {"name": "shop"}
    if credential:
        body["credential"] = credential
    if orgs is not None:
        body["orgs"] = orgs
    created = client.post("/v1/operator/op-1/tenants/Apple-billing/applications", json=body)
    assert created.status_code == 201, created.text
    return created.json()  # type: ignore[no-any-return]


class FakeGitHub:
    """Provider double. Verify-then-list, tuples with truncation flags."""

    def __init__(
        self,
        orgs: tuple[str, ...] = ("acme",),
        repos: dict[str, tuple[str, ...]] | None = None,
        broken: bool = False,
        failure: str = "github unreachable",
        ids: dict[str, str] | None = None,
    ) -> None:
        self._orgs = orgs
        self._repos = repos if repos is not None else {"acme": ("acme/shop",)}
        self._broken = broken
        self._failure = failure
        self._ids = ids or {}

    async def verify_token(self, token: object) -> GitHubIdentity:
        if self._broken or not token:
            raise GitHubError("github rejected the token")
        return GitHubIdentity(login="ada", scopes=("repo",), rate_limit_remaining=10)

    async def list_orgs(self, token: object) -> tuple[tuple[GitHubOrg, ...], bool]:
        if self._broken:
            raise GitHubError(self._failure)
        return tuple(GitHubOrg(login=name) for name in self._orgs), False

    async def list_repos(self, token: object, org: str) -> tuple[tuple[GitHubRepo, ...], bool]:
        if self._broken:
            raise GitHubError(self._failure)
        rows = tuple(
            GitHubRepo(
                full_name=name,
                remote_id=self._ids.get(name, ""),
                default_branch="main",
                private=False,
            )
            for name in self._repos.get(org, ())
        )
        return rows, False


def _githubed(client: TestClient, github: FakeGitHub) -> TestClient:
    """Serve provider calls from the double instead of the network."""
    client.app.state.github_client = github
    return client


class FakeDbProbe:
    """Database prober double. Refuses with a reason when told; records attempts."""

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason
        self.attempts: list[tuple[str, str]] = []

    async def __call__(self, dsn: SecretStr, dialect: str, *, probe: str = "") -> None:
        self.attempts.append((dsn.get_secret_value(), dialect))
        if self.reason is not None:
            raise DatabaseCredentialError(self.reason)


def _dbed(client: TestClient, probe: FakeDbProbe) -> TestClient:
    """Serve database probes from the double instead of a live database."""
    client.app.state.db_probe = probe
    return client


_DSN = "postgresql+asyncpg://billing_ro:s3cret@db.internal:5432/billing"


def _real_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixture: Path,
    repo_root: str = "acme/shop",
    operator_id: str = "op-1",
    tenant_id: str = "Apple-billing",
) -> Path:
    """Copy a fixture tree into the clone base as a committable checkout."""
    import shutil
    import subprocess

    org, _, repo = repo_root.partition("/")
    dest = tmp_path / operator_id / tenant_id / org / repo
    shutil.copytree(fixture, dest)
    subprocess.run(["git", "init"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "seed"],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path))
    return dest


def _credentialed(client: TestClient, name: str = "github") -> TestClient:
    """Store a provider token through the fake provider client."""
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": name, "token": "gho_good"},
    )
    assert created.status_code == 201, created.text
    return client


def _captured(client: TestClient, repo_root: str, serv: str = "api") -> None:
    """Fake a captured registry row with one hosted service."""
    services = client.app.state.operator_services
    assert isinstance(services.registry, FakeRegistry)
    services.registry.rows[("Apple-billing", repo_root)] = RepositoryDetails(
        tenant_id="Apple-billing",
        repo_root=repo_root,
        name=repo_root.rsplit("/", 1)[-1],
        services=(serv,),
        datasources=("db",),
    )


class FakeClone:
    """Checkout double. Records calls, pins a fixed revision."""

    def __init__(
        self,
        revision: str = "abc123",
        broken: str | None = None,
        seed_jndi: str | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.tokens: list[str | None] = []
        self._revision = revision
        self._broken = broken
        self._seed_jndi = seed_jndi

    def clone(self, remote_url: str, dest, branch, token, timeout_s: float):  # noqa: ANN001, ANN202
        from pathlib import Path as _Path

        from inquest.runtime.git_clone import CloneAuthFailed, CloneResult

        self.calls.append(remote_url)
        self.tokens.append(token.get_secret_value() if token is not None else None)
        if self._broken == "auth":
            raise CloneAuthFailed("remote rejected the credential during clone")
        if self._seed_jndi is not None:
            root = _Path(dest)
            root.mkdir(parents=True, exist_ok=True)
            (root / "datasource.xml").write_text(
                f'<beans><jee:jndi-lookup id="ds" jndi-name="{self._seed_jndi}" /></beans>'
            )
        return CloneResult(dest=_Path(dest), revision_sha=self._revision, branch=branch or "main")


class HealingClone:
    """Clone double that materializes a real git checkout at dest on clone."""

    def __init__(self, revision: str = "b" * 40) -> None:
        self.calls: list[str] = []
        self.tokens: list[str | None] = []
        self._revision = revision

    def clone(self, remote_url: str, dest, branch, token, timeout_s: float):  # noqa: ANN001, ANN202
        import subprocess
        from pathlib import Path as _Path

        from inquest.runtime.git_clone import CloneResult

        self.calls.append(remote_url)
        self.tokens.append(token.get_secret_value() if token is not None else None)
        root = _Path(dest)
        root.mkdir(parents=True, exist_ok=True)
        (root / "app.py").write_text("import os\n\nprint(os.getcwd())\n")
        (root / "application.properties").write_text(
            "spring.datasource.url=jdbc:oracle:thin:@db:1521/xe\n"
        )
        (root / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>")
        (root / "datasource.xml").write_text(
            '<beans xmlns:jee="http://www.springframework.org/schema/jee">'
            '<jee:jndi-lookup id="shopDs" jndi-name="acme.shop.DataSource" />'
            "</beans>"
        )
        subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
        # Tolerate re-clones over a persistent dest: identical content means
        # nothing to commit, and the prior HEAD is the pinned revision.
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "seed"],
            cwd=root,
            check=False,
            capture_output=True,
        )
        return CloneResult(dest=root, revision_sha=self._revision, branch=branch or "main")


def _cloned(client: TestClient, clone: FakeClone) -> TestClient:
    """Serve checkouts from the double instead of system git."""
    client.app.state.clone_port = clone
    return client


def _scratch_checkout(
    base: Path, tenant_id: str = "Apple-billing", operator_id: str = "op-1"
) -> Path:
    """A real git checkout with one python file. Clone machinery not involved."""
    import subprocess

    dest = base / operator_id / tenant_id / "acme" / "shop"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "app.py").write_text("import os\n\nprint(os.getcwd())\n")
    (dest / "application.properties").write_text(
        "spring.datasource.url=jdbc:oracle:thin:@db:1521/xe\n"
    )
    (dest / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>")
    subprocess.run(["git", "init"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=dest, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "seed"],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    return dest


def _sso_config() -> dict[str, object]:
    """Minimal valid Entra config body."""
    return {
        "sso_kind": "entra",
        "sso_issuer": "https://login.microsoftonline.com/tenant/v2.0",
        "sso_client_id": "client-1",
        "sso_tenant_hint": "tenant",
        "external_subject": "subject-1",
        "external_issuer": "https://login.microsoftonline.com/tenant/v2.0",
    }


def _db_tables() -> list:
    """Two canned tables the scripted catalog serves for billing-db."""
    from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema

    def table(name: str) -> TableSchema:
        return TableSchema(
            table_ref=TableRef(datasource_id="billing-db", table_name=name),
            columns=(ColumnSchema(name="id", data_type="INTEGER", nullable=False),),
            primary_key=("id",),
            foreign_keys=(),
        )

    return [table("orders"), table("order_item")]


def _bound_client(
    tenant_id: str = "Apple-billing",
    credential_name: str = "billing-ro",
    datasource_id: str = "billing-db",
) -> tuple:
    """Root client with an app, a stored DB credential, and a scripted catalog."""
    import asyncio

    from inquest.edge.deps import EdgeServices
    from tests.doubles import ScriptedCatalog

    operator = _operator(tenant_id=tenant_id)
    client = _client(operator, tenant_id=tenant_id)
    asyncio.run(
        operator.credentials.put(
            tenant_id, credential_name, "db", b"postgresql://db:5432/orders", ("db.read",)
        )
    )
    created = client.post(
        f"/v1/operator/op-1/tenants/{tenant_id}/applications",
        json={"name": "shop", "repos": ["shop"]},
    )
    assert created.status_code == 201, created.text
    services = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=ScriptedCatalog(*_db_tables(), tenant_id=tenant_id, datasource_id=datasource_id),
        evidence=services.evidence,
        checkout_root=services.checkout_root,
    )
    client.app.state.db_probe = FakeDbProbe()
    return client, operator


def _catalog_client() -> TestClient:
    """Root client with a stored credential and a scripted live catalog."""
    client, _ = _bound_client()
    return client


def _org_app(client: TestClient, credential: str = "") -> TestClient:
    """One application ready for org capture, credential linked when named."""
    body: dict[str, object] = {"name": "shop"}
    if credential:
        _credentialed(client)
        body["credential"] = credential
    created = client.post("/v1/operator/op-1/tenants/Apple-billing/applications", json=body)
    assert created.status_code == 201, created.text
    return client


def _poll_run(client: TestClient, run_id: str) -> dict[str, object]:
    """Poll one run to a terminal state. Refused and done both stop the poll."""
    import time as _time

    for _ in range(100):
        status = client.get(f"/v1/operator/op-1/tenants/Apple-billing/orgs/captures/{run_id}")
        assert status.status_code == 200, status.text
        body = status.json()
        if body["state"] in ("done", "refused"):
            return body  # type: ignore[no-any-return]
        _time.sleep(0.05)
    raise AssertionError("org run never reached a terminal state")


def _member_client() -> TestClient:
    """Seeded app acting as a plain tenant member. Kept for reference; prefer inline."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    return _tenant_client(client, "u-9")
