"""Gateway routes. Thin delegation: validate, call the port, return the envelope.

Code search reads the server's configured checkout (bounded sweep, sorted for
determinism); the other routes translate their body straight into the port
request. No business logic lives here beyond that translation. Services ride
on app state, set once by the app factory — never in the request.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from inquest.code_intel.config import CodeIntelligenceConfig
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchDocument, CodeSearchRequest, CodeSearchResult
from inquest.edge.deps import require_services
from inquest.edge.enforcement import require_tenant
from inquest.edge.models import CatalogCaptureBody, CodeSearchBody
from inquest.edge.operator_deps import require_operator_services
from inquest.evidence.model import EvidenceRequest, EvidenceResult
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.applications import DatasourceBinding, decode_binding
from inquest.runtime.db import DatabaseCatalogRequest, DatabaseCatalogResult, DatasourceRef
from inquest.runtime.logs import LogSearchRequest, LogSearchResult

logger = get_logger(__name__)

router = APIRouter()

MAX_CHECKOUT_FILES = 200
_CODE_SUFFIXES = (".py", ".java")


def _read_checkout(root: Path, cap_bytes: int) -> list[CodeSearchDocument]:
    """Sweep a checkout for code files. Sorted, capped, unreadable skipped silently."""
    documents: list[CodeSearchDocument] = []
    skipped = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in _CODE_SUFFIXES:
            continue
        if len(documents) >= MAX_CHECKOUT_FILES:
            skipped += 1
            continue
        try:
            if path.stat().st_size > cap_bytes:
                skipped += 1
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            skipped += 1
            continue
        documents.append(CodeSearchDocument(path=str(path.relative_to(root)), text=text))
    if skipped:
        logger.warning("checkout sweep skipped files=%d root=%s", skipped, root.name)
    return documents


@router.get("/healthz")
async def healthz() -> dict[str, bool]:
    """Liveness probe. No dependencies, no I/O beyond the socket."""
    return {"ok": True}


@router.post("/v1/code/search", response_model=CodeSearchResult)
@traced("edge.code.search")
@timed("edge.code.search")
async def code_search(request: Request, body: CodeSearchBody) -> CodeSearchResult:
    """Search the configured checkout. Corpus is server-side, never in the body."""
    require_tenant(request, body.tenant_id)
    services = require_services(request)
    documents = _read_checkout(services.checkout_root, CodeIntelligenceConfig().max_file_bytes)
    logger.debug(
        "code search requested tenant_id=%s query_chars=%d docs=%d",
        body.tenant_id,
        len(body.query),
        len(documents),
    )
    result = services.code_search.search(
        CodeSearchRequest(
            scope=RevisionScope(repo_ref=body.repo_ref, revision=body.revision),
            query=body.query,
            documents=documents,
            limit=body.limit,
        )
    )
    logger.info("code search completed tenant_id=%s hits=%d", body.tenant_id, len(result.hits))
    return result


@router.post("/v1/logs/search", response_model=LogSearchResult)
@traced("edge.logs.search")
@timed("edge.logs.search")
async def logs_search(request: Request, body: LogSearchRequest) -> LogSearchResult:
    """Search tenant logs. Tenant scoping is enforced by the adapter."""
    require_tenant(request, body.tenant_id)
    services = require_services(request)
    logger.debug("log search requested tenant_id=%s index=%s", body.tenant_id, body.index)
    result = await services.log_search.search(body)
    logger.info(
        "log search completed tenant_id=%s total=%d truncated=%s",
        body.tenant_id,
        result.total,
        result.truncated,
    )
    return result


async def _verified_binding_or_none(
    request: Request, tenant_id: str, datasource_id: str
) -> DatasourceBinding | None:
    """Active binding for one datasource, or None when nothing is bound."""
    operator_services = require_operator_services(request)
    for profile in await operator_services.applications.list_for_tenant(tenant_id):
        for entry in profile.systems:
            if entry.get("datasource_id", "").strip() != datasource_id:
                continue
            try:
                return decode_binding(entry)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    return None


@router.post("/v1/catalog/capture", response_model=DatabaseCatalogResult)
@traced("edge.catalog.capture")
@timed("edge.catalog.capture")
async def catalog_capture(request: Request, body: CatalogCaptureBody) -> DatabaseCatalogResult:
    """Capture or refresh one datasource catalog. Read-only against the tenant DB."""
    require_tenant(request, body.tenant_id)
    services = require_services(request)
    logger.debug(
        "catalog capture requested tenant_id=%s datasource_id=%s",
        body.tenant_id,
        body.source.datasource_id,
    )
    namespace = body.source.namespace
    table_allowlist = body.table_allowlist
    binding = await _verified_binding_or_none(
        request, body.tenant_id, body.source.datasource_id.strip()
    )
    if binding is not None:
        if not binding.verified:
            raise HTTPException(
                status_code=400,
                detail=f"datasource bound but not verified: {binding.datasource_id}",
            )
        if binding.dialect != body.source.dialect:
            raise HTTPException(
                status_code=400,
                detail=f"binding dialect {binding.dialect} does not match request",
            )
        if not binding.tables:
            raise HTTPException(
                status_code=400,
                detail=f"binding has no approved tables: {binding.datasource_id}",
            )
        if namespace is not None and binding.schemas and namespace not in binding.schemas:
            raise HTTPException(
                status_code=400,
                detail=f"namespace outside approved scope: {namespace}",
            )
        if namespace is None and len(binding.schemas) == 1:
            namespace = binding.schemas[0]
        if table_allowlist is not None:
            outside = sorted(set(table_allowlist) - set(binding.tables))
            if outside:
                raise HTTPException(
                    status_code=400,
                    detail=f"tables outside approved scope: {','.join(outside[:5])}",
                )
        else:
            table_allowlist = binding.tables
    result = await services.catalog.capture(
        DatabaseCatalogRequest(
            tenant_id=body.tenant_id,
            source=DatasourceRef(
                datasource_id=body.source.datasource_id,
                dialect=body.source.dialect,
                namespace=namespace,
                dsn=body.source.dsn,
            ),
            table_allowlist=table_allowlist,
            max_tables=body.max_tables,
            max_age_s=body.max_age_s,
            force_refresh=body.force_refresh,
        )
    )
    logger.info(
        "catalog capture completed tenant_id=%s tables=%d from_snapshot=%s",
        body.tenant_id,
        len(result.tables),
        result.from_snapshot,
    )
    return result


@router.post("/v1/evidence/retrieve", response_model=EvidenceResult)
@traced("edge.evidence.retrieve")
@timed("edge.evidence.retrieve")
async def evidence_retrieve(request: Request, body: EvidenceRequest) -> EvidenceResult:
    """Pull qualified evidence rows. Grants enforced per row by the gateway."""
    require_tenant(request, body.tenant_id)
    services = require_services(request)
    logger.debug(
        "evidence retrieve requested tenant_id=%s query_chars=%d",
        body.tenant_id,
        len(body.query),
    )
    result = await services.evidence.retrieve(body)
    logger.info(
        "evidence retrieve completed tenant_id=%s rows=%d misses=%d",
        body.tenant_id,
        len(result.entries),
        len(result.misses),
    )
    return result


__all__ = [
    "MAX_CHECKOUT_FILES",
    "code_search",
    "evidence_retrieve",
    "healthz",
    "logs_search",
    "router",
    "catalog_capture",
]
