"""Diagnose RepoGuidingAgent against the LIVE registry and snapshots. Reads only.

Loads questions from operator-held files, builds inventory plus signals plus
table evidence from the live databases, then routes each question under each
selected engine (deterministic with and without evidence, optional LLM judge)
and reports hints against expectations. File paths and tenant arrive via
argv; the driver holds no environment-specific defaults and never writes.

Supports an --export-inventory mode that dumps the live inventory to a JSON
file (operator-held path) so question files can be authored against real
repo roots, then reuses that dump via --corpus like the file-based driver.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


class _ChatLoggingClient:
    """Local-only wrapper: echoes chat messages plus reply to stdout.

    Gated by INQUEST_LLM_LOG_CHAT (default 1). Logs text only, never keys.
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner

    async def result_for(self, request: object) -> object:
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
        except Exception as exc:  # logging must never break the run
            print(f"(chat dump failed: {exc})")
        return result

    async def complete(self, request: object) -> object:
        return await self.result_for(request)


def _references(query: str) -> tuple[object, ...]:
    from inquest.intake.framing import extract_references
    from inquest.routing.model import RoutingReference

    return tuple(
        RoutingReference(kind=ref.kind, value=ref.value) for ref in extract_references(query)
    )


def _pool() -> object:
    from inquest.foundation.persistence import EnginePool
    from inquest.foundation.persistence.config import PersistenceConfig

    config = PersistenceConfig()  # type: ignore[call-arg]
    return EnginePool(
        metadata_dsn=config.metadata_dsn.get_secret_value(),
        investigations_dsn=config.investigations_dsn.get_secret_value(),
    )


def _question_extras(paths: list[str]) -> dict[str, dict[str, object]]:
    """Raw per-question keys the frozen model ignores: expected_top_repo, expect_empty."""
    extras: dict[str, dict[str, object]] = {}
    for path in paths:
        raw: object = json.loads(Path(path).read_text(encoding="utf-8"))
        items: object = raw.get("questions") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            qid = item.get("id")
            if isinstance(qid, str):
                extras[qid] = item
    return extras


async def _load_inventory(tenant: str) -> list[object]:
    from inquest.registry.persistence.stores import DbRepositoryRegistryStore
    from inquest.routing.inventory import DbRepoInventory

    pool = _pool()
    try:
        return list(await DbRepoInventory(DbRepositoryRegistryStore(pool)).list_repos(tenant))
    finally:
        await pool.dispose()


