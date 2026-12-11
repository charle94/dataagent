# DataAgent

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Impala JDK 8](https://img.shields.io/badge/Impala%20JDBC-JDK%208%20%2F%20Kerberos-orange)](#windows-10-离线内网与-impala-kerberos-部署)
[![Tests](https://img.shields.io/badge/Tests-37%20Passed-brightgreen)](#开发与测试)

面向企业数仓（Impala Kerberos / DuckDB）与本地数据文件的 **5 工具 Data Agent**，融合 **渐进式业务本体沉淀**、**三源确定性 Join Graph**、**离线受限 Python 建模沙箱（`scikit-learn` / `scipy` / 加密 Excel）** 与 **纯离线 Web 工作台**。

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

### 系统技术架构

![DataAgent Architecture](docs/architecture.jpg)

---

## 核心特性

- **极简 5 工具架构**：`run_sql`、`run_python`、`rg`、`read_file`、`write_file`
  - **`run_sql`**：只读 SQL 安全护栏（AST 级拦截写操作与危险函数）、自动 `DESCRIBE` 缓存与样例探测（保留 Impala 字段 `comment`）、支持直接导出 `.xlsx` 与 `.csv`。
  - **`run_python`**：无密钥环境变量的离线受限子进程沙箱，内置 `scikit-learn`、`scipy`、`pandas`、`numpy`、`openpyxl`、`msoffcrypto-tool`、`matplotlib`，支持风控规则/机器学习建模、统计检验、绘图与多 Sheet 格式化 Excel 输出。
  - **带密码 Excel 读取**：通过 `msoffcrypto-tool` 在内存中解密 `.xlsx`/`.xlsm`（不向磁盘写明文临时文件），预置 `list_excel_sheets(path, password)` 与 `read_excel(path, password)`。
- **防幻觉与上下文治理**：
  - **先验结构门禁（Schema-First Gate）**：查询任意表前必须先查阅其 `ontology/` 定义或执行 `DESCRIBE`，杜绝凭空猜字段。
  - **压缩免疫 `<working_state>` + 无损折叠**：已探查表结构、数据集句柄与历史报错常驻系统状态；大查询结果自动落盘 `outputs/_cache/` 并折叠为紧凑引用，支持 `rg`/`read_file` 随时回查。
  - **三源确定性 Join Graph**：自动从 `history/` 历史 SQL（AST 抽取）、表样本池标准化重合（识别前导零差异）与同前缀字典表自动发现关联线索。
- **渐进式业务本体（Progressive Ontology）**：自动把验证过的表结构、口径与踩坑教训（`lessons`）沉淀到 `ontology/drafts/`，严格禁止覆盖已审阅的 `ontology/certified/`。
- **离线 Web 工作台**：单文件零 CDN 依赖，支持流式思考链、底部实时运行状态动画、工具执行轨迹、生成的 `.png` 图表内联预览、`.xlsx`/`.csv` 一键下载、可视化模型/输出目录配置与「配置向导」模式。

---

## 快速开始（macOS / Linux）

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：如需连接 Impala Kerberos（兼容 JDK 8）
pip install -e ".[jdbc]"

# 启动本地 Web 工作台（自动打开 http://127.0.0.1:8765）
dataagent web --project . --open
```

启动后点击页面右上角「设置」，填入兼容 OpenAI / DeepSeek 协议的 `base_url` 与 `API Key`（仅保存在本地 `.dataagent/secrets.json`，不会写入 `dataagent.yaml`），将本地 CSV / Excel（含加密 Excel）放入 `data/`、历史 SQL 放入 `history/` 即可使用。

---

## Windows 10 离线内网与 Impala Kerberos 部署

内置零安装离线便携包构建脚本（内嵌 Python 3.11.9 + `JPype1 1.5.2` JDK 8 字节码 `major=52` + `JayDeBeApi` + 全套 `sklearn` / `openpyxl` / `msoffcrypto` 二进制轮子）：

```bash
python3 scripts/build_win10_portable.py
```

生成的 `dist/dataagent-win10-portable.zip` 拷贝到离线 Windows 10 机器解压即可双击运行，支持在 Web 顶部切换到「配置向导」模式自动扫描 `drivers/` 下的 `ImpalaJDBC42.jar`、`krb5.conf` 与 `.keytab` 并生成配置。

---

## 评测表现（KramaBench `wildfire`）

在 `deepseek-flash`（`reasoning_effort: max`）下实测 KramaBench `wildfire` 全部 17 道本地可跑纯表题：
- **基准严格命中**：15 / 17（Hard 题 10 / 11）
- **实际数据正确率**：**16 / 17（94.1%）**（其中 `wildfire-hard-18` 实测发现 NOAA 原始数据字典将 `dom_strat_ind_75` 的 0/1 编码写反，Agent 依据真实字符串列给出了正确结论）
- **引入 `run_python` 对比（`wildfire-hard-16` 卡方检验）**：总耗时 `105.7s → 59.3s`（**-43.9%**），SQL 次数 `20 → 11`（**-45.0%**），零报错精确通过 `[6.3260, 0.7872]`。

---

## 项目结构

```text
dataagent/
├── docs/
│   └── architecture.jpg          # 系统架构图
├── src/dataagent/
│   ├── kernel/                   # 多轮 AgentLoop、流式 LLM 适配、无损折叠 SessionLog
│   ├── data/                     # DuckDB / Impala Kerberos 连接器、SQL 护栏、Join Graph、加密 Excel I/O
│   ├── tools/                    # 5 原子工具（run_sql, run_python, rg, read_file, write_file）与沙箱
│   ├── prompts/                  # 动态工作区与能力系统提示词
│   ├── static/index.html         # 纯离线 Web 工作台前端
│   ├── runtime.py                # 门控 Hooks 与 <working_state> 编排
│   ├── setup_mode.py             # Impala / Kerberos 对话式配置向导
│   ├── web.py                    # Starlette + Uvicorn 服务
│   └── cli.py                    # CLI 入口（web / chat / ask / setup / init）
├── skills/                       # Impala 方言规范与渐进本体沉淀手册
├── scripts/                      # Windows 10 离线便携包构建脚本
└── tests/                        # 37 项单元测试（门控、Join Graph、Python 沙箱、加密 Excel、Web API）
```

---

## 开发与测试

```bash
pip install -e ".[dev]"
pytest -v
```
