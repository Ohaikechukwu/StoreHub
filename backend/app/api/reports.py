from datetime import date
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.licensing import require_module_access
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.user import TenantMembership
from app.services.dashboard import (management_dashboard, normalise_period, staff_dashboard,
                                    tenant_reporting_context)
from app.services.reports import (accounting_report, hospital_report, inventory_report,
                                  pharmacy_report, purchasing_report, sales_report,
                                  cash_reconciliation_report, stock_movement_report,
                                  aged_ledger_report)

router = APIRouter(prefix="/reports", tags=["reports"])


async def require_report_module(db: AsyncSession, actor: CurrentActor, module: str) -> None:
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.tenant_id == actor.tenant_id,
        TenantMembership.user_id == actor.user_id,
        TenantMembership.active.is_(True)))
    await require_module_access(db, actor.tenant_id, module, membership,
                                actor.role == "platform_super_admin")


async def _can(db: AsyncSession, actor: CurrentActor, permission: str) -> bool:
    try:
        await authorize(db, actor, permission)
        return True
    except HTTPException as error:
        if error.status_code != 403:
            raise
        return False


async def report_period(db: AsyncSession, actor: CurrentActor,
                        start: date | None, end: date | None) -> tuple[date, date, object]:
    _tenant, reporting_timezone = await tenant_reporting_context(db, actor.tenant_id)
    period_start, period_end = normalise_period(start, end, reporting_timezone)
    return period_start, period_end, reporting_timezone


@router.get("/my-overview")
async def my_overview(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    """Return a safe, role-specific workbench for the signed-in staff member."""
    return await staff_dashboard(db, actor.tenant_id, actor.user_id, actor.role, actor.branch_ids)


@router.get("/dashboard")
async def dashboard(start: date | None = None, end: date | None = None,
                    branch_id: uuid.UUID | None = None,
                    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    try:
        return await management_dashboard(db, actor.tenant_id, start, end, branch_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/accounting")
async def accounting(start: date | None = None, end: date | None = None,
                     actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await accounting_report(db, actor.tenant_id, period_start, period_end, reporting_timezone)


@router.get("/accounting/aged")
async def aged_accounting(as_of: date | None = None,
                          actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    return await aged_ledger_report(db, actor.tenant_id, as_of)


@router.get("/sales")
async def sales(start: date | None = None, end: date | None = None,
                branch_id: uuid.UUID | None = None,
                actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await sales_report(db, actor.tenant_id, period_start, period_end, branch_id, reporting_timezone)


@router.get("/inventory")
async def inventory(branch_id: uuid.UUID | None = None,
                    expiry_before: date | None = Query(default=None),
                    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    _start, _end, reporting_timezone = await report_period(db, actor, None, None)
    return await inventory_report(db, actor.tenant_id, branch_id, expiry_before,
                                  reporting_timezone=reporting_timezone)


@router.get("/stock-movements")
async def stock_movements(start: date | None = None, end: date | None = None,
                          branch_id: uuid.UUID | None = None, limit: int = 500,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await stock_movement_report(db, actor.tenant_id, period_start, period_end,
                                       branch_id, reporting_timezone, limit)


@router.get("/pharmacy")
async def pharmacy(start: date | None = None, end: date | None = None,
                   actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await require_report_module(db, actor, "pharmacy")
    await authorize(db, actor, "reports.read")
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await pharmacy_report(db, actor.tenant_id, period_start, period_end, reporting_timezone)


@router.get("/hospital")
async def hospital(start: date | None = None, end: date | None = None,
                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await require_report_module(db, actor, "hospital")
    await authorize(db, actor, "reports.read")
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await hospital_report(db, actor.tenant_id, period_start, period_end, reporting_timezone)


@router.get("/purchasing")
async def purchasing(start: date | None = None, end: date | None = None,
                    branch_id: uuid.UUID | None = None,
                    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await purchasing_report(db, actor.tenant_id, period_start, period_end, branch_id,
                                  reporting_timezone)


@router.get("/cash-reconciliation")
async def cash_reconciliation(start: date | None = None, end: date | None = None,
                              branch_id: uuid.UUID | None = None,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    if branch_id:
        assert_branch_access(actor, branch_id)
    elif actor.branch_ids:
        branch_id = next(iter(actor.branch_ids))
    period_start, period_end, reporting_timezone = await report_period(db, actor, start, end)
    return await cash_reconciliation_report(db, actor.tenant_id, period_start, period_end, branch_id,
                                            reporting_timezone)
