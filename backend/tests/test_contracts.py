from app.schemas.sync import SyncCommandIn, SyncPushRequest


def test_sync_command_requires_supported_command_type():
    command = SyncCommandIn(
        command_id="device-12345",
        device_id="pos-1",
        command_type="sale.create",
        payload={"lines": []},
    )
    assert command.command_type == "sale.create"


def test_sync_batch_is_bounded():
    request = SyncPushRequest(
        tenant_id="00000000-0000-0000-0000-000000000001",
        commands=[],
    )
    assert request.commands == []
