"""Quote register: pro-forma pricing documents and their lifecycle."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.services.quotes import create_quote, list_quotes, quote_details, update_quote_status

router = APIRouter(prefix="/quotes", tags=["quotes"])


@router.post("", status_code=201)
async def create_new_quote(data: dict, actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "quotes.manage", request=data)
    try:
        result = await create_quote(db, actor.tenant_id, data, actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.get("")
async def list_all_quotes(status: str | None = Query(default=None), limit: int = 100,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "quotes.read")
    return await list_quotes(db, actor.tenant_id, status, limit)


@router.get("/number/{quote_number}")
async def quote_by_number(quote_number: str,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    """Quote detail by number; the POS uses this to load a basket."""
    await authorize(db, actor, "quotes.read")
    try:
        return await quote_details(db, actor.tenant_id, quote_number)
    except ValueError as caught:
        raise HTTPException(404, str(caught)) from caught


@router.post("/{quote_id}/status")
async def change_quote_status(quote_id: uuid.UUID, data: dict,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "quotes.manage", request=data)
    try:
        result = await update_quote_status(db, actor.tenant_id, quote_id,
                                           (data.get("status") or "").strip(),
                                           actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


__all__ = ["router"]
