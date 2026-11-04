"""Config: frozen settings root with fail-fast boot validation."""

from inquest.foundation.config.config import InquestBaseSettings, SettingsBootError
from inquest.foundation.config.core.fail_fast import format_boot_error

__all__ = ["InquestBaseSettings", "SettingsBootError", "format_boot_error"]
