import pytest
from sqlalchemy import BigInteger

from app.core.licensing import (ALL_MODULES, CORE_MODULES, LICENSED_MODULES,
                                membership_modules, normalize_enabled_modules,
                                normalize_licensed_modules)
from app.models.licensing import LicensePayment, LicensePlan
from app.schemas.platform import LicensePlanCreate


def test_every_product_module_can_be_licensed():
    assert LICENSED_MODULES == ALL_MODULES
    assert normalize_licensed_modules(
        ["Store", "inventory", "stock", "accounting", "Laboratory", "pharmacy", "hospital"]
    ) == ["accounting", "hospital", "inventory", "laboratory", "pharmacy", "stock", "store"]


def test_unknown_module_cannot_be_added_to_a_tenant_license():
    with pytest.raises(ValueError, match="unsupported licensed module"):
        normalize_licensed_modules(["unknown_module"])


def test_platform_super_admin_has_all_modules_even_without_tenant_license():
    assert membership_modules([], None, is_platform_super_admin=True) == sorted(ALL_MODULES)


def test_non_super_administrators_still_require_tenant_module_entitlement():
    assert membership_modules([], None, is_platform_super_admin=False) == []


def test_core_module_names_are_canonical_and_legacy_enabled_values_are_supported():
    assert CORE_MODULES == frozenset({"store", "inventory", "stock", "accounting"})
    assert normalize_enabled_modules(["pos", "purchasing", "inventory", "reports", "hospital"]) == [
        "accounting", "hospital", "inventory", "stock", "store",
    ]


def test_annual_plan_and_payment_amounts_support_large_minor_unit_values():
    amount = 150_000_000_000
    assert LicensePlanCreate(name="Large annual plan", amount=amount).amount == amount
    assert isinstance(LicensePlan.__table__.c.amount.type, BigInteger)
    assert isinstance(LicensePayment.__table__.c.amount.type, BigInteger)
