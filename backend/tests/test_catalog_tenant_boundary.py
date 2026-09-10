"""The legacy bootstrap tenant endpoint is local-development only."""

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register mapped tables
from app.api.catalog import create_tenant
from app.core.config import settings
from app.models.base import Base
from app.models.organization import Tenant
from app.schemas.catalog import TenantCreate


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_legacy_tenant_bootstrap_is_hidden_outside_local_development(monkeypatch):
    engine, sessions = await make_session()
    async with sessions() as db:
        monkeypatch.setattr(settings, "environment", "production")
        with pytest.raises(HTTPException) as denied:
            await create_tenant(TenantCreate(name="Untrusted", slug=f"untrusted-{uuid.uuid4().hex[:8]}"), db)
        assert denied.value.status_code == 404
        assert await db.scalar(select(Tenant.id)) is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_tenant_bootstrap_remains_available_for_local_setup(monkeypatch):
    engine, sessions = await make_session()
    async with sessions() as db:
        monkeypatch.setattr(settings, "environment", "development")
        created = await create_tenant(TenantCreate(name="Local", slug=f"local-{uuid.uuid4().hex[:8]}"), db)
        assert created["name"] == "Local"
    await engine.dispose()
