from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.schemas.edge import (
    EdgeBackupManifest,
    EdgeBackupUploadRequest,
    EdgeMessageIn,
    EdgeSyncExchangeRequest,
    StoreNodeCreate,
)
from app.services.edge import command_branch_ids, hash_node_secret, payload_hash


def test_store_node_enrollment_requires_at_least_one_branch():
    with pytest.raises(ValidationError):
        StoreNodeCreate(tenant_id="4d5a2b91-e77f-422a-a541-303005ad192d", name="Main store", branch_ids=[])


def test_edge_exchange_message_contract_is_ordered_and_typed():
    message = EdgeMessageIn(message_id="3d0e0ec5-76cb-40d3-9e7b-c2d03881dddc", origin_sequence=1,
                            message_type="sale.posted", payload={"sale_id": "sale-1"},
                            occurred_at=datetime(2026, 8, 26, tzinfo=timezone.utc))
    request = EdgeSyncExchangeRequest(messages=[message])
    assert request.messages[0].origin_sequence == 1
    with pytest.raises(ValidationError):
        EdgeSyncExchangeRequest(messages=[{**message.model_dump(), "origin_sequence": 0}])


def test_edge_payload_hash_is_stable_and_node_secret_is_not_plaintext():
    assert payload_hash({"b": 2, "a": 1}) == payload_hash({"a": 1, "b": 2})
    assert hash_node_secret("high-entropy-secret") != "high-entropy-secret"


def test_backup_manifest_requires_sha256_and_positive_size():
    manifest = EdgeBackupManifest(object_key="tenant/node/backup.dump", sha256="a" * 64,
                                  size_bytes=1, outbox_through_sequence=0,
                                  completed_at=datetime(2026, 8, 26, tzinfo=timezone.utc))
    assert manifest.sha256 == "a" * 64
    with pytest.raises(ValidationError):
        EdgeBackupManifest(object_key="backup", sha256="invalid", size_bytes=0,
                           outbox_through_sequence=0,
                           completed_at=datetime.now(timezone.utc))
    upload = EdgeBackupUploadRequest(sha256="b" * 64, size_bytes=10, outbox_through_sequence=4)
    assert upload.outbox_through_sequence == 4


def test_store_node_mode_rejects_sqlite_and_requires_assigned_branches():
    with pytest.raises(ValidationError, match="PostgreSQL"):
        Settings(edge_mode=True, database_url="sqlite+aiosqlite:///./store.db",
                 edge_branch_ids="4d5a2b91-e77f-422a-a541-303005ad192d")
    with pytest.raises(ValidationError, match="EDGE_BRANCH_IDS"):
        Settings(edge_mode=True, database_url="postgresql+asyncpg://store:pass@db/store",
                 edge_branch_ids="not-a-uuid")


def test_purchase_creation_has_an_edge_branch_scope():
    branch_id = "4d5a2b91-e77f-422a-a541-303005ad192d"
    assert command_branch_ids("purchasing.create", {"branch_id": branch_id}) == [branch_id]
    assert command_branch_ids("hospital.ward.create", {"branch_id": branch_id}) == [branch_id]
