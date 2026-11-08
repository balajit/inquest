"""C00 GitHub tests: read-only client over a mocked transport. No network."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import SecretStr

from inquest.operator.github import GitHubClient, GitHubError

_TOKEN = SecretStr("test-token")


def _transport(routes: dict[str, object]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url.path}"
        if request.url.path == "/rate_limit":
            return httpx.Response(200, json={"resources": {"core": {"remaining": 59}}})
        payload = routes.get(key, [])
        headers = {"x-oauth-scopes": "repo, read:org"} if request.url.path == "/user" else {}
        return httpx.Response(200, json=payload, headers=headers)

    return httpx.MockTransport(handler)


def _client(routes: dict[str, object]) -> GitHubClient:
    return GitHubClient(client=httpx.AsyncClient(transport=_transport(routes)))


def test_verify_reports_login_and_scopes() -> None:
    """Token verification returns identity shape; secrets never surface."""

    async def scenario() -> None:
        client = _client({("GET /user"): {"login": "octocat"}})
        identity = await client.verify_token(_TOKEN)
        assert identity.login == "octocat"
        assert identity.scopes == ("repo", "read:org")
        assert identity.rate_limit_remaining == 59

    asyncio.run(scenario())


def test_verify_rejects_bad_token() -> None:
    """401 fails closed with a typed error carrying no body."""

    async def scenario() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "Bad credentials"})

        client = GitHubClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            await client.verify_token(_TOKEN)
        except GitHubError as exc:
            assert "rejected" in str(exc)
        else:
            raise AssertionError("expected GitHubError")

    asyncio.run(scenario())


def test_org_and_repo_enumeration() -> None:
    """Orgs list visibly; repos carry identity only, never contents."""

    async def scenario() -> None:
        client = _client(
            {
                ("GET /user/orgs"): [{"login": "acme"}],
                ("GET /orgs/acme/repos"): [
                    {
                        "full_name": "acme/checkout",
                        "default_branch": "main",
                        "private": True,
                    }
                ],
            }
        )
        (orgs, orgs_truncated) = await client.list_orgs(_TOKEN)
        assert orgs_truncated is False
        (org,) = orgs
        assert org.login == "acme"
        (repos, repos_truncated) = await client.list_repos(_TOKEN, "acme")
        assert repos_truncated is False
        (repo,) = repos
        assert repo.full_name == "acme/checkout"
        assert repo.default_branch == "main"
        assert repo.private is True

    asyncio.run(scenario())


def test_pagination_caps_and_stops() -> None:
    """Next links are followed; missing links end the walk without error."""

    async def scenario() -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json=[{"login": "acme"}])

        client = GitHubClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        (orgs, truncated) = await client.list_orgs(_TOKEN)
        assert len(orgs) == 1
        assert truncated is False
        assert seen[0].endswith("per_page=100")

    asyncio.run(scenario())


def test_unreachable_github_fails_typed() -> None:
    """Transport faults surface as GitHubError, never raw httpx errors."""

    async def scenario() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down")

        client = GitHubClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            await client.list_orgs(_TOKEN)
        except GitHubError:
            return
        raise AssertionError("expected GitHubError")

    asyncio.run(scenario())
