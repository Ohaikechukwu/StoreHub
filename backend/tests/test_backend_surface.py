import sys

sys.path.insert(0, ".")


def test_backend_surface_contains_final_operational_modules():
    from app.main import app

    paths = set(app.openapi()["paths"])
    expected = {
        "/api/v1/reports/accounting",
        "/api/v1/reports/sales",
        "/api/v1/reports/inventory",
        "/api/v1/reports/purchasing",
        "/api/v1/reports/cash-reconciliation",
        "/api/v1/reports/my-overview",
        "/api/v1/reports/dashboard",
        "/api/v1/auth/me/authorization",
        "/api/v1/platform/tenants/{tenant_id}/license",
        "/api/v1/platform/tenants/{tenant_id}/members",
        "/api/v1/platform/tenants/{tenant_id}/members/{user_id}/modules",
        "/api/v1/platform/tenants/{tenant_id}/stock/summary",
        "/api/v1/platform/tenants/{tenant_id}/stock/zero",
        "/api/v1/platform/users/{user_id}/system-license",
        "/api/v1/platform/license-plans",
        "/api/v1/platform/license-plans/{plan_id}",
        "/api/v1/platform/license-payments",
        "/api/v1/auth/companies",
        "/api/v1/auth/companies/license",
        "/api/v1/billing/checkout",
        "/api/v1/billing/payments/{reference}/verify",
        "/api/v1/billing/webhooks/paystack",
        "/api/v1/billing/webhooks/stripe",
        "/api/v1/inventory/health/{branch_id}",
        "/api/v1/inventory/upsert",
        "/api/v1/purchasing/orders",
        "/api/v1/purchasing/suppliers/{supplier_id}",
        "/api/v1/store/customers/{customer_id}",
        "/api/v1/store/expenses",
        "/api/v1/purchasing/orders/{order_id}/cancel",
        "/api/v1/purchasing/orders/{order_id}/post-for-receipt",
        "/api/v1/purchasing/orders/{order_id}/rollback-to-draft",
        "/api/v1/pos/sales",
        "/api/v1/pos/held-sales",
        "/api/v1/pos/cash-points",
        "/api/v1/pos/sessions",
        "/api/v1/pos/sessions/{session_id}",
        "/api/v1/pos/sales/return-search",
        "/api/v1/employees/directory",
        "/api/v1/employees/access-roles",
        "/api/v1/employees/{employee_id}/access",
        "/api/v1/employees/{employee_id}/access/reset-password",
        "/api/v1/employees/{employee_id}/access/revoke-sessions",
        "/api/v1/accounting/dashboard",
        "/api/v1/edge/nodes",
        "/api/v1/edge/tenants/{tenant_id}/branches",
        "/api/v1/edge/heartbeat",
        "/api/v1/edge/sync/exchange",
        "/api/v1/edge/backups",
        "/api/v1/edge/backups/upload-url",
        "/api/v1/edge/releases",
        "/api/v1/edge/releases/{release_id}/publish",
        "/api/v1/edge/releases/{release_id}/assign",
        "/api/v1/edge/releases/acknowledge",
        "/api/v1/edge/bootstrap",
        "/api/v1/edge/status",
    }
    assert expected <= paths
    assert any(getattr(route, "path", None) == "/metrics" for route in app.routes)


def test_production_security_defaults_are_explicit():
    from app.core.config import settings

    assert settings.environment
    assert settings.rate_limit_per_minute > 0
    assert settings.auth_rate_limit_per_minute > 0


def test_cash_session_closed_at_is_timezone_aware():
    from app.models.sales import CashSession

    assert CashSession.__table__.c.closed_at.type.timezone is True
