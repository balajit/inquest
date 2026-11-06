"""Diagnose RepoGuidingAgent against external question files. Reads only, prints only.

Loads questions plus inventory, frames each query with C08 reference
extraction, routes deterministically (and optionally with the LLM judge),
then reports hints against expected_services_top_k. File paths arrive
via argv; the driver holds no environment-specific defaults.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


class _ChatLoggingClient:
    """Temporary local-only wrapper: echoes chat messages plus reply to stdout.

    Gated by INQUEST_LLM_LOG_CHAT (default 1). Logs text only, never keys.
    Lives in this untracked driver so no tracked file carries chat output.
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner

    async def complete(self, request: object) -> object:
        result = await self._inner.complete(request)  # type: ignore[union-attr]
        if os.getenv("INQUEST_LLM_LOG_CHAT", "1") != "1":
            return result
        try:
            messages = getattr(request, "messages", ())
            print("--- llm chat ---")
            for message in messages:
                print(f"[{message.role.value}]")
                print(message.content)
            tools = getattr(request, "tools", ())
            print(f"--- llm tools: {[tool.name for tool in tools]} ---")
            print(f"tool_choice={getattr(request, 'tool_choice', '')}")
            print("--- llm reply ---")
            print(getattr(result, "text", ""))
            for call in getattr(result, "tool_calls", ()) or ():
                print(f"[tool_call name={call.name} id={call.call_id}]")
                print(call.arguments)
            print(
                f"(model={getattr(result, 'model', '')} "
                f"provider={getattr(result, 'provider', '')} "
                f"input_tokens={getattr(result, 'input_tokens', 0)} "
                f"output_tokens={getattr(result, 'output_tokens', 0)} "
                f"tool_calls={len(getattr(result, 'tool_calls', ()) or ())})"
            )
        except Exception as exc:  # logging must never break the run
            print(f"(chat dump failed: {exc})")
        return result


def _references(query: str) -> tuple[object, ...]:
    from inquest.intake.framing import extract_references
    from inquest.routing.model import RoutingReference

    return tuple(
        RoutingReference(kind=ref.kind, value=ref.value) for ref in extract_references(query)
    )


async def _diagnose(args: argparse.Namespace) -> int:
    from inquest.routing.model import RoutingRequest
    from inquest.routing.services import build_repo_guiding_agent
    from tests.benchmark.questions import load_inventory, load_questions, select_questions
    from tests.doubles import ScriptedRepoInventory

    questions: list[object] = []
    for path in args.questions:
        questions.extend(load_questions(path))
    selected = select_questions(questions, tuple(args.only) or None, args.band)
    if not selected:
        print("no questions selected", file=sys.stderr)
        return 2

    inventory = load_inventory(args.corpus)
    from inquest.routing.services import inventory_digest

    digest = inventory_digest(inventory)
    import time

    wall_started = time.perf_counter()
    print(f"inventory repos={len(inventory)} digest={digest}")
    deterministic = build_repo_guiding_agent(ScriptedRepoInventory(*inventory))
    judge = None
    if args.router == "llm":
        from inquest.foundation.llm.config import LlmConfig
        from inquest.foundation.llm.core.factory import build_llm_client_for
        from inquest.foundation.resiliency import NotConfiguredError

        try:
            judge = build_llm_client_for(LlmConfig(), "routing")
        except NotConfiguredError as exc:
            print(f"llm router refused: {exc}", file=sys.stderr)
            return 2
        judge = _ChatLoggingClient(judge)

    agents = {"deterministic": deterministic}
    if judge is not None:
        agents["llm"] = build_repo_guiding_agent(ScriptedRepoInventory(*inventory), llm=judge)

    passes = 0
    for question in selected:
        refs = _references(question.query)
        request = RoutingRequest(
            tenant_id=args.tenant,
            frame_id=f"frm-diag-{question.id}",
            kind=question.kind,
            references=refs,
            query=question.query,
        )
        for name, agent in agents.items():
            route_started = time.perf_counter()
            result = await agent.route(request)
            route_ms = (time.perf_counter() - route_started) * 1000.0
            by_root = {entry.repo_root: entry for entry in inventory}
            got_repos = [hint.repo_root for hint in result.hints]
            got = [
                ds
                for root in got_repos
                for ds in sorted(set(by_root[root].datasource_ids))
                if root in by_root
            ]
            want = list(question.expected_services_top_k or ())
            hit = all(item in got[: len(want)] for item in want) if want else True
            passes += hit
            hint_str = ",".join(f"{h.repo_root}#{h.rank}" for h in result.hints[:5])
            print(
                f"{question.id} [{question.band}] {name}: "
                f"strategy={result.strategy} model={result.model or '-'} "
                f"refs={len(refs)} repos=[{hint_str}] "
                f"want={want} {'HIT' if hit else 'MISS'} route_ms={route_ms:.1f}"
            )
            if not hit:
                for hint in result.hints[:5]:
                    print(f"    - {hint.repo_root} rank={hint.rank} reason={hint.reason}")
    total = len(selected) * len(agents)
    wall_ms = (time.perf_counter() - wall_started) * 1000.0
    print(f"hit_rate={passes}/{total} wall_ms={wall_ms:.0f}")
    return 0 if passes == total else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnose RepoGuidingAgent routing")
    parser.add_argument(
        "--questions", action="append", default=[], help="Question file, repeatable"
    )
    parser.add_argument("--corpus", default="", help="Inventory/corpus file")
    parser.add_argument("--only", action="append", default=[], help="Question id, repeatable")
    parser.add_argument("--band", default=None)
    parser.add_argument("--tenant", default="diag")
    parser.add_argument("--router", choices=("deterministic", "llm"), default="deterministic")
    args = parser.parse_args(argv)
    if not args.questions or not args.corpus:
        print("missing --questions and/or --corpus", file=sys.stderr)
        return 2
    return asyncio.run(_diagnose(args))


if __name__ == "__main__":
    raise SystemExit(main())
