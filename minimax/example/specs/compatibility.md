# ORD-COMPAT — 原有行为必须保持

适用符号：`orders.py::select_orders`。

- 省略 `status` 或显式传 `None` 时，保留原来的 customer_id filtering 行为。
- 不指定筛选条件时返回全部记录；未知客户返回空列表；空输入返回空列表。
- 筛选保持输入顺序，不排序，不改动输入列表及其中任何订单字段。
- 返回类型仍为列表，函数名称、关键字参数和原有 `customer_id` 含义不变。

回归验证：`tests/test_regression.py`。不得删除、跳过测试或改变断言来使修改通过。
