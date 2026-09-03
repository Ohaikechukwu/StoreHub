"""Product catalogue identity and search helpers."""

import hashlib
import re

from sqlalchemy import and_, func, or_
from sqlalchemy.sql.elements import ColumnElement

from app.models.catalog import Product


def product_search_tokens(value: str | None) -> list[str]:
    """Return safe, prefix-searchable tokens in the order supplied."""
    return re.findall(r"[a-z0-9]+", (value or "").lower())


def generated_product_sku(name: str) -> str:
    """Create a stable reference code when an import only provides a name.

    Using a digest makes a retry of the same name idempotent while the short
    readable slug still gives staff something useful to identify in a PO.
    """
    tokens = product_search_tokens(name)
    slug = "-".join(tokens)[:48].upper() or "PRODUCT"
    digest = hashlib.sha256(" ".join(tokens).encode()).hexdigest()[:12].upper()
    return f"REF-{slug}-{digest}"[:80]


def supplied_or_generated_sku(stock_code: str | None, name: str) -> str:
    value = (stock_code or "").strip().upper()
    return value or generated_product_sku(name)


def product_search_filter(query: str | None, dialect_name: str) -> ColumnElement[bool] | None:
    """Build strict prefix matching for names, codes, and barcodes.

    PostgreSQL uses its built-in full-text index, which supports word-prefix
    searches such as ``teva amlo`` without allowing a lone ``p`` to match the
    middle of ``amlodipine``. SQLite keeps an equivalent, less optimised
    fallback for local tests.
    """
    tokens = product_search_tokens(query)
    if not tokens:
        return None
    if dialect_name == "postgresql":
        document = func.to_tsvector(
            "simple",
            func.coalesce(Product.name, "") + " " + func.coalesce(Product.manufacturer, "")
            + " " + func.coalesce(Product.sku, "")
            + " " + func.coalesce(Product.barcode, ""),
        )
        tsquery = " & ".join(f"{token}:*" for token in tokens)
        return document.op("@@")(func.to_tsquery("simple", tsquery))

    # Local fallback: each token must begin the name, a later name word, the
    # SKU, or the barcode. Tokens are alphanumeric, so LIKE wildcards are safe.
    clauses = []
    for token in tokens:
        clauses.append(or_(
            Product.name.ilike(f"{token}%"),
            Product.name.ilike(f"% {token}%"),
            Product.manufacturer.ilike(f"{token}%"),
            Product.manufacturer.ilike(f"% {token}%"),
            Product.sku.ilike(f"{token}%"),
            Product.barcode.ilike(f"{token}%"),
        ))
    return and_(*clauses)
