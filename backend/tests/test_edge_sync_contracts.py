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


def test_release_signature_roundtrip_and_tamper_rejection():
    """The staged-release channel: cloud signs per node, agent verifies."""
    from app.services.edge import sign_release_payload, verify_release_signature

    secret = "enrollment-secret-xyz"
    payload = {"release_id": "r-1", "version": "1.2.3",
               "image_ref": "registry/app@sha256:" + "a" * 64}
    signature = sign_release_payload(payload, secret)
    assert verify_release_signature(payload, signature, secret)

    # Tampered descriptor (e.g. swapped image_ref) fails verification.
    tampered = {**payload, "image_ref": "registry/evil@sha256:" + "b" * 64}
    assert not verify_release_signature(tampered, signature, secret)
    # Wrong key (different node) cannot forge.
    assert not verify_release_signature(payload, signature, "other-node-secret")
    # Missing signature never passes.
    assert not verify_release_signature(payload, "", secret)


def test_agent_staging_rejects_unsigned_release(monkeypatch, tmp_path):
    from app.workers import edge_sync_agent

    import hashlib
    from app.services.edge import hash_node_secret, sign_release_payload

    secret = "node-secret"
    monkeypatch.setattr(edge_sync_agent.settings, "edge_node_secret", secret)
    monkeypatch.setattr(edge_sync_agent.settings, "edge_update_directory", str(tmp_path))
    payload = {"release_id": "r-2", "version": "9.9.9",
               "image_ref": "registry/app@sha256:" + "c" * 64}
    unsigned = {k: v for k, v in payload.items() if k != "signature"}

    with pytest.raises(ValueError, match="signature"):
        edge_sync_agent.stage_release(unsigned)  # no signature at all

    with pytest.raises(ValueError, match="signature"):
        edge_sync_agent.stage_release({**unsigned, "signature": "deadbeef"})  # wrong

    # Cloud signs with the stored secret hash; agent verifies with the same
    # derivation from its plaintext secret.
    payload["signature"] = sign_release_payload(unsigned, hash_node_secret(secret))
    edge_sync_agent.stage_release(payload)  # correct signature stages
    assert edge_sync_agent.load_staged_release()["version"] == "9.9.9"


def test_edge_cloud_url_must_be_https():
    """run_forever refuses plaintext cloud endpoints; post/get enforce per call."""
    from app.workers.edge_sync_agent import require_secure_transport

    import app.core.config as config_module
    original = config_module.settings.edge_cloud_url
    try:
        config_module.settings.edge_cloud_url = "http://insecure.example.com"
        with pytest.raises(RuntimeError, match="https"):
            require_secure_transport()
        config_module.settings.edge_cloud_url = "https://api.example.com"
        require_secure_transport()
    finally:
        config_module.settings.edge_cloud_url = original
