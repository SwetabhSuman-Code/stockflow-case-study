"""
StockFlow — Part 1: Corrected Product Creation Endpoint
========================================================

Issues fixed (see SUBMISSION.md for full analysis):

  1. No input validation           → request body and all fields validated
  2. No SKU uniqueness check       → pre-check + DB UNIQUE constraint + race-condition handler
  3. Non-atomic transaction        → flush() + single commit() + rollback on error
  4. No warehouse validation       → warehouse verified to belong to caller's company
  5. Price not validated           → Decimal with non-negative check
  6. initial_quantity not handled  → optional field, defaults to 0, accepts int or float
  7. No authentication             → @require_auth decorator
  8. Wrong HTTP status (200 → 201) → returns 201 Created
"""

from flask import request, jsonify, g
from sqlalchemy.exc import IntegrityError
from decimal import Decimal, InvalidOperation


@app.route('/api/products', methods=['POST'])
@require_auth  # validates API token and sets g.company_id
def create_product():
    data = request.get_json(silent=True)

    # --- Input Validation ---
    if not data:
        return jsonify({"error": "Request body must be valid JSON"}), 400

    required_fields = ['name', 'sku', 'price', 'warehouse_id']
    missing = [f for f in required_fields if f not in data]
    if missing:
        return jsonify({"error": f"Missing required fields: {missing}"}), 400

    # Validate price — use Decimal to avoid float precision issues
    try:
        price = Decimal(str(data['price']))
        if price < 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        return jsonify({"error": "price must be a non-negative number"}), 400

    # Validate initial_quantity (optional, defaults to 0).
    # Accept int or whole-number float — JSON has no integer type, so 0.0 is valid.
    initial_quantity = data.get('initial_quantity', 0)
    try:
        fval = float(initial_quantity)
        if not fval.is_integer() or fval < 0:
            raise ValueError()
        initial_quantity = int(fval)
    except (TypeError, ValueError):
        return jsonify({"error": "initial_quantity must be a non-negative integer"}), 400

    # --- Authorization: verify warehouse belongs to this company ---
    # Prevents cross-tenant data assignment (a product being linked to another
    # company's warehouse by passing an arbitrary warehouse_id).
    warehouse = Warehouse.query.filter_by(
        id=data['warehouse_id'],
        company_id=g.company_id
    ).first()
    if not warehouse:
        return jsonify({"error": "Warehouse not found or access denied"}), 404

    # --- SKU uniqueness pre-check ---
    # Gives a clean 409 for the common case. The DB-level UNIQUE(company_id, sku)
    # constraint is the true guard; the IntegrityError catch below handles the
    # race-condition window between this check and the commit.
    if Product.query.filter_by(sku=data['sku'].strip().upper(),
                               company_id=g.company_id).first():
        return jsonify({"error": f"SKU '{data['sku']}' already exists"}), 409

    # --- Atomic Transaction ---
    # flush() assigns product.id without committing. Both the product and its
    # inventory record are then committed together in a single transaction.
    # If either fails, rollback() ensures no partial data is persisted.
    try:
        product = Product(
            name=data['name'],
            sku=data['sku'].strip().upper(),
            price=price,
            company_id=g.company_id,
            description=data.get('description'),
            product_type=data.get('product_type', 'standard'),
        )
        db.session.add(product)
        db.session.flush()  # get product.id without committing

        inventory = Inventory(
            product_id=product.id,
            warehouse_id=data['warehouse_id'],
            quantity=initial_quantity,
        )
        db.session.add(inventory)
        db.session.commit()  # single commit — fully atomic

    except IntegrityError:
        db.session.rollback()
        # Catches race condition: two concurrent requests with the same SKU
        return jsonify({"error": f"SKU '{data['sku']}' already exists"}), 409
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Failed to create product: {e}")
        return jsonify({"error": "Internal server error"}), 500

    return jsonify({
        "message": "Product created successfully",
        "product_id": product.id,
        "sku": product.sku,
    }), 201  # 201 Created
