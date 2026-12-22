# Evaluation Methodology, Error Analysis, and Roadmap

This document records how DataAgent was evaluated on KramaBench `wildfire`, what the published 17-task run actually measured, how the recorded miss and near-matches should be read, and which engineering work follows from those results and from the current codebase.

All task names, answers, latencies, tool-call counts, and failure notes below are taken from the repository README, earlier README revisions in git history (`30bb345`, `6f27cdd`, `ffd0591`), and the current runtime. No additional benchmark runs are claimed here.

Chinese version: [evaluation.zh-CN.md](evaluation.zh-CN.md).

---

## 1. Evaluation methodology and design

### 1.1 Why end-to-end result accuracy, not SQL exact-match

KramaBench `wildfire` asks multi-table analytical questions. The published DataAgent results score the **final analytical answer**, not whether the generated SQL string equals a reference query.

That choice matches the product path:

- The same business question can be answered by more than one valid plan. `wildfire-hard-16` (Jan–Mar region × cause chi-square) was solved as SQL-only (`20` SQL calls, `105.7s`) and later as SQL plus Python (`1` SQL + `1` Python on the certified warm start). Both published paths returned `[6.326, 0.787]`.
- Real warehouse analysis is not a single `SELECT`. The runtime first searches `ontology/` and `history/` with `rg`, inspects schema (`DESCRIBE` or a certified ontology file), executes read-only SQL, and, when needed, runs statistics in the Python sandbox.
- Metric-definition alignment matters as much as syntax. History SQL is reference material for joins and filters; it is not executed as the answer query. Certified ontology is the long-term definition store.

SQL exact-match would penalize a correct Python chi-square, a correct answer computed from a cleaner column than a corrupted dictionary, and any equivalent rewrite. End-to-end result accuracy scores the number, label, or decision the analyst would actually use.

Two published scores are kept distinct:

| Score | Definition used in the published run | Result |
|---|---|---|
| Strict ground-truth match | Agent output matches the benchmark label | **15 / 17** (`5 / 5` Easy, `10 / 12` Hard) |
| Verified analytical accuracy | Answer is correct against the raw data, including the `wildfire-hard-18` dictionary inversion | **16 / 17 (94.1%)** |

Each of the 17 tasks has one published output and one published latency. That single-attempt score is reported here as **Pass@1 = 16 / 17 (94.1%)** on verified analytical accuracy. The repository does not record repeated trials, a Pass@k sweep, or a confidence interval.

### 1.2 Multi-dimensional metric framework

Accuracy alone does not describe this agent. The published evidence supports three axes.

#### Accuracy

- Suite: KramaBench `wildfire`, **17 locally runnable multi-table / tabular tasks**.
- Model: `deepseek-flash`, `reasoning_effort: max`.
- Grounding: `enforce_schema_grounding=True` (recorded in the `ffd0591` README).
- Headline: **16 / 17 (94.1%)** verified analytical accuracy; **15 / 17** strict label match.
- Remaining miss: `wildfire-hard-17` (station-table selection). See §3.1.
- Label exception: `wildfire-hard-18` (NOAA dictionary `0`/`1` inversion). Counted in the 16 / 17 verified score, not in the 15 / 17 strict score.

Two published Pass rows are numerically close to, but not identical with, the printed ground truth:

| Task | Ground truth | DataAgent output | Published result |
|---|---|---|---|
| `wildfire-easy-9` | `-0.0059` | `-0.0053` | Pass |
| `wildfire-hard-14` | `0.65` | `0.64` | Pass |

The repository does not publish a numeric tolerance rule for those two rows. They are recorded as Pass in the 17-task table and are included in both the 15 / 17 strict count and the 16 / 17 verified count as published.

#### Repeatability and latency

The only published multi-stage latency comparison is `wildfire-hard-16`:

| Stage | Latency | Tool calls | SQL / Python | Gate blocks | Result |
|---|---:|---:|:---:|---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 SQL / 0 Python | — | `[6.326, 0.787]` |
| Cold start (+ Python sandbox) | `43.7s` | 16 | 10 SQL / 5 Python | 1 | `[6.326, 0.787]` |
| Warm start (+ certified ontology) | `10.5s` | 4 | 1 SQL / 1 Python | 0 | `[6.326, 0.787]` |

`105.7s → 10.5s` is a **~10×** reduction on this one task after the verified definition was certified. An earlier `30bb345` README recorded an intermediate Python-sandbox measurement of `105.7s → 59.3s` and `20 → 11` SQL calls, with exact result `[6.3260, 0.7872]`. Later READMEs publish the three-stage table above; this document treats that later table as the current comparison and keeps `59.3s` only as a historical intermediate.

