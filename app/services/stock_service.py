from typing import Optional, List
from app.db.database import db_helper
import aiosqlite
import uuid


class StockService:

    @staticmethod
    async def get_stock(product_id: str, variant_id: Optional[str] = None) -> int:
        async with db_helper.get_db_connection() as db:
            if variant_id:
                async with db.execute(
                    "SELECT quantity FROM inventory WHERE variant_id = ?", (variant_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                    return row[0] if row else 0
            else:
                async with db.execute(
                    "SELECT SUM(quantity) FROM inventory WHERE product_id = ?", (product_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                    return row[0] if row and row[0] is not None else 0

    @staticmethod
    async def _ensure_product_exists(db: aiosqlite.Connection, product_id: str, variant_id: Optional[str] = None):
        async with db.execute("SELECT id FROM products WHERE id = ?", (product_id,)) as cursor:
            if not await cursor.fetchone():
                raise ValueError(f"Product with id {product_id} does not exist")

        if variant_id:
            async with db.execute(
                "SELECT id FROM product_variants WHERE id = ? AND product_id = ?", (variant_id, product_id)
            ) as cursor:
                if not await cursor.fetchone():
                    raise ValueError(f"Variant with id {variant_id} does not exist for product {product_id}")

    @staticmethod
    async def _init_inventory_if_missing(db: aiosqlite.Connection, product_id: str, variant_id: Optional[str] = None):
        if variant_id:
            async with db.execute(
                "SELECT id FROM inventory WHERE variant_id = ?", (variant_id,)
            ) as cursor:
                if not await cursor.fetchone():
                    await db.execute(
                        "INSERT INTO inventory (id, product_id, variant_id, quantity) VALUES (?, ?, ?, 0)",
                        (str(uuid.uuid4()), product_id, variant_id)
                    )
        else:
            async with db.execute(
                "SELECT id FROM inventory WHERE product_id = ? AND variant_id IS NULL", (product_id,)
            ) as cursor:
                if not await cursor.fetchone():
                    await db.execute(
                        "INSERT INTO inventory (id, product_id, variant_id, quantity) VALUES (?, ?, NULL, 0)",
                        (str(uuid.uuid4()), product_id)
                    )

    @staticmethod
    async def _check_idempotency(
        db: aiosqlite.Connection,
        product_id: str,
        variant_id: Optional[str],
        reference_id: Optional[str]
    ) -> Optional[int]:
        if not reference_id:
            return None

        query = "SELECT id FROM stock_movements WHERE product_id = ? AND reference_id = ?"
        params: list = [product_id, reference_id]
        if variant_id:
            query += " AND variant_id = ?"
            params.append(variant_id)
        else:
            query += " AND variant_id IS NULL"

        async with db.execute(query, params) as cursor:
            if await cursor.fetchone():
                return await StockService.get_stock(product_id, variant_id)
        return None

    # ------------------------------------------------------------------ #
    #  Stock Operations                                                    #
    # ------------------------------------------------------------------ #

    @staticmethod
    async def add_stock(product_id: str, qty: int, reference_id: Optional[str] = None, variant_id: Optional[str] = None) -> int:
        if qty <= 0:
            raise ValueError("Quantity must be positive")

        async with db_helper.get_db_connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await StockService._ensure_product_exists(db, product_id, variant_id)
                await StockService._init_inventory_if_missing(db, product_id, variant_id)

                existing_qty = await StockService._check_idempotency(db, product_id, variant_id, reference_id)
                if existing_qty is not None:
                    await db.rollback()
                    return existing_qty

                query = "UPDATE inventory SET quantity = quantity + ?, updated_at = CURRENT_TIMESTAMP WHERE product_id = ?"
                params: list = [qty, product_id]
                if variant_id:
                    query += " AND variant_id = ?"
                    params.append(variant_id)
                else:
                    query += " AND variant_id IS NULL"

                await db.execute(query, params)
                await db.execute(
                    "INSERT INTO stock_movements (id, product_id, variant_id, quantity, type, reference_id) VALUES (?, ?, ?, ?, 'IN', ?)",
                    (str(uuid.uuid4()), product_id, variant_id, qty, reference_id)
                )
                await db.commit()
                return await StockService.get_stock(product_id, variant_id)
            except Exception as e:
                await db.rollback()
                raise e

    @staticmethod
    async def remove_stock(product_id: str, qty: int, reference_id: Optional[str] = None, variant_id: Optional[str] = None) -> int:
        if qty <= 0:
            raise ValueError("Quantity must be positive")

        async with db_helper.get_db_connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await StockService._ensure_product_exists(db, product_id, variant_id)
                await StockService._init_inventory_if_missing(db, product_id, variant_id)

                existing_qty = await StockService._check_idempotency(db, product_id, variant_id, reference_id)
                if existing_qty is not None:
                    await db.rollback()
                    return existing_qty

                current_qty = await StockService.get_stock(product_id, variant_id)
                if current_qty < qty:
                    raise ValueError(f"Insufficient stock. Available: {current_qty}, Requested: {qty}")

                query = "UPDATE inventory SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP WHERE product_id = ?"
                params: list = [qty, product_id]
                if variant_id:
                    query += " AND variant_id = ?"
                    params.append(variant_id)
                else:
                    query += " AND variant_id IS NULL"

                await db.execute(query, params)
                await db.execute(
                    "INSERT INTO stock_movements (id, product_id, variant_id, quantity, type, reference_id) VALUES (?, ?, ?, ?, 'OUT', ?)",
                    (str(uuid.uuid4()), product_id, variant_id, -qty, reference_id)
                )
                await db.commit()
                return await StockService.get_stock(product_id, variant_id)
            except Exception as e:
                await db.rollback()
                raise e

    @staticmethod
    async def adjust_stock(product_id: str, new_qty: int, reference_id: Optional[str] = None, variant_id: Optional[str] = None) -> int:
        if new_qty < 0:
            raise ValueError("Stock quantity cannot be negative")

        async with db_helper.get_db_connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await StockService._ensure_product_exists(db, product_id, variant_id)
                await StockService._init_inventory_if_missing(db, product_id, variant_id)

                existing_qty = await StockService._check_idempotency(db, product_id, variant_id, reference_id)
                if existing_qty is not None:
                    await db.rollback()
                    return existing_qty

                query = "UPDATE inventory SET quantity = ?, updated_at = CURRENT_TIMESTAMP WHERE product_id = ?"
                params: list = [new_qty, product_id]
                if variant_id:
                    query += " AND variant_id = ?"
                    params.append(variant_id)
                else:
                    query += " AND variant_id IS NULL"

                await db.execute(query, params)
                await db.execute(
                    "INSERT INTO stock_movements (id, product_id, variant_id, quantity, type, reference_id) VALUES (?, ?, ?, ?, 'ADJUST', ?)",
                    (str(uuid.uuid4()), product_id, variant_id, new_qty, reference_id)
                )
                await db.commit()
                return new_qty
            except Exception as e:
                await db.rollback()
                raise e

    @staticmethod
    async def bulk_add_stock(updates: List[dict], global_reference_id: Optional[str] = None) -> List[dict]:
        async with db_helper.get_db_connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                results = []
                for update in updates:
                    product_id: str = update["product_id"]
                    variant_id: Optional[str] = update.get("variant_id")
                    qty: int = update["quantity"]
                    reference_id = update.get("reference_id") or global_reference_id

                    if qty <= 0:
                        raise ValueError(f"Quantity for product {product_id} must be positive")

                    await StockService._ensure_product_exists(db, product_id, variant_id)
                    await StockService._init_inventory_if_missing(db, product_id, variant_id)

                    existing_qty = await StockService._check_idempotency(db, product_id, variant_id, reference_id)
                    if existing_qty is not None:
                        results.append({"product_id": product_id, "variant_id": variant_id, "quantity": existing_qty, "status": "already_processed"})
                        continue

                    query = "UPDATE inventory SET quantity = quantity + ?, updated_at = CURRENT_TIMESTAMP WHERE product_id = ?"
                    params: list = [qty, product_id]
                    if variant_id:
                        query += " AND variant_id = ?"
                        params.append(variant_id)
                    else:
                        query += " AND variant_id IS NULL"
                    await db.execute(query, params)

                    await db.execute(
                        "INSERT INTO stock_movements (id, product_id, variant_id, quantity, type, reference_id) VALUES (?, ?, ?, ?, 'IN', ?)",
                        (str(uuid.uuid4()), product_id, variant_id, qty, reference_id)
                    )
                    updated_qty = await StockService.get_stock(product_id, variant_id)
                    results.append({"product_id": product_id, "variant_id": variant_id, "quantity": updated_qty, "status": "updated"})

                await db.commit()
                return results
            except Exception as e:
                await db.rollback()
                raise e

    @staticmethod
    async def bulk_remove_stock(updates: List[dict], global_reference_id: Optional[str] = None) -> List[dict]:
        async with db_helper.get_db_connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                results = []
                for update in updates:
                    product_id: str = update["product_id"]
                    variant_id: Optional[str] = update.get("variant_id")
                    qty: int = update["quantity"]
                    reference_id = update.get("reference_id") or global_reference_id

                    if qty <= 0:
                        raise ValueError(f"Quantity for product {product_id} must be positive")

                    await StockService._ensure_product_exists(db, product_id, variant_id)
                    await StockService._init_inventory_if_missing(db, product_id, variant_id)

                    existing_qty = await StockService._check_idempotency(db, product_id, variant_id, reference_id)
                    if existing_qty is not None:
                        results.append({"product_id": product_id, "variant_id": variant_id, "quantity": existing_qty, "status": "already_processed"})
                        continue

                    current_qty = await StockService.get_stock(product_id, variant_id)
                    if current_qty < qty:
                        raise ValueError(f"Insufficient stock for product {product_id}. Available: {current_qty}, Requested: {qty}")

                    query = "UPDATE inventory SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP WHERE product_id = ?"
                    params: list = [qty, product_id]
                    if variant_id:
                        query += " AND variant_id = ?"
                        params.append(variant_id)
                    else:
                        query += " AND variant_id IS NULL"
                    await db.execute(query, params)

                    await db.execute(
                        "INSERT INTO stock_movements (id, product_id, variant_id, quantity, type, reference_id) VALUES (?, ?, ?, ?, 'OUT', ?)",
                        (str(uuid.uuid4()), product_id, variant_id, -qty, reference_id)
                    )
                    updated_qty = await StockService.get_stock(product_id, variant_id)
                    results.append({"product_id": product_id, "variant_id": variant_id, "quantity": updated_qty, "status": "updated"})

                await db.commit()
                return results
            except Exception as e:
                await db.rollback()
                raise e

    @staticmethod
    def _classify_stock_status(available: int, total_qty: int, threshold: int, low_count: int, out_count: int) -> str:
        """Classify product inventory health based on availability and thresholds."""
        if out_count > 0 or total_qty <= 0 or available <= 0:
            return "OUT_OF_STOCK"
        if low_count > 0 or available < threshold:
            return "LOW_STOCK"
        return "HEALTHY"

    @staticmethod
    async def get_dashboard_stats() -> dict:
        """Return warehouse KPI totals, per-product stock health breakdown, and recent movements."""
        async with db_helper.get_db_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM products") as cursor:
                total_products = (await cursor.fetchone())[0]

            async with db.execute("SELECT COUNT(*) FROM inventory WHERE quantity < low_stock_threshold") as cursor:
                low_stock = (await cursor.fetchone())[0]

            async with db.execute("SELECT COUNT(*) FROM inventory WHERE quantity <= 0") as cursor:
                out_of_stock_count = (await cursor.fetchone())[0]

            async with db.execute("SELECT COUNT(*) FROM reservations WHERE status = 'RESERVED'") as cursor:
                pending_reservations = (await cursor.fetchone())[0]

            async with db.execute("SELECT COALESCE(SUM(quantity), 0) FROM reservations WHERE status = 'RESERVED'") as cursor:
                reserved_units = int((await cursor.fetchone())[0] or 0)

            async with db.execute(
                "SELECT COUNT(*) FROM stock_movements WHERE datetime(created_at) > datetime('now', '-1 day')"
            ) as cursor:
                movements_24h = (await cursor.fetchone())[0]

            async with db.execute("""
                SELECT
                    COALESCE(SUM(i.quantity), 0) AS total_units,
                    COALESCE(SUM(
                        i.quantity * COALESCE(NULLIF(v.price, 0), NULLIF(p.discounted_price, 0), p.base_price, 0)
                    ), 0) AS total_value
                FROM inventory i
                JOIN products p ON i.product_id = p.id
                LEFT JOIN product_variants v ON i.variant_id = v.id
            """) as cursor:
                totals_row = await cursor.fetchone()
                total_units = int((totals_row[0] if totals_row else 0) or 0)
                total_stock_value = round(float((totals_row[1] if totals_row else 0) or 0), 2)

            available_units = max(total_units - reserved_units, 0)

            async with db.execute("""
                SELECT
                    p.id,
                    p.name,
                    p.sku,
                    COALESCE(inv.total_qty, 0) AS total_qty,
                    COALESCE(res.reserved_qty, 0) AS reserved_qty,
                    COALESCE(inv.min_threshold, 10) AS threshold,
                    COALESCE(inv.stock_value, 0) AS stock_value,
                    COALESCE(inv.low_count, 0) AS low_count,
                    COALESCE(inv.out_count, 0) AS out_count
                FROM products p
                JOIN (
                    SELECT
                        i.product_id,
                        SUM(i.quantity) AS total_qty,
                        MIN(i.low_stock_threshold) AS min_threshold,
                        SUM(CASE WHEN i.quantity <= 0 THEN 1 ELSE 0 END) AS out_count,
                        SUM(CASE WHEN i.quantity > 0 AND i.quantity < i.low_stock_threshold THEN 1 ELSE 0 END) AS low_count,
                        SUM(i.quantity * COALESCE(NULLIF(v.price, 0), NULLIF(prod.discounted_price, 0), prod.base_price, 0)) AS stock_value
                    FROM inventory i
                    JOIN products prod ON i.product_id = prod.id
                    LEFT JOIN product_variants v ON i.variant_id = v.id
                    GROUP BY i.product_id
                ) inv ON p.id = inv.product_id
                LEFT JOIN (
                    SELECT product_id, SUM(quantity) AS reserved_qty
                    FROM reservations
                    WHERE status = 'RESERVED'
                    GROUP BY product_id
                ) res ON p.id = res.product_id
                ORDER BY
                    CASE
                        WHEN COALESCE(inv.out_count, 0) > 0 OR (COALESCE(inv.total_qty, 0) - COALESCE(res.reserved_qty, 0)) <= 0 THEN 0
                        WHEN COALESCE(inv.low_count, 0) > 0 OR (COALESCE(inv.total_qty, 0) - COALESCE(res.reserved_qty, 0)) < COALESCE(inv.min_threshold, 10) THEN 1
                        ELSE 2
                    END ASC,
                    total_qty DESC
            """) as cursor:
                rows = await cursor.fetchall()

            breakdown_items = []
            for r in rows:
                qty = int(r[3] or 0)
                reserved = int(r[4] or 0)
                available = max(qty - reserved, 0)
                threshold = int(r[5] or 10)
                stock_value = round(float(r[6] or 0), 2)
                low_count = int(r[7] or 0)
                out_count = int(r[8] or 0)
                status = StockService._classify_stock_status(available, qty, threshold, low_count, out_count)
                share_pct = round((qty / total_units) * 100, 1) if total_units > 0 else 0.0
                breakdown_items.append({
                    "product_id": r[0],
                    "name": r[1],
                    "sku": r[2],
                    "quantity": qty,
                    "reserved": reserved,
                    "available": available,
                    "threshold": threshold,
                    "share_pct": share_pct,
                    "stock_value": stock_value,
                    "status": status,
                })

            stock_distribution = breakdown_items[:8]
            attention_items = [item for item in breakdown_items if item["status"] != "HEALTHY"][:8]

            async with db.execute("""
                SELECT
                    sm.id,
                    sm.product_id,
                    p.name,
                    COALESCE(v.sku, p.sku) AS sku,
                    sm.quantity,
                    sm.type,
                    sm.reference_id,
                    sm.created_at
                FROM stock_movements sm
                JOIN products p ON sm.product_id = p.id
                LEFT JOIN product_variants v ON sm.variant_id = v.id
                ORDER BY datetime(sm.created_at) DESC, sm.id DESC
                LIMIT 6
            """) as cursor:
                movement_rows = await cursor.fetchall()
                recent_movements = [
                    {
                        "id": m[0],
                        "product_id": m[1],
                        "product_name": m[2],
                        "sku": m[3],
                        "quantity": int(m[4] or 0),
                        "type": m[5],
                        "reference_id": m[6],
                        "created_at": m[7],
                    }
                    for m in movement_rows
                ]

            return {
                "total_products": total_products,
                "low_stock_count": low_stock,
                "out_of_stock_count": out_of_stock_count,
                "pending_reservations": pending_reservations,
                "movements_24h": movements_24h,
                "total_units": total_units,
                "reserved_units": reserved_units,
                "available_units": available_units,
                "total_stock_value": total_stock_value,
                "stock_distribution": stock_distribution,
                "attention_items": attention_items,
                "recent_movements": recent_movements,
            }


stock_service = StockService()
