from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession


@asynccontextmanager
async def transaction(db: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Commit once on success and roll back every mutation on failure."""
    try:
        yield db
        await db.commit()
    except Exception:
        await db.rollback()
        raise
