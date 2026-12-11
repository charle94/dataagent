# DataAgent

**English** | [简体中文](README.zh-CN.md)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release v0.3.0](https://img.shields.io/badge/Release-v0.3.0-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.0)
[![Impala JDK 8](https://img.shields.io/badge/Impala%20JDBC-JDK%208%20%2F%20Kerberos-orange)](#air-gapped-windows-10--impala-kerberos)
[![Tests](https://img.shields.io/badge/Tests-43%20Passed-brightgreen)](#development--testing)

> **Every Query Builds Your Moat.**

DataAgent is an air-gap-ready enterprise Data Agent built on a **minimalist 5-tool kernel** (`run_sql`, `run_python`, `rg`, `read_file`, `write_file`). Instead of forcing 6 months of upfront semantic modeling, DataAgent answers complex warehouse questions on **Day 1** and continuously compiles verified schemas, business metrics, and real-world SQL pitfalls into a **Git-versioned, human-certified Progressive Ontology**.

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## Why DataAgent?

Most Text-to-SQL and enterprise BI agents fail in production for three reasons:
1. **Massive upfront tax**: Traditional semantic layers require months of manual YAML/DBT modeling before answering a single question.
2. **Groundhog Day amnesia**: Stateless agents rediscover the same dirty values, broken joins, and domain definitions over and over—burning tokens and time on every turn.
3. **Uncontrolled hallucinations**: LLMs guess column names, silently misread legacy SQL, or break in locked-down enterprise networks (Kerberos, JDK 8, encrypted Excel files, zero internet access).

DataAgent solves this with a **zero-database, file-first Progressive Ontology** and **deterministic execution guardrails**—no Postgres, no vector DB cluster, no microservices required.

![DataAgent Technical Architecture](docs/architecture.jpg)

---

## Benchmarks (KramaBench `wildfire`)

Evaluated live on `deepseek-flash` (`reasoning_effort: max`) across all 17 locally runnable tabular tasks in KramaBench `wildfire`:

- **Strict Ground-Truth Match**: `15 / 17` (`10 / 11` Hard tasks)
- **Verified Analytical Accuracy**: **`16 / 17` (94.1%)** *(on `wildfire-hard-18`, DataAgent caught an inverted 0/1 coding bug in NOAA's raw data dictionary and computed the true relationship from the string column)*

### Progressive Ontology Flywheel in Action (`wildfire-hard-16`, Chi-Square Test)

| Stage | Latency | Total Tool Calls | `run_sql` | `run_python` | Gate Blocks | Exact Match (`[6.326, 0.787]`) |
|---|---:|---:|---:|---:|---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 | 0 | — | Yes |
| + Sandboxed `run_python` (Cold Start) | `43.7s` | 16 | 10 | 5 | 1 | Yes |
| **+ Certified Ontology (Warm Start)** | **`10.5s`** | **4** | **1** | **1** | **0** | **Yes** |

> **10× faster end-to-end (`105.7s → 10.5s`)** once a metric is promoted from `drafts/` to `certified/`: the runtime injects verified `[CERTIFIED]` semantics and cached physical column signatures straight into `<working_state>`, eliminating exploratory queries and gate round-trips.

---

## Core Capabilities

- **Progressive Ontology Engine (`src/dataagent/ontology/`)**
  - **Trust-Tiered Lifecycle**: `_cache/` (L0 physical profiles) → `drafts/` (L1 auto-accumulated drafts) → `certified/` (L2 immutable, human-approved ground truth).
  - **Merge-on-Write**: Writing to `ontology/drafts/*.yaml` monotonically merges `lessons`, `synonyms`, `relationships`, and `columns`—prior pitfalls are never overwritten, and `formula_hint` SQL is AST-validated as read-only.
  - **Precedence & Drift Detection**: In-memory `OntologyIndex` enforces strict `certified > draft` precedence and automatically flags `[Schema Drift]` when physical warehouse columns diverge from certified definitions.
  - **Web UI Governance**: Inspect, edit, and promote any draft to `certified/` in one click (automatically stamping `certified_at` and a 16-char `schema_fingerprint`), with live certified coverage tracking in the sidebar.
- **Minimalist 5-Tool Kernel**
  - **`run_sql`**: AST-level read-only SQL guard, O(1) cached `DESCRIBE` with sample profiling (preserving Impala column comments), and direct `.xlsx`/`.csv` export.
  - **`run_python`**: Secret-stripped offline subprocess sandbox with unified `outputs/` path coordinates and pre-installed `scikit-learn`, `scipy`, `pandas`, `numpy`, `openpyxl`, `msoffcrypto-tool`, and `matplotlib`. Supports ML/risk modeling, statistical testing, inline chart rendering, and formatted multi-sheet Excel export.
  - **Encrypted Excel Support**: Decrypts password-protected `.xlsx`/`.xlsm` strictly in memory via `msoffcrypto-tool` (zero plaintext temp files on disk) through `list_excel_sheets(path, password)` and `read_excel(path, password)`.
  - **`rg` / `read_file` / `write_file`**: Confined workspace search over historical SQL (`history/`), ontology YAML, and skills, with strict write protection on `ontology/certified/`.
- **Anti-Hallucination & Context Engineering**
  - **Schema-First Grounding Gate**: Blocks blind `SELECT` queries on uninspected tables while auto-grounding tables backed by `[CERTIFIED]` ontology + valid physical cache.
  - **Deterministic 3-Source Join Graph**: Extracts join keys from `history/` SQL ASTs, normalized sample overlap (catching leading-zero mismatches), and same-prefix dictionary tables.
  - **Compaction-Immune `<working_state>`**: Pinned schemas, certified metrics, dataset handles, and prior SQL errors survive context compaction; large query outputs fold losslessly to `outputs/_cache/`.
- **100% Offline Web Workbench**
  - Single-file frontend with zero CDN dependencies, streaming chain-of-thought, live phase/timer bar, inline PNG chart cards, one-click `.xlsx`/`.csv` downloads, visual model/output settings, and an interactive **Setup Wizard** for Impala/Kerberos.

---

## Quick Start

### Option 1: Pre-built Releases (Zero Setup)

Download directly from **[Releases · v0.3.0](https://github.com/charle94/dataagent/releases/tag/v0.3.0)**:
- **macOS**: `dataagent-macos.zip` — unzip and double-click the `.command` launcher.
- **Windows 10 x64 (Air-Gapped)**: `dataagent-win10-portable.zip` — 100% offline portable bundle with embedded Python 3.11.9, JDK 8-compatible `JPype1 1.5.2` (`major=52`), `JayDeBeApi`, and full scientific Python stack.

### Option 2: Run from Source (macOS / Linux)

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Optional: Impala Kerberos JDBC support (JDK 8 compatible)
pip install -e ".[jdbc]"

# Launch the offline Web UI (opens http://127.0.0.1:8765)
dataagent web --project . --open
```

Click **Settings** in the UI to configure any OpenAI- or DeepSeek-compatible `base_url` and `API Key` (stored locally in `.dataagent/secrets.json`, never written to `dataagent.yaml`). Drop CSV/Parquet/Excel files (including password-protected workbooks) into `data/` and legacy SQL scripts into `history/`.

---

## Air-Gapped Windows 10 & Impala Kerberos

Build a self-contained Windows 10 x64 offline bundle from any machine:

```bash
python3 scripts/build_win10_portable.py
```

Copy `dist/dataagent-win10-portable.zip` into your air-gapped Windows 10 environment, unzip, and double-click to launch. Switch to **Setup Wizard** in the top bar to auto-scan `drivers/` for `ImpalaJDBC42.jar`, `krb5.conf`, and `.keytab` files and generate a validated `dataagent.yaml`.

---

## Project Structure

```text
dataagent/
├── docs/
│   ├── value-proposition.jpg     # Commercial value & Progressive Ontology flywheel
│   └── architecture.jpg          # System architecture diagram
├── src/dataagent/
│   ├── kernel/                   # Multi-turn AgentLoop, streaming LLM adapters, lossless SessionLog
│   ├── ontology/                 # OntologyStore (Merge-on-Write/certify), OntologyIndex, drift & projector
│   ├── data/                     # DuckDB / Impala Kerberos connectors, SQL guard, Join Graph, Excel I/O
│   ├── tools/                    # 5 atomic tools (run_sql, run_python, rg, read_file, write_file) & sandbox
│   ├── prompts/                  # Dynamic workspace & capability system prompt builder
│   ├── static/index.html         # Zero-CDN offline Web UI with online YAML editor & certification
│   ├── runtime.py                # Grounding gates, hooks, and <working_state> orchestration
│   ├── setup_mode.py             # Interactive Impala / Kerberos setup wizard
│   ├── web.py                    # Starlette + Uvicorn backend & governance APIs
│   └── cli.py                    # CLI entrypoint (web / chat / ask / setup / init)
├── skills/                       # Impala dialect rules & progressive ontology playbook
├── scripts/                      # Windows 10 offline portable bundle builder
└── tests/                        # 43 unit & E2E tests (ontology, gates, Join Graph, Python sandbox, Web API)
```

---

## Development & Testing

```bash
pip install -e ".[dev]"
PYTHONPATH=src pytest -v
```

---

## License

[MIT](LICENSE)
