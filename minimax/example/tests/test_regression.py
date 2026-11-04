from copy import deepcopy

from orders import select_orders


def test_default_returns_all(orders):
    assert select_orders(orders) == orders


def test_customer_filter(orders):
    assert [o["id"] for o in select_orders(orders, customer_id="alice")] == ["A1", "A2", "A3"]


def test_explicit_none(orders):
    assert [o["id"] for o in select_orders(orders, customer_id="bob", status=None)] == ["B1", "B2"]


def test_unknown_customer(orders):
    assert select_orders(orders, customer_id="missing") == []


def test_empty_input():
    assert select_orders([]) == []


def test_no_input_mutation(orders):
    original = deepcopy(orders)
    result = select_orders(orders, customer_id="alice")
    assert orders == original
    assert [o["id"] for o in result] == ["A1", "A2", "A3"]
