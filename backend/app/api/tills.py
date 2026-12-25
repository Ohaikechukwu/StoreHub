"""Till PCs: pairing, approval, and terminal binding for multi-till LAN stores.

A till PC self-registers with a device code after a staff member signs in on
it. An administrator then approves the device and may bind it to one numbered
terminal slot; a bound slot only opens sessions from requests that present
that device's code, which is how per-PC licensing is enforced in the shop.
"""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.organization import Branch
from app.models.sales import CashPoint, TillDevice
from app.services.audit import audit

router = APIRouter(prefix="/tills", tags=["tills"])


def till_response(device: TillDevice, cash_point_number: int | None = None) -> dict:
    return {"id": str(device.id), "device_code": device.device_code, "name": device.name,
            "branch_id": str(device.branch_id),
            "cash_point_id": str(device.cash_point_id) if device.cash_point_id else None,
            "cash_point_number": cash_point_number,
            "status": device.status,
            "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
            "created_at": device.created_at.isoformat() if device.created_at else None}


async def _load(db: AsyncSession, tenant_id: uuid.UUID, till_id: uuid.UUID) -> TillDevice:
    device = await db.scalar(select(TillDevice).where(
        TillDevice.id == till_id, TillDevice.tenant_id == tenant_id).with_for_update())
    if not device:
        raise HTTPException(404, "till device not found")
    return device


@router.post("/register")
async def register_till(data: dict, actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    """A till PC announces itself after a staff login on that machine."""
    await authorize(db, actor, "sales.create", request=data)
    device_code = (data.get("device_code") or "").strip().upper()
    if not device_code or len(device_code) < 4 or len(device_code) > 80:
        raise HTTPException(400, "device_code must be 4-80 characters")
    branch_id = uuid.UUID(str(data["branch_id"]))
    branch = await db.scalar(select(Branch).where(
        Branch.id == branch_id, Branch.tenant_id == actor.tenant_id))
    if not branch:
        raise HTTPException(404, "branch not found")
    device = await db.scalar(select(TillDevice).where(
        TillDevice.tenant_id == actor.tenant_id, TillDevice.device_code == device_code))
    if device:
        device.last_seen_at = datetime.now(timezone.utc)
        if device.status == "pending":
            device.name = (data.get("name") or device.name).strip()[:120]
    else:
        device = TillDevice(tenant_id=actor.tenant_id, branch_id=branch_id,
                            device_code=device_code,
                            name=(data.get("name") or f"Till {device_code[-4:]}").strip()[:120],
                            status="pending", last_seen_at=datetime.now(timezone.utc),
                            created_by_user_id=actor.user_id)
        db.add(device)
    await db.flush()
    await audit(db, actor.tenant_id, "till.registered", "till_device", str(device.id), {
        "device_code": device_code, "name": device.name, "status": device.status,
    }, str(actor.user_id))
    await db.commit()
    return till_response(device)


@router.get("")
async def list_tills(actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pos.cash_points.manage")
    rows = (await db.execute(
        select(TillDevice, CashPoint.number)
        .outerjoin(CashPoint, CashPoint.id == TillDevice.cash_point_id)
        .where(TillDevice.tenant_id == actor.tenant_id)
        .order_by(TillDevice.created_at.desc()))).all()
    return [till_response(device, number) for device, number in rows]


@router.post("/{till_id}/approve")
async def approve_till(till_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pos.cash_points.manage")
    device = await _load(db, actor.tenant_id, till_id)
    if device.status == "revoked":
        raise HTTPException(400, "a revoked till must be re-registered to be approved again")
    device.status = "approved"
    device.approved_by_user_id = actor.user_id
    device.last_seen_at = device.last_seen_at or datetime.now(timezone.utc)
    await audit(db, actor.tenant_id, "till.approved", "till_device", str(device.id), {
        "device_code": device.device_code,
    }, str(actor.user_id))
    await db.commit()
    return till_response(device)


@router.post("/{till_id}/revoke")
async def revoke_till(till_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pos.cash_points.manage")
    device = await _load(db, actor.tenant_id, till_id)
    device.status = "revoked"
    device.cash_point_id = None
    await audit(db, actor.tenant_id, "till.revoked", "till_device", str(device.id), {
        "device_code": device.device_code,
    }, str(actor.user_id))
    await db.commit()
    return till_response(device)


@router.post("/{till_id}/bind")
async def bind_till(till_id: uuid.UUID, data: dict,
                    actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    """Bind an approved till to one terminal slot (or unbind with a null id)."""
    await authorize(db, actor, "pos.cash_points.manage", request=data)
    device = await _load(db, actor.tenant_id, till_id)
    if device.status != "approved":
        raise HTTPException(400, "approve the till before binding it to a terminal")
    raw_point = data.get("cash_point_id")
    if raw_point in (None, "", "null"):
        device.cash_point_id = None
        await db.flush()
        await audit(db, actor.tenant_id, "till.unbinded", "till_device", str(device.id), {
            "device_code": device.device_code,
        }, str(actor.user_id))
        await db.commit()
        return till_response(device)
    point = await db.scalar(select(CashPoint).where(
        CashPoint.id == uuid.UUID(str(raw_point)), CashPoint.tenant_id == actor.tenant_id))
    if not point:
        raise HTTPException(404, "cash point not found")
    if point.branch_id != device.branch_id:
        raise HTTPException(400, "the terminal belongs to a different branch than the till")
    taken = await db.scalar(select(TillDevice).where(
        TillDevice.cash_point_id == point.id, TillDevice.id != device.id))
    if taken:
        raise HTTPException(409, f"that terminal is already bound to till '{taken.name}'")
    device.cash_point_id = point.id
    await db.flush()
    await audit(db, actor.tenant_id, "till.bound", "till_device", str(device.id), {
        "device_code": device.device_code, "cash_point_number": point.number,
    }, str(actor.user_id))
    await db.commit()
    return till_response(device, point.number)


__all__ = ["router"]
