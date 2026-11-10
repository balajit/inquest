"""Integration: org capture over real git remotes plus the real cloner.

Proves the run handoff the routes will drive: enumerate a scripted roster,
clone each member from a local git remote with GitCliCloner, record rows
with provisional evidence, and group a renamed member as transferred.
Needs no network and no live backend; git itself is the only dependency.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from inquest.operator.applications import ApplicationProfile
from inquest.operator.github import GitHubError, GitHubRepo
from inquest.operator.org_capture import start_run_record
from inquest.registry.model import RepositoryDetails
from inquest.runtime.git_clone import GitCliCloner, clone_base
from tests.doubles.operator_ports import FakeApplications


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "it",
            "GIT_AUTHOR_EMAIL": "it@example.com",
            "GIT_COMMITTER_NAME": "it",
            "GIT_COMMITTER_EMAIL": "it@example.com",
        },
    )


def _seed_remote(root: Path, name: str) -> Path:
    """One committable remote with a manifest the miner can read."""
    remote = root / f"{name}.git"
    work = root / f"{name}-work"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    work.mkdir(parents=True, exist_ok=True)
    _git("init", cwd=work)
    _git("checkout", "-b", "main", cwd=work)
    (work / "app.py").write_text("print('hello')\n")
    _git("add", "app.py", cwd=work)
    _git("commit", "-m", "seed", cwd=work)
    _git("remote", "add", "origin", str(remote), cwd=work)
    _git("push", "origin", "HEAD:main", cwd=work)
    subprocess.run(
        ["git", "symbolic-ref", "HEAD", "refs/heads/main"],
        cwd=remote,
        check=True,
        capture_output=True,
    )
    return remote


class _ScriptedGithub:
    """Roster double keyed by remote path. Verify-then-list, like the real client."""

    def __init__(self, members: tuple[GitHubRepo, ...], dead: bool = False) -> None:
        self._members = members
        self._dead = dead

    async def verify_token(self, token: SecretStr) -> object:
        if self._dead or not token.get_secret_value():
            raise GitHubError("github rejected the token")
        return None

    async def list_repos(self, token: SecretStr, org: str) -> tuple[tuple[GitHubRepo, ...], bool]:
        return self._members, False


class _MemoryRegistry:
    """Registry double keyed by (tenant_id, repo_root)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], RepositoryDetails] = {}

    async def list_for_tenant(self, tenant_id: str) -> list[RepositoryDetails]:
        return [row for (tenant, _), row in self.rows.items() if tenant == tenant_id]

    async def record(self, entry: RepositoryDetails) -> RepositoryDetails:
        self.rows[(entry.tenant_id, entry.repo_root)] = entry
        return entry


@pytest.mark.integration
def test_org_run_clones_records_and_transfers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real clones land pinned rows; a renamed member names its survivor."""
    import asyncio

    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    shop = _seed_remote(tmp_path, "shop")
    ledger = _seed_remote(tmp_path, "ledger")
    assert clone_base() == tmp_path / "checkouts"

    registry = _MemoryRegistry()
    preseed = RepositoryDetails(
        tenant_id="it-org",
        repo_root="acme/old-shop",
        name="old-shop",
        services=("shop",),
        datasources=("acme/old-shop",),
        evidence={"remote_id": "7", "provisional": True},
    )
    asyncio.run(registry.record(preseed))

    members = (
        GitHubRepo(full_name="Acme/Shop", remote_id="7", default_branch="main"),
        GitHubRepo(full_name="acme/ledger", remote_id="8", default_branch="main"),
    )
    github = _ScriptedGithub(members)
    applications = FakeApplications()

    async def scenario() -> tuple[object, ...]:
        await applications.put(ApplicationProfile(tenant_id="it-org", name="shop", orgs=("acme",)))
        run = start_run_record("it-org", "shop", "acme", "", "it-op")
        # Local paths are not clonable as https URLs, so clone by path here
        # while the route layer keeps building https remotes for the provider.
        from inquest.operator import org_capture as capture_mod

        real_clone = GitCliCloner().clone
        remotes = {"acme/shop": str(shop), "acme/ledger": str(ledger)}

        def _pathed(
            remote_url: str, dest: Path, branch: str | None, token: object, timeout: float
        ) -> object:
            canonical = remote_url.removeprefix("https://github.com/")
            return real_clone(remotes[canonical], dest, branch, None, timeout)

        class _PathedClone:
            def clone(
                self,
                remote_url: str,
                dest: Path,
                branch: str | None,
                token: object,
                timeout_s: float,
            ) -> object:
                return _pathed(remote_url, dest, branch, token, timeout_s)

        await capture_mod.run_org_capture(
            run=run,
            org="acme",
            token=None,
            github=github,  # type: ignore[arg-type]
            clone=_PathedClone(),  # type: ignore[arg-type]
            registry=registry,
            applications=applications,
        )
        linked = await applications.get("it-org", "shop")
        assert linked is not None
        assert list(linked.repos) == ["acme/ledger", "acme/old-shop"]
        return run, registry, applications

    run, _, _ = asyncio.run(scenario())
    assert run.state == "done"
    by_root = {outcome.repo_root: outcome for outcome in run.outcomes}
    assert by_root["acme/shop"].outcome == "transferred"
    assert "acme/old-shop" in by_root["acme/shop"].detail
    assert by_root["acme/ledger"].outcome == "captured"
    assert len(by_root["acme/ledger"].revision) == 40
    stored = registry.rows[("it-org", "acme/ledger")]
    assert stored.evidence["provisional"] is True
    assert stored.evidence["remote_id"] == "8"
    assert stored.evidence["display_root"] == "acme/ledger"
    assert (tmp_path / "checkouts" / "it-op" / "it-org" / "acme" / "ledger").is_dir()
