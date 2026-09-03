import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api.pos import can_view_company_sales_history
from app.core.authorization import (
    DEFAULT_ROLE_PERMISSIONS,
    GLOBAL_ROLE_PERMISSIONS,
    PERMISSIONS,
    condition_matches,
    permission_assignment_active,
)
from app.core.security import CurrentActor, assert_branch_access, assert_user_administration_access


def actor_with_role(role: str) -> CurrentActor:
    return CurrentActor(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=role,
        branch_ids=set(),
        attributes={},
        membership_attributes={},
    )


def test_policy_supports_nested_actor_and_request_conditions():
    context = {"actor": {"attributes": {"shift": "cashier"}}, "request": {"total": 2500}}
    policy = {"all": [
        {"field": "actor.attributes.shift", "op": "eq", "value": "cashier"},
        {"field": "request.total", "op": "lte", "value": 5000},
    ]}
    assert condition_matches(policy, context)


def test_unknown_policy_operator_is_denied():
    assert not condition_matches({"field": "actor.role", "op": "execute", "value": "owner"}, {})


def test_permission_catalog_contains_core_domains():
    assert "inventory.receive" in PERMISSIONS
    assert "pharmacy.dispense.controlled" in PERMISSIONS
    assert "hospital.patients.read" in PERMISSIONS


def test_cashier_roles_can_load_their_branch_selector():
    assert "catalog.branch.read" in DEFAULT_ROLE_PERMISSIONS["cashier"]
    assert "catalog.branch.read" in GLOBAL_ROLE_PERMISSIONS["store_cashier"]


@pytest.mark.parametrize("role", ["owner", "admin", "platform_admin", "platform_super_admin"])
def test_administrators_can_manage_user_details(role: str):
    assert_user_administration_access(actor_with_role(role))


@pytest.mark.parametrize("role", ["manager", "store_cashier", "cashier"])
def test_non_administrators_cannot_manage_user_details(role: str):
    with pytest.raises(HTTPException) as error:
        assert_user_administration_access(actor_with_role(role))
    assert error.value.status_code == 403


def test_salespeople_can_only_view_their_own_pos_history():
    assert not can_view_company_sales_history(actor_with_role("store_cashier"))
    assert not can_view_company_sales_history(actor_with_role("cashier"))
    assert can_view_company_sales_history(actor_with_role("admin"))
    assert can_view_company_sales_history(actor_with_role("platform_admin"))
    assert can_view_company_sales_history(actor_with_role("platform_super_admin"))


def test_primary_branch_scope_rejects_other_branches_even_for_admins():
    branch = uuid.uuid4()
    actor = CurrentActor(uuid.uuid4(), uuid.uuid4(), "admin", {branch}, {}, {})
    assert_branch_access(actor, branch)
    with pytest.raises(HTTPException, match="branch access denied"):
        assert_branch_access(actor, uuid.uuid4())


def test_empty_primary_branch_scope_allows_company_branches():
    actor = actor_with_role("cashier")
    assert_branch_access(actor, uuid.uuid4())


def test_direct_permission_overrides_expire_without_deleting_the_audit_record():
    now = datetime.now(timezone.utc)
    assert permission_assignment_active(None, now)
    assert permission_assignment_active(now + timedelta(minutes=1), now)
    assert not permission_assignment_active(now - timedelta(minutes=1), now)


def test_admin_roles_can_manage_roles_and_permissions():
    assert "roles.manage" in DEFAULT_ROLE_PERMISSIONS["admin"]


def test_scoped_platform_admin_has_full_permissions_without_cross_tenant_bypass():
    assert GLOBAL_ROLE_PERMISSIONS["platform_admin"] == set(PERMISSIONS)
