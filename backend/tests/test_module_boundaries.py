from app.models.accounting import JournalEntry
from app.models.inventory import ProductBatch, StockTransfer
from app.models.purchasing import PurchaseOrder
from app.models.sales import CashSession, Sale
from app.services import inventory, pos, purchasing


def test_models_are_defined_in_bounded_context_modules():
    assert JournalEntry.__module__.endswith("models.accounting")
    assert ProductBatch.__module__.endswith("models.inventory")
    assert StockTransfer.__module__.endswith("models.inventory")
    assert PurchaseOrder.__module__.endswith("models.purchasing")
    assert CashSession.__module__.endswith("models.sales")
    assert Sale.__module__.endswith("models.sales")


def test_services_expose_context_operations():
    assert callable(inventory.adjust_stock)
    assert callable(inventory.transfer_stock)
    assert callable(purchasing.receive_purchase_order)
    assert callable(pos.create_sale)
