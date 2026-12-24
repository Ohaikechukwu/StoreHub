"""Operational alerts delivered over the tenant's own SMS/email providers.

Three standard digests share one plumbing path: low-stock warnings, the
daily sales summary, and overdue-credit reminders. Every alert honours a
per-key cooldown recorded in ``alert_deliveries`` so repeated triggers
within the window never spam recipients, and all delivery goes through the
same communication adapters the deployment already configured.
"""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import TenantSettings
from app.models.store import AlertDelivery, Customer
from app.services.audit import audit
from app.services.communication_delivery import DeliveryError, configured_provider, deliver
from app.services.common import money

LOW_STOCK = "low_stock"
DAILY_SUMMARY = "daily_summary"
CREDIT_REMINDER = "credit_reminder"

DEFAULT_SETTINGS: dict[str, Any] = {
    "low_stock": {"enabled": False, "cooldown_hours": 24, "recipients": []},
    "daily_summary": {"enabled": False, "recipients": []},
    "credit_reminder": {"enabled": False, "min_age_days": 14, "cooldown_hours": 168, "recipients": []},
}
MAX_RECIPIENTS = 20


def normalise_alert_settings(raw: Any) -> dict[str, Any]:
    """Validate an alerts settings blob, filling defaults for anything absent."""
    merged: dict[str, Any] = {}
    source = raw if isinstance(raw, dict) else {}
    for kind, defaults in DEFAULT_SETTINGS.items():
        block = dict(defaults)
        configured = source.get(kind) or {}
        if isinstance(configured, dict):
            if "enabled" in configured:
                block["enabled"] = bool(configured["enabled"])
            if kind != "daily_summary" and "cooldown_hours" in configured:
                cooldown = configured["cooldown_hours"]
                block["cooldown_hours"] = max(1, min(int(cooldown or defaults.get("cooldown_hours", 24)), 24 * 30))
            if kind == "credit_reminder" and "min_age_days" in configured:
                block["min_age_days"] = max(1, min(int(configured["min_age_days"] or 14), 365))
            recipients = configured.get("recipients")
            if isinstance(recipients, list):
                cleaned = [str(item).strip() for item in recipients if str(item).strip()][:MAX_RECIPIENTS]
                block["recipients"] = cleaned
        merged[kind] = block
    return merged


def alert_settings(db_settings: TenantSettings | None) -> dict[str, Any]:
    flags = (db_settings.feature_flags or {}) if db_settings else {}
    return normalise_alert_settings(flags.get("alerts"))


async def _save_settings(db: AsyncSession, tenant_id: uuid.UUID, settings: dict[str, Any]) -> None:
    saved = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    if not saved:
        saved = TenantSettings(tenant_id=tenant_id)
        db.add(saved)
        await db.flush()
    flags = dict(saved.feature_flags or {})
    flags["alerts"] = settings
    saved.feature_flags = flags


async def update_alert_settings(db: AsyncSession, tenant_id: uuid.UUID,
                                raw: Any) -> dict[str, Any]:
    settings = normalise_alert_settings(raw)
    await _save_settings(db, tenant_id, settings)
    await db.commit()
    return settings


async def _should_send(db: AsyncSession, tenant_id: uuid.UUID, alert_type: str,
                       dedupe_key: str, cooldown_hours: int) -> bool:
    now = datetime.now(timezone.utc)
    existing = await db.scalar(select(AlertDelivery).where(
        AlertDelivery.tenant_id == tenant_id, AlertDelivery.alert_type == alert_type,
        AlertDelivery.dedupe_key == dedupe_key).with_for_update())
    if existing:
        last = existing.last_sent_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if now - last < timedelta(hours=cooldown_hours):
            return False
        existing.last_sent_at = now
        return True
    db.add(AlertDelivery(tenant_id=tenant_id, alert_type=alert_type,
                         dedupe_key=dedupe_key, last_sent_at=now))
    return True


async def _deliver_all(db: AsyncSession, tenant_id: uuid.UUID, alert_type: str,
                       dedupe_key: str, settings: dict[str, Any], message: str,
                       user_id: str | None) -> int:
    """Send one message to every recipient; cooldown is decided before this."""
    if not await _should_send(db, tenant_id, alert_type, dedupe_key,
                              int(settings.get("cooldown_hours") or 24)):
        return 0
    saved = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    communication_settings = ((saved.feature_flags or {}).get("communications") or {}) if saved else {}
    sent = 0
    for recipient in settings.get("recipients") or []:
        channel = "sms" if any(character.isdigit() for character in recipient[:6]) and "@" not in recipient else "email"
        provider = configured_provider(channel, communication_settings)
        try:
            await deliver(channel=channel, provider=provider, recipient=recipient,
                          message=message, communication_type=f"alert_{alert_type}",
                          sender_name=None)
            sent += 1
        except DeliveryError:
            continue  # provider problems must never break the maintenance cycle
    await audit(db, tenant_id, f"alert.{alert_type}_sent", "alert", dedupe_key,
                {"recipients": len(settings.get("recipients") or []), "sent": sent,
                 "message_chars": len(message)}, user_id)
    return sent


