# ORD-STATUS — 订单状态筛选

适用符号：`orders.py::select_orders`。本规格是本次 status filtering 修复的当前要求。

- 可选参数 `status` 为 `None` 时不按状态筛选。
- 传入字符串时，先去掉首尾空白并转为小写。允许值仅为 `pending`、`paid`、`cancelled`。
- 返回订单的 `status` 与规范化参数完全匹配的记录。
- 空字符串、只有空白的字符串、未知状态及非字符串非 None 参数必须抛出 `ValueError`。
- 同时指定 `customer_id` 和 `status` 时，必须同时满足两个条件。
- 无匹配时返回空列表。

目标验证：`tests/test_status.py`，包括正常筛选、参数规范化、无结果、非法输入和组合条件。
