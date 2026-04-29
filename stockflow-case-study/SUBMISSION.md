# StockFlow — Full Written Submission

**Candidate Submission | StockFlow B2B SaaS | April 2026**

> Code files are in `part1-code-review/`, `part2-schema/`, and `part3-api/`.
> This document contains the written analysis, design decisions, and assumptions.

---

## Part 1: Code Review & Debugging

### Issues Identified

#### Issue 1 — No Input Validation
**Problem:** The code blindly accesses `data['name']`, `data['sku']`, etc. with no validation. If `request.json` is `None` (wrong `Content-Type` header) or a required field is missing, this raises an unhandled `KeyError` or `TypeError` that returns a 500 with a stack trace.

**Production Impact:** Attackers or misconfigured clients can crash the endpoint. Stack traces may leak internal model structure.

---

#### Issue 2 — No SKU Uniqueness Check (Race Condition)
**Problem:** There is no guard against duplicate SKUs. Even if a `UNIQUE` constraint exists on the DB column, two concurrent requests with the same SKU will both pass the application layer and one will fail with a raw `IntegrityError`, returning an unformatted 500.

**Production Impact:** Duplicate SKUs corrupt inventory tracking — the entire platform relies on SKU as a human-readable unique identifier for products.

---

#### Issue 3 — Two Separate `db.session.commit()` Calls (Non-Atomic Transaction)
**Problem:** The product is committed first, then the inventory record. If the second commit fails (e.g., invalid `warehouse_id` FK, DB timeout), the product exists in the DB but has **no inventory record**. The system is now in an inconsistent state.

**Production Impact:** Orphaned products with no inventory records break stock-level queries, dashboards, and reports. This is a critical data integrity bug.

---

#### Issue 4 — No Warehouse Validation
**Problem:** `warehouse_id` is accepted and used without verifying that the warehouse exists or belongs to the calling company.

**Production Impact:** Products can be silently assigned to nonexistent or other companies' warehouses — a serious multi-tenancy security flaw.

---

#### Issue 5 — Price Has No Type/Range Validation
**Problem:** `data['price']` is passed directly. No check that it's a positive numeric value. A client could send `price: -5` or `price: "free"`.

**Production Impact:** Negative prices corrupt financial reporting and order calculations.

---

#### Issue 6 — `initial_quantity` Missing Handling
**Problem:** If `initial_quantity` is omitted and the field is optional per requirements, this will `KeyError`. If it should default to 0, that logic is absent.

---

#### Issue 7 — No Authentication / Authorization
**Problem:** Any caller can create products. There's no check for a valid API token, company context, or warehouse ownership.

---

#### Issue 8 — Response Returns 200 on Creation (Should Be 201)
**Problem:** HTTP semantics dictate `201 Created` for successful resource creation. Returning `200 OK` is technically incorrect.

---

### Key Fixes Summary

| Fix | Technique |
|---|---|
| Atomic transaction | `db.session.flush()` + single `commit()` + `rollback()` on error |
| SKU uniqueness | Pre-check + DB-level `UNIQUE(company_id, sku)` constraint + race condition handler |
| Input validation | Type checks, range checks, missing field detection |
| `initial_quantity` type check | Accept `int` or whole-number `float` (JSON has no integer type); reject negatives |
| Warehouse auth | Filter by both `id` and `company_id` |
| Price precision | Use `Decimal` to avoid float rounding errors |
| Correct HTTP status | Return `201 Created` |

See `part1-code-review/create_product.py` for the full corrected implementation.

---

## Part 2: Database Schema Design

> **SKU scope note:** The brief states "SKUs must be unique across the platform." In a B2B multi-tenant system, two companies legitimately share the same SKU strings for unrelated products. This schema implements `UNIQUE(company_id, sku)` as the more correct default. This is raised explicitly as a gap question for the product team below.

See `part2-schema/schema.sql` for the full DDL.

### Design Decisions

| Decision | Rationale |
|---|---|
| `NUMERIC(12,4)` for prices | Avoids float precision errors; 4 decimal places for currencies like KWD |
| `UNIQUE(company_id, sku)` | Per-company SKU uniqueness — correct for multi-tenant B2B (see note above) |
| `users` defined before `inventory_transactions` | `inventory_transactions.created_by` references `users(id)` — FK target must exist first in DDL |
| `inventory_transactions` audit table | Required for "track when inventory levels change" + enables sales velocity calculation in Part 3 |
| Composite `idx_inv_txn_inventory_created(inventory_id, created_at DESC)` | Covers the dominant query pattern: filter by inventory record AND date range in one index scan |
| `reserved_qty` in inventory | Supports order reservations without immediately decrementing stock |
| `bundle_items` self-referential | Handles product bundles without a separate entity; `ON DELETE RESTRICT` prevents deleting a product that is still a bundle component |
| `product_suppliers` junction table | One product → multiple suppliers, one supplier → multiple products |
| `is_preferred` on product_suppliers | Enables auto-selecting preferred supplier for reorder alerts |

