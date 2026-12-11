# pi-data-agent / dataagent

自研 Data Agent（Python 第一版）：从 CSV / Parquet / SQLite（DuckDB）以及 JDBC（Impala）抽取目录与 profiling，规则 + 可选 LLM 起草业务本体，再通过 [pi-agent-core](https://pypi.org/project/pi-agent-core/) 注册只读查询工具做自然语言问答。

**不是** NVIDIA Auto Ontology 的 fork 或封装；只借鉴其「profiling → 推断 → 数据验证 join → 本体辅助 text-to-SQL」思路。

## 功能

- 数据目录抽取与列 profiling（行数、空值率、distinct、样本、范围）
- 自动本体草稿：概念 / 同义词 / 列映射 / 关系（join 数据验证）/ 指标；无模型时也能用规则生成
- 本体检索（中文友好：名称 / 同义词 / 子串）
- Agent 工具：`get_schema`、`profile_column`、`search_ontology`、`find_join_path`、`run_sql`（只读防护）、`submit_answer`
- CLI：`init` / `check-source` / `infer` / `review` / `search` / `ask` / `chat` / `demo`
- 模型：OpenAI 兼容接口（`base_url` + `api_key` 环境变量 + `model`）；内置 mock LLM 可离线演示

## 快速开始（开发机）

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -e ".[dev]"
pi-data-agent demo
```

或手动：

```bash
pi-data-agent init --project ./myproj
pi-data-agent check-source --project ./myproj
pi-data-agent infer --project ./myproj --mock-llm
pi-data-agent search --project ./myproj 贷款
pi-data-agent ask --project ./myproj --mock "各贷款状态的笔数和总金额是多少？"
```

## 配置

项目根目录 `pi-data-agent.yaml` 示例：

```yaml
project_dir: .
ontology_path: ontology/ontology.yaml
catalog_path: ontology/catalog.json
model:
  base_url: http://127.0.0.1:8000/v1
  api_key_env: OPENAI_API_KEY
  model: local-model
  temperature: 0.1
sources:
  - type: files
    paths: [data/sample]
  # Impala 示例（驱动 JAR 需自行放置，不随仓库分发）：
  # - type: impala
  #   jdbc_url: jdbc:impala://host:21050/default
  #   driver_class: com.cloudera.impala.jdbc.Driver
  #   driver_jar: drivers/ImpalaJDBC42.jar
  #   user: your_user
  #   password_env: IMPALA_PASSWORD
limits:
  max_sql_rows: 100
  sql_timeout_seconds: 30
java_home: null  # 可选，指向本机或随离线包附带的 JRE
```

密钥只通过环境变量提供：`OPENAI_API_KEY` / `PI_DATA_AGENT_API_KEY`、`IMPALA_PASSWORD`。不要把密钥写进配置或代码。

## Impala JDBC

1. 从厂商获取 Impala JDBC 驱动（可能有许可限制，**本仓库不收录 jar**）
2. 放到项目 `drivers/` 目录，并在配置里写 `driver_jar`
3. 安装 JDBC 可选依赖：`pip install ".[jdbc]"`（JPype1 + JayDeBeApi）
4. 需要可用的 JRE/JDK；离线包会尽量附带 Windows x64 JRE，内网也可自备并设置 `java_home`

## SQL 只读防护

`run_sql` 使用 sqlglot 校验：仅允许 SELECT/WITH；拒绝写入/DDL；拒绝危险函数（如 COPY、read_csv 读任意路径等）；限制返回行数。DuckDB 侧在加载文件后关闭 `enable_external_access`。

## 与 pi-agent-core 的关系

使用 PyPI 上的 `pi-agent-core`（Huvinesh Rajendran 维护的 Python 移植，API 对齐 Mario Zechner 的 pi-agent-core 设计：`Agent` / `AgentTool` / `StreamFn`）。本项目自带 OpenAI 兼容 `StreamFn` 与 mock 实现。

## 许可

MIT（第三方依赖各从其许可；Impala JDBC 驱动由用户自行合规获取）


## Web 界面

启动（默认监听 `0.0.0.0:8765`）：

```bash
# Linux / macOS
./start-web.sh

# Windows
start-web.bat

# 或
pi-data-agent web --host 0.0.0.0 --port 8765
```

浏览器打开 `http://<主机>:8765/`。需要环境变量 `DEEPSEEK_API_KEY`。页面不会展示 API key。

## 渐进式本体推断与历史口径检索

本地历史查询代码（examples/history_code，模拟样例）只作为大模型理解业务口径的参考，**不用于拼接 SQL**。

提问时流程：本地检索历史代码与已有口径 → 判断涉及表 → 只对尚未推断的表做增量推断 → 合并进本体（不覆盖 reviewed/certified）。

本地检索算法（无大模型）：literal / bm25 / tfidf / rrf（默认）。对比结果见 eval-artifacts/history-retrieval-compare.json。

检索按字段加权：代码正文（含注释与口径说明）权重 1.0，抽取的表名 0.4，文件名 0.3（BM25F 式与字段加权 TF-IDF）；rrf 融合权重 literal 1 / bm25 1 / tfidf 2；同一文件最多返回 2 个片段。命中后交给大模型的是片段全文（保留换行，单个片段上限 6000 字符），`snippet` 仅作 240 字符预览，网页可展开全文。历史口径由大模型从片段全文归纳为 draft 并记录来源文件；无大模型时按「口径说明/定义」行和 SQL 中文别名做规则抽取，不依赖固定指标词表。

评测集：原 6 条查询 + 新增 14 条（只在正文出现答案、文件名有误导、换说法、多语句文件中的某一段）。新增历史文件均标注【模拟样例】。改动前结果见 eval-artifacts/history-retrieval-compare.before-expanded.json。

```bash
pi-data-agent history-search --history-dir examples/history_code --compare "逾期率怎么算？"
pi-data-agent progressive-infer --history-dir examples/history_code --use-llm "逾期率怎么算？"
pi-data-agent retrieval-eval
```

网页提问会自动渐进推断，回答下方展示命中的历史片段、候选表与新推断表。

## 问答 Agent 的 rg 与文件工具

- `rg`：只读搜索**历史查询代码目录**（配置了该目录且目录存在时才注册）。参数：`pattern`、`regex`（默认字面匹配）、`glob`、`path`（目录内的子目录或文件）、`context_lines`（默认 3，最多 10）、`max_matches`（默认 20，最多 50）、`ignore_case`。返回相对路径、行号和上下文；单次输出上限约 12000 字符；每题最多调用 8 次。拒绝 `..` 越界、目录外的绝对路径、指向目录外的符号链接，只搜索历史代码后缀的文件（.sql/.py/.ipynb/.txt/.md/.hql/.hive）。系统提示告诉模型：首轮本地检索给出的历史参考不够或口径对不上时再用 rg 补查，历史代码只用于理解口径。
- 离线：默认使用纯 Python 实现，不依赖 rg 可执行文件；设置 `PI_DATA_AGENT_RG_ENGINE=auto`（或 `rg`）且 PATH 中有 rg 时，用 rg 查找匹配行号，文件枚举、范围限制、上下文和输出格式仍由 Python 完成，结果一致。Windows 10 离线包无需附带 rg.exe。
- 渐进推断中归纳历史口径的 LLM 调用是单轮 (system, user) 文本接口，不支持工具调用，因此那里仍传入检索命中的片段全文。
- `read_file`：只能读历史代码目录和当前会话/项目工作目录中的文本文件（.sql/.py/.txt/.md/.hql/.hive/.yaml/.yml/.json/.csv）；支持 `offset`/`limit` 按行分段，单次返回上限约 20000 字符；拒绝二进制、.env 和密钥类文件，并对 api_key 之类的值打码。历史代码文件可用 `history:相对路径`。
- `list_dir`：列出上述两个可读目录中的文件。
- `write_file`：只能在 `<会话或项目目录>/outputs/` 内新建或覆盖文件（.txt/.md/.csv/.json/.sql/.yaml/.yml），内容上限 200000 字符，返回写入路径。不能写数据源、上传文件、历史代码、本体/目录文件、配置和程序代码；拒绝越界与符号链接逃逸。
- 没有提供终端、shell 或 PowerShell 工具。
