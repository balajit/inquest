"""Unit tests for config."""

from __future__ import annotations

import pytest
from pydantic import Field, ValidationError
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings, SettingsBootError, format_boot_error


class SampleSettings(InquestBaseSettings):
    """Test double settings with a required field."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_SAMPLE_", frozen=True, extra="forbid")

    host: str = Field(description="Hostname under test.")
    port: int = Field(default=5432, description="Port under test.")
    retries: int = Field(default=3, description="Attempts under test.")


def test_from_env_loads_prefixed_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prefixed env vars populate the model."""
    monkeypatch.setenv("INQUEST_SAMPLE_HOST", "db.internal")
    settings = SampleSettings.from_env()
    assert settings.host == "db.internal"
    assert settings.port == 5432


def test_from_env_fails_fast_without_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing required field raises SettingsBootError naming the field only."""
    monkeypatch.delenv("INQUEST_SAMPLE_HOST", raising=False)
    with pytest.raises(SettingsBootError) as exc_info:
        SampleSettings.from_env()
    assert exc_info.value.settings_name == "SampleSettings"
    assert exc_info.value.reasons == ("host",)
    assert "db.internal" not in str(exc_info.value)


def test_from_env_reports_malformed_values_without_exposing_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unparseable values name the field; the offending value never appears."""
    monkeypatch.setenv("INQUEST_SAMPLE_HOST", "db.internal")
    monkeypatch.setenv("INQUEST_SAMPLE_PORT", "not-a-port-s3cret")
    with pytest.raises(SettingsBootError) as exc_info:
        SampleSettings.from_env()
    assert exc_info.value.reasons == ("port",)
    assert "not-a-port-s3cret" not in str(exc_info.value)


def test_from_env_sorts_and_dedups_multiple_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Multiple bad fields report once each, sorted."""
    monkeypatch.delenv("INQUEST_SAMPLE_HOST", raising=False)
    monkeypatch.setenv("INQUEST_SAMPLE_PORT", "bad")
    monkeypatch.setenv("INQUEST_SAMPLE_RETRIES", "worse")
    with pytest.raises(SettingsBootError) as exc_info:
        SampleSettings.from_env()
    assert exc_info.value.reasons == ("host", "port", "retries")
    assert "bad" not in str(exc_info.value)


def test_model_is_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Instances reject mutation after load."""
    monkeypatch.setenv("INQUEST_SAMPLE_HOST", "db.internal")
    settings = SampleSettings.from_env()
    with pytest.raises(ValidationError):
        settings.host = "other"


def test_format_boot_error_lists_names_only() -> None:
    """Formatter carries field names, never values."""
    rendered = format_boot_error("SampleSettings", ("host", "port"))
    assert rendered == "SampleSettings failed boot validation: host; port"
