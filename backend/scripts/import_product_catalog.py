"""Import a supplier catalogue CSV as safe product references.

Usage:
    DATABASE_URL=postgresql+asyncpg://... \
      venv/bin/python scripts/import_product_catalog.py /path/catalog.csv --tenant-slug platform

The importer is resumable: stock codes and barcodes that are already present
for the tenant are skipped.  Imported rows deliberately remain POS-disabled;
they become sellable only after a PO receipt records the stock and cost.
"""

import argparse
import asyncio
import csv
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import SessionLocal
from app.models.catalog import Product
from app.models.organization import Tenant
from app.services.audit import audit


BATCH_SIZE = 500

# The supplied catalogue prefixes medicine names with a maker/brand.  The
# longer values must be tried first so, for example, "Dr Reddy's" is retained
# as one manufacturer rather than just "Dr".
MULTI_WORD_MANUFACTURERS = (
    "Reals Pharmaceuticals",
    "Chi Pharmaceuticals",
    "May&Baker Nig",
    "Dr Reddy's",
    "Boehringer Ingelheim",
    "Bliss GVS",
    "Global Pharma",
    "Guilin Pharma",
    "Unique Pharma",
    "Ronse Pharma",
    "ACT Pharma",
    "SKG Pharma",
    "Sun Pharma",
    "Evans Medical",
)


@dataclass(frozen=True)
class CatalogueRow:
    name: str
    manufacturer: str | None
    stock_code: str
    barcode: str | None
    category: str
    unit: str
    reorder_level: int
    controlled: bool
    selling_price: Decimal


def truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "y"}


def split_manufacturer(source_name: str, supplied: str | None = None) -> tuple[str, str | None]:
    """Separate the supplied catalogue's maker/brand prefix from the item name."""
    name = source_name.strip()
    if supplied and supplied.strip():
        return name, supplied.strip()
    lower_name = name.lower()
    for manufacturer in MULTI_WORD_MANUFACTURERS:
        prefix = f"{manufacturer} "
        if lower_name.startswith(prefix.lower()):
            return name[len(prefix):].strip(), manufacturer
    parts = name.split(maxsplit=1)
    if len(parts) == 2:
        return parts[1].strip(), parts[0]
    return name, None


def parse_rows(path: Path) -> Iterable[CatalogueRow]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        required = {"name", "stock_code", "category", "unit", "reorder_level", "controlled"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")
        for number, raw in enumerate(reader, start=2):
            try:
                name, manufacturer = split_manufacturer(raw["name"], raw.get("manufacturer"))
                stock_code = raw["stock_code"].strip().upper()
                barcode = (raw.get("barcode") or "").strip() or None
                category = raw["category"].strip() or "general"
                unit = raw["unit"].strip() or "unit"
                reorder_level = int(raw["reorder_level"] or 0)
                price = Decimal(raw.get("selling_price") or raw.get("price_ngn") or "0")
            except (AttributeError, InvalidOperation, ValueError) as error:
                raise ValueError(f"row {number} is invalid: {error}") from error
            if not name or not stock_code:
                raise ValueError(f"row {number} needs a product name and stock code")
            if len(name) > 200 or len(manufacturer or "") > 160 or len(stock_code) > 80:
                raise ValueError(f"row {number} exceeds a product field limit")
            if len(barcode or "") > 120 or len(category) > 80 or len(unit) > 20:
                raise ValueError(f"row {number} exceeds a product field limit")
            if reorder_level < 0 or price < 0:
                raise ValueError(f"row {number} has a negative price or reorder level")
            yield CatalogueRow(
                name=name,
                manufacturer=manufacturer,
                stock_code=stock_code,
                barcode=barcode,
                category=category,
                unit=unit,
                reorder_level=reorder_level,
                controlled=truthy(raw.get("controlled")),
                selling_price=price,
            )


async def import_catalogue(path: Path, tenant_slug: str, dry_run: bool) -> tuple[int, int]:
    rows = list(parse_rows(path))
    stock_codes = [row.stock_code for row in rows]
    barcodes = [row.barcode for row in rows if row.barcode]
    if len(stock_codes) != len(set(stock_codes)):
        raise ValueError("CSV contains duplicate stock codes")
    if len(barcodes) != len(set(barcodes)):
        raise ValueError("CSV contains duplicate barcodes")

    created = 0
    skipped = 0
    async with SessionLocal() as db:
        tenant = await db.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
        if not tenant:
            raise ValueError(f"tenant '{tenant_slug}' was not found")
        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start:start + BATCH_SIZE]
            batch_codes = [row.stock_code for row in batch]
            batch_barcodes = [row.barcode for row in batch if row.barcode]
            existing_codes = set((await db.scalars(select(Product.sku).where(
                Product.tenant_id == tenant.id, Product.sku.in_(batch_codes)))).all())
            existing_barcodes = set()
            if batch_barcodes:
                existing_barcodes = set((await db.scalars(select(Product.barcode).where(
                    Product.tenant_id == tenant.id, Product.barcode.in_(batch_barcodes)))).all())
            new_rows = [row for row in batch if row.stock_code not in existing_codes
                        and row.barcode not in existing_barcodes]
            skipped += len(batch) - len(new_rows)
            created += len(new_rows)
            if not dry_run and new_rows:
                db.add_all([Product(
                    tenant_id=tenant.id,
                    sku=row.stock_code,
                    barcode=row.barcode,
                    name=row.name,
                    manufacturer=row.manufacturer,
                    category=row.category,
                    unit=row.unit,
                    selling_price=row.selling_price,
                    cost_price=Decimal("0"),
                    pricing_method="manual",
                    markup_value=None,
                    reorder_level=row.reorder_level,
                    controlled=row.controlled,
                    active=True,
                    pos_enabled=False,
                ) for row in new_rows])
                await db.flush()
                await db.commit()
        if not dry_run:
            await audit(db, tenant.id, "product.imported", "product_catalogue", "bulk-csv-import", {
                "source": path.name,
                "created": created,
                "skipped": skipped,
                "rows": len(rows),
            }, None)
            await db.commit()
    return created, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description="Import a product catalogue CSV")
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--tenant-slug", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    created, skipped = asyncio.run(import_catalogue(args.csv_file, args.tenant_slug, args.dry_run))
    print(f"{'Would import' if args.dry_run else 'Imported'} {created} products; skipped {skipped} existing products.")


if __name__ == "__main__":
    main()
