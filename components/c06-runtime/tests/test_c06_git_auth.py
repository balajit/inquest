"""C06 git auth args: single-source header, helpers disabled, nothing persisted."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr

from inquest.runtime.git_clone import _clone_args, _fetch_args

_TOKEN = SecretStr("s3cret")


def test_clone_args_single_header_with_token() -> None:
    """One extraHeader, helpers disabled, URL carries no credentials."""
    args = _clone_args("https://github.com/acme/shop", Path("/tmp/dest"), None, _TOKEN)
    headers = [arg for arg in args if arg.startswith("http.extraHeader=")]
    assert len(headers) == 1
    assert args.count("credential.helper=") == 1
    assert not any("s3cret@" in arg for arg in args)
    assert not any("s3cret" in arg and "extraHeader" not in arg for arg in args)


def test_clone_args_anonymous_disables_helpers() -> None:
    """No token means no header, but helpers stay disabled."""
    args = _clone_args("https://github.com/acme/shop", Path("/tmp/dest"), "main", None)
    assert not any(arg.startswith("http.extraHeader=") for arg in args)
    assert args.count("credential.helper=") == 1


def test_fetch_args_match_clone_auth() -> None:
    """Refresh sends the same single-source auth as fresh clones."""
    with_token = _fetch_args(Path("/tmp/dest"), _TOKEN)
    assert len([arg for arg in with_token if arg.startswith("http.extraHeader=")]) == 1
    assert with_token.count("credential.helper=") == 1
    without_token = _fetch_args(Path("/tmp/dest"), None)
    assert not any(arg.startswith("http.extraHeader=") for arg in without_token)
    assert without_token.count("credential.helper=") == 1
