# DataAgent

**English** | [简体中文](README.zh-CN.md)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release v0.3.0](https://img.shields.io/badge/Release-v0.3.0-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.0)
[![Impala JDK 8](https://img.shields.io/badge/Impala%20JDBC-JDK%208%20%2F%20Kerberos-orange)](#air-gapped-windows-10--impala-kerberos)
[![Tests](https://img.shields.io/badge/Tests-43%20Passed-brightgreen)](#benchmarks--verification)

> **Every Query Builds Your Moat.**  
> Ship an enterprise Data Agent on **Day 1**—zero upfront semantic modeling, zero Postgres/vector-DB ops, zero cloud lock-in.

- **`94.1%` Verified Accuracy** on KramaBench `wildfire` (`16 / 17` real-world multi-table tasks—including catching an inverted 0/1 coding bug in NOAA's official data dictionary).
- **`10× Faster` Repeat Queries** (`105.7s → 10.5s`, **0 gate blocks**, **1 SQL + 1 Python**) as verified queries compile into your Git-versioned Progressive Ontology.
- **`60-Second` Air-Gapped Deploy** on macOS, Linux, or locked-down Windows 10 x64 with Impala Kerberos (JDK 8 `major=52`), sandboxed `scikit-learn` / `scipy`, and in-memory encrypted Excel support.

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## Run It in 60 Seconds

### Option A: One-Click Pre-Built Bundles (Zero Setup)

Grab the latest release from **[Releases · v0.3.0](https://github.com/charle94/dataagent/releases/tag/v0.3.0)**:
- **macOS**: `dataagent-macos.zip` — unzip and double-click the `.command` launcher.
- **Windows 10 x64 (100% Offline)**: `dataagent-win10-portable.zip` — embedded Python 3.11.9 + JDK 8 `JPype1 1.5.2` (`major=52`) + `JayDeBeApi` + full `scikit-learn` / `scipy` / `openpyxl` / `msoffcrypto` stack. Unzip and double-click.

### Option B: From Source (macOS / Linux)

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .
# Optional: Impala Kerberos JDBC (JDK 8 compatible)
pip install -e ".[jdbc]"

# Launch the offline Web Workbench (auto-opens http://127.0.0.1:8765)
dataagent web --project . --open
```

Drop your CSV/Parquet/Excel files (even password-protected `.xlsx`) into `data/`, drop legacy SQL into `history/`, paste any OpenAI- or DeepSeek-compatible endpoint in **Settings** (stored locally in `.dataagent/secrets.json`, never written to `dataagent.yaml`), and start asking questions immediately.

---

## Why Teams Switch to DataAgent

Most Text-to-SQL and enterprise BI agents stall before production:
1. **The 6-month semantic tax** — Heavyweight semantic layers demand months of manual modeling before answering Question #1.
2. **Groundhog Day amnesia** — Stateless agents re-hit the same dirty values, broken joins, and domain definitions on every single run.
3. **Enterprise reality shock** — Demos collapse behind air-gapped firewalls, Kerberos keytabs, JDK 8 clusters, and password-locked Excel sheets.

DataAgent flips the model with a **5-tool minimalist kernel** (`run_sql`, `run_python`, `rg`, `read_file`, `write_file`) and a **file-first Progressive Ontology**—no Postgres, no vector DB cluster, no microservices to babysit.

![DataAgent Technical Architecture](docs/architecture.jpg)

---

## Benchmarks & Verification

### 1. Progressive Ontology Flywheel (`wildfire-hard-16`, Chi-Square Test)

| Stage | Latency | Total Tool Calls | `run_sql` | `run_python` | Gate Blocks | Exact Match (`[6.326, 0.787]`) |
|---|---:|---:|---:|---:|---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 | 0 | — | Pass |
| + Sandboxed `run_python` (Cold Start) | `43.7s` | 16 | 10 | 5 | 1 | Pass |
| **+ Certified Ontology (Warm Start)** | **`10.5s`** | **4** | **1** | **1** | **0** | **Pass** |

Once a draft is promoted to `certified/` in the Web UI, `<working_state>` automatically projects verified `[CERTIFIED]` metrics, pitfall lessons, and cached physical column signatures—cutting latency by **10×** with zero blind exploration.

### 2. Full KramaBench `wildfire` Suite (17 / 17 Locally Runnable Tabular Tasks)

Evaluated live on `deepseek-flash` (`reasoning_effort: max`, `enforce_schema_grounding=True`):
- **Strict Ground-Truth Match**: **`15 / 17`** (`5 / 5` Easy, `10 / 12` Hard)
- **Verified Analytical Accuracy**: **`16 / 17` (94.1%)** *(see `wildfire-hard-18` below)*

| Task ID | Difficulty | Analytical Task | Ground Truth | DataAgent Output | Latency | Result |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | Peak 3-month acres burned since Jan 2000 | `7,805,421` | `7,805,421` | `16.3s` | Pass |
| `wildfire-easy-8` | Easy | Primary cause of wildfire burned area | `Lightning` | `Lightning` | `21.6s` | Pass |
| `wildfire-easy-9` | Easy | Fatality delta for low-humidity (`<30%`) fires | `-0.0059` | `-0.0053` | `14.9s` | Pass |
| `wildfire-easy-13` | Easy | Top NICC geographic area by helicopter requests | `Great Basin Area` | `Great Basin Area` | `4.6s` | Pass |
| `wildfire-easy-15` | Easy | July fire size vs. regional median wind correlation | `No` | `No` | `20.4s` | Pass |
| `wildfire-hard-4` | Hard | Peak suppression cost/acre of human-caused fires | `$2,065.1` | `$2,065.1` | `41.6s` | Pass |
| `wildfire-hard-5` | Hard | Mean annual fire-count gap (`NOAA − NIFC`, 2000–2024) | `-1,039` | `-1,039` | `75.3s` | Pass |
| `wildfire-hard-6` | Hard | Pearson *r* of annual count gap vs. acres gap | `0.519` | `0.519` | `38.8s` | Pass |
| `wildfire-hard-7` | Hard | Multi-table region & peak-year identification | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | Pass |
| `wildfire-hard-10` | Hard | Dominant political lean of top-wildfire states | `Republican` | `Republican` | `4.3s` | Pass |
| `wildfire-hard-11` | Hard | State with highest wildfire impact per capita | `Wyoming` | `Wyoming` | `8.2s` | Pass |
| `wildfire-hard-12` | Hard | Cross-table statistical hypothesis check | `No` | `No` | `6.5s` | Pass |
| `wildfire-hard-14` | Hard | EPA unsafe AQI share vs. wildfire correlation (`n=50`) | `0.65` | `0.64` | `45.7s` | Pass |
| `wildfire-hard-16` | Hard | Jan–Mar region × cause Chi-square `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s` *(warm)* / `43.7s` *(cold)* | Pass |
| `wildfire-hard-17` | Hard | Mean elevation of NOAA monitoring stations | `4,830.9` | `3,330.9` | `26.2s` | Miss¹ |
| `wildfire-hard-18` | Hard | Suppression aggressiveness vs. duration & homes | Inverted GT² | True relationship | `135.9s` | Verified² |
| `wildfire-hard-20` | Hard | Share of 2008 fires driving 90% of threatened homes | `4.65%` | `4.65%` | `36.6s` | Pass |

<sub>¹ `wildfire-hard-17`: Computed deduplicated mean elevation from the RAWS station observation table (`3,330.9 ft`, 2,900 stations) rather than the benchmark's target station table.</sub><br/>
<sub>² `wildfire-hard-18`: Live inspection caught that NOAA's `noaa_wildfires_variabledescrip.csv` inverted the `0`/`1` coding of `dom_strat_ind_75` (`0` = `Full Suppression`, 5,633 rows; `1` = `Other`, 900 rows). DataAgent grounded on the actual `dominant_strategy_75_s` string column and reported the true relationship.</sub>

### 3. Automated Engineering Test Suite (`43 / 43 Passed` in `6.42s`)

| Test Module | Tests | Verified Guarantees |
|---|---:|---|
| `tests/test_ontology_engine.py` | 5 | Merge-on-Write (`lessons`/`synonyms`/`relationships`), `formula_hint` SQL safety, `certified > draft` precedence, Schema Drift, certified auto-grounding (`0` blocks), Web save/certify APIs |
| `tests/test_pi_agent_core_e2e.py` | 9 | Multi-turn `AgentLoop`, Schema-First Gate, verification-before-drafting, DeepSeek thinking-chain echo, lossless folding, reserved ontology write budget |
| `tests/test_sql_guard.py` | 6 | AST read-only SQL enforcement, CTE table exclusion, literal false-positive prevention, dialect-aware `LIMIT` wrapping |
| `tests/test_connectors.py` | 5 | DuckDB local file isolation & timeout interruption, Impala Kerberos JAAS/JVM generation & missing-file validation, non-UTF8/TSV handling |
| `tests/test_tools_and_sandbox.py` | 5 | 5-tool registration & toggle, `rg`/`read_file` path confinement, `ontology/certified/` write protection, wide-table `DESCRIBE` |
| `tests/test_python_excel.py` | 5 | In-memory encrypted Excel decryption, AST sandbox guardrails & secret-free env, `sklearn` pipeline + `.xlsx` export, unified `outputs/` path coordinates |
| `tests/test_join_graph.py` | 4 | History SQL AST join extraction, Impala `DESCRIBE` comment preservation, leading-zero sample overlap, `<working_state>` projection |
| `tests/test_web.py` | 2 | Starlette SSE streaming, session persistence, ontology endpoints, Setup Mode `apply_config` & local secret storage |
| `tests/test_setup_mode.py` | 2 | `drivers/` JAR/keytab/krb5 scanning, Kerberos config validation, `/v1/models` discovery fallback |

---

## Core Architecture

- **Progressive Ontology Engine (`src/dataagent/ontology/`)**
  - **Trust-Tiered State Machine**: `_cache/` (L0 physical profiles) → `drafts/` (L1 auto-accumulated drafts) → `certified/` (L2 immutable human-certified ground truth).
  - **Merge-on-Write**: Writing `ontology/drafts/*.yaml` monotonically merges `lessons`, `synonyms`, `relationships`, and `columns`—prior pitfalls are never lost, and `formula_hint` SQL is AST-validated as read-only.
  - **Precedence, Auto-Grounding & Drift Alerts**: `OntologyIndex` enforces `certified > draft`, auto-grounds certified cached tables for zero-block hot paths, and flags `[Schema Drift]` whenever physical columns diverge.
  - **One-Click Web Governance**: Edit YAML inline, promote any draft to `certified/` (stamping `certified_at` + 16-char `schema_fingerprint`), and track certified table coverage live in the sidebar.
- **Minimalist 5-Tool Kernel**
  - **`run_sql`**: AST read-only guard, O(1) cached `DESCRIBE` with sample profiling (preserving Impala comments), and direct `.xlsx`/`.csv` export.
  - **`run_python`**: Secret-free offline sandbox with unified `outputs/` coordinates and `scikit-learn`, `scipy`, `pandas`, `numpy`, `openpyxl`, `msoffcrypto-tool`, and `matplotlib`—plus in-memory decryption for password-protected Excel files.
  - **`rg` / `read_file` / `write_file`**: Confined search across `history/` SQL, ontology YAML, and skills, with strict write protection on `ontology/certified/`.
- **Deterministic Anti-Hallucination & Offline Workbench**
  - **3-Source Join Graph** (history SQL AST + leading-zero sample overlap + same-prefix dictionary tables), **compaction-immune `<working_state>`**, and a **single-file, zero-CDN Web UI** with streaming chain-of-thought, inline PNG charts, and an interactive Impala/Kerberos **Setup Wizard**.

---

## Air-Gapped Windows 10 & Impala Kerberos

Build a self-contained Windows 10 x64 offline portable bundle from any machine:

```bash
python3 scripts/build_win10_portable.py
```

Copy `dist/dataagent-win10-portable.zip` to your air-gapped Windows 10 machine, unzip, and launch. Switch to **Setup Wizard** in the top bar to auto-scan `drivers/` for `ImpalaJDBC42.jar`, `krb5.conf`, and `.keytab` and generate a validated `dataagent.yaml`.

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
└── tests/                        # 43 unit & E2E tests
```

---

## Development & Testing

```bash
pip install -e ".[dev]"
PYTHONPATH=src pytest -v
```

## License

[MIT](LICENSE)
