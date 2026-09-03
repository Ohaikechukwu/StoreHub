import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.schemas.sync import ConflictResolution, DeviceRegister, SyncCommandIn
from app.services.sync import decode_cursor, encode_cursor


def test_sync_cursor_round_trips_event_position():
    event = SimpleNamespace(
        id=uuid.uuid4(),
        created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )
    cursor = encode_cursor(event)
    created_at, event_id = decode_cursor(cursor)
    assert created_at == event.created_at
    assert event_id == event.id


def test_legacy_timestamp_cursor_remains_supported():
    timestamp = "2026-01-02T03:04:05+00:00"
    created_at, event_id = decode_cursor(timestamp)
    assert created_at.isoformat() == timestamp
    assert event_id is None


def test_sync_device_and_conflict_contracts():
    device = DeviceRegister(device_id="pos-001", name="Front counter", platform="web")
    conflict = ConflictResolution(resolution="retry")
    command = SyncCommandIn(command_id="command-123", device_id=device.device_id,
                             command_type="sale.create", payload={"lines": []})
    assert device.device_id == command.device_id
    assert conflict.resolution == "retry"


def test_conflict_resolution_cannot_force_a_stale_command():
    with pytest.raises(ValueError):
        ConflictResolution(resolution="force")
