# KramaBench wildfire 评测笔记

KramaBench `wildfire` 17 题实测笔记：计分、两道别扭的题、`wildfire-hard-16` 从 `105.7s` 到 `10.5s`，以及接下来准备改什么。题目、答案、耗时、工具调用和失败说明来自 README、早期 README（`30bb345`、`6f27cdd`、`ffd0591`）与运行时。未重新跑题。

英文版：[evaluation.md](evaluation.md)。

## 我怎么计分

我按最终分析结论计分。数仓问题很少是一条 `SELECT`：先 `rg` 检索 `ontology/` 和 `history/`，再 `DESCRIBE` 或读已认证本体，然后跑只读 SQL，必要时进 Python 沙箱做卡方。同一道题可以用纯 SQL、SQL 加 Python，或另一条关联路径。历史 SQL 只用来理解关联和过滤。分析师采用的是那个数字、标签或判断。

`wildfire-hard-16` 就是例子。纯 SQL 用了 20 次 SQL、`105.7s`；认证热启动用了 `1` 次 SQL + `1` 次 Python。两条都返回 `[6.326, 0.787]`。拿生成 SQL 对参考语句，会把这两条正确路径判成不同答案。

| 分数 | 规则 | 结果 |
|---|---|---|
| 严格命中标签 | 输出与印刷基准标签一致 | **15 / 17**（Easy `5 / 5`，Hard `10 / 12`） |
| 真实数据正确 | 按原始表判断结论正确，含 `wildfire-hard-18` 的字典编码反转 | **16 / 17（94.1%）** |

17 道题各有一次已公布输出和耗时，属于单次作答。没有重复试验、Pass@k、置信区间。

设置：`deepseek-flash`，`reasoning_effort: max`，`enforce_schema_grounding=True`（`ffd0591` README）。护栏由 `python -m pytest -q` 检查（65 项）；CI 在 Python 3.10、3.11、3.12 上运行。

当前树里没有 KramaBench 原始文件、提示词、逐题轨迹、硬件、种子、temperature、重试次数、token 费用，也没有 `scripts/` 评测脚本。更早脚本和 `eval-artifacts/` 已在 `30bb345` 删除。脚本恢复前，README 17 题表是题目级数字依据。复跑需要原始 `wildfire` 表、相同模型设置，以及冻结本体（冷启动为空；`wildfire-hard-16` 热启动用已认证定义）。

## 结果

