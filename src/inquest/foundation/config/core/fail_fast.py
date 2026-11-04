"""Fail-fast error formatting. Field names only, never values."""

from __future__ import annotations


def format_boot_error(settings_name: str, reasons: tuple[str, ...]) -> str:
    """Render a boot error with field names only. No values, no secrets."""
    detail = "; ".join(reasons) if reasons else "unknown reason"
    return f"{settings_name} failed boot validation: {detail}"
