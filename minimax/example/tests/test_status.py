import pytest

from orders import select_orders


def test_pending_status(orders):
    assert [o["id"] for o in select_orders(orders, status="pending")] == ["A1", "A3"]


def test_normalize_status(orders):
    assert [o["id"] for o in select_orders(orders, status=" PAID ")] == ["B1", "A2"]


def test_status_and_customer_intersection(orders):
    assert [o["id"] for o in select_orders(orders, customer_id="alice", status="paid")] == ["A2"]


def test_no_matching_status(orders):
    assert select_orders(orders, customer_id="alice", status="cancelled") == []


@pytest.mark.parametrize("status", ["", "  ", "refunded", 1, False])
def test_invalid_status(orders, status):
    with pytest.raises(ValueError):
        select_orders(orders, status=status)
