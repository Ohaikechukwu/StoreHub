import pytest

from app.core.config import settings
from app.models.edge import LocalReplicationOutbox
from app.services.audit import _EDGE_REFERENCE_ENTITY_TYPES
from app.services.local_replication import assert_local_branch_scope


def test_local_outbox_uses_immutable_sequence_and_message_id_constraints():
    table = LocalReplicationOutbox.__table__
    assert table.c.origin_sequence.unique is True
    assert table.c.message_id.unique is True
    assert table.c.status.default.arg == "pending"


def test_local_node_rejects_commands_outside_its_assigned_branch():
    old_edge_mode, old_branches = settings.edge_mode, settings.edge_branch_ids
    settings.edge_mode, settings.edge_branch_ids = True, "branch-a"
    try:
        with pytest.raises(ValueError, match="outside"):
            assert_local_branch_scope(["branch-b"])
    finally:
        settings.edge_mode, settings.edge_branch_ids = old_edge_mode, old_branches


def test_cloud_reference_changes_are_eligible_for_store_refresh():
    assert {"product", "product_catalogue", "cash_point_set", "tenant_membership", "ward", "bed"} <= _EDGE_REFERENCE_ENTITY_TYPES
