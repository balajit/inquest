"""Dispatch port fakes for consumer tests. Recording, never executing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from inquest.profiles.dispatch import DispatchIntent, DispatchPort


class RecordingDispatch:
    """DispatchPort fake that records intents and replays by dispatch key.

    Unlike the service, it performs no profile or grant validation: consumers
    testing orchestration care that intents were dispatched, not whether they
    would pass admission.
    """

    def __init__(self) -> None:
        self.dispatched: list[DispatchIntent] = []

    def dispatch(self, intent: DispatchIntent, at: datetime | None = None) -> DispatchIntent:
        """Record once per key; replays return the recorded intent."""
        _ = at
        for recorded in self.dispatched:
            if (recorded.tenant_id, recorded.dispatch_key) == (
                intent.tenant_id,
                intent.dispatch_key,
            ):
                return recorded
        self.dispatched.append(intent)
        return intent


def assert_dispatch_port_contract(make: Callable[[], tuple[DispatchPort, DispatchIntent]]) -> None:
    """Shared DispatchPort shape: dispatch echoes, replays return the record."""
    port, intent = make()
    first = port.dispatch(intent)
    assert first == intent
    assert port.dispatch(intent) == first


__all__ = ["RecordingDispatch", "assert_dispatch_port_contract"]
