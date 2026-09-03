"""Backward-compatible model exports.

Definitions live in bounded-context modules. New code should import directly
from identity, organization, catalog, inventory, purchasing, sales, accounting,
audit, or sync.
"""

from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.audit import AuditEvent
from app.models.catalog import Product
from app.models.inventory import (
    ProductBatch,
    StockBalance,
    StockCount,
    StockCountLine,
    StockMovement,
    StockTransfer,
    StockTransferLine,
)
from app.models.organization import Branch, Employee, Tenant, TenantSettings
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.models.rbac import MembershipPermission, Permission, Role, RolePermission
from app.models.sales import (
    CashPoint,
    CashSession,
    Payment,
    Sale,
    SaleLine,
    SaleReturn,
    SaleReturnLine,
)
from app.models.sync import SyncCommand
from app.models.user import TenantMembership, User

__all__ = [
    "Account", "AuditEvent", "Branch", "CashSession", "Employee", "JournalEntry", "JournalLine",
    "Payment", "Permission", "Product", "ProductBatch", "PurchaseOrder", "PurchaseOrderLine",
    "MembershipPermission", "Role", "RolePermission", "Sale", "SaleLine", "SaleReturn", "SaleReturnLine", "CashPoint", "StockBalance",
    "StockCount", "StockCountLine", "StockMovement", "StockTransfer", "StockTransferLine",
    "Supplier", "SyncCommand", "Tenant", "TenantMembership", "TenantSettings", "User",
]
