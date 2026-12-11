# DataAgent

**English** | [简体中文](README.zh-CN.md)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Release v0.3.0](https://img.shields.io/badge/Release-v0.3.0-blue)](https://github.com/charle94/dataagent/releases/tag/v0.3.0)
[![Tests](https://img.shields.io/badge/Tests-43%20Passed-brightgreen)](#proven-results)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Every Query Builds Your Moat.**  
> Ask complex warehouse questions on **Day 1**—and watch every verified answer compound into a reusable, human-certified semantic asset.

- **`94.1%` Real-World Accuracy** on KramaBench `wildfire` (`16 / 17` multi-table tasks—even catching a raw data-dictionary bug in NOAA's official dataset).
- **`10×` Faster Repeat Analysis** (`105.7s → 10.5s`, **1 SQL + 1 Python**) once verified insights are promoted to Certified Ontology.
- **`60-Second` Offline Deploy** on macOS, Linux, or air-gapped Windows 10—no Postgres, no vector DB cluster, no cloud lock-in.

![DataAgent Progressive Ontology Value Proposition](docs/value-proposition.jpg)

---

## Try It in 60 Seconds

### Option 1: One-Click Bundles (Zero Setup)

Download from **[Releases · v0.3.0](https://github.com/charle94/dataagent/releases/tag/v0.3.0)**:
- **macOS (`dataagent-macos.zip`)** — Unzip and double-click to launch.
- **Windows 10 Offline (`dataagent-win10-portable.zip`)** — 100% air-gapped portable bundle (embedded Python, Impala Kerberos / JDK 8, ML & Excel stack). Unzip and run.

### Option 2: From Source

```bash
git clone https://github.com/charle94/dataagent.git
cd dataagent

python3 -m venv .venv && source .venv/bin/activate
pip install -e .
dataagent web --project . --open
```

---

## How to Use

### 1. Drop In Your Data & Model Key
- Put CSV, Parquet, or Excel files (even password-protected `.xlsx`) into `data/`.
- *(Optional)* Drop legacy SQL or analyst scripts into `history/` so DataAgent learns your existing metric definitions and joins automatically.
- Click **Settings** in the Web UI and enter any OpenAI- or DeepSeek-compatible `base_url` and `API Key` (saved locally in `.dataagent/secrets.json`, never committed to Git).
- Connecting to an enterprise **Impala Kerberos** cluster? Switch the top toggle to **Setup Wizard**—it auto-scans your `drivers/` folder for JDBC JARs, `krb5.conf`, and `.keytab` files.

### 2. Ask Real Business Questions
DataAgent handles SQL, Python modeling, charts, and formatted Excel exports in one conversation:

- *"Calculate 90+ DPD delinquency rate by vintage month using our historical SQL definition and export a formatted Excel report."*
- *"Run a chi-square test across region × cause for Q1 incidents and plot the breakdown."*
- *"Read password-protected `data/q4_book.xlsx`, train a logistic regression scorecard, and report AUC & KS."*
- *"Compare Q3 vs. Q2 retention by channel—explain what drove the drop."*

### 3. Certify & Compound
Every time DataAgent verifies a new table, metric, or data pitfall, it saves a clean YAML draft in the sidebar:
1. Click any draft chip in the left sidebar to inspect or tweak the definition inline.
2. Click **Certify** to promote it to immutable **Certified Ontology**.
3. Future queries automatically load your certified definitions first—cutting latency by up to **10×** with zero re-exploration.

### Three Ways to Run

```bash
# 1. Offline Web Workbench (recommended)
dataagent web --project . --open

# 2. Interactive Terminal Chat
dataagent chat --project .

# 3. Single-Shot CLI / Script Automation
dataagent ask --project . "Summarize top 5 regions by revenue and export to Excel"
```

---

## Why DataAgent?

Most Text-to-SQL agents hit a wall in production: they either demand **6 months of upfront semantic modeling**, or they suffer from **perpetual amnesia**—rediscovering the same dirty data, broken joins, and business definitions on every query.

DataAgent takes a simpler, higher-leverage approach:

- **Progressive Ontology That Compounds** — Works out of the box on Day 1. Verified schemas, metrics, and pitfalls accumulate automatically as Git-friendly drafts and graduate to immutable **Certified** definitions with one click.
- **Beyond SQL: Full Analytics & Modeling** — Pairs read-only SQL with an offline Python sandbox (`scikit-learn`, `scipy`, `pandas`, `matplotlib`) for statistical tests, ML/risk modeling, charts, and multi-sheet Excel reports—including password-protected workbooks.
- **Grounded, Not Guessing** — Verifies real schemas before querying, mines join logic from your SQL history, flags schema drift automatically, and strictly prioritizes certified definitions.
- **Zero-Ops & Air-Gap Ready** — Pure local files and a single-file offline Web workbench. Runs on local files (DuckDB) or enterprise Impala Kerberos clusters with zero Docker, Postgres, or cloud dependencies.

![DataAgent Architecture](docs/architecture.jpg)

---

## Proven Results

### 10× Speedup Through Progressive Ontology (`wildfire-hard-16`)

| Stage | Latency | Tool Calls | SQL / Python | Result (`[6.326, 0.787]`) |
|---|---:|---:|:---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 SQL | Exact Match |
| Cold Start (+ Python sandbox) | `43.7s` | 16 | 10 SQL / 5 Python | Exact Match |
| **Warm Start (+ Certified Ontology)** | **`10.5s`** | **4** | **1 SQL / 1 Python** | **Exact Match** |

### Full KramaBench `wildfire` Benchmark — **16 / 17 (94.1%)**

Evaluated end-to-end on `deepseek-flash` across all 17 locally runnable multi-table tasks: **15 / 17 strict ground-truth matches** and **16 / 17 (94.1%) verified analytical accuracy** *(on `wildfire-hard-18`, DataAgent caught an inverted 0/1 coding error in NOAA's official variable dictionary and computed the true relationship directly from the data)*. Backed by **43 / 43 passing automated tests**.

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

## Enterprise & Development

- **Impala Kerberos**: `pip install -e ".[jdbc]"` (or use the Windows 10 portable bundle).
- **Build Windows 10 Offline Bundle**: `python3 scripts/build_win10_portable.py`
- **Run Test Suite**: `pip install -e ".[dev]" && PYTHONPATH=src pytest -v`

## License

[MIT](LICENSE)
