# DataAgent

**English** | [简体中文](README.zh-CN.md)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Release v0.3.5](https://img.shields.io/badge/Release-v0.3.5-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.5)
[![CI](https://github.com/charle94/dataagent/actions/workflows/ci.yml/badge.svg)](https://github.com/charle94/dataagent/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/Tests-65%20Passed-brightgreen)](#development)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Build your semantic layer as a byproduct of answering real questions — not as a 3-month upfront modeling project.**

DataAgent is a local data-analysis agent for warehouse and file-based datasets. Day 1 it queries raw tables and legacy SQL with five tools — `run_sql`, `run_python`, `rg`, `read_file`, and `write_file`. Verified table grain, join keys, filters, and metric formulas land as draft YAML that a human can certify.

- **`94.1%` accuracy** on KramaBench `wildfire`: **16 / 17** multi-table tasks, including a NOAA data-dictionary coding error the agent caught from the raw data.
- **`10×` faster repeat analysis** on `wildfire-hard-16`: **105.7s → 10.5s** after the verified result was promoted to certified ontology (`1` SQL + `1` Python call).
- **`60-second` offline setup** on macOS, Linux, or air-gapped Windows 10. No Postgres, vector database, or cloud control plane.

![DataAgent Web workbench demo: English delinquency-rate query, SQL and Python execution, two-panel chart with English labels, ontology draft, and certified metric](docs/assets/web-demo-en.gif)

*Web workbench demo: an English delinquency-rate question runs SQL and Python, returns result tables and a two-panel chart with English labels, drafts ontology, and shows the certified overdue-rate metric.*

<details>
<summary><b>More screenshots</b></summary>

![Result tables and two-panel delinquency-rate chart by customer risk tier and loan product](docs/assets/result-chart-en.png)

*Result tables and two-panel comparison of delinquency rate by loan product and customer risk tier.*

![Progressive ontology dialog showing the certified overdue-rate metric YAML after one-click certification](docs/assets/ontology-certified.png)

*Progressive ontology dialog after one-click certification of the overdue-rate metric.*

</details>

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## Progressive Ontology Discovery

Plain Text-to-SQL starts fast and then re-guesses schema and joins on every question. An upfront semantic layer (dbt MetricFlow, LookML, Palantir-style ontology) is consistent after months of manual modeling, and it goes stale when business logic changes. DataAgent takes a third path: answer question #1 on the raw tables, then grow the semantic layer from those runs.

| Approach | First question | Repeat questions | Failure mode |
|---|---|---|---|
| Plain Text-to-SQL | Fast. The model writes SQL against the live schema. | Re-guesses tables, joins, and filters every time. | Metric drift; slow repeated exploration. |
| Upfront semantic layer / ontology (dbt MetricFlow, LookML, Palantir-style) | Blocked until months of manual modeling land. | Consistent once the model exists. | Question #1 waits on the modeling project; definitions go stale when logic changes. |
| **DataAgent Progressive Ontology Discovery** | Day-1 usable on raw tables + legacy SQL. Draft YAML is captured from real runs. | Human certifies `draft → certified`. Later queries load certified definitions first. | Uncertified drafts stay drafts. On `wildfire-hard-16`, certification cut latency from `105.7s` to `10.5s` (`10×`). |

### How a definition is captured

1. **Cold-start discovery.** The agent `rg`s `ontology/` and `history/`, inspects schema with `DESCRIBE` or an existing ontology file, then runs read-only SQL and, when needed, Python. History SQL is reference material for joins and filters; it is not executed as the answer query.
2. **Draft YAML.** After a verified run, `write_file` stores a compact file under `ontology/drafts/`: table `grain` and `primary_key`, join keys in `relationships`, metric `population` / `filters`, `formula_hint`, and typed `invariants` for caveats. Drafts that fail `skills/progressive_ontology.md` are rejected.
3. **Human certification.** One click in the Web workbench promotes `draft → certified` into `ontology/certified/`. Later turns load certified definitions first. Runtime write protection blocks `write_file` from writing `ontology/certified/` and from overwriting any YAML whose `status` is `reviewed` or `certified`. The agent can read and reuse those files; it cannot silently rewrite a certified business definition.

A draft captured from the sample credit tables after an overdue-rate run:

```yaml
metric: overdue_rate
status: draft
entity: 贷款
tables: [loans, customers]
grain: loan
aggregability: non_additive
population: all loans in the selected group; numerator is 贷款状态 = '逾期'
formula_hint: COUNT(*) FILTER (WHERE 贷款状态 = '逾期') * 1.0 / NULLIF(COUNT(*), 0)
invariants:
  - {type: domain, rule: join customers only after aggregating loans by 客户编号}
```

---

## Architecture

```mermaid
flowchart TB
  UI["Web workbench / CLI"] --> RT["runtime.DataAgent"]
  RT --> LOOP["kernel/loop"]
  LOOP <--> LLM["OpenAI-compatible LLM"]
  LOOP --> TOOLS["5 tools"]

  TOOLS --> SQL["run_sql"]
  SQL --> GUARD["sql_guard"]
  GUARD --> DUCK["DuckDB: CSV / Parquet / SQLite"]
  GUARD --> IMPALA["Impala JDBC / Kerberos"]

  TOOLS --> PY["run_python sandbox"]
  TOOLS --> RG["rg"]
  RG --> HIST["history/"]
  TOOLS --> RF["read_file"]
  TOOLS --> WF["write_file"]

  RT --> JG["join_graph"]
  RT --> ONTO["ontology drafts → certified"]
  RT --> SK["skills/"]
  WF --> ONTO
  RF --> ONTO
  RF --> SK
  RG --> ONTO
  RG --> SK
```

The Web UI and CLI both construct a `DataAgent` runtime. Each turn runs through `kernel/loop`, which streams model output, executes tool calls, and can accept a mid-run steer. `run_sql` is read-only: `sql_guard` validates the statement before DuckDB or Impala executes it. `run_python` runs in an offline sandbox. `rg`, `read_file`, and `write_file` operate on workspace files such as `history/`, `ontology/`, `skills/`, and `outputs/`.

Alongside the tools, the runtime loads:

- **`join_graph`**: join edges mined from history SQL, sample-value overlap, and dictionary tables.
- **Progressive ontology**: drafts in `ontology/drafts/` can be certified into `ontology/certified/`. Certified definitions take precedence.
- **`skills/`**: built-in and user-installed SOP manuals loaded on demand or via `/skill-name`.

![DataAgent Architecture](docs/architecture.jpg)

---

## Features

### Five tools

| Tool | Role |
|---|---|
| `run_sql` | Read-only SQL against DuckDB or Impala. Results are cached; optional `export_file` writes CSV or Excel to `outputs/`. |
| `run_python` | Offline sandbox with pandas, NumPy, SciPy, scikit-learn, matplotlib, and Excel helpers, including password-protected workbooks. |
| `rg` | Search `ontology/`, `history/`, `skills/`, and `outputs/` for existing metric definitions and prior queries. |
| `read_file` | Read a file or list a directory inside the workspace sandbox. |
| `write_file` | Write ontology drafts or analysis artifacts. Certified ontology is not overwritten. |

### Built-in skills

`dataagent init` copies the repository `skills/` directory into the project:

| Skill | Purpose |
|---|---|
| `vintage-cohort` | Static-pool vintage / cohort analysis with right-censoring and charge-off handling. |
| `scorecard-ml` | Binary scorecard modeling with leakage checks, OOT split, IV/WOE, AUC/KS/PSI. |
| `strategy-swap-analysis` | Rule add/replace evaluation with Swap-In / Swap-Out analysis. |
| `root-cause-drilldown` | Metric-move drilldown with false-alarm checks and rate/mix decomposition. |
| `impala_dialect` | Impala / Hive dialect and large-table query rules. |
| `init_setup` | Setup-mode checklist for model, data source, and Kerberos files. |
| `progressive_ontology` | Formal ontology draft specification used when writing `ontology/drafts/`. |

Activate a skill in chat with `/vintage-cohort` (or `\vintage-cohort`). The Web UI can also list, edit, enable, disable, and install skills.

### Web workbench

`dataagent web` serves a local UI from `src/dataagent/static/index.html`:

- Drag-and-drop upload of data files (`.csv`, `.tsv`, `.xlsx`, `.xls`, `.parquet`, `.json`, `.jsonl`), history SQL (`.sql`), and skill packages (`.md`, `.zip`).
- Image input by paste (`Ctrl+V` / `Cmd+V`), drag-and-drop, or the attach button, up to 4 images per message.
- Mid-run correction via **中途纠偏** / `POST /api/chat/steer` without aborting the current turn.
- Background runs that survive a page refresh. The server keeps the turn in an independent task; the browser reattaches through `GET /api/chat/events/{session_id}`. **Stop** is the action that cancels the run.
- Ontology draft review and one-click certification, plus a setup wizard for model and Impala / Kerberos configuration.

DuckDB auto-registers CSV, Parquet, and SQLite files as tables. Excel workbooks, including password-protected files, are read through `run_python`.

### Data sources

- Local files through DuckDB.
- Impala / Hive over JDBC, including Kerberos (`pip install -e ".[jdbc]"` plus vendor JAR, `krb5.conf`, and keytab).

---

## Quick Start

### Option 1: Release bundles

Download from **[Releases · v0.3.5](https://github.com/charle94/dataagent/releases/tag/v0.3.5)**:

- **macOS (`dataagent-macos.zip`)** — unzip and launch.
- **Windows 10 offline (`dataagent-win10-portable.zip`)** — air-gapped portable bundle with embedded Python, Impala Kerberos / JDK 8 support, and the ML / Excel stack.

### Option 2: From source, using the included examples

The repository ships a small credit sample in `examples/sample_data/` (`customers.csv`, `loans.csv`, `loans.parquet`, `payments.sqlite`) and matching mock history SQL / notes in `examples/history_code/`.

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .

# Default: copies sample data to data/sample/ and history files to history/
dataagent init --project .

export DEEPSEEK_API_KEY=your-key   # or set the key in Web UI Settings
dataagent check-source --project .
dataagent web --project . --open
```

Verified `init` behavior:

- `dataagent init` defaults to `--with-sample`. It creates `data/`, `ontology/drafts/`, `ontology/certified/`, `history/`, `skills/`, `outputs/`, and `drivers/`, copies `examples/sample_data/` to `data/sample/`, copies `examples/history_code/` into `history/`, copies built-in skills, and writes `dataagent.yaml` with `sources.paths = ["data/sample"]`.
- `dataagent init --no-with-sample` creates the same directories but leaves `data/` empty and points the source at `data/`.
- `dataagent check-source --project .` after a sample init lists `customers`, `loans`, and `payments`.

If you skip `init` and run `dataagent web --project .` from the repository root, the connector still loads `examples/sample_data/` when no `dataagent.yaml` sources are configured. History search needs `history/`, which `init` populates from `examples/history_code/`.

Then ask a question such as:

- "Using the historical overdue-rate definition, compute the current delinquency rate by customer grade."
- `/vintage-cohort` then ask for a vintage delinquency matrix from the sample loans and payments.

### Other run modes

```bash
# Interactive terminal chat
dataagent chat --project .

# Single-shot question
dataagent ask --project . "Summarize loan balance by status and export to Excel"

# Model + data-source setup wizard
dataagent setup --project .
```

API keys are resolved from the environment (`DEEPSEEK_API_KEY`, `DATAAGENT_API_KEY`, `OPENAI_API_KEY`) or from `.dataagent/secrets.json`. See [`.env.example`](.env.example). DataAgent reads process environment variables; it does not auto-load `.env` files.

---

## Benchmark

I score the final analytical answer. The same question can be solved with SQL only, SQL plus Python, or a different join; what matters is the number and the logic that produced it. The published run used `deepseek-flash` (`reasoning_effort: max`) with `enforce_schema_grounding=True` on all 17 locally runnable KramaBench `wildfire` tasks: **15 / 17** strict label match, **16 / 17 (94.1%)** verified against the raw tables. Scoring notes, the two awkward rows, and the next code changes are in [docs/evaluation.md](docs/evaluation.md). Pytest is **65 / 65**.

On `wildfire-hard-16` the SQL-only baseline took `105.7s` and 20 SQL calls, mostly repeated schema scans and trial joins. After the verified definition was certified, the same `[6.326, 0.787]` result came back in `10.5s` with `1` SQL + `1` Python.

| Stage | Latency | Tool Calls | SQL / Python | Result (`[6.326, 0.787]`) |
|---|---:|---:|:---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 SQL | Exact Match |
| Cold Start (+ Python sandbox) | `43.7s` | 16 | 10 SQL / 5 Python | Exact Match |
| **Warm Start (+ Certified Ontology)** | **`10.5s`** | **4** | **1 SQL / 1 Python** | **Exact Match** |

The remaining miss is `wildfire-hard-17`: mean NOAA station elevation, output `3,330.9` vs ground truth `4,830.9`. The agent used a deduplicated RAWS observation table (`2,900` stations). `wildfire-hard-18` is counted as verified and sits outside the 15 / 17 strict match: NOAA's dictionary inverted `dom_strat_ind_75` `0`/`1`, and the agent followed the raw string column. That task was also the slowest published run (`135.9s`).

<details>
<summary><b>View all 17 KramaBench wildfire task results</b></summary>

| Task ID | Difficulty | Analytical Task | Ground Truth | DataAgent Output | Latency | Result |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | Peak 3-month acres burned since Jan 2000 | `7,805,421` | `7,805,421` | `16.3s` | Pass |
| `wildfire-easy-8` | Easy | Primary cause of wildfire burned area | `Lightning` | `Lightning` | `21.6s` | Pass |
| `wildfire-easy-9` | Easy | Fatality delta for low-humidity (`<30%`) fires | `-0.0059` | `-0.0053` | `14.9s` | Pass |
| `wildfire-easy-13` | Easy | Top NICC region by helicopter requests | `Great Basin Area` | `Great Basin Area` | `4.6s` | Pass |
| `wildfire-easy-15` | Easy | July fire size vs. median wind correlation | `No` | `No` | `20.4s` | Pass |
| `wildfire-hard-4` | Hard | Peak suppression cost/acre (human-caused) | `$2,065.1` | `$2,065.1` | `41.6s` | Pass |
| `wildfire-hard-5` | Hard | Mean annual fire-count gap (`NOAA − NIFC`) | `-1,039` | `-1,039` | `75.3s` | Pass |
| `wildfire-hard-6` | Hard | Pearson *r* of count gap vs. acres gap | `0.519` | `0.519` | `38.8s` | Pass |
| `wildfire-hard-7` | Hard | Multi-table region & peak-year lookup | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | Pass |
| `wildfire-hard-10` | Hard | Political lean of top-wildfire states | `Republican` | `Republican` | `4.3s` | Pass |
| `wildfire-hard-11` | Hard | Highest wildfire impact per capita (state) | `Wyoming` | `Wyoming` | `8.2s` | Pass |
| `wildfire-hard-12` | Hard | Cross-table hypothesis check | `No` | `No` | `6.5s` | Pass |
| `wildfire-hard-14` | Hard | EPA unsafe AQI share vs. wildfire correlation | `0.65` | `0.64` | `45.7s` | Pass |
| `wildfire-hard-16` | Hard | Jan–Mar region × cause Chi-square `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s` *(warm)* / `43.7s` *(cold)* | Pass |
| `wildfire-hard-17` | Hard | Mean elevation of NOAA stations | `4,830.9` | `3,330.9` | `26.2s` | Miss¹ |
| `wildfire-hard-18` | Hard | Suppression aggressiveness vs. outcomes | Inverted GT² | True relationship | `135.9s` | Verified² |
| `wildfire-hard-20` | Hard | Share of 2008 fires driving 90% threatened homes | `4.65%` | `4.65%` | `36.6s` | Pass |

<sub>¹ `wildfire-hard-17`: Computed deduplicated mean elevation from the RAWS observation table (`3,330.9 ft`, 2,900 stations) instead of the benchmark's target table.</sub><br/>
<sub>² `wildfire-hard-18`: NOAA's `noaa_wildfires_variabledescrip.csv` inverted the `0`/`1` coding of `dom_strat_ind_75` (`0` = `Full Suppression`, 5,633 rows; `1` = `Other`, 900 rows); DataAgent grounded on the raw string column and surfaced the true relationship.</sub>

</details>

---

## Project Structure

```text
dataagent/
├── src/dataagent/          # runtime, kernel loop, tools, connectors, Web UI
│   ├── kernel/             # LLM client, agent loop, session log
│   ├── tools/              # run_sql, run_python, rg, read_file, write_file
│   ├── data/               # DuckDB, Impala JDBC, SQL guard, join graph, Excel I/O
│   ├── ontology/           # draft/certified store and index
│   └── static/index.html   # offline Web workbench
├── skills/                 # built-in SKILL.md packages and manuals
├── examples/
│   ├── sample_data/        # customers, loans, payments
│   └── history_code/       # mock historical SQL / notes for the sample
├── tests/                  # pytest suite
├── scripts/                # Windows 10 portable / offline bundle builders
├── docs/                   # architecture figures, evaluation notes, Web demo, screenshots
│   ├── evaluation.md       # scoring notes, 17-task results, next code changes
│   ├── evaluation.zh-CN.md
│   └── assets/             # Web workbench demo GIF and screenshots
├── pyproject.toml
├── CHANGELOG.md
└── .env.example
```

A project created by `dataagent init` adds `data/`, `history/`, `ontology/`, `skills/`, `outputs/`, `drivers/`, and `dataagent.yaml`.

---

## Design Tradeoffs and Roadmap

**Tradeoffs encoded in the current design**

- Five general tools instead of a large tool catalog. Domain procedure lives in `skills/` and ontology files, not in extra tool APIs.
- Progressive ontology instead of a required upfront semantic model. Day-1 questions still run; certified YAML is the long-term memory.
- Local files and a single-process Web server instead of a warehouse-side service. Air-gapped installs stay simple; concurrency is session-scoped inside one process.
- Read-only SQL plus a sandboxed Python runtime. The agent can model and export, but it cannot open network sockets or run shell commands from `run_python`.
- History code is reference material for metric definitions. It is not executed as the answer query.

**Roadmap grounded in current limits**

The working list is in [docs/evaluation.md](docs/evaluation.md): restore a 17-task eval script, bind the `wildfire-hard-17` station population in certified ontology, and check dictionary tables against raw value counts after cases like `wildfire-hard-18`. Keep version metadata, README badges, and release tags aligned on each release. Expand CI beyond pytest if packaging or JDBC smoke tests are added later.

---

## Development

```bash
pip install -e ".[dev]"
python -m pytest -q
```

- **Impala Kerberos**: `pip install -e ".[jdbc]"` (or use the Windows 10 portable bundle).
- **Build Windows 10 offline bundle**: `python3 scripts/build_win10_portable.py`
- **Changelog**: [CHANGELOG.md](CHANGELOG.md)

CI runs `pytest` on Python 3.10, 3.11, and 3.12 for pushes and pull requests.

## License

[MIT](LICENSE)
