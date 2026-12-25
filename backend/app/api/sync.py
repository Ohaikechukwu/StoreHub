import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.sync import SyncCommand, SyncConflict, SyncDevice
from app.schemas.sync import (ConflictResolution, DeviceRegister, SyncCommandResult,
                              SyncPushRequest)
from app.services.sync import (DeviceRegistrationError, latest_outbox_cursor, list_outbox,
                               process_command, register_device)

from app.services.sync_authorization import authorize_sync_command

router = APIRouter(prefix="/sync", tags=["sync"])


@router.post("/devices")
async def add_device(data: DeviceRegister, actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    # Registering a browser only creates a device bound to this authenticated
    # user. Cashiers must be able to do this for their own offline work; they
    # still cannot list, deactivate, or reassign any device.
    try:
        device = await register_device(db, actor.tenant_id, actor.user_id, data.model_dump())
    except DeviceRegistrationError as error:
        raise HTTPException(409, str(error)) from error
    await db.commit()
    return {"id": str(device.id), "device_id": device.device_id, "name": device.name,
            "platform": device.platform, "active": device.active}


@router.get("/devices")
async def list_devices(actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "sync.devices.manage")
    devices = (await db.scalars(select(SyncDevice).where(
        SyncDevice.tenant_id == actor.tenant_id).order_by(SyncDevice.name))).all()
    return [{"id": str(item.id), "device_id": item.device_id, "name": item.name,
             "platform": item.platform, "active": item.active,
             "last_seen_at": item.last_seen_at.isoformat() if item.last_seen_at else None}
            for item in devices]


@router.post("/push", response_model=list[SyncCommandResult])
async def push_commands(request: SyncPushRequest, db: AsyncSession = Depends(get_db),
                        actor: CurrentActor = Depends(current_actor)):
    if actor.tenant_id != request.tenant_id:
        raise HTTPException(403, "tenant access denied")
    results: list[SyncCommandResult] = []
    for command in request.commands:
        device = await db.scalar(select(SyncDevice).where(
            SyncDevice.tenant_id == actor.tenant_id, SyncDevice.device_id == command.device_id,
            SyncDevice.active.is_(True)))
        if not device or device.user_id != actor.user_id:
            raise HTTPException(403, "device is not registered to this user")
        device.last_seen_at = datetime.now(timezone.utc)
        existing = await db.scalar(select(SyncCommand).where(
            SyncCommand.tenant_id == request.tenant_id, SyncCommand.command_id == command.command_id))
        # A command id can only ever be replayed from the same registered
        # browser. This prevents an id guessed from another device from being
        # used as a status probe and lets retries survive later role changes.
        if existing:
            if existing.device_id != command.device_id:
                raise HTTPException(409, "command id is already owned by another device")
            results.append(SyncCommandResult(command_id=command.command_id,
                                             status="duplicate" if existing.status == "accepted" else existing.status,
                                             result=existing.result, error=existing.last_error))
            continue
        await authorize_sync_command(db, actor, command.command_type, command.payload)
        # Offline POS payloads deliberately do not trust a browser-provided
        # cashier identity. Bind the authenticated operator before recording
        # and executing the command, just as the online POS endpoint does.
        command_payload = dict(command.payload)
        if command.command_type == "sale.create":
            command_payload["sold_by_user_id"] = str(actor.user_id)
        record = SyncCommand(tenant_id=request.tenant_id, command_id=command.command_id,
                             device_id=command.device_id, command_type=command.command_type,
                             payload=command_payload, status="pending")
        db.add(record)
        await db.flush()
        status, result, error = await process_command(db, record)
        results.append(SyncCommandResult(command_id=command.command_id, status=status,
                                         result=result, error=error))
    await db.commit()
    return results


@router.post("/commands/{command_id}/retry", response_model=SyncCommandResult)
async def retry_command(command_id: str, actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "sync.conflicts.resolve")
    record = await db.scalar(select(SyncCommand).where(
        SyncCommand.command_id == command_id, SyncCommand.tenant_id == actor.tenant_id).with_for_update())
    if not record:
        raise HTTPException(404, "sync command not found")
    if record.status in {"accepted", "failed", "conflict", "dead_letter"}:
        raise HTTPException(409, "resolve the command conflict before retrying it")
    await authorize_sync_command(db, actor, record.command_type, record.payload)
    status, result, error = await process_command(db, record)
    await db.commit()
    return SyncCommandResult(command_id=record.command_id, status=status,
                             result=result, error=error)


@router.get("/local/failed")
async def list_failed_local_commands(actor: CurrentActor = Depends(current_actor),
                                     db: AsyncSession = Depends(get_db)):
    """Store-node tool: dead-lettered local commands blocking nothing but
    awaiting a fix — review, repair the cause, then requeue."""
    await authorize(db, actor, "sync.commands.read")
    from app.models.edge import LocalReplicationOutbox
    rows = (await db.scalars(select(LocalReplicationOutbox).where(
        LocalReplicationOutbox.tenant_id == actor.tenant_id,
        LocalReplicationOutbox.status == "failed").order_by(
        LocalReplicationOutbox.created_at.desc()).limit(200))).all()
    return [{"message_id": row.message_id, "command_type": row.command_type,
             "attempts": row.attempts, "last_error": row.last_error,
             "created_at": row.created_at.isoformat() if row.created_at else None}
            for row in rows]


@router.post("/local/failed/{message_id}/requeue")
async def requeue_failed_local_command(message_id: str, actor: CurrentActor = Depends(current_actor),
                                       db: AsyncSession = Depends(get_db)):
    """Return a dead-lettered command to the retry queue after fixing its cause."""
    await authorize(db, actor, "sync.conflicts.resolve")
    from app.models.edge import LocalReplicationOutbox
    record = await db.scalar(select(LocalReplicationOutbox).where(
        LocalReplicationOutbox.tenant_id == actor.tenant_id,
        LocalReplicationOutbox.message_id == message_id).with_for_update())
    if not record:
        raise HTTPException(404, "no dead-lettered command with that id")
    if record.status != "failed":
        raise HTTPException(409, f"command is {record.status}, not failed")
    record.status = "pending"
    record.attempts = 0
    await db.commit()
    return {"message_id": record.message_id, "status": record.status}


@router.get("/commands")
async def list_commands(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db), status: str | None = Query(default=None)):
    await authorize(db, actor, "sync.commands.read")
    query = select(SyncCommand).where(SyncCommand.tenant_id == actor.tenant_id)
    if status:
        query = query.where(SyncCommand.status == status)
    records = (await db.scalars(query.order_by(SyncCommand.created_at.desc()).limit(500))).all()
    return [{"command_id": item.command_id, "device_id": item.device_id,
             "command_type": item.command_type, "status": item.status,
             "attempts": item.attempts, "last_error": item.last_error,
             "dead_lettered": item.dead_lettered, "result": item.result}
            for item in records]


