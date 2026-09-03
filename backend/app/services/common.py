import uuid
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import Account
from app.services.audit import audit

MONEY = Decimal("0.01")


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(MONEY, rounding=ROUND_HALF_UP)


async def account(db: AsyncSession, tenant_id: uuid.UUID, code: str, name: str, kind: str,
                  *, is_system: bool = False, allow_manual_posting: bool = True):
    record = await db.scalar(select(Account).where(Account.tenant_id == tenant_id,
                                                   Account.code == code))
    if not record:
        record = Account(tenant_id=tenant_id, code=code, name=name, account_type=kind,
                         is_system=is_system, allow_manual_posting=allow_manual_posting)
        db.add(record)
        await db.flush()
    elif record.account_type != kind:
        raise ValueError(f"account {code} has type {record.account_type}, expected {kind}")
    elif is_system:
        record.is_system = True
        record.allow_manual_posting = allow_manual_posting
    return record


__all__ = ["MONEY", "account", "audit", "money"]
