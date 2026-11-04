"""Probe port fakes for consumer tests. Scripted results, no I/O, no clock reads."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from inquest.profiles.probes import ProbeDefinition, ProbePort, ProbeResult, ProbeStatus


class ScriptedProbePort:
    """ProbePort fake returning scripted results by probe name.

    Unscripted probes return UNKNOWN rather than guessing, and every
    invocation is recorded for assertions.
    """

    def __init__(self, scripted: dict[str, ProbeStatus] | None = None) -> None:
        self.scripted = dict(scripted or {})
        self.ran: list[ProbeDefinition] = []

    def run(self, definition: ProbeDefinition) -> ProbeResult:
        """Return the scripted status, or UNKNOWN when unscripted."""
        self.ran.append(definition)
        return ProbeResult(
            probe=definition.name,
            status=self.scripted.get(definition.name, ProbeStatus.UNKNOWN),
            observed_at=datetime.now(UTC),
        )


def assert_probe_port_contract(make: Callable[[], tuple[ProbePort, str]]) -> None:
    """Shared ProbePort shape: scripted statuses return, unknowns stay UNKNOWN."""
    port, scripted = make()
    assert (
        port.run(
            ProbeDefinition(datasource_id="d", system="s", name=scripted, kind="connectivity")
        ).status
        is ProbeStatus.PASS
    )
    assert (
        port.run(
            ProbeDefinition(datasource_id="d", system="s", name="unscripted", kind="connectivity")
        ).status
        is ProbeStatus.UNKNOWN
    )


__all__ = ["ScriptedProbePort", "assert_probe_port_contract"]
