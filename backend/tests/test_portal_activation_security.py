import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers every table for the test schema
from app.models.base import Base
from app.models.user import User
from app.services.security import consume_security_token, issue_security_token


@pytest.mark.asyncio
async def test_new_portal_activation_link_invalidates_the_previous_link():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async with sessions() as db:
        user = User(email=f"patient-{uuid.uuid4().hex}@example.test", full_name="Patient",
                    password_hash="not-a-usable-password")
        db.add(user)
        await db.flush()
        first = await issue_security_token(db, user, "portal_activation")
        second = await issue_security_token(db, user, "portal_activation")
        await db.commit()

        assert first != second
        assert await consume_security_token(db, first, "portal_activation") is None
        assert await consume_security_token(db, second, "portal_activation") == user

    await engine.dispose()
