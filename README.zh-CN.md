# DataAgent

[English](README.md) | **简体中文**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Release v0.3.5](https://img.shields.io/badge/Release-v0.3.5-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.5)
[![CI](https://github.com/charle94/dataagent/actions/workflows/ci.yml/badge.svg)](https://github.com/charle94/dataagent/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/Tests-65%20Passed-brightgreen)](#开发)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**不用先花几个月建语义层——第一天就能直连原始表和历史 SQL，把每次分析沉淀成可复用的业务本体。**

DataAgent 是面向数仓与本地文件数据集的本地数据分析智能体。它用五个工具回答业务问题——`run_sql`、`run_python`、`rg`、`read_file`、`write_file`——并把经过验证的表粒度、关联键、过滤条件和指标公式写成草稿 YAML，供人工认证。

- **`94.1%` 正确率**：KramaBench `wildfire` **16 / 17** 道跨表题，其中包含 Agent 依据原始数据发现的 NOAA 数据字典编码错误。
- **`10×` 重复分析提速**：`wildfire-hard-16` 在认证本体后由 **105.7s 降至 10.5s**（`1` 次 SQL + `1` 次 Python）。
- **`60 秒` 离线落地**：支持 macOS、Linux 与断网 Windows 10，无需 Postgres、向量库或云端控制面。

![DataAgent Web 工作台演示：自然语言信贷风险查询、SQL 与 Python 执行、三栏对比图、本体草稿与一键认证](docs/assets/web-demo.gif)

*Web 工作台演示：用自然语言提出信贷风险问题，执行 SQL 与 Python，生成三栏对比图，沉淀本体草稿并一键认证。*

<details>
<summary><b>更多界面截图</b></summary>

![按客户等级展示贷款笔数、贷款金额与逾期率的分析结果表和三栏对比柱状图](docs/assets/result-chart.png)

*分析结果表，以及按客户等级对比贷款笔数、贷款金额与逾期率的三栏柱状图。*

![一键认证后展示已认证逾期率指标 YAML 的渐进式本体对话框](docs/assets/ontology-certified.png)

*一键认证逾期率指标后的渐进式本体对话框。*

</details>

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## 渐进式本体发现

纯 Text-to-SQL 上手快，但每次都要重猜表结构与关联，口径容易漂，重复探查也慢。先建语义层 / 本体（dbt MetricFlow、LookML、Palantir 一类）建成之后口径稳定，但第 1 个问题往往要等几个月人工建模，业务逻辑一变定义就过期。DataAgent 走第三条路：第 1 天直接打原始表和历史 SQL，语义层从这些真实分析里长出来。

| 路径 | 第 1 个问题 | 重复提问 | 会出什么问题 |
|---|---|---|---|
| 纯 Text-to-SQL | 快。模型对着当前表结构写 SQL。 | 每次重猜表、关联和过滤条件。 | 口径漂移；重复探查慢。 |
| 先建语义层 / 本体（dbt MetricFlow、LookML、Palantir 一类） | 要等几个月人工建模才能提问。 | 模型建成后口径一致。 | 第 1 问卡在建模项目上；业务逻辑一变定义就过期。 |
| **DataAgent 渐进式本体发现** | 第 1 天就能用原始表 + 历史 SQL。真实跑数后自动起草 YAML。 | 人工把 `draft → certified`。后续提问优先读取已认证定义。 | 未认证草稿仍是草稿。`wildfire-hard-16` 认证后耗时从 `105.7s` 降到 `10.5s`（`10×`）。 |

### 一条口径怎么沉淀下来

1. **冷启动发现。** 智能体先用 `rg` 检索 `ontology/` 和 `history/`，再用 `DESCRIBE` 或已有本体文件核对表结构，然后执行只读 SQL，必要时再跑 Python。历史 SQL 只用来理解关联和过滤，不会当作最终查询直接执行。
2. **写入草稿 YAML。** 一次核验通过的分析结束后，`write_file` 把精简文件写到 `ontology/drafts/`：表的 `grain` 与 `primary_key`、`relationships` 里的关联键、指标的 `population` / `filters`、`formula_hint`，以及记录注意事项的分类 `invariants`。不符合 `skills/progressive_ontology.md` 的草稿会被拦截。
3. **人工认证。** 在 Web 工作台一键把 `draft → certified`，文件迁入 `ontology/certified/`。后续轮次优先加载已认证定义。运行时写保护禁止 `write_file` 写入 `ontology/certified/`，也禁止覆盖 `status` 为 `reviewed` 或 `certified` 的 YAML。智能体可以读取并复用这些文件，但不能悄悄改写已认证的业务口径。

示例信贷表上，一次逾期率分析后落下的草稿：

```yaml
metric: overdue_rate
status: draft
entity: 贷款
tables: [loans, customers]
grain: loan
aggregability: non_additive
population: 所选分组下的全部贷款；分子为 贷款状态 = '逾期'
formula_hint: COUNT(*) FILTER (WHERE 贷款状态 = '逾期') * 1.0 / NULLIF(COUNT(*), 0)
invariants:
  - {type: domain, rule: 先按 客户编号 聚合 loans，再关联 customers}
```

---

## 架构

```mermaid
flowchart TB
  UI["Web 工作台 / CLI"] --> RT["runtime.DataAgent"]
  RT --> LOOP["kernel/loop"]
  LOOP <--> LLM["兼容 OpenAI 协议的 LLM"]
  LOOP --> TOOLS["5 个工具"]

  TOOLS --> SQL["run_sql"]
  SQL --> GUARD["sql_guard"]
  GUARD --> DUCK["DuckDB：CSV / Parquet / SQLite"]
  GUARD --> IMPALA["Impala JDBC / Kerberos"]

  TOOLS --> PY["run_python 沙箱"]
  TOOLS --> RG["rg"]
  RG --> HIST["history/"]
  TOOLS --> RF["read_file"]
  TOOLS --> WF["write_file"]

  RT --> JG["join_graph"]
  RT --> ONTO["本体草稿 → 认证"]
  RT --> SK["skills/"]
  WF --> ONTO
  RF --> ONTO
  RF --> SK
  RG --> ONTO
  RG --> SK
```

Web UI 与 CLI 都会构造 `DataAgent` 运行时。每一轮对话经过 `kernel/loop`：流式输出模型结果、执行工具调用，并支持中途纠偏。`run_sql` 只读，语句先经 `sql_guard` 校验，再交给 DuckDB 或 Impala。`run_python` 在离线沙箱中执行。`rg`、`read_file`、`write_file` 作用于 `history/`、`ontology/`、`skills/`、`outputs/` 等工作区文件。

运行时还会加载：

- **`join_graph`**：从历史 SQL、样例值重合和字典表挖掘关联边。
- **渐进式本体**：`ontology/drafts/` 中的草稿可认证到 `ontology/certified/`，认证定义优先。
- **`skills/`**：内置与用户安装的分析手册，可按需读取，也可用 `/技能名` 激活。

![DataAgent Architecture](docs/architecture.jpg)

---

## 功能

### 五个工具

| 工具 | 作用 |
|---|---|
| `run_sql` | 对 DuckDB 或 Impala 执行只读 SQL。结果会缓存；可选 `export_file` 将 CSV 或 Excel 写到 `outputs/`。 |
| `run_python` | 离线沙箱，内置 pandas、NumPy、SciPy、scikit-learn、matplotlib 与 Excel 辅助函数，支持带密码的工作簿。 |
| `rg` | 在 `ontology/`、`history/`、`skills/`、`outputs/` 中检索已有口径与历史查询。 |
| `read_file` | 在工作区沙箱内读取文件或列出目录。 |
| `write_file` | 写入本体草稿或分析产物，不会覆盖已认证本体。 |

### 内置技能

`dataagent init` 会把仓库中的 `skills/` 复制到项目目录：

| 技能 | 用途 |
|---|---|
| `vintage-cohort` | 静态池 Vintage / 同期群分析，处理右删失与核销口径。 |
| `scorecard-ml` | 二分类评分卡建模，含泄漏检查、OOT 切分、IV/WOE、AUC/KS/PSI。 |
| `strategy-swap-analysis` | 规则新增 / 替换评估，含 Swap-In / Swap-Out 分析。 |
| `root-cause-drilldown` | 指标异动下钻，先排除假异动，再做比率 / 结构拆解。 |
| `impala_dialect` | Impala / Hive 方言与大表查询规则。 |
| `init_setup` | 配置模式下的模型、数据源与 Kerberos 检查清单。 |
| `progressive_ontology` | 编写 `ontology/drafts/` 时使用的正式本体草稿规范。 |

在对话中输入 `/vintage-cohort`（或 `\vintage-cohort`）即可激活技能。Web UI 也可以列出、编辑、启用、停用和安装技能。

### Web 工作台

`dataagent web` 从 `src/dataagent/static/index.html` 提供本地界面：

- 拖拽上传数据文件（`.csv`、`.tsv`、`.xlsx`、`.xls`、`.parquet`、`.json`、`.jsonl`）、历史 SQL（`.sql`）和技能包（`.md`、`.zip`）。
- 通过粘贴（`Ctrl+V` / `Cmd+V`）、拖拽或附件按钮输入图片，每条消息最多 4 张。
- 通过 **中途纠偏** / `POST /api/chat/steer` 在不中断当前轮次的情况下补充口径。
- 后台运行可在刷新页面后继续。服务端把该轮对话放在独立任务中执行；浏览器通过 `GET /api/chat/events/{session_id}` 重新接入。只有点击 **停止** 才会取消运行。
- 本体草稿审阅与一键认证，以及模型和 Impala / Kerberos 配置向导。

DuckDB 会把 CSV、Parquet、SQLite 自动注册为表。Excel（含加密工作簿）通过 `run_python` 读取。

### 数据源

- 本地文件，经 DuckDB 查询。
- Impala / Hive JDBC，支持 Kerberos（`pip install -e ".[jdbc]"`，并准备厂商 JAR、`krb5.conf` 与 keytab）。

---

## 快速开始

### 方式一：发行包

前往 **[Releases · v0.3.5](https://github.com/charle94/dataagent/releases/tag/v0.3.5)** 下载：

- **macOS（`dataagent-macos.zip`）** — 解压后启动。
- **Windows 10 离线包（`dataagent-win10-portable.zip`）** — 断网便携包，内置 Python、Impala Kerberos / JDK 8 支持，以及机器学习与 Excel 组件。

### 方式二：从源码启动，使用仓库自带示例

仓库在 `examples/sample_data/` 提供信贷小样本（`customers.csv`、`loans.csv`、`loans.parquet`、`payments.sqlite`），并在 `examples/history_code/` 提供对应的模拟历史 SQL 与备注。

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .

# 默认会把示例数据复制到 data/sample/，历史文件复制到 history/
dataagent init --project .

export DEEPSEEK_API_KEY=your-key   # 也可在 Web UI 设置中填写
dataagent check-source --project .
dataagent web --project . --open
```

已核实的 `init` 行为：

- `dataagent init` 默认启用 `--with-sample`。它会创建 `data/`、`ontology/drafts/`、`ontology/certified/`、`history/`、`skills/`、`outputs/`、`drivers/`，把 `examples/sample_data/` 复制到 `data/sample/`，把 `examples/history_code/` 复制到 `history/`，复制内置技能，并写入 `dataagent.yaml`（`sources.paths = ["data/sample"]`）。
- `dataagent init --no-with-sample` 创建相同目录，但 `data/` 为空，数据源指向 `data/`。
- 示例初始化后执行 `dataagent check-source --project .`，会列出 `customers`、`loans`、`payments`。

如果跳过 `init`，直接在仓库根目录运行 `dataagent web --project .`，且没有配置 `dataagent.yaml` 数据源时，连接器仍会加载 `examples/sample_data/`。历史检索需要 `history/`，该目录由 `init` 从 `examples/history_code/` 填充。

随后可以提问，例如：

- 「按历史逾期率口径，统计各客户等级的当前不良率。」
- 先输入 `/vintage-cohort`，再要求基于示例贷款与还款数据生成 Vintage 逾期矩阵。

### 其他运行方式

```bash
# 终端多轮对话
dataagent chat --project .

# 单次提问
dataagent ask --project . "按状态汇总贷款余额并导出为 Excel"

# 模型与数据源配置向导
dataagent setup --project .
```

API Key 从环境变量（`DEEPSEEK_API_KEY`、`DATAAGENT_API_KEY`、`OPENAI_API_KEY`）或 `.dataagent/secrets.json` 读取。参见 [`.env.example`](.env.example)。DataAgent 读取进程环境变量，不会自动加载 `.env` 文件。

---

## 实测

我按最终分析结论计分。同一道题可以用纯 SQL、SQL 加 Python，或另一条关联路径做出来；要看的是数字，以及得出这个数字的逻辑。已公布实测使用 `deepseek-flash`（`reasoning_effort: max`），并打开 `enforce_schema_grounding=True`，覆盖全部 17 道本地可跑的 KramaBench `wildfire` 题：**15 / 17** 严格命中标签，**16 / 17（94.1%）** 按原始表核实正确。计分说明、两道别扭的题，以及接下来准备改的代码，见 [docs/evaluation.zh-CN.md](docs/evaluation.zh-CN.md)。pytest 为 **65 / 65**。

`wildfire-hard-16` 的纯 SQL 基线用了 `105.7s` 和 20 次 SQL，主要耗在反复扫表结构和试探关联。口径认证之后，同样的 `[6.326, 0.787]` 用 `10.5s`、`1` 次 SQL + `1` 次 Python 返回。

| 阶段 | 总耗时 | 工具调用 | SQL / Python | 结论（`[6.326, 0.787]`） |
|---|---:|---:|:---:|:---:|
| 初版基线（纯 SQL、无本体） | `105.7s` | — | 20 SQL | 精确命中 |
| 冷启动（+ Python 沙箱） | `43.7s` | 16 | 10 SQL / 5 Python | 精确命中 |
| **热启动（+ 已认证本体）** | **`10.5s`** | **4** | **1 SQL / 1 Python** | **精确命中** |

剩下的未命中是 `wildfire-hard-17`：NOAA 监测站点平均海拔，输出 `3,330.9`，基准 `4,830.9`。Agent 用了去重后的 RAWS 观测站表（`2,900` 站）。`wildfire-hard-18` 计入真实正确，并落在 15 / 17 严格命中之外：NOAA 字典将 `dom_strat_ind_75` 的 `0`/`1` 编码写反，Agent 依据原始字符串列给出真实关系。该题也是已公布最慢任务（`135.9s`）。

<details>
<summary><b>展开查看全部 17 道 KramaBench wildfire 实测明细</b></summary>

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
| `wildfire-hard-16` | Hard | 1–3 月地区 × 起火原因卡方检验 `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s`（热）/ `43.7s`（冷） | 通过 |
| `wildfire-hard-17` | Hard | NOAA 监测站点平均海拔 | `4,830.9` | `3,330.9` | `26.2s` | 未命中¹ |
| `wildfire-hard-18` | Hard | 扑救激进程度与结果关系 | 基准标签反转² | 数据真实关系 | `135.9s` | 数据核实² |
| `wildfire-hard-20` | Hard | 2008 年导致 90% 受威胁住宅的头部火灾占比 | `4.65%` | `4.65%` | `36.6s` | 通过 |

<sub>¹ `wildfire-hard-17`：按去重口径取用了 RAWS 观测站表均值（`3,330.9 ft`，2,900 站），与基准所选站点表不同。</sub><br/>
<sub>² `wildfire-hard-18`：NOAA 原始字典 `noaa_wildfires_variabledescrip.csv` 将 `dom_strat_ind_75` 的 `0`/`1` 编码写反（实际 `0` = `Full Suppression` 5,633 行，`1` = `Other` 900 行）；Agent 依据真实字符串列给出了正确结论。</sub>

</details>

---

## 项目结构

```text
dataagent/
├── src/dataagent/          # 运行时、kernel loop、工具、连接器、Web UI
│   ├── kernel/             # LLM 客户端、agent loop、会话日志
│   ├── tools/              # run_sql、run_python、rg、read_file、write_file
│   ├── data/               # DuckDB、Impala JDBC、SQL guard、join graph、Excel I/O
│   ├── ontology/           # 草稿 / 认证存储与索引
│   └── static/index.html   # 离线 Web 工作台
├── skills/                 # 内置 SKILL.md 技能包与手册
├── examples/
│   ├── sample_data/        # customers、loans、payments
│   └── history_code/       # 对应示例的模拟历史 SQL / 备注
├── tests/                  # pytest 测试
├── scripts/                # Windows 10 便携 / 离线包构建脚本
├── docs/                   # 架构图、评测说明、Web 演示与界面截图
│   ├── evaluation.md       # 计分说明、17 题结果、接下来要改的代码
│   ├── evaluation.zh-CN.md
│   └── assets/             # Web 工作台演示 GIF 与截图
├── pyproject.toml
├── CHANGELOG.md
└── .env.example
```

`dataagent init` 创建的项目还会包含 `data/`、`history/`、`ontology/`、`skills/`、`outputs/`、`drivers/` 和 `dataagent.yaml`。

---

## 设计取舍与后续计划

**当前设计中的取舍**

- 用五个通用工具，而不是庞大的专用工具目录。领域流程放在 `skills/` 与本体文件中。
- 用渐进式本体，而不是强制先完成语义建模。第一天即可提问；认证后的 YAML 作为长期记忆。
- 用本地文件和单进程 Web 服务，而不是数仓侧服务。断网安装更简单；并发以单进程内的会话为范围。
- 只读 SQL 加沙箱 Python。智能体可以建模和导出，但不能从 `run_python` 打开网络套接字或执行系统命令。
- 历史代码用于理解口径，不会当作最终查询直接执行。

**基于当前限制的后续计划**

接下来要改的事项写在 [docs/evaluation.zh-CN.md](docs/evaluation.zh-CN.md)：恢复 17 题评测脚本，把 `wildfire-hard-17` 的站点母体写进认证本体，并在 `wildfire-hard-18` 这类情况后用原始值计数核对字典表。每次发版时同步版本元数据、README 徽章与 release tag。若后续加入打包或 JDBC 冒烟测试，再扩展当前 pytest CI 矩阵。

---

## 开发

```bash
pip install -e ".[dev]"
python -m pytest -q
```

- **Impala Kerberos**：`pip install -e ".[jdbc]"`（或使用 Windows 10 离线便携包）。
- **构建 Windows 10 离线包**：`python3 scripts/build_win10_portable.py`
- **变更记录**：[CHANGELOG.md](CHANGELOG.md)

CI 会在 push 与 pull request 上，针对 Python 3.10、3.11、3.12 运行 `pytest`。

## 开源协议

[MIT](LICENSE)