The 17-task table also records per-task latency. Fastest published task: `wildfire-hard-10` at `4.3s`. Slowest: `wildfire-hard-18` at `135.9s`. `wildfire-hard-16` is listed as `10.5s` warm / `43.7s` cold. Those figures are wall-clock times from the published run, not a controlled hardware benchmark.

The repository does **not** record repeated-run variance, token cost, or a suite-level total latency. Those belong on the P0 measurement list in §4.

#### Safety and guardrail compliance

The 17-task write-up does not publish a separate safety score. Guardrail behavior is specified in code and covered by the current pytest suite (**65 / 65**):

| Control | Where it lives | What it enforces |
|---|---|---|
| Read-only SQL AST guard | `src/dataagent/data/sql_guard.py` | Single `SELECT` / `WITH` or allow-listed metadata (`DESCRIBE`, `SHOW …`). Blocks writes, multi-statement SQL, `SELECT INTO`, locks, and file/system functions such as `read_csv` / `COPY`. Dialect-aware `LIMIT` wrap. |
| Impala metadata rules | `sql_guard.py`, `skills/impala_dialect.md` | Hive/Impala dialect rejects bare `SHOW TABLES`; requires `SHOW TABLES IN <db>`. Playbook requires `SHOW PARTITIONS` instead of `SELECT MAX(dt)` on large tables. |
| Join fan-out protection | `detect_join_fanout_risk`, `runtime.py` | Aggregation over a single-column join whose cached distinct ratio is `< 0.95` is blocked once per SQL signature, with a rewrite hint to pre-aggregate. |
| Schema-first and history-first gates | `runtime.py` | Business SQL is blocked until the table is `DESCRIBE`d or grounded by ontology; if `history/` exists, one `rg` / history-or-ontology `read_file` is required unless every queried table is already certified. |
| Python sandbox | `src/dataagent/tools/python_runner.py` | AST denylist for shell, network, FFI, and `eval` / `exec`; secret-stripped environment; default 60s timeout; writes confined to `outputs/`. |
| Certified ontology write protection | `sandbox.py`, `ontology/store.py` | Agent writes only `ontology/drafts/` or `outputs/`. `reviewed` / `certified` YAML cannot be overwritten. Drafts must pass schema, size, and anti-snapshot lint. |
| Tool budgets | `kernel/loop.py`, `config.py` | Defaults: 40 tool calls, 25 business SQL calls, 15 Python calls per turn. Identical read-only calls in the same turn are short-circuited. |

These controls are engineering guarantees. They are not a measured attack-success rate on KramaBench.

### 1.3 Evaluation setup and reproducibility notes

Recorded setup:

- Benchmark slice: all **17** locally runnable KramaBench `wildfire` tabular tasks listed in the README.
- Model and decoding: `deepseek-flash`, `reasoning_effort: max`.
- Runtime flag: `enforce_schema_grounding=True`.
- Scoring: end-to-end answer vs. published ground truth, plus a separate verified-accuracy judgment on `wildfire-hard-18`.
- Engineering verification: `python -m pytest -q` (currently 65 tests). CI runs that suite on Python 3.10, 3.11, and 3.12.

Not recorded in the current tree or in the README history used here:

- KramaBench raw files, prompt transcripts, or per-task tool traces for the 17-task run.
- Hardware, wall-clock timezone, random seed, temperature, or number of retries.
- Token usage or dollar cost.
- An automated offline harness in the current `scripts/` directory. Older eval scripts and `eval-artifacts/` existed on the pre-`v0.3.0` tree and were removed in `30bb345`.

Until a harness is restored, the 17-task table in the README is the source of truth for task-level numbers. Re-running the suite requires the original KramaBench `wildfire` tables, the same model settings, and a frozen ontology state (empty for cold start; certified definitions for the `wildfire-hard-16` warm start).

---

## 2. Benchmark results

### 2.1 Seventeen KramaBench `wildfire` tasks