async def _diagnose(args: argparse.Namespace) -> int:
    from inquest.registry.persistence.stores import DbRepositoryRegistryStore
    from inquest.routing.evidence import DbTableEvidenceReader
    from inquest.routing.inventory import DbRepoInventory
    from inquest.routing.model import RoutingRequest
    from inquest.routing.services import build_repo_guiding_agent, inventory_digest
    from inquest.routing.signals import DbDatasourceSignalsReader
    from inquest.runtime.persistence.stores import (
        DbCatalogStore,
        DbSignalsStore,
        DbTableFailureStore,
    )
    from tests.benchmark.questions import load_questions, select_questions

    questions: list[object] = []
    for path in args.questions:
        questions.extend(load_questions(path))
    selected = select_questions(questions, tuple(args.only) or None, args.band)
    if not selected:
        print("no questions selected", file=sys.stderr)
        return 2
    extras = _question_extras(list(args.questions))

    pool = _pool()
    try:
        registry = DbRepositoryRegistryStore(pool)
        snapshots = DbCatalogStore(pool)
        failures = DbTableFailureStore(pool)
        signals_store = DbSignalsStore(pool)
        inventory = DbRepoInventory(registry)
        entries = await inventory.list_repos(args.tenant)
        if not entries:
            print(f"live inventory empty tenant={args.tenant}", file=sys.stderr)
            return 2
        print(f"live inventory repos={len(entries)} digest={inventory_digest(entries)}")
        owns_total = sum(len(entry.owns) for entry in entries)
        print(f"live inventory owns_nouns={owns_total}")
        if owns_total == 0:
            print("note: inventory owns empty, table evidence cannot fire on owns")

        signals = DbDatasourceSignalsReader(signals_store, snapshots)
        evidence_reader = DbTableEvidenceReader(snapshots, failures)
        agents: dict[str, object] = {}
        if args.evidence in ("off", "both"):
            agents["det-off"] = build_repo_guiding_agent(
                inventory, signals=signals, snapshots=snapshots
            )
        if args.evidence in ("on", "both"):
            agents["det-on"] = build_repo_guiding_agent(
                inventory, signals=signals, snapshots=snapshots, evidence=evidence_reader
            )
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
            agents["llm-on"] = build_repo_guiding_agent(
                inventory,
                llm=judge,  # type: ignore[arg-type]
                signals=signals,
                snapshots=snapshots,
                evidence=evidence_reader,
            )

        passes = 0
        total = 0
        for question in selected:
            refs = _references(question.query)
            request = RoutingRequest(
                tenant_id=args.tenant,
                frame_id=f"frm-live-{question.id}",
                kind=question.kind,
                references=refs,
                query=question.query,
            )
            extra = extras.get(question.id, {})
            want_top = extra.get("expected_top_repo")
            want_empty = bool(extra.get("expect_empty", False))
            for name, agent in agents.items():
                total += 1
                started = time.perf_counter()
                result = await agent.route(request)  # type: ignore[union-attr]
                route_ms = (time.perf_counter() - started) * 1000.0
                by_root = {entry.repo_root: entry for entry in entries}
                got_repos = [hint.repo_root for hint in result.hints]
                got = [
                    ds
                    for root in got_repos
                    for ds in sorted(set(by_root[root].datasource_ids))
                    if root in by_root
                ]
                want = list(question.expected_services_top_k or ())
                ds_hit = all(item in got[: len(want)] for item in want) if want else True
                if want_empty:
                    top_hit = not got_repos
                elif isinstance(want_top, str):
                    top_hit = bool(got_repos) and got_repos[0] == want_top
                else:
                    top_hit = True
                hit = ds_hit and top_hit
                passes += hit
                hint_str = ",".join(f"{h.repo_root}#{h.rank}" for h in result.hints[:5])
                print(
                    f"{question.id} [{question.band}] {name}: "
                    f"strategy={result.strategy} refs={len(refs)} repos=[{hint_str}] "
                    f"want_ds={want} ds_hit={ds_hit} top_hit={top_hit} "
                    f"{'HIT' if hit else 'MISS'} route_ms={route_ms:.1f}"
                )
                if not hit:
                    for hint in result.hints[:5]:
                        print(f"    - {hint.repo_root} rank={hint.rank} reason={hint.reason}")
        print(f"hit_rate={passes}/{total}")
        return 0 if passes == total else 1
    finally:
        await pool.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnose RepoGuidingAgent against live stores")
    parser.add_argument("--tenant", default="", help="Tenant id owning the registry rows")
    parser.add_argument(
        "--questions", action="append", default=[], help="Question file, repeatable"
    )
    parser.add_argument("--corpus", default="", help="Unused; live inventory always wins")
    parser.add_argument("--only", action="append", default=[], help="Question id, repeatable")
    parser.add_argument("--band", default=None)
    parser.add_argument("--router", choices=("deterministic", "llm"), default="deterministic")
    parser.add_argument("--evidence", choices=("on", "off", "both"), default="both")
    parser.add_argument("--export-inventory", default="", help="Dump live inventory JSON and exit")
    args = parser.parse_args(argv)
    if args.export_inventory:
        if not args.tenant:
            print("missing --tenant", file=sys.stderr)
            return 2
        entries = asyncio.run(_load_inventory(args.tenant))
        payload = {
            "tenant": args.tenant,
            "repos": [entry.model_dump(mode="json") for entry in entries],
        }
        Path(args.export_inventory).write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        print(f"inventory exported tenant={args.tenant} repos={len(entries)}")
        return 0
    if not args.tenant or not args.questions:
        print("missing --tenant and/or --questions", file=sys.stderr)
        return 2
    return asyncio.run(_diagnose(args))


if __name__ == "__main__":
    raise SystemExit(main())
