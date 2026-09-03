"""Backward-compatible service imports.

Business workflows live in bounded-context modules. Existing integrations may
continue importing from this module while they migrate to the explicit entrypoints.
"""

from app.services.accounting import account
from app.services.audit import audit
from app.services.common import money
from app.services.inventory import adjust_stock, get_balance, post_stock_count, transfer_stock
from app.services.pos import (
                              close_cash_session,
                              create_sale,
                              open_cash_session,
                              refund_sale,
                              void_sale,
                              void_sale_return,
)
from app.services.purchasing import (
                              approve_purchase_order,
                              create_purchase_order,
                              receive_purchase_order,
)
from app.services.sync import execute_command

__all__ = [
    "account", "adjust_stock", "approve_purchase_order", "audit", "close_cash_session",
    "create_purchase_order", "create_sale", "execute_command", "get_balance", "money",
    "open_cash_session", "post_stock_count", "receive_purchase_order", "refund_sale",
    "transfer_stock", "void_sale", "void_sale_return",
]
