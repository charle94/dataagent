# 渐进式本体推断手册（Progressive Ontology Playbook）

只在用户问题涉及的表尚未在 `ontology/` 中沉淀时按需执行；绝不一次性全库扫描，也不把易过期的查询快照数字写进本体。

## 1. 抽样探测结构与数据验真（先验后写）
- 执行 `DESCRIBE <table>` 确认列名与类型（系统已开启 Schema-First 门禁，未看结构或本体前无法直接跑业务 SQL）。
- 写本体草稿前，用带 `LIMIT 1000` 的 CTE 抽样验证主键唯一性、枚举值和空值异常：
  ```sql
  WITH sample AS (SELECT * FROM loans LIMIT 1000)
  SELECT COUNT(*) AS n, COUNT(DISTINCT 贷款编号) AS d_id FROM sample
  ```

## 2. 跨表关联验证（不局限于同名列）
- 结合 `history/` 代码与语义相似列（如 `cust_id` / `customer_id`），用采样 `INNER JOIN` 验证匹配关系、值域重叠情况，并标明基数（`1:1` / `1:N` / `N:1`）。

## 3. 沉淀踩坑经验（Lessons / Experience）
- 在查询或验真过程中发现的**脏数据、类型陷阱、分区条件要求、文档与实际不符、曾被推翻的假设或报错教训**，全部写入对应表本体的 `lessons:` 列表。
- 下次 `rg` 搜到该表时，这些经验会按需带出，避免重复踩坑，且不污染全局上下文。

## 4. 统一草稿命名与格式
- **表级本体**：写入 `ontology/drafts/table_<表名>.yaml`
- **跨表/专题指标**：写入 `ontology/drafts/metric_<指标名>.yaml`
- **硬性约束**：
  - 全部标为 `status: draft`；禁止写入 `ontology/certified/` 或覆盖已认证条目。
  - 只记录**经数据验证的稳定语义**（表含义、列定义、枚举值、验证过的 join 关系、口径公式、踩坑经验 `lessons`），**严禁写入易过期的查询快照数字**（如 `current_result`）。

### 表级 YAML 模板
```yaml
table: loans
concept: 贷款业务表
status: draft
description: 记录每笔贷款的金额、状态与客户归属
synonyms: [贷款, 借款, 放款]
columns:
  贷款编号: 贷款唯一编号（主键候选）
  客户编号: 关联客户编号
  贷款状态: 贷款状态（枚举：正常、逾期、结清）
relationships:
  - target: customers.客户编号
    on: loans.客户编号 = customers.客户编号
    cardinality: N:1
    validated: true
metrics:
  - name: 贷款逾期率
    status: draft
    definition: 贷款状态 = '逾期' 的贷款笔数 / 全部贷款笔数
    source: history/逾期率口径.sql
lessons:
  - 贷款金额为数值型，不存在单位换算；贷款状态仅包含 正常/逾期/结清 三种取值（已抽样验证）
```

### 专题指标 YAML 模板
```yaml
metric: 逾期率_还款侧
status: draft
description: 按 payments.是否逾期=1 认定逾期贷款（按贷款编号去重），分母排除已结清贷款
tables: [loans, payments]
formula_hint: |
  WITH unpaid AS (SELECT 贷款编号, 贷款金额 FROM loans WHERE 贷款状态 <> '结清'),
       overdue AS (SELECT DISTINCT p.贷款编号 FROM payments p JOIN unpaid u ON p.贷款编号 = u.贷款编号 WHERE p.是否逾期 = 1)
  SELECT COUNT(*) FROM overdue
source: 用户对话确认
lessons:
  - 需按贷款编号去重，否则多期还款记录会导致笔数虚高
```
