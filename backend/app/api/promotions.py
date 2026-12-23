"""Promotion register: configure automatic checkout discounts."""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.organization import Branch
from app.models.store import Promotion
from app.schemas.promotions import PromotionCreate, PromotionOut, PromotionUpdate
from app.services.audit import audit
from app.services.promotions import promotion_is_running

router = APIRouter(prefix="/promotions", tags=["promotions"])


def promotion_response(item: Promotion) -> dict:
    return {"id": str(item.id), "name": item.name,
            "branch_id": str(item.branch_id) if item.branch_id else None,
            "kind": item.kind, "value": str(item.value),
            "scope_type": item.scope_type, "scope_values": item.scope_values or [],
            "starts_at": item.starts_at.isoformat(),
            "ends_at": item.ends_at.isoformat() if item.ends_at else None,
            "active": item.active, "is_running": promotion_is_running(item)}


async def _branch_or_error(db: AsyncSession, tenant_id: uuid.UUID, branch_id: uuid.UUID) -> None:
    branch = await db.scalar(select(Branch).where(
        Branch.id == branch_id, Branch.tenant_id == tenant_id))
    if not branch:
        raise HTTPException(404, "branch not found in this company")


@router.get("")
async def list_promotions(active_only: bool = Query(default=False),
                          branch_id: uuid.UUID | None = None,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    """List the promotion register; POS uses active_only for basket display."""
    await authorize(db, actor, "promotions.read")
    filters = [Promotion.tenant_id == actor.tenant_id]
    if active_only:
        filters.append(Promotion.active.is_(True))
    if branch_id:
        # A branch-scoped listing still includes company-wide promotions.
        filters.append((Promotion.branch_id.is_(None)) | (Promotion.branch_id == branch_id))
    rows = (await db.scalars(select(Promotion).where(*filters).order_by(
        Promotion.starts_at.desc()))).all()
    return [promotion_response(item) for item in rows]


@router.post("", status_code=201)
async def create_promotion(data: PromotionCreate,
                           actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "promotions.manage")
    if data.branch_id:
        await _branch_or_error(db, actor.tenant_id, data.branch_id)
    promotion = Promotion(
        tenant_id=actor.tenant_id, branch_id=data.branch_id, name=data.name.strip(),
        kind=data.kind, value=data.value, scope_type=data.scope_type,
        scope_values=[str(item).strip() for item in data.scope_values],
        starts_at=data.starts_at, ends_at=data.ends_at, active=data.active,
    )
    db.add(promotion)
    await db.flush()
    await audit(db, actor.tenant_id, "promotion.created", "promotion", str(promotion.id),
                {"name": promotion.name, "kind": promotion.kind, "value": str(promotion.value),
                 "scope_type": promotion.scope_type, "active": promotion.active},
                str(actor.user_id))
    await db.commit()
    return promotion_response(promotion)


@router.put("/{promotion_id}")
async def update_promotion(promotion_id: uuid.UUID, data: PromotionUpdate,
                           actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "promotions.manage")
    promotion = await db.scalar(select(Promotion).where(
        Promotion.id == promotion_id, Promotion.tenant_id == actor.tenant_id).with_for_update())
    if not promotion:
        raise HTTPException(404, "promotion not found")
    before = promotion_response(promotion)
    updates = data.model_dump(exclude_unset=True)
    if "branch_id" in updates and updates["branch_id"]:
        await _branch_or_error(db, actor.tenant_id, updates["branch_id"])
    for field, value in updates.items():
        if field == "scope_values":
            promotion.scope_values = [str(item).strip() for item in value]
        elif field == "name" and value is not None:
            promotion.name = value.strip()
        else:
            setattr(promotion, field, value)
    await db.flush()
    await audit(db, actor.tenant_id, "promotion.updated", "promotion", str(promotion.id),
                {"before": before, "after": promotion_response(promotion)}, str(actor.user_id))
    await db.commit()
    return promotion_response(promotion)


__all__ = ["router"]
