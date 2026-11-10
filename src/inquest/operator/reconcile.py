"""Startup reconciliation. Resume re-runs from what was already started.

A restart marks running sweep rows failed-interrupted and moves cloning
rows back to queued, so the next trigger retries instead of sticking.
Tenant rows are reconciled per tenant; unknown tenants are skipped.
No new RLS: isolation rides the tenant_id predicate in the stores.
"""

from __future__ import annotations

from inquest.edge.operator_deps import OperatorServices
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


@traced("operator.reconcile.startup")
@timed("operator.reconcile.startup")
async def reconcile_tenant_runs(services: OperatorServices, tenant_id: str) -> dict[str, int]:
    """Reconcile one tenant's interrupted runs. Returns the marked counts."""
    logger.debug("run reconcile requested tenant_id=%s", tenant_id)
    swept = 0
    requeued = 0
    if services.sweep_runs is not None:
        swept = await services.sweep_runs.mark_interrupted(tenant_id)
    if services.clone_runs is not None:
        requeued = await services.clone_runs.requeue_cloning(tenant_id)
    logger.info(
        "run reconcile completed tenant_id=%s swept=%d requeued=%d",
        tenant_id,
        swept,
        requeued,
    )
    return {"swept": swept, "requeued": requeued}


@traced("operator.reconcile.all_tenants")
@timed("operator.reconcile.all_tenants")
async def reconcile_all_tenants(services: OperatorServices) -> dict[str, int]:
    """Reconcile every tenant known to the operator store. Never raises."""
    total = {"swept": 0, "requeued": 0, "tenants": 0}
    try:
        operators = await services.operators.list()
    except Exception:
        logger.warning("run reconcile skipped reason=operator-list-failed", exc_info=True)
        return total
    seen: set[str] = set()
    for operator in operators:
        try:
            tenants = await services.tenants.list_for_operator(operator.id)
        except Exception:
            logger.warning(
                "run reconcile skipped reason=tenant-list-failed operator_id=%s",
                operator.id,
                exc_info=True,
            )
            continue
        for tenant in tenants:
            if tenant.tenant_id in seen:
                continue
            seen.add(tenant.tenant_id)
            try:
                marked = await reconcile_tenant_runs(services, tenant.tenant_id)
                total["swept"] += marked["swept"]
                total["requeued"] += marked["requeued"]
                total["tenants"] += 1
            except Exception:
                logger.warning("run reconcile failed tenant_id=%s", tenant.tenant_id, exc_info=True)
    logger.info(
        "run reconcile swept tenants=%d swept=%d requeued=%d",
        total["tenants"],
        total["swept"],
        total["requeued"],
    )
    return total


__all__ = ["reconcile_all_tenants", "reconcile_tenant_runs"]
