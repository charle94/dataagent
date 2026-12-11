# DataAgent

[English](README.md) | **简体中文**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release v0.3.0](https://img.shields.io/badge/Release-v0.3.0-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.0)
[![Impala JDK 8](https://img.shields.io/badge/Impala%20JDBC-JDK%208%20%2F%20Kerberos-orange)](#windows-10-离线内网与-impala-kerberos-部署)
[![Tests](https://img.shields.io/badge/Tests-43%20Passed-brightgreen)](#评测与测试表现)

> **Every Query Builds Your Moat. 每一次查询，都在沉淀企业专属语义护城河。**  
> **Day 1 即插即用**的企业级 Data Agent——零前置语义建模、零 Postgres/向量库运维、零云端依赖。

- **`94.1%` 真实数据正确率**：KramaBench `wildfire` 17 道跨表复杂实测题通过 `16 / 17`（其中实测抓出了 NOAA 官方数据字典 `0/1` 编码写反的原始数据缺陷）。
- **`10×` 重复查询提速**：认证本体热启动耗时从 `105.7s` 压至 **`10.5s`**（仅 `1` 次 SQL + `1` 次 Python，**`0` 门禁拦截**），每一次高质量查询都在持续复利。
- **`60 秒` 离线落地**：支持 macOS、Linux 及完全断网的 Windows 10 x64 内网（原生兼容 Impala Kerberos + JDK 8 `major=52`、`scikit-learn` / `scipy` 沙箱建模、加密 Excel 内存解密）。

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## 60 秒快速上手

### 方式一：下载开箱即用发行包（零环境配置）

直接前往 **[Releases · v0.3.0](https://github.com/charle94/dataagent/releases/tag/v0.3.0)** 下载：
- **macOS**：`dataagent-macos.zip` —— 解压双击 `.command` 即可启动 Web 工作台。
- **Windows 10 x64（100% 离线内网便携版）**：`dataagent-win10-portable.zip` —— 内嵌 Python 3.11.9 + JDK 8 兼容 `JPype1 1.5.2`（`major=52`）+ `JayDeBeApi` + 全套 `scikit-learn` / `scipy` / `openpyxl` / `msoffcrypto` 轮子，解压即用。

### 方式二：源码启动（macOS / Linux）

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .
# 可选：连接 Impala Kerberos（兼容 JDK 8）
pip install -e ".[jdbc]"

# 启动纯离线 Web 工作台（自动打开 http://127.0.0.1:8765）
dataagent web --project . --open
```

将 CSV / Parquet / Excel（含带密码加密 Excel）放入 `data/`、历史 SQL 放入 `history/`，在页面右上角「设置」填入任意兼容 OpenAI / DeepSeek 协议的 `base_url` 与 `API Key`（仅保存在本地 `.dataagent/secrets.json`，绝不写入 `dataagent.yaml`），即可立即提问。

---

## 为什么选择 DataAgent

绝大多数 Text-to-SQL / 企业 BI Agent 落不了地，本质卡在三件事：
1. **漫长的前置建模税**：传统语义层要求先花半年手工建完 YAML/DBT，第一天根本问不出数。
2. **永远失忆的重复踩坑**：无状态 Agent 每次都在重复试错脏值、断联字段和业务口径，越问越慢、越问越贵。
3. **扛不住真实内网环境**：一进企业内网遇到 Kerberos、JDK 8、加密 Excel 和断网环境直接瘫痪。

DataAgent 用 **极简 5 工具内核（`run_sql`、`run_python`、`rg`、`read_file`、`write_file`）+ 文件优先的渐进式本体引擎** 从根上破局——无需 Postgres、无需向量数据库集群、无需微服务编排，一套纯 Git 可版本化的轻量架构直接打穿生产环境。

![DataAgent Technical Architecture](docs/architecture.jpg)

---

## 评测与测试表现

### 1. 渐进本体飞轮提速实测（`wildfire-hard-16`，卡方独立性检验）

| 阶段 / 配置 | 总耗时 | 总工具调用 | `run_sql` | `run_python` | 门禁拦截 | 精确命中（`[6.326, 0.787]`） |
|---|---:|---:|---:|---:|---:|:---:|
| 初版基线（纯 SQL、无本体） | `105.7s` | — | 20 | 0 | — | 通过 |
| + 受限 `run_python`（冷启动） | `43.7s` | 16 | 10 | 5 | 1 | 通过 |
| **+ 已认证本体（热启动）** | **`10.5s`** | **4** | **1** | **1** | **0** | **通过** |

指标在 Web UI 中一键从 `drafts/` 认证至 `certified/` 后，运行时自动将 `[CERTIFIED]` 口径、避坑经验与 `_cache` 物理列签名投影进 `<working_state>`，首步零试错直出结果，端到端提速 **10×**。

### 2. KramaBench `wildfire` 完整 17 题实测明细

基于 `deepseek-flash`（`reasoning_effort: max`，开启 `enforce_schema_grounding=True`）全量实测 17 道本地可跑纯表题：
- **基准严格命中**：**`15 / 17`**（Easy `5 / 5`，Hard `10 / 12`）
- **真实数据正确率**：**`16 / 17`（94.1%）**（详见下方 `wildfire-hard-18` 说明）

| 题目 ID | 难度 | 分析任务概述 | 基准答案 | DataAgent 实测输出 | 耗时 | 结果 |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | 2000 年以来连续 3 个月过火面积峰值 | `7,805,421` | `7,805,421` | `16.3s` | 通过 |
| `wildfire-easy-8` | Easy | 导致过火面积最大的首要起火原因 | `Lightning` | `Lightning` | `21.6s` | 通过 |
| `wildfire-easy-9` | Easy | 低湿度（`<30%`）火灾与整体平均死亡人数差值 | `-0.0059` | `-0.0053` | `14.9s` | 通过 |
| `wildfire-easy-13` | Easy | 直升机调度请求最高的 NICC 地理大区 | `Great Basin Area` | `Great Basin Area` | `4.6s` | 通过 |
| `wildfire-easy-15` | Easy | 7 月火灾规模与区域风速中位数是否显著相关 | `No` | `No` | `20.4s` | 通过 |
| `wildfire-hard-4` | Hard | 人为火灾单位过火面积最高扑救成本 | `$2,065.1` | `$2,065.1` | `41.6s` | 通过 |
| `wildfire-hard-5` | Hard | NOAA 与 NIFC 历年火灾起数年均差值（2000–2024） | `-1,039` | `-1,039` | `75.3s` | 通过 |
| `wildfire-hard-6` | Hard | 年度起数差值与过火面积差值的 Pearson *r* | `0.519` | `0.519` | `38.8s` | 通过 |
| `wildfire-hard-7` | Hard | 跨表关联定位峰值区域与年份 | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | 通过 |
| `wildfire-hard-10` | Hard | 高发山火州的主导政治倾向归属 | `Republican` | `Republican` | `4.3s` | 通过 |
| `wildfire-hard-11` | Hard | 人均野火影响最大的州 | `Wyoming` | `Wyoming` | `8.2s` | 通过 |
| `wildfire-hard-12` | Hard | 跨表统计假设检验判断 | `No` | `No` | `6.5s` | 通过 |
| `wildfire-hard-14` | Hard | EPA 不安全空气天数占比与山火相关性（`n=50` 州） | `0.65` | `0.64` | `45.7s` | 通过 |
| `wildfire-hard-16` | Hard | 1–3 月地区 × 起火原因卡方检验 `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s`（热）/ `43.7s`（冷） | 通过 |
| `wildfire-hard-17` | Hard | NOAA 监测站点平均海拔 | `4,830.9` | `3,330.9` | `26.2s` | 未命中¹ |
| `wildfire-hard-18` | Hard | 扑救激进程度与持续时间及受威胁建筑关系 | 基准标签反转² | 数据真实关系 | `135.9s` | 数据核实² |
| `wildfire-hard-20` | Hard | 2008 年导致 90% 受威胁住宅的头部火灾占比 | `4.65%` | `4.65%` | `36.6s` | 通过 |

<sub>¹ `wildfire-hard-17`：Agent 按去重口径取用了 RAWS 气象观测站表均值（`3,330.9 ft`，2,900 个站点），与基准所选站点表存在口径差异。</sub><br/>
<sub>² `wildfire-hard-18`：实测发现 NOAA 原始数据字典 `noaa_wildfires_variabledescrip.csv` 将 `dom_strat_ind_75` 的 `0`/`1` 编码写反（实际 `0` = `Full Suppression` 共 5,633 行，`1` = `Other` 共 900 行）；Agent 依据真实字符串列 `dominant_strategy_75_s` 给出了符合原始数据的正确结论。</sub>

### 3. 工程自动化测试矩阵（`43 / 43 全部通过`，耗时 `6.42s`）

| 测试模块 | 用例数 | 核心验证能力 |
|---|---:|---|
| `tests/test_ontology_engine.py` | 5 | Merge-on-Write 单调合并、`formula_hint` SQL 校验、`certified > draft` 优先级、Schema Drift、已认证表零拦截自动落地、Web 保存与认证 API |
| `tests/test_pi_agent_core_e2e.py` | 9 | 多轮 `AgentLoop`、先验结构门禁、本体写前验真、DeepSeek 思考链回传、无损折叠、本体写入独立预算 |
| `tests/test_sql_guard.py` | 6 | AST 只读 SQL 拦截、CTE 表名剥离、字符串字面量防误杀、方言自适应 `LIMIT` 包装 |
| `tests/test_connectors.py` | 5 | DuckDB 本地文件隔离与超时中断、Impala Kerberos JAAS/JVM 参数生成与缺失文件拦截、非 UTF-8/TSV 兼容 |
| `tests/test_tools_and_sandbox.py` | 5 | 5 工具注册与开关、`rg`/`read_file` 越界防护、`ontology/certified/` 不可覆写保护、宽表 `DESCRIBE` 不截断 |
| `tests/test_python_excel.py` | 5 | 加密 Excel 内存解密、AST 沙箱安全护栏与无密钥环境、`sklearn` 建模 + `.xlsx` 导出、统一 `outputs/` 路径坐标系 |
| `tests/test_join_graph.py` | 4 | 历史 SQL AST 关联抽取、Impala 字段 `comment` 保留、前导零样本重合识别、`<working_state>` 投影 |
| `tests/test_web.py` | 2 | Starlette SSE 流式响应、会话持久化、本体查询接口、配置向导 `apply_config` 与本地密钥隔离 |
| `tests/test_setup_mode.py` | 2 | `drivers/` 驱动与 Kerberos 文件扫描、配置生成校验、`/v1/models` 接口探测与回退 |

---

## 核心架构亮点

- **渐进式业务本体引擎（`src/dataagent/ontology/`）**
  - **三级信任状态机**：`_cache/`（L0 物理画像）→ `drafts/`（L1 自动沉淀草稿）→ `certified/`（L2 人工认证黄金口径，禁止 Agent 覆写）。
  - **Merge-on-Write 单调合并**：写入 `ontology/drafts/*.yaml` 自动保留已有 `lessons`、`synonyms`、`relationships` 与 `columns`，并对 `formula_hint` 执行只读 SQL 校验。
  - **优先级仲裁、自动落地与漂移告警**：`OntologyIndex` 严格执行 `certified > draft` 优先级；命中已认证本体且缓存有效时自动落地（零门禁拦截），物理列变更时自动触发 `[Schema Drift]` 告警。
  - **Web 在线一键治理**：侧边栏实时展示已认证表覆盖率，弹窗支持在线编辑 YAML 与一键「✅ 认证为正式本体」（自动写入 `certified_at` 与 16 位 `schema_fingerprint`）。
- **极简 5 工具内核**
  - **`run_sql`**：AST 只读安全护栏、O(1) 缓存 `DESCRIBE`（保留 Impala 字段 `comment`）、支持直接导出 `.xlsx` / `.csv`。
  - **`run_python`**：无密钥环境变量的离线沙箱，统一 `outputs/` 路径坐标系，内置 `scikit-learn` / `scipy` / `pandas` / `numpy` / `openpyxl` / `msoffcrypto-tool` / `matplotlib`，支持内存解密带密码 Excel 与多 Sheet 格式化导出。
  - **`rg` / `read_file` / `write_file`**：受控检索 `history/` 历史 SQL、本体 YAML 与操作手册，严防覆盖已认证本体。
- **确定性防幻觉与离线工作台**
  - **三源 Join Graph**（历史 SQL AST + 前导零样本重合 + 同前缀字典表）、**压缩免疫 `<working_state>`**，以及 **单文件零 CDN 的离线 Web 工作台**（流式思考链、内联 PNG 图表卡片、对话式 Impala/Kerberos 配置向导）。

---

## Windows 10 离线内网与 Impala Kerberos 部署

任意机器一行命令构建自包含 Windows 10 x64 离线便携包：

```bash
python3 scripts/build_win10_portable.py
```

将生成的 `dist/dataagent-win10-portable.zip` 拷贝至断网 Windows 10 机器解压双击运行；在顶部切换到「配置向导」模式，即可自动扫描 `drivers/` 下的 `ImpalaJDBC42.jar`、`krb5.conf` 与 `.keytab` 并生成校验后的 `dataagent.yaml`。

---

## 项目结构

```text
dataagent/
├── docs/
│   ├── value-proposition.jpg     # 商业价值与渐进本体飞轮图
│   └── architecture.jpg          # 系统架构图
├── src/dataagent/
│   ├── kernel/                   # 多轮 AgentLoop、流式 LLM 适配、无损折叠 SessionLog
│   ├── ontology/                 # OntologyStore（增量合并/认证）、OntologyIndex、漂移检测与上下文投影
│   ├── data/                     # DuckDB / Impala Kerberos 连接器、SQL 护栏、Join Graph、加密 Excel I/O
│   ├── tools/                    # 5 原子工具（run_sql, run_python, rg, read_file, write_file）与沙箱
│   ├── prompts/                  # 动态工作区与能力系统提示词
│   ├── static/index.html         # 纯离线 Web 工作台前端（含在线 YAML 编辑与一键认证）
│   ├── runtime.py                # 门控 Hooks 与 <working_state> 编排
│   ├── setup_mode.py             # Impala / Kerberos 对话式配置向导
│   ├── web.py                    # Starlette + Uvicorn 服务与本体治理 API
│   └── cli.py                    # CLI 入口（web / chat / ask / setup / init）
├── skills/                       # Impala 方言规范与渐进本体沉淀手册
├── scripts/                      # Windows 10 离线便携包构建脚本
└── tests/                        # 43 项单元与端到端测试
```

---

## 开发与测试

```bash
pip install -e ".[dev]"
PYTHONPATH=src pytest -v
```

## 开源协议

[MIT](LICENSE)
