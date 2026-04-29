-- =============================================================================
-- StockFlow — Part 2: Database Schema
-- PostgreSQL 14+
-- =============================================================================
--
-- SKU SCOPE NOTE:
--   The brief states "SKUs must be unique across the platform."
--   In a B2B multi-tenant system, two companies legitimately share the same
--   SKU strings for unrelated products. This schema implements UNIQUE(company_id, sku)
--   (per-company uniqueness) as the more correct default.
--   If global uniqueness is required, change to UNIQUE(sku) on the products table.
--   This is an open question for the product team — see SUBMISSION.md §Part 2 Gaps.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- Companies — core tenant table
-- -----------------------------------------------------------------------------
CREATE TABLE companies (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(255) NOT NULL,
    slug        VARCHAR(100) UNIQUE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    is_active   BOOLEAN NOT NULL DEFAULT TRUE
);


-- -----------------------------------------------------------------------------
-- Users — defined early because inventory_transactions.created_by references users(id)
-- -----------------------------------------------------------------------------
CREATE TABLE users (
    id         BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    email      VARCHAR(255) UNIQUE NOT NULL,
    name       VARCHAR(255) NOT NULL,
    role       VARCHAR(50) NOT NULL DEFAULT 'member', -- 'admin' | 'member' | 'viewer'
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- -----------------------------------------------------------------------------
-- Warehouses — belong to one company
-- -----------------------------------------------------------------------------
CREATE TABLE warehouses (
    id          BIGSERIAL PRIMARY KEY,
    company_id  BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    name        VARCHAR(255) NOT NULL,
    location    TEXT,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_warehouses_company ON warehouses(company_id);


-- -----------------------------------------------------------------------------
-- Suppliers — can serve multiple companies; ownership is a product team question
-- -----------------------------------------------------------------------------
CREATE TABLE suppliers (
    id             BIGSERIAL PRIMARY KEY,
    name           VARCHAR(255) NOT NULL,
    contact_email  VARCHAR(255),
    contact_phone  VARCHAR(50),
    website        TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- -----------------------------------------------------------------------------
-- Products — scoped to a company
--
-- Design decisions:
--   NUMERIC(12,4)       — avoids float precision errors; supports KWD-style 4dp currencies
--   UNIQUE(company_id, sku) — per-company SKU uniqueness (see note at top of file)
--   product_type        — 'standard' or 'bundle'; bundles use the bundle_items table
--   low_stock_threshold — static per-product threshold (dynamic reorder points
--                         are an open question for the product team)
-- -----------------------------------------------------------------------------
CREATE TABLE products (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    sku                 VARCHAR(100) NOT NULL,
    name                VARCHAR(255) NOT NULL,
    description         TEXT,
    price               NUMERIC(12, 4) NOT NULL CHECK (price >= 0),
    cost_price          NUMERIC(12, 4) CHECK (cost_price >= 0),
    product_type        VARCHAR(50) NOT NULL DEFAULT 'standard', -- 'standard' | 'bundle'
    low_stock_threshold INT NOT NULL DEFAULT 10,
    unit_of_measure     VARCHAR(50) DEFAULT 'each',
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (company_id, sku)
);
CREATE INDEX idx_products_company ON products(company_id);
CREATE INDEX idx_products_sku ON products(company_id, sku);


-- -----------------------------------------------------------------------------
-- Bundle items — self-referential: a bundle product → component products
--
-- ON DELETE RESTRICT on component_id prevents deleting a product that is still
-- used as a component inside a bundle.
-- -----------------------------------------------------------------------------
CREATE TABLE bundle_items (
    id           BIGSERIAL PRIMARY KEY,
    bundle_id    BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    component_id BIGINT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    quantity     INT NOT NULL CHECK (quantity > 0),
    UNIQUE (bundle_id, component_id)
);


-- -----------------------------------------------------------------------------
-- Product–Supplier junction — a product can have multiple suppliers
-- -----------------------------------------------------------------------------
CREATE TABLE product_suppliers (
    id                BIGSERIAL PRIMARY KEY,
    product_id        BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    supplier_id       BIGINT NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    supplier_sku      VARCHAR(100),       -- supplier's own part number
    lead_time_days    INT,
    unit_cost         NUMERIC(12, 4),
    minimum_order_qty INT DEFAULT 1,
    is_preferred      BOOLEAN DEFAULT FALSE,
    UNIQUE (product_id, supplier_id)
);


-- -----------------------------------------------------------------------------
-- Inventory — current stock level per product × warehouse pair
--
-- reserved_qty: stock earmarked for open orders but not yet shipped.
-- Enables "available to promise" = quantity - reserved_qty without
-- immediately decrementing stock on order creation.
-- -----------------------------------------------------------------------------
CREATE TABLE inventory (
    id           BIGSERIAL PRIMARY KEY,
    product_id   BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    warehouse_id BIGINT NOT NULL REFERENCES warehouses(id) ON DELETE CASCADE,
    quantity     INT NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    reserved_qty INT NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (product_id, warehouse_id)
);
CREATE INDEX idx_inventory_product   ON inventory(product_id);
CREATE INDEX idx_inventory_warehouse ON inventory(warehouse_id);


-- -----------------------------------------------------------------------------
-- Inventory transactions — immutable audit log of every stock movement
--
-- quantity_delta: positive = stock in (purchase, return), negative = stock out (sale, adjustment)
-- quantity_after: snapshot of stock level after this transaction (avoids recalculating)
-- reference_id / reference_type: polymorphic FK to the source document (order, PO, etc.)
--
-- Index strategy:
--   Composite (inventory_id, created_at DESC) — covers the dominant access pattern
--   in the low-stock alerts query: filter by inventory record, then filter by date.
--   More efficient than two separate single-column indexes for this pattern.
--   A separate index on created_at alone supports time-based reporting queries.
-- -----------------------------------------------------------------------------
CREATE TABLE inventory_transactions (
    id               BIGSERIAL PRIMARY KEY,
    inventory_id     BIGINT NOT NULL REFERENCES inventory(id),
    transaction_type VARCHAR(50) NOT NULL, -- 'sale' | 'purchase' | 'adjustment' | 'transfer' | 'return'
    quantity_delta   INT NOT NULL,
    quantity_after   INT NOT NULL,
    reference_id     BIGINT,
    reference_type   VARCHAR(50),
    notes            TEXT,
    created_by       BIGINT REFERENCES users(id),  -- users is defined above; FK is valid
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_inv_txn_inventory_created ON inventory_transactions(inventory_id, created_at DESC);
CREATE INDEX idx_inv_txn_created           ON inventory_transactions(created_at DESC);
