"""Inject context carriers into every log record. No values invented."""

from __future__ import annotations

import logging as _stdlib_logging

from inquest.foundation.context import correlation_id, investigation_id, tenant_id


class ContextFilter(_stdlib_logging.Filter):
    """Attach tenant, investigation, and correlation ids to the record.

    Missing carriers stay None. Never fabricates, never logs payloads.
    """

    def filter(self, record: _stdlib_logging.LogRecord) -> bool:
        """Enrich the record in place. Always returns True."""
        record.tenant_id = tenant_id()
        record.investigation_id = investigation_id()
        record.correlation_id = correlation_id()
        return True
