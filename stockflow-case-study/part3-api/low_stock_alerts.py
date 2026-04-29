"""
StockFlow — Part 3: Low-Stock Alerts Endpoint
=============================================

GET /api/companies/<company_id>/alerts/low-stock

A product/warehouse pair appears in the response when ALL of these are true:
  1. current quantity < product's low_stock_threshold
  2. The product has had at least one sale in the last RECENT_SALES_DAYS days
     (products with no recent sales are excluded — they may be discontinued)

Results are ordered by urgency: soonest projected stockout first.

Assumptions:
  - "Recent sales activity" = at least 1 sale in last 30 days
  - Sales velocity = avg daily units sold over the 30-day window
  - days_until_stockout = current_stock / daily_velocity
    (daily_velocity is always > 0 — guaranteed by the INNER JOIN on sales_velocity)
  - Only the preferred supplier (or first by id) is returned per product
  - DISTINCT ON is PostgreSQL-specific; replace with ROW_NUMBER() for other DBs
"""

from flask import jsonify, g
from datetime import datetime, timedelta
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


RECENT_SALES_DAYS = 30


@app.route('/api/companies/<int:company_id>/alerts/low-stock', methods=['GET'])
@require_auth
def get_low_stock_alerts(company_id: int):

    # Authorization: caller must belong to this company
    if g.company_id != company_id:
        return jsonify({"error": "Access denied"}), 403

    # Verify company exists (SQLAlchemy 2.x — .query.get() is deprecated)
    company = db.session.get(Company, company_id)
    if not company or not company.is_active:
        return jsonify({"error": "Company not found"}), 404

    cutoff_date = datetime.utcnow() - timedelta(days=RECENT_SALES_DAYS)

    # ------------------------------------------------------------------
    # Single SQL query — no N+1 queries.
    #
    # CTE 1: sales_velocity
    #   Computes avg daily units sold per product/warehouse over the window.
    #   The INNER JOIN back to the main SELECT implicitly filters out any
    #   product that had zero sales in the window (inactive / discontinued).
    #
    # CTE 2: preferred_suppliers
    #   Picks one supplier per product: preferred first, then lowest id.
    #   DISTINCT ON is PostgreSQL-specific.
    #
    # ORDER BY: days of stock remaining ASC — most urgent alert first.
    #   daily_units_sold > 0 is guaranteed by the INNER JOIN on sales_velocity
    #   (COUNT(*) >= 1, divided by RECENT_SALES_DAYS > 0), so no zero-division
    #   guard or NULLIF is needed.
    # ------------------------------------------------------------------
    query = text("""
        WITH sales_velocity AS (
            SELECT
                inv.product_id,
                inv.warehouse_id,
                COUNT(*)::FLOAT / :days AS daily_units_sold
            FROM inventory_transactions it
            JOIN inventory inv ON inv.id = it.inventory_id
            JOIN warehouses w  ON w.id  = inv.warehouse_id
            WHERE
                it.transaction_type = 'sale'
                AND it.created_at   >= :cutoff_date
                AND w.company_id     = :company_id
                AND it.quantity_delta < 0
            GROUP BY inv.product_id, inv.warehouse_id
        ),
        preferred_suppliers AS (
            SELECT DISTINCT ON (ps.product_id)
                ps.product_id,
                s.id            AS supplier_id,
                s.name          AS supplier_name,
                s.contact_email
            FROM product_suppliers ps
            JOIN suppliers s ON s.id = ps.supplier_id
            ORDER BY ps.product_id, ps.is_preferred DESC, ps.id ASC
        )
        SELECT
            p.id                  AS product_id,
            p.name                AS product_name,
            p.sku,
            w.id                  AS warehouse_id,
            w.name                AS warehouse_name,
            inv.quantity          AS current_stock,
            p.low_stock_threshold AS threshold,
            sv.daily_units_sold,
            ps.supplier_id,
            ps.supplier_name,
            ps.contact_email      AS supplier_email
        FROM inventory inv
        JOIN products p   ON p.id  = inv.product_id
        JOIN warehouses w ON w.id  = inv.warehouse_id
        JOIN sales_velocity sv
            ON  sv.product_id   = inv.product_id
            AND sv.warehouse_id = inv.warehouse_id
        LEFT JOIN preferred_suppliers ps ON ps.product_id = p.id
        WHERE
            w.company_id     = :company_id
            AND p.company_id = :company_id
            AND p.is_active  = TRUE
            AND w.is_active  = TRUE
            AND inv.quantity < p.low_stock_threshold
        ORDER BY
            (inv.quantity::FLOAT / sv.daily_units_sold) ASC
    """)

    try:
        rows = db.session.execute(query, {
            "company_id":  company_id,
            "cutoff_date": cutoff_date,
            "days":        RECENT_SALES_DAYS,
        }).fetchall()
    except SQLAlchemyError as e:
        app.logger.error(f"Low-stock alert query failed for company {company_id}: {e}")
        return jsonify({"error": "Internal server error"}), 500

    alerts = []
    for row in rows:
        # daily_units_sold is always > 0 here (see query comment above)
        days_until_stockout = int(row.current_stock / row.daily_units_sold)

        alerts.append({
            "product_id":          row.product_id,
            "product_name":        row.product_name,
            "sku":                 row.sku,
            "warehouse_id":        row.warehouse_id,
            "warehouse_name":      row.warehouse_name,
            "current_stock":       row.current_stock,
            "threshold":           row.threshold,
            "days_until_stockout": days_until_stockout,
            "supplier": {
                "id":            row.supplier_id,
                "name":          row.supplier_name,
                "contact_email": row.supplier_email,
            } if row.supplier_id else None,
        })

    return jsonify({
        "alerts":       alerts,
        "total_alerts": len(alerts),
    }), 200


# =============================================================================
# Edge cases handled
# =============================================================================
#
# | Edge case                        | How it's handled                         |
# |----------------------------------|------------------------------------------|
# | Company not found / inactive     | 404 before query runs                    |
# | Wrong company (auth bypass)      | 403 — g.company_id != company_id         |
# | Product has no supplier          | LEFT JOIN → supplier field = null        |
# | Product with no recent sales     | Excluded by INNER JOIN on sales_velocity |
# | Zero-division on stockout calc   | Not possible — see query comment         |
# | Product in multiple warehouses   | Each product×warehouse row returned      |
# | Company has no low-stock items   | Returns {"alerts": [], "total_alerts": 0}|
# | DB error / timeout               | Caught by SQLAlchemyError → 500          |
# | Bundle products                  | Alert on bundle's own inventory record;  |
# |                                  | component depletion is a separate concern|
#
# Future improvements:
#   - Pagination: add ?page= and ?limit= with OFFSET/LIMIT
#   - Caching: Redis with short TTL (e.g. 5 min) — alerts don't need real-time precision
#   - Materialised view: for large catalogs, pre-compute velocity nightly
# =============================================================================
