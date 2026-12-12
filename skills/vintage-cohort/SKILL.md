---
name: vintage-cohort
description: 同期群 / Vintage 账龄矩阵分析（放款月/注册月 × MOB/留存周期），输出热力图与格式化 Excel 报表。
---

# Vintage / Cohort 同期群分析 SOP

当用户需要按「放款月 / 注册月 / 获客批次」观察「账龄（MOB）/ 留存期 / 逾期率 / 复购率」的演进趋势时，严格按以下步骤执行：

## 1. 口径与字段确认
- 优先用 `rg` 检查 `ontology/` 与 `history/` 中是否已有 Cohort/Vintage 或逾期口径定义；命中已认证本体时必须严格遵循。
- 识别 3 个核心字段：
  1. **队列维度（Cohort）**：如放款月 `origination_month`、注册月 `signup_month`（统一截断到 `YYYY-MM`）。
  2. **观测期 / 账龄（Period / MOB）**：观测月与队列月的月差（`MOB 0, 1, 2, ...`）或周差。
  3. **分子与分母指标**：如分母为队列初始放款余额/人数（按实体去重），分子为对应账龄的 30+/90+ 逾期余额或留存人数。

## 2. 一条聚合 SQL 拉取明细分箱
- 用一条带 `WITH` CTE 的只读 SQL 汇总出 `(cohort, mob, cohort_size, metric_num, metric_rate)`，不要把百万行明细拉进 Python。
- 注意剔除未成熟账龄（例如当前最新观测日期尚未满 `MOB 6` 的新批次应留空 `NULL` 而非填 `0`）。

## 3. Python 矩阵透视、热力图与格式化 Excel
在 `run_python` 中一次性完成：
1. 读取上一步导出的中间 CSV，透视为 **行 = Cohort、列 = MOB** 的二维矩阵，并补充每批次样本量 `N`。
2. 绘制清晰的 Vintage 曲线图或热力图，保存至 `outputs/vintage_cohort.png`（中文标题/坐标轴清晰，标注关键拐点）。
3. 使用 `openpyxl` 导出格式化报表 `outputs/vintage_cohort_report.xlsx`（包含 `Vintage矩阵`、`样本量`、`原始汇总` 三个 Sheet，百分比保留 2 位小数、表头加粗冻结首行、自动列宽）。

## 4. 结论输出结构
- **一句话核心结论**：点明表现最好/最差的队列批次与整体趋势（是否出现新批次恶化或留存提升）。
- **关键对比数据**：列出核心账龄（如 MOB 3 / MOB 6 / MOB 12）的跨批次变化幅度（bp 或 pct）。
- **风险与口径说明**：注明未成熟批次截断规则与输出文件路径。