@router.get("/conflicts")
async def list_conflicts(actor: CurrentActor = Depends(current_actor),
                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "sync.commands.read")
    conflicts = (await db.scalars(select(SyncConflict).where(
        SyncConflict.tenant_id == actor.tenant_id, SyncConflict.status == "open")
        .order_by(SyncConflict.created_at.desc()))).all()
    return [{"id": str(item.id), "command_id": str(item.command_id), "reason": item.reason,
             "status": item.status, "created_at": item.created_at.isoformat()}
            for item in conflicts]


@router.post("/conflicts/{conflict_id}/resolve")
async def resolve_conflict(conflict_id: uuid.UUID, data: ConflictResolution,
                           actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "sync.conflicts.resolve")
    conflict = await db.scalar(select(SyncConflict).where(
        SyncConflict.id == conflict_id, SyncConflict.tenant_id == actor.tenant_id,
        SyncConflict.status == "open").with_for_update())
    if not conflict:
        raise HTTPException(404, "open sync conflict not found")
    command = await db.scalar(select(SyncCommand).where(
        SyncCommand.id == conflict.command_id, SyncCommand.tenant_id == actor.tenant_id,
    ).with_for_update())
    if not command:
        raise HTTPException(404, "sync command not found")
    conflict.status = "resolved"
    conflict.resolution = data.resolution
    conflict.resolved_by = actor.user_id
    conflict.resolution_payload = data.payload
    if data.resolution == "retry":
        await authorize_sync_command(db, actor, command.command_type, command.payload)
        command.dead_lettered = False
        command.status = "pending"
        command.attempts = 0
        await process_command(db, command)
    elif data.resolution == "reject":
        command.status = "failed"
    await db.commit()
    return {"status": "resolved", "conflict_id": str(conflict.id),
            "command_status": command.status}


@router.get("/pull")
async def pull_changes(tenant_id: uuid.UUID, cursor: str | None = Query(default=None),
                       db: AsyncSession = Depends(get_db),
                       actor: CurrentActor = Depends(current_actor)):
    if actor.tenant_id != tenant_id:
        raise HTTPException(403, "tenant access denied")
    await authorize(db, actor, "audit.read")
    try:
        events, next_cursor, has_more = await list_outbox(db, tenant_id, cursor)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"items": [{"id": str(event.id), "event_id": str(event.event_id),
                       "action": event.action, "entity_type": event.entity_type,
                       "entity_id": event.entity_id, "payload": event.payload,
                       "created_at": event.created_at.isoformat()} for event in events],
            "next_cursor": next_cursor, "has_more": has_more}


@router.get("/version")
async def live_change_marker(tenant_id: uuid.UUID, db: AsyncSession = Depends(get_db),
                             actor: CurrentActor = Depends(current_actor)):
    """An access-safe marker used by browsers to notice live tenant changes.

    The marker intentionally contains no event payload. Each page refreshes
    through its normal, permission-checked endpoint after it changes.
    """
    if actor.tenant_id != tenant_id:
        raise HTTPException(403, "tenant access denied")
    return {"cursor": await latest_outbox_cursor(db, tenant_id)}
