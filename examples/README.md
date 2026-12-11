# 示例数据

`sample_data/` 为虚构的信贷小样本：

- `customers.csv`：客户
- `loans.csv` / `loans.parquet`：贷款（同内容；加载时按表名去重，优先先扫到的文件）
- `payments.sqlite`：还款

字段名为中文，便于测试本体检索与中文问答。