async def run_low_stock_alert(db: AsyncSession, tenant_id: uuid.UUID,
                              user_id: str | None = None) -> int:
    """Warn when tracked products sit at or below their reorder level."""
    from app.services.purchasing import reorder_suggestions
    from app.models.organization import Branch
    settings = alert_settings(await db.scalar(select(TenantSettings).where(
        TenantSettings.tenant_id == tenant_id)))
    if not settings["low_stock"]["enabled"] or not settings["low_stock"]["recipients"]:
        return 0
    branches = (await db.scalars(select(Branch).where(
        Branch.tenant_id == tenant_id, Branch.active.is_(True)))).all()
    sent = 0
    for branch in branches:
        suggestions = await reorder_suggestions(db, tenant_id, branch.id)
        if not suggestions:
            continue
        worst = sorted(suggestions, key=lambda item: Decimal(item["on_hand"]))[:8]
        lines = "\n".join(f"• {item['name']} ({item['sku']}): {item['on_hand']} left, "
                          f"reorder at {item['reorder_level']}" for item in worst)
        message = (f"Low stock at {branch.name}: {len(suggestions)} product(s) at or below "
                   f"reorder level.\n{lines}\n"
                   + ("…" if len(suggestions) > 8 else ""))
        sent += await _deliver_all(db, tenant_id, LOW_STOCK, str(branch.id),
                                   settings["low_stock"], message, user_id)
    return sent


async def run_daily_sales_summary(db: AsyncSession, tenant_id: uuid.UUID,
                                  business_date: date | None = None,
                                  user_id: str | None = None) -> int:
    """Send one end-of-day digest: net sales, receipts, top payment method."""
    from app.services.reports import sales_report
    from zoneinfo import ZoneInfo
    settings = alert_settings(await db.scalar(select(TenantSettings).where(
        TenantSettings.tenant_id == tenant_id)))
    if not settings["daily_summary"]["enabled"] or not settings["daily_summary"]["recipients"]:
        return 0
    saved = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    zone = ZoneInfo((saved.timezone if saved else None) or "Africa/Lagos")
    day = business_date or datetime.now(zone).date()
    report = await sales_report(db, tenant_id, day, day, None, zone)
    methods = report.get("payments_by_method") or []
    top_method = max(methods, key=lambda item: Decimal(item["amount"])) if methods else None
    message = (f"Sales summary for {day.isoformat()}: "
               f"{report.get('sale_count')} receipt(s), net {report.get('net_sales')}"
               + (f", top tender {top_method['method']} {top_method['amount']}" if top_method else ""))
    sent = await _deliver_all(db, tenant_id, DAILY_SUMMARY, day.isoformat(),
                              settings["daily_summary"], message, user_id)
    return sent


async def run_credit_reminders(db: AsyncSession, tenant_id: uuid.UUID,
                               user_id: str | None = None) -> int:
    """Nudge about POS-credit balances older than the configured age."""
    from app.models.accounting import Receivable
    settings = alert_settings(await db.scalar(select(TenantSettings).where(
        TenantSettings.tenant_id == tenant_id)))
    if not settings["credit_reminder"]["enabled"] or not settings["credit_reminder"]["recipients"]:
        return 0
    cutoff = date.today() - timedelta(days=int(settings["credit_reminder"]["min_age_days"]))
    receivables = (await db.scalars(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "pos_credit_sale",
        Receivable.status.in_(["open", "partially_paid"])).order_by(
        Receivable.created_at).with_for_update())).all()
    debtors: dict[uuid.UUID, dict[str, Any]] = {}
    for receivable in receivables:
        outstanding = money(Decimal(receivable.amount) - Decimal(receivable.received_amount or 0))
        if outstanding <= 0:
            continue
        age_days = (date.today() - receivable.created_at.date()).days
        if age_days < int(settings["credit_reminder"]["min_age_days"]):
            continue
        entry = debtors.setdefault(receivable.customer_id, {"total": Decimal(0), "oldest": age_days})
        entry["total"] += outstanding
        entry["oldest"] = min(entry["oldest"], age_days)
    if not debtors:
        return 0
    customer_ids = list(debtors)
    customers = {customer.id: customer for customer in (await db.scalars(select(Customer).where(
        Customer.tenant_id == tenant_id, Customer.id.in_(customer_ids)))).all()}
    sent = 0
    cooldown = int(settings["credit_reminder"].get("cooldown_hours") or 168)
    for debtor_id, summary in debtors.items():
        customer = customers.get(debtor_id)
        name = customer.name if customer else "a customer"
        message = (f"Credit reminder: {name} owes {summary['total']} on POS credit, "
                   f"oldest unpaid {summary['oldest']} day(s). Record repayments on the creditors page.")
        # Cooldown key is per debtor so new debtors alert immediately while
        # reminded ones stay quiet for the configured window.
        if not await _should_send(db, tenant_id, CREDIT_REMINDER, str(debtor_id), cooldown):
            continue
        saved = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
        communication_settings = ((saved.feature_flags or {}).get("communications") or {}) if saved else {}
        for recipient in settings["credit_reminder"]["recipients"]:
            channel = "sms" if "@" not in recipient else "email"
            provider = configured_provider(channel, communication_settings)
            try:
                await deliver(channel=channel, provider=provider, recipient=recipient,
                              message=message, communication_type="alert_credit_reminder",
                              sender_name=None)
                sent += 1
            except DeliveryError:
                continue
        await audit(db, tenant_id, "alert.credit_reminder_sent", "customer", str(debtor_id),
                    {"owed": str(summary["total"]), "age_days": summary["oldest"]}, user_id)
    return sent


async def run_all_alerts(db: AsyncSession, tenant_id: uuid.UUID,
                         user_id: str | None = None) -> dict[str, int]:
    """Maintenance-cycle entry point: run every enabled alert for one tenant."""
    return {
        "low_stock": await run_low_stock_alert(db, tenant_id, user_id),
        "daily_summary": await run_daily_sales_summary(db, tenant_id, None, user_id),
        "credit_reminder": await run_credit_reminders(db, tenant_id, user_id),
    }


__all__ = ["alert_settings", "normalise_alert_settings", "run_all_alerts",
           "run_credit_reminders", "run_daily_sales_summary", "run_low_stock_alert",
           "update_alert_settings"]