| Task ID | Difficulty | Analytical task | Ground truth | DataAgent output | Latency | Result |
|---|:---:|---|---|---|---:|:---:|
| `wildfire-easy-1` | Easy | Peak 3-month acres burned since Jan 2000 | `7,805,421` | `7,805,421` | `16.3s` | Pass |
| `wildfire-easy-8` | Easy | Primary cause of wildfire burned area | `Lightning` | `Lightning` | `21.6s` | Pass |
| `wildfire-easy-9` | Easy | Fatality delta for low-humidity (`<30%`) fires | `-0.0059` | `-0.0053` | `14.9s` | Pass |
| `wildfire-easy-13` | Easy | Top NICC region by helicopter requests | `Great Basin Area` | `Great Basin Area` | `4.6s` | Pass |
| `wildfire-easy-15` | Easy | July fire size vs. median wind correlation | `No` | `No` | `20.4s` | Pass |
| `wildfire-hard-4` | Hard | Peak suppression cost/acre (human-caused) | `$2,065.1` | `$2,065.1` | `41.6s` | Pass |
| `wildfire-hard-5` | Hard | Mean annual fire-count gap (`NOAA − NIFC`) | `-1,039` | `-1,039` | `75.3s` | Pass |
| `wildfire-hard-6` | Hard | Pearson *r* of count gap vs. acres gap | `0.519` | `0.519` | `38.8s` | Pass |
| `wildfire-hard-7` | Hard | Multi-table region and peak-year lookup | `Northwest, 2020` | `Northwest, 2020` | `51.5s` | Pass |
| `wildfire-hard-10` | Hard | Political lean of top-wildfire states | `Republican` | `Republican` | `4.3s` | Pass |
| `wildfire-hard-11` | Hard | Highest wildfire impact per capita (state) | `Wyoming` | `Wyoming` | `8.2s` | Pass |
| `wildfire-hard-12` | Hard | Cross-table hypothesis check | `No` | `No` | `6.5s` | Pass |
| `wildfire-hard-14` | Hard | EPA unsafe AQI share vs. wildfire correlation | `0.65` | `0.64` | `45.7s` | Pass |
| `wildfire-hard-16` | Hard | Jan–Mar region × cause chi-square `[χ², p]` | `[6.326, 0.787]` | `[6.326, 0.787]` | `10.5s` warm / `43.7s` cold | Pass |
| `wildfire-hard-17` | Hard | Mean elevation of NOAA stations | `4,830.9` | `3,330.9` | `26.2s` | Miss |
| `wildfire-hard-18` | Hard | Suppression aggressiveness vs. outcomes | Inverted label | True relationship | `135.9s` | Verified |
| `wildfire-hard-20` | Hard | Share of 2008 fires driving 90% of threatened homes | `4.65%` | `4.65%` | `36.6s` | Pass |

Breakdown of the published scoring:

- Easy: **5 / 5** Pass, and **5 / 5** strict match.
- Hard: **10 / 12** strict match; **11 / 12** verified after accepting `wildfire-hard-18`.
- Full suite: **15 / 17** strict, **16 / 17 (94.1%)** verified.

### 2.2 Cold start vs. certified ontology

On `wildfire-hard-16`, certification is the step that changes the trajectory, not a change to the chi-square definition:

1. **SQL-only baseline (`105.7s`, 20 SQL).** The agent had to express the contingency table and the test in SQL, with no Python sandbox and no ontology.
2. **Cold start with Python (`43.7s`, 16 calls, 1 gate block).** Schema discovery, trial SQL, and five Python calls still dominate. The schema-first gate fired once.
3. **Warm start with certified ontology (`10.5s`, 4 calls, 0 gate blocks).** Certified definitions and cached column signatures are projected into `<working_state>`. Certified tables with a cached profile and no missing-column drift are auto-grounded, so the schema gate does not re-block them. The published warm path used one SQL extract and one Python test.

The same mechanism is implemented in `OntologyIndex.match_query` (certified entries rank first), `project_ontology_context` (2,400-character budget), and `runtime.py` auto-grounding. The 10× figure is measured on this task only; it is not a suite-wide average.

---

## 3. Badcase taxonomy and root-cause analysis

The published 17-task run has **one scored miss** (`wildfire-hard-17`) and **one label conflict** (`wildfire-hard-18`). Other rows passed. The categories below separate that evidence from operational bottlenecks that the codebase is built to constrain, even when those bottlenecks did not flip a published Pass/Miss bit.

### 3.1 Definition and semantic ambiguity

**Scored miss: `wildfire-hard-17`.**  
Question: mean elevation of NOAA stations. Ground truth `4,830.9`. DataAgent output `3,330.9` in `26.2s`. The README footnote states that the agent computed a **deduplicated** mean elevation from the **RAWS observation table** (`3,330.9 ft`, **2,900 stations**) rather than the benchmark’s target station table.

Root cause, grounded in that note:

