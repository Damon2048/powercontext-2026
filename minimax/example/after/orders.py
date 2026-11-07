"""Small order-selection module. Input records remain owned by the caller."""


_ALLOWED_STATUSES = frozenset({"pending", "paid", "cancelled"})


def select_orders(orders, *, customer_id=None, status=None):
    """Select orders by customer and status while preserving input order."""
    normalized_status = None
    if status is not None:
        if not isinstance(status, str):
            raise ValueError("status must be one of: pending, paid, cancelled")
        normalized_status = status.strip().lower()
        if normalized_status not in _ALLOWED_STATUSES:
            raise ValueError("status must be one of: pending, paid, cancelled")

    return [
        order
        for order in orders
        if (customer_id is None or order["customer_id"] == customer_id)
        and (normalized_status is None or order["status"] == normalized_status)
    ]
