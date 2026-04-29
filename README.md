# StockFlow — Inventory Management Case Study

**Candidate Submission | April 2026**

B2B inventory management platform case study covering code review, database design, and API implementation for StockFlow — a multi-warehouse inventory tracking system for small businesses.

---

## Repository Structure

```
stockflow-case-study/
├── part1-code-review/
│   ├── original_buggy.py       # Original code provided (for reference)
│   └── create_product.py       # Corrected implementation with explanations
├── part2-schema/
│   └── schema.sql              # Full database schema (DDL) with indexes and comments
├── part3-api/
│   └── low_stock_alerts.py     # Low-stock alerts endpoint implementation
├── SUBMISSION.md               # Full written submission (issues, decisions, assumptions)
└── requirements.txt            # Python dependencies
```

---

## Parts Overview

### Part 1 — Code Review & Debugging
Identified and fixed 8 issues in a Flask endpoint for creating products, including a critical non-atomic transaction bug, missing input validation, a multi-tenancy warehouse ownership leak, and incorrect HTTP status codes.

**Key fix:** Replaced two separate `db.session.commit()` calls with `flush()` + single `commit()` to make the product + inventory creation atomic.

### Part 2 — Database Schema Design
Designed a normalized PostgreSQL schema for a multi-tenant B2B inventory platform covering companies, warehouses, products, suppliers, inventory levels, audit transactions, and bundle composition.

**Notable decisions:** `UNIQUE(company_id, sku)` for per-company SKU scoping, `NUMERIC(12,4)` for prices, composite index on `inventory_transactions(inventory_id, created_at)` for velocity queries, and `reserved_qty` to support order reservations.

### Part 3 — API Implementation
Implemented `GET /api/companies/{company_id}/alerts/low-stock` using a single optimised SQL query with CTEs for sales velocity and preferred supplier resolution — no N+1 queries.

**Notable:** Results ordered by days-until-stockout (most urgent first); products with no recent sales are implicitly excluded via INNER JOIN.

---

## Tech Stack Assumed

- **Language:** Python 3.11+
- **Framework:** Flask
- **ORM:** SQLAlchemy 2.x
- **Database:** PostgreSQL 14+

## Setup

```bash
pip install -r requirements.txt
```

> **Note:** This is a case study submission — the code is not a runnable application but is written to production standards with full context for review.

---

## Key Assumptions

| Assumption | Detail |
|---|---|
| Auth | `@require_auth` decorator sets `g.company_id` from API token |
| SKU scope | Unique per-company (not globally) — flagged as open question for product team |
| Recent sales window | 30 days |
| Sales velocity | Avg daily units sold over 30-day window |
| Bundle inventory | Bundles carry their own inventory records |
| Preferred supplier | `is_preferred = TRUE` on `product_suppliers`; falls back to lowest id |
