import uuid
from decimal import Decimal

from app.models.catalog import Product
from app.schemas.catalog import ProductImport, ProductImportRow
from app.services.catalog import generated_product_sku, product_search_tokens


def test_name_only_catalogue_rows_are_unbounded_and_get_stable_reference_codes():
    rows = [ProductImportRow(name="Paracetamol 500mg Tablets") for _ in range(12_001)]
    payload = ProductImport(tenant_id=uuid.uuid4(), items=rows)
    assert len(payload.items) == 12_001
    assert payload.items[0].selling_price == 0
    assert generated_product_sku("Paracetamol 500mg Tablets") == generated_product_sku("Paracetamol 500mg Tablets")
    assert product_search_tokens("Teva Amlodipine 5mg") == ["teva", "amlodipine", "5mg"]


def test_catalogue_rows_preserve_a_separate_manufacturer():
    item = ProductImportRow(name="Tramadol 50mg Capsules X10", manufacturer="Swipha")
    assert item.name == "Tramadol 50mg Capsules X10"
    assert item.manufacturer == "Swipha"


def test_imported_product_starts_outside_pos():
    product = Product(tenant_id=uuid.uuid4(), sku="REF-PARA", name="Paracetamol",
                      selling_price=Decimal("0"), cost_price=Decimal("0"), pos_enabled=False)
    assert product.pos_enabled is False
