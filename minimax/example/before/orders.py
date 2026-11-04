"""Small order-selection module. Input records remain owned by the caller."""


def select_orders(orders, *, customer_id=None, status=None):
    """Select orders in input order; status is currently ignored (the target bug)."""
    return [order for order in orders if customer_id is None or order["customer_id"] == customer_id]
