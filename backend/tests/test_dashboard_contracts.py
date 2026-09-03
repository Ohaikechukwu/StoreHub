from datetime import date
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def test_dashboard_period_defaults_and_rejects_invalid_ranges():
    from app.services.dashboard import normalise_period

    start, end = normalise_period(date(2026, 8, 20), None, ZoneInfo("Africa/Lagos"))
    assert (start, end) == (date(2026, 8, 20), date(2026, 8, 20))

    try:
        normalise_period(date(2026, 8, 25), date(2026, 8, 24), ZoneInfo("Africa/Lagos"))
    except ValueError as error:
        assert "start date" in str(error)
    else:
        raise AssertionError("an inverted reporting period must be rejected")


def test_dashboard_persists_company_timezone_and_sale_cost_snapshots():
    from app.models.organization import TenantSettings
    from app.models.sales import SaleLine, SaleReturnLine

    assert TenantSettings.__table__.c.timezone.default.arg == "Africa/Lagos"
    assert SaleLine.__table__.c.unit_cost.nullable is True
    assert SaleReturnLine.__table__.c.unit_cost.nullable is True


def test_reporting_bounds_follow_the_company_business_day():
    from app.services.reports import _bounds

    lower, upper = _bounds(date(2026, 8, 25), date(2026, 8, 25), ZoneInfo("Africa/Lagos"))
    assert lower == datetime(2026, 8, 24, 23, 0, tzinfo=timezone.utc)
    assert upper == datetime(2026, 8, 25, 22, 59, 59, 999999, tzinfo=timezone.utc)
