"""Routing prompt. Deterministic rendering; the model judges, never invents scope."""

from __future__ import annotations

from inquest.foundation.llm.core.model import ChatMessage, ChatRole
from inquest.routing.model import RepoEntry, RoutingRequest


def render_routing_prompt(
    request: RoutingRequest, inventory: tuple[RepoEntry, ...]
) -> tuple[ChatMessage, ChatMessage]:
    """Build the system plus user messages for one routing ask. Pure and golden-tested."""
    system = ChatMessage(
        role=ChatRole.SYSTEM,
        content=(
            "You rank code repositories to investigate first. "
            "Respond with a JSON array and nothing else. "
            "Each item has exactly two string fields: datasource_id and reason. "
            "Return at most 3 items, ordered best first. "
            "Use only datasource ids from the provided inventory; invent none. "
            "If nothing grounds the problem, return an empty array. "
            'Example: [{"datasource_id": "checkout", "reason": "owns orders table"}]'
        ),
    )
    lines = [
        f"tenant: {request.tenant_id}",
        f"kind: {request.kind or 'unknown'}",
        f"query: {request.query}",
    ]
    references = "; ".join(f"{ref.kind}:{ref.value}" for ref in request.references)
    lines.append(f"references: {references or 'none'}")
    lines.append("inventory:")
    for entry in inventory:
        lines.append(
            f"- repo={entry.repo_root} "
            f"services={','.join(entry.service_names)} "
            f"datasource_ids={','.join(entry.datasource_ids)} "
            f"owns={','.join(entry.owns) or 'none'} "
            f"aliases={','.join(entry.aliases) or 'none'}"
        )
    user = ChatMessage(role=ChatRole.USER, content="\n".join(lines))
    return system, user


__all__ = ["render_routing_prompt"]
