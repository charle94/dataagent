# Progressive Formal Ontology Specification (NVIDIA 6-Element + Ossie Layering)

本体层（`ontology/drafts/` → `ontology/certified/`）只沉淀**稳定、可复用、可机读的语义原语**。
四层严格隔离：
- **物理目录**（`ontology/_cache/`）：机器自动维护全量列、类型、去重率、5 个样例值与分区，**禁止手写进本体**。
- **语义本体**（`ontology/drafts/` & `certified/`）：只写概念、核心语义映射、经数据验真的关系、参数化指标与分类公理。
- **分析方法**（`skills/`）：统计检验、因果/归因建模 SOP（如 OLS、IPW、倾向性匹配、卡方检验）归属 `skills/`，**严禁写进本体**。
- **实例结果**（`outputs/`）：当次查询的笔数、均值、p 值、多月结果表严禁写入本体。

## 1. 表对象本体模板 (`ontology/drafts/table_<表名>.yaml`)

```yaml
table: <physical_table_name>
status: draft
object_kind: event            # 必填枚举: event | snapshot | dimension | aggregate
entity: <business_concept>
grain: <one row represents ...>
primary_key: [<col1>, <col2>] # 唯一标识或复合键
temporal:
  event_time: <col_or_null>
  partition_key: <col_or_null> # 只写列名，严禁写具体日期
description: <1-2句话概括业务实体与粒度，严禁超过240字>
synonyms: [<中文别名>, <英文别名>]
columns:                      # 只记录核心/易错的真实物理列（禁止 a/b 拼接；每列语义<=120字）
  <col_name>:
    type: <type>
    semantics: <1句话业务语义>
    enum: {A: 含义A, B: 含义B} # 可选
    null_meaning: <空值含义>    # 可选
relationships:                # 必须先经 run_sql 实测有匹配行才写入
  - target: <other_table>
    cardinality: N:1          # 必填: 1:1 | 1:N | N:1 | N:M
    join: <a.key = b.key>
invariants:                   # 1-8条原子公理，每条<=200字，严禁使用 lessons
  - type: key                 # 枚举: key | domain | temporal | lineage | casting
    rule: <经数据验证的原子结构公理>
source_refs: [history/xxx.sql] # 可选血缘
```

## 2. 指标本体模板 (`ontology/drafts/metric_<指标名>.yaml`)

```yaml
metric: <metric_id>
name_cn: <中文指标名>
status: draft
entity: <business_concept>
tables: [<table_a>, <table_b>]
grain: <day | month | year | customer | loan>
aggregability: non_additive   # 必填枚举: additive | semi_additive | non_additive
population: <母体/分母过滤公理，严禁硬编码日期>
formula_hint: <参数化SQL表达式，<=500字，严禁硬编码日期或写OLS/IPW等建模步骤>
dimensions: [<dim1>, <dim2>]
invariants:                   # 1-8条原子公理
  - type: domain              # 枚举: key | domain | temporal | lineage | casting
    rule: <口径边界或防呆公理>
source_refs: [history/xxx.sql]
```

## 硬性校验红线（违反将被 `OntologyStore` 直接拦截）
1. 单份草稿总计 **≤ 4,500 字节**，`description` **≤ 240 字**，每列语义 **≤ 120 字**，`formula_hint` **≤ 500 字**，`invariants` **≤ 8 条**。
2. 严禁写入 `lessons`、快照字段（`reference_result` / `latest_dt` 等）、Markdown 结果表、硬编码 8 位分区日期、大数统计结果或 OLS/IPW/p-value 等统计建模流程。
