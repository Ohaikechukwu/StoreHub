from fastapi import Query
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


def pagination_params(page: int = Query(default=1, ge=1),
                      page_size: int = Query(default=50, ge=1, le=200)) -> tuple[int, int]:
    return page, page_size


async def paginate(db: AsyncSession, query: Select, count_query: Select | None = None,
                   page: int = 1, page_size: int = 50):
    total_query = count_query or select(func.count()).select_from(query.subquery())
    total = int(await db.scalar(total_query) or 0)
    items = (await db.scalars(query.offset((page - 1) * page_size).limit(page_size))).all()
    return items, total, total > page * page_size
