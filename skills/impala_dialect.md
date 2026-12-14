# Impala / Hive 方言与大表安全查询手册

当连接方言为 `hive`（Impala JDBC）时，严格遵守以下规则：

1. **查最新分区必用 `SHOW PARTITIONS`（零全表扫描）**：
   - 严禁执行 `SELECT MAX(dt) FROM <db>.<table>`、`WHERE dt IN (...)` 或 `UNION ALL` 探分区（大表极易触发 30s 查询超时）。
   - 直接执行 `SHOW PARTITIONS <db>.<table>`（毫秒级元数据查询，系统会自动汇总总分区数与最新 25 个分区）。
2. **禁止裸跑 `SHOW TABLES`**：
   - 内网账号通常无 `default` 库权限，无库名的 `SHOW TABLES` 会直接触发 `AuthorizationException`。
   - 必须显式指定库名：`SHOW TABLES IN dws` / `SHOW TABLES IN dwd` / `SHOW TABLES IN dim`，或优先用 `rg` 搜索 `history/` 与 `ontology/`。
3. **大表严禁无分区扫描与多表盲连**：
   - 业务查询必须锁定单一精确分区（如 `WHERE dt = '20261213'`）；探测样本时必须同时带精确分区与 `LIMIT 10`。
   - 多张千万级大表关联时，先在子查询/CTE 中按关联键预聚合、过滤分区后再 `LEFT JOIN`，避免打爆 Impala 资源池（Admission Control 队列或内存上限）。
4. **标识符与语法兼容**：
   - 表名或中文列名使用反引号 `` ` ``，不要使用双引号 `"`（Impala 中双引号会被视为字符串常量）。
   - 支持 `WITH cte AS (...) SELECT ...`，字符串拼接用 `CONCAT(...)`，月份截断用 `SUBSTR(in_dt, 1, 7)` 或 `TRUNC(dt, 'MM')`，日期差用 `DATEDIFF(end_dt, start_dt)`。