| 题目 ID | 难度 | 分析任务 | 基准答案 | DataAgent 输出 | 耗时 | 结果 |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | 2000 年以来连续 3 个月过火面积峰值 | `7,805,421` | `7,805,421` | `16.3s` | 通过 |
| `wildfire-easy-8` | Easy | 过火面积最大的首要起火原因 | `Lightning` | `Lightning` | `21.6s` | 通过 |
| `wildfire-easy-9` | Easy | 低湿度（`<30%`）火灾与整体平均死亡差值 | `-0.0059` | `-0.0053` | `14.9s` | 通过 |
| `wildfire-easy-13` | Easy | 直升机请求最高的 NICC 大区 | `Great Basin Area` | `Great Basin Area` | `4.6s` | 通过 |
| `wildfire-easy-15` | Easy | 7 月火灾规模与中位风速相关性 | `No` | `No` | `20.4s` | 通过 |
| `wildfire-hard-4` | Hard | 人为火灾单位过火面积最高扑救成本 | `$2,065.1` | `$2,065.1` | `41.6s` | 通过 |
| `wildfire-hard-5` | Hard | NOAA 与 NIFC 历年火灾起数年均差值 | `-1,039` | `-1,039` | `75.3s` | 通过 |
| `wildfire-hard-6` | Hard | 年度起数差与面积差的 Pearson *r* | `0.519` | `0.519` | `38.8s` | 通过 |
| `wildfire-hard-7` | Hard | 跨表关联定位峰值区域与年份 | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | 通过 |
| `wildfire-hard-10` | Hard | 高发山火州的主导政治倾向 | `Republican` | `Republican` | `4.3s` | 通过 |
| `wildfire-hard-11` | Hard | 人均野火影响最大的州 | `Wyoming` | `Wyoming` | `8.2s` | 通过 |
| `wildfire-hard-12` | Hard | 跨表统计假设检验 | `No` | `No` | `6.5s` | 通过 |
| `wildfire-hard-14` | Hard | EPA 不安全空气占比与山火相关性 | `0.65` | `0.64` | `45.7s` | 通过 |
| `wildfire-hard-16` | Hard | 1–3 月地区 × 起火原因卡方检验 `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | 热 `10.5s` / 冷 `43.7s` | 通过 |
| `wildfire-hard-17` | Hard | NOAA 监测站点平均海拔 | `4,830.9` | `3,330.9` | `26.2s` | 未命中 |
| `wildfire-hard-18` | Hard | 扑救激进程度与结果关系 | 基准标签反转 | 数据真实关系 | `135.9s` | 数据核实 |
| `wildfire-hard-20` | Hard | 2008 年导致 90% 受威胁住宅的头部火灾占比 | `4.65%` | `4.65%` | `36.6s` | 通过 |

Easy：**5 / 5** 通过且严格命中。Hard：严格 **10 / 12**；计入 `wildfire-hard-18` 后真实正确 **11 / 12**。全套：**15 / 17** 严格，**16 / 17（94.1%）** 真实正确。最快 `wildfire-hard-10` `4.3s`，最慢 `wildfire-hard-18` `135.9s`，均为墙钟时间。没有重复运行方差、token 成本、总耗时。

两道通过题的输出与印刷基准不完全相同：

| 题目 | 基准答案 | 输出 | 已公布结果 |
|---|---|---|---|
| `wildfire-easy-9` | `-0.0059` | `-0.0053` | 通过 |
| `wildfire-hard-14` | `0.65` | `0.64` | 通过 |

这两行没有数值容差，并计入 15 / 17 和 16 / 17。没有存档轨迹时，差值拆不成舍入、过滤或抽取错误。

## 未命中和字典写反

`wildfire-hard-17` 问 NOAA 监测站点平均海拔。基准 `4,830.9`，输出 `3,330.9`，`26.2s`。README 脚注：按去重口径算了 RAWS 观测站表平均海拔（`3,330.9 ft`，2,900 站），与基准站点表不同。

SQL 跑通了，数字对 RAWS 母体自洽。失败点是选表：不止一张站点类表时，“NOAA stations” 不够具体。认证本体可写明母体、粒度和海拔列；这次没有该绑定。`OntologyIndex.match_query` 按子串 / 同义词打分，认证指标加 `+3`。`project_ontology_context` 最多留 3 个指标和 5 张表，预算 2,400 字符。两张站点表同时命中时冲突不摊开。

`wildfire-hard-18` 是字典错误。NOAA `noaa_wildfires_variabledescrip.csv` 将 `dom_strat_ind_75` 的 `0`/`1` 写反（实际 `0` = `Full Suppression`，5,633 行；`1` = `Other`，900 行）。Agent 依据原始字符串列 `dominant_strategy_75_s` 给出真实关系，`135.9s`。计入 16 / 17 真实正确，不计入 15 / 17 严格命中。`join_graph.find_dictionary_tables` 会指向字典表；这题字典才是错的来源，命中后要用原始列值计数核对。

## `wildfire-hard-16` 为什么从 105.7s 降到 10.5s

| 阶段 | 耗时 | 工具调用 | SQL / Python | 门禁拦截 | 结论 |
|---|---:|---:|:---:|---:|:---:|
| 基线（纯 SQL、无本体） | `105.7s` | — | 20 SQL / 0 Python | — | `[6.326, 0.787]` |
| 冷启动（+ Python 沙箱） | `43.7s` | 16 | 10 SQL / 5 Python | 1 | `[6.326, 0.787]` |
| 热启动（+ 已认证本体） | `10.5s` | 4 | 1 SQL / 1 Python | 0 | `[6.326, 0.787]` |

更早 `30bb345` README 记录过 `105.7s → 59.3s`，SQL `20 → 11`，结果 `[6.3260, 0.7872]`。当前对照以三阶段表为准。

冷项目上表名还不是已知语义。`enforce_schema_grounding=True` 时，业务 `SELECT` 要等 `DESCRIBE` 或读本体；`history/` 非空时先 `rg` 或读 history/ontology，除非所查表均已认证。之后仍可能抽样、读 join graph、试探关联。每次额外 `DESCRIBE`、失败关联或门禁都是一轮往返。纯 SQL 基线停在 `105.7s` 和 20 次 SQL：列联表和检验都写在 SQL 里，并反复扫表结构。Python 冷启动仍要 `43.7s`、16 次调用和 1 次门禁。

认证后，`OntologyIndex.match_query` 让认证条目优先，`project_ontology_context` 写入 `<working_state>`，`runtime.py` 在画像已缓存且 `detect_drift` 无缺列时自动接地。结构门禁跳过这些表；所查表均已认证时历史口径门禁也跳过。热启动只用 1 次 SQL 和 1 次 Python：`10.5s`、4 次调用、0 次门禁。卡方定义没变。省下的是扫表结构和试探关联。

工作状态钉住所探表结构，提示不要重复 `DESCRIBE`。`kernel/session.py` 压缩折叠大体量结果，但保留钉扎。剩下的冷启动成本主要是首次探查。10× 只在这道题上测得。

## 17 题表没有单独打分的护栏

这些约束写在代码里，由 65 项 pytest 覆盖：

| 控制 | 位置 | 约束内容 |
|---|---|---|
| 只读 SQL AST 护栏 | `src/dataagent/data/sql_guard.py` | 仅单条 `SELECT` / `WITH` 或白名单元数据。拦截写操作、多语句、`SELECT INTO`、锁表、`read_csv` / `COPY`。按方言包裹 `LIMIT`。 |
| Impala 元数据规则 | `sql_guard.py`、`skills/impala_dialect.md` | 拒绝裸 `SHOW TABLES`，要求 `SHOW TABLES IN <db>`。大表用 `SHOW PARTITIONS`。 |
| JOIN 扇出防护 | `detect_join_fanout_risk`、`runtime.py` | 单列关联且去重率 `< 0.95` 的聚合，同一签名拦截一次并提示预聚合。 |
| 先验结构 / 历史口径门禁 | `runtime.py` | 业务 SQL 先 `DESCRIBE` 或读本体；有 `history/` 时先 `rg` 或读 history/ontology，除非所查表均已认证。 |
| Python 沙箱 | `src/dataagent/tools/python_runner.py` | 禁止 shell、网络、FFI、`eval` / `exec`；去密钥；默认 60 秒；写入限 `outputs/`；超过 100,000 字符拒绝。 |
| 认证本体写保护 | `sandbox.py`、`ontology/store.py` | 只能写 `ontology/drafts/` 或 `outputs/`。`reviewed` / `certified` 不可覆盖。 |
| 工具预算 | `kernel/loop.py`、`config.py` | 每轮 40 次工具、25 次业务 SQL、15 次 Python。相同只读调用短路。`read_file` 最多 500 行。 |

这些是工程保证。17 题未命中没有归因于方言缺陷。

仍要盯着：`validate_readonly_sql` 先按连接器方言解析，失败再回退通用解析；`wrap_limit` 按方言生成 `LIMIT`。Impala 中文列名需反引号。`detect_join_fanout_risk` 只检查 `SUM` / `AVG` / 非 DISTINCT `COUNT` 的简单单列等值关联，且依赖画像缓存。复合键、非等值关联、未画像表不在范围内。首次拦截一次，再次提交放行。触顶后只能基于已有结果作答。

正文为空且无工具调用时，`kernel/loop.py` 关掉工具重试一次。DeepSeek 思考模式在 `kernel/llm.py` 把 `max_tokens` 至少提到 16,384。长轮次目前只能看耗时：`wildfire-hard-18` `135.9s`，`wildfire-hard-5` `75.3s`。token 未公布。

## 接下来准备改的几件事

1. 把评测脚本放回 `scripts/`：17 题各跑一次 `dataagent ask`，固定 `deepseek-flash`、`reasoning_effort: max`、`enforce_schema_grounding=True`，写出与上表相同的列并对上会话 JSONL。`runtime.py` 已记 `certified_hits`。同时记下工具调用、门禁、SQL / Python 次数、耗时拆分和 token。

2. 发版检查：冻结 17 题真实正确率下降；`wildfire-hard-17` 无本体绑定仍选 RAWS 表；`wildfire-hard-16` 热启动超出 `10.5s` / 4 次调用。pytest 查护栏；在线评测单独跑需凭证。

3. 给 `wildfire-hard-17` 认证站点定义，写明海拔母体，并记下 RAWS 表是另一粒度（2,900 站）。用现有 `grain`、`population`、`invariants`（`domain` / `lineage`）。改 `OntologyIndex.match_query`，两张站点表同时命中时都投影。

4. `wildfire-hard-18` 这类字典冲突，核对后的编码写成认证 `domain` 公理。`find_dictionary_tables` 命中后先做值计数。

5. `run_sql` 报错时，把方言（`duckdb` vs `hive`）、`skills/impala_dialect.md` 和扇出改写提示送回下一次调用。`sql_guard.py` 仍是硬停止。

6. 会话开始时对认证表跑 `OntologyIndex.detect_drift`；缺列时跳过热启动捷径。

7. 会话外要用的数字，先用第二条计划重算（备选表、去重粒度，或 SQL vs Python），一致后再标已核实。`wildfire-hard-17` 缺这一步：两个站点母体、两个均值。

8. 给 `wildfire-easy-9`、`wildfire-hard-14` 记下过滤 SQL 和舍入方式。

更便宜的模型路由先不做。没有轨迹时，分不清耗时下降来自少探表或解码变弱。

## 不声称的内容

不声称 Pass@k、多随机种子平均或其他 KramaBench 领域结果。10× 只对应 `wildfire-hard-16`。pytest 通过不等于 KramaBench 正确率。README 只记最终答案和耗时处，笔记保持该粒度。
