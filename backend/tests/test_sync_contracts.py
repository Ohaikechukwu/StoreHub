import uuid
from types import SimpleNamespace

import pytest

from app.schemas.sync import ConflictResolution, DeviceRegister, SyncCommandIn
from app.services.sync import decode_cursor, encode_cursor


def test_sync_cursor_round_trips_event_position():
    event = SimpleNamespace(
        tenant_id=uuid.uuid4(), delivery_sequence=42,
    )
    cursor = encode_cursor(event)
    tenant_id, sequence = decode_cursor(cursor)
    assert tenant_id == event.tenant_id
    assert sequence == 42


def test_legacy_timestamp_cursor_remains_supported():
    timestamp = "2026-01-02T03:04:05+00:00"
    assert decode_cursor(timestamp) == (None, 0)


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


@pytest.mark.parametrize("value", ["bad cursor", "e30=", "W10=", "bnVsbA=="])
def test_malformed_cursor_is_rejected(value):
    with pytest.raises(ValueError, match="invalid sync cursor"):
        decode_cursor(value)