### Gaps & Questions for Product Team

1. **Multi-currency:** Are prices stored in a single currency or per-company? Should there be an `exchange_rates` table?
2. **SKU scope:** The brief says "SKUs must be unique across the platform" — is this a true global constraint, or is per-company uniqueness the real intent? (I've implemented per-company; please confirm.)
3. **Bundle stock:** Does a bundle have its own inventory, or is it computed from components?
4. **Reorder points:** Is `low_stock_threshold` fixed per product or dynamic (e.g., based on lead time × avg daily sales)?
5. **Reserved stock:** Do you need order management / reservations, or is stock decremented immediately on sale?
6. **Warehouse transfers:** Are inter-warehouse transfers a first-class operation with approval workflows?
7. **Soft deletes:** Can products/warehouses be deleted, or only deactivated?
8. **User permissions:** Is RBAC per-company only, or per-warehouse too?
9. **Supplier ownership:** Are suppliers global or per-company? Can two companies share a supplier record?
10. **Negative stock:** Is it ever permitted (backorders)? The `CHECK (quantity >= 0)` assumes not.

---

## Part 3: Low-Stock Alerts API

See `part3-api/low_stock_alerts.py` for the full implementation.

### Approach

A single SQL query with two CTEs:

- **`sales_velocity`** — computes avg daily units sold per product/warehouse over the last 30 days. The INNER JOIN back to the main SELECT implicitly filters out products with no recent sales.
- **`preferred_suppliers`** — picks one supplier per product (preferred first, then lowest id) using `DISTINCT ON` (PostgreSQL).

Results are ordered by `current_stock / daily_units_sold` ascending — most urgent stockout first.

### Assumptions Documented

| Assumption | Rationale |
|---|---|
| "Recent sales activity" = at least 1 sale in last 30 days | Prevents alerting on dormant/discontinued products |
| Sales velocity = avg daily units sold over last 30 days | Simple, interpretable metric |
| `days_until_stockout` = `current_stock / daily_velocity` | Standard inventory KPI; velocity always > 0 (guaranteed by INNER JOIN) |
| Alert fires when `quantity < threshold` AND recent sales exist | Both conditions required |
| Only the preferred supplier is returned | Response spec shows one supplier per alert |
| Warehouses filtered by `company_id` | Multi-tenancy enforced at query level |

### Edge Cases Handled

| Edge case | Handling |
|---|---|
| Company not found / inactive | 404 before query runs |
| Wrong company (auth bypass) | 403 — `g.company_id != company_id` |
| Product has no supplier | `LEFT JOIN` → `supplier` field returns `null` |
| Product with no recent sales | Excluded by `INNER JOIN` on `sales_velocity` |
| Zero-division on stockout calc | Not possible — INNER JOIN guarantees `daily_units_sold > 0` |
| Product in multiple warehouses | Each `product × warehouse` row returned separately |
| Company has no low-stock items | Returns `{"alerts": [], "total_alerts": 0}` |
| DB error / timeout | Caught by `SQLAlchemyError` → 500 with server-side logging |
| Bundle products | Alert fires on bundle's own inventory; component depletion is a separate concern |

### Performance Considerations

- **Single round-trip:** All data in one parameterized query — no N+1.
- **Indexes:** `idx_inv_txn_inventory_created` (composite) covers the velocity CTE's main access pattern.
- **Pagination:** Add `?page=` / `?limit=` with `OFFSET`/`LIMIT` for large catalogs.
- **Caching:** Redis with a short TTL (e.g. 5 min) — alerts don't need real-time precision.
- **Materialised view:** For very large catalogs, pre-compute velocity nightly.

---

## Summary of All Assumptions

1. Auth is handled by a `@require_auth` decorator that sets `g.company_id`.
2. "Recent sales activity" window = 30 days (configurable via env var in real code).
3. SKUs are unique **per company** — see Part 2 note and gap question #2.
4. `inventory_transactions` uses negative `quantity_delta` for sales.
5. Bundles have their own inventory entries (not computed from components).
6. Prices use `NUMERIC` type in the DB; Python uses `Decimal` for calculations.
7. A product can have multiple suppliers; only the preferred one surfaces in alerts.
8. `low_stock_threshold` is a static integer per product.
9. `DISTINCT ON` in the preferred_suppliers CTE is PostgreSQL-specific; replace with `ROW_NUMBER()` for other databases.

---

*Prepared by candidate | StockFlow Case Study | Time taken: ~85 minutes*