- “NOAA stations” is underspecified when more than one station-like table is present.
- The agent chose a physically coherent grain (deduplicated RAWS stations) and computed a consistent statistic on that grain.
- Nothing in the published run shows a SQL execution error. The failure is **table / population selection**, which is a semantic-grounding error.
- Certified ontology is the intended fix: a certified table or metric definition can name the station population, grain, and elevation column. The published miss occurred without that certified binding.

**Label conflict: `wildfire-hard-18`.**  
NOAA `noaa_wildfires_variabledescrip.csv` inverted the `0`/`1` coding of `dom_strat_ind_75` (`0` = `Full Suppression`, 5,633 rows; `1` = `Other`, 900 rows). DataAgent ignored the inverted dictionary, grounded on the raw string column `dominant_strategy_75_s`, and reported the true relationship. Latency `135.9s`, the slowest task in the table. This is counted as verified analytical accuracy and as a **data-dictionary failure**, not as an agent miss. It is also evidence that dictionary tables discovered by `join_graph.find_dictionary_tables` must be checked against value distributions, not trusted blindly.

**Near-matches that still passed.**  
`wildfire-easy-9` (`-0.0059` vs `-0.0053`) and `wildfire-hard-14` (`0.65` vs `0.64`) show residual definition or rounding sensitivity (filter boundary, aggregation grain, or display rounding). They did not change the published Pass count. A future harness should log the exact filter SQL and rounding so these deltas can be classified instead of only marked Pass.

### 3.2 Cold-start exploration latency

On a cold project the runtime cannot treat table names as known semantics. The playbook and gates force a discovery loop:

1. `rg` over `ontology/` and `history/` (history-first gate if `history/` is non-empty).
2. `DESCRIBE` or ontology `read_file` before the first business `SELECT` (schema-first gate).
3. Optional sample queries, join-graph hints, and trial joins.
4. SQL extract, then Python for tests such as chi-square.

That loop is why the SQL-only `wildfire-hard-16` baseline took `105.7s` and 20 SQL calls, and why the Python cold start still took `43.7s`, 16 tool calls, and one gate block. Each extra `DESCRIBE`, failed join, or gate rejection is another model round-trip.

Certified ontology short-circuits the loop: matched certified tables and metrics are injected into `<working_state>`; cached profiles auto-ground certified tables; history-first grounding is skipped when every queried table is already certified. The published warm start dropped to `10.5s`, 4 tool calls, `1` SQL + `1` Python, and 0 gate blocks.

Working-state also pins inspected schemas so the model is told not to repeat `DESCRIBE`. Session compaction folds large tool payloads but keeps those pins. The remaining cold-start cost is therefore mostly **first-time discovery**, not re-reading the same schema inside one session.

### 3.3 SQL dialect and execution edge cases

The 17-task table does not attribute any miss to a dialect bug. The production connectors still have dialect and execution edges that evaluation should keep watching:

- **DuckDB vs Impala / Hive.** `sql_guard.validate_readonly_sql` parses with the connector dialect and falls back to a generic parse. `wrap_limit` emits dialect-specific `LIMIT`. Impala rejects bare `SHOW TABLES`; identifiers with Chinese names need backticks, not double quotes (`skills/impala_dialect.md`).
- **Join fan-out.** `detect_join_fanout_risk` only inspects simple single-column equality joins on aggregations (`SUM` / `AVG` / non-distinct `COUNT`) and only when a profile cache exists. Composite keys, non-equality joins, and unprofiled tables are outside that check. The first hit blocks once; a resubmit is allowed.
- **Tool-argument and budget constraints.** `run_sql` requires `sql`; `read_file` pages at most 500 lines; `run_python` rejects code over 100,000 characters and times out at 60s by default. Business SQL is capped (default 25 per turn, metadata excluded). Hitting a cap forces an answer from partial work.
- **Schema grounding vs. exploration.** A premature business `SELECT` is blocked until `DESCRIBE` or ontology read. That is intentional, and it is also why cold-start traces contain gate blocks (1 on the published `wildfire-hard-16` cold start).

These are operational risks for warehouse use. They are not additional KramaBench misses.

### 3.4 LLM output and formatting variance

The published table scores extracted answers, not raw model prose. The runtime already treats two formatting failures as first-class:

- **Empty final answer after long reasoning.** If the assistant message has no tool calls and empty content, `kernel/loop.py` retries once with tools disabled and asks for a short conclusion. The retry comment in code attributes the empty body to thinking that exhausted the output budget. DeepSeek thinking mode also raises `max_tokens` to at least 16,384 in `kernel/llm.py`.
- **Answer rendering vs. ground truth.** Several Pass rows are labels (`Lightning`, `No`, `Wyoming`) or rounded figures (`$2,065.1`, `4.65%`). `wildfire-easy-9` and `wildfire-hard-14` show that a correct procedure can still print a nearby number. Without stored traces, those deltas cannot be split into rounding, filter, or extraction error.

Reasoning verbosity is visible indirectly in latency: `wildfire-hard-18` took `135.9s` while checking a dictionary against raw codes; `wildfire-hard-5` took `75.3s` for a multi-year NOAA−NIFC gap. The repository does not publish token counts for those turns.

---

## 4. Engineering improvement roadmap

Priorities follow the taxonomy above and the modules that already exist. None of these items is claimed as done.

### P0 — Measure every run, then gate regressions

Tied to: missing traces for the 17-task run; no token or ontology-hit metrics; CI today only runs pytest.

1. **Automated offline eval harness.** Restore a script that loads the 17 KramaBench `wildfire` tasks, runs `dataagent ask` (or the runtime `ask` path) once per task, extracts the answer, and writes a machine-readable result table with the same columns as §2.1. Pin model name, `reasoning_effort`, and `enforce_schema_grounding`.
2. **Structured trajectory logging.** Persist per task: tool calls, gate blocks, SQL vs Python counts, latency breakdown (model vs tool), token usage if the provider returns it, and ontology hit rate (`certified_hits` is already computed in `runtime.py`). Session JSONL already exists; the harness should join it to the score row.
3. **Regression gate.** Fail CI or a release check if verified accuracy on the frozen 17-task set drops, if `wildfire-hard-17` still selects the RAWS table without an explicit ontology binding, or if the `wildfire-hard-16` warm-start path regresses past a recorded budget. Keep pytest as the guardrail gate; add the live eval as a separate, credentialed job.

### P1 — Accuracy and semantic grounding

Tied to: §3.1 miss and dictionary conflict; current retrieval and SQL repair limits.

1. **Ontology retrieval ranking.** `OntologyIndex.match_query` currently scores substring / synonym hits and boosts certified metrics by `+3`, then keeps at most 3 metrics and 5 tables in the projector. Rank by question intent (station elevation vs. fire incidence), grain, and certified population, and surface competing tables when two station sources match.
2. **Disambiguation and negative examples in certified ontology.** For `wildfire-hard-17`, a certified station definition should state which table is the elevation population and that the RAWS observation table is a different grain (`2,900` stations in the published miss). Use existing fields (`grain`, `population`, `invariants` of type `domain` / `lineage`) rather than a new store. Dictionary tables that disagree with value counts, as on `wildfire-hard-18`, should be recorded as a `domain` invariant after human certification.
3. **Dialect-aware SQL self-repair.** When `run_sql` returns a guard or engine error, feed the dialect (`duckdb` vs `hive`), the Impala rules in `skills/impala_dialect.md`, and the fan-out rewrite hint back into the next tool call. Keep the AST guard as the hard stop; repair is a retry policy, not a bypass.

### P2 — Latency and production reliability

Tied to: §3.2 cold-start cost; §3.3 warehouse edges; §3.4 high-stakes answers.

1. **Tiered model routing.** Use a cheaper / faster setting for schema listing, `DESCRIBE`, and certified-ontology hits; reserve `reasoning_effort: max` for multi-table statistics and conflict checks such as `wildfire-hard-18`. Routing must be logged so accuracy regressions can be attributed.
2. **Schema-drift proactive validation.** `OntologyIndex.detect_drift` already compares ontology columns with physical profiles and skips auto-grounding when certified columns are missing. Run that check at session start for certified tables, not only after a match, and block warm-start shortcuts when the fingerprint is stale.
3. **Self-consistency for high-stakes queries.** For risk, finance, or externally reported numbers, recompute with a second plan (alternate table, distinct grain, or SQL vs Python) and require agreement before the answer is marked verified. `wildfire-hard-17` is the template: two station populations, two means, no agreement check.

---

## 5. What this evaluation does not claim

- It does not claim Pass@k, multi-seed averages, or results on other KramaBench domains.
- It does not claim that 10× applies to every task; the published 10× path is `wildfire-hard-16`.
- It does not treat pytest success as KramaBench accuracy. The 65 tests lock guardrails, ontology, connectors, and Web APIs.
- It does not invent tool traces for individual tasks. Where the README only records the final answer and latency, the analysis stays at that grain.
