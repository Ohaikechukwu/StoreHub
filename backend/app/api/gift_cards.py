"""Gift card register: issue, list, and void store credit."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.services.gift_cards import issue_gift_card, list_gift_cards, void_gift_card

router = APIRouter(prefix="/gift-cards", tags=["gift-cards"])


@router.post("", status_code=201)
async def issue(data: dict, actor: CurrentActor = Depends(current_actor),
                db: AsyncSession = Depends(get_db)):
    """Issue a gift card: takes cash now and records the liability."""
    await authorize(db, actor, "sales.create", request=data)
    try:
        result = await issue_gift_card(db, actor.tenant_id, data, actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.get("")
async def list_all(include_voided: bool = Query(default=True), limit: int = Query(default=200),
                   actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "sales.read")
    return await list_gift_cards(db, actor.tenant_id, include_voided, limit)


@router.post("/{card_id}/void")
async def void(card_id: uuid.UUID, data: dict, actor: CurrentActor = Depends(current_actor),
               db: AsyncSession = Depends(get_db)):
    """Void a fully spent card; cards holding value are refundable, not voidable."""
    await authorize(db, actor, "users.administer", request=data)
    try:
        result = await void_gift_card(db, actor.tenant_id, card_id, actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


__all__ = ["router"]
