# KramaBench wildfire evaluation notes

These notes record the published 17-task KramaBench `wildfire` run: how I scored it, the two awkward rows, why `wildfire-hard-16` dropped from `105.7s` to `10.5s`, and what I am changing next.

Task IDs, answers, latencies, tool-call counts, and failure notes come from the README, earlier README revisions (`30bb345`, `6f27cdd`, `ffd0591`), and the current runtime. I did not re-run the suite for this write-up.

Chinese version: [evaluation.zh-CN.md](evaluation.zh-CN.md).

## How I scored the run

I score the final analytical answer. A warehouse question is rarely one `SELECT`. The runtime searches `ontology/` and `history/` with `rg`, inspects schema with `DESCRIBE` or a certified ontology file, runs read-only SQL, and finishes in the Python sandbox when the question needs a test such as chi-square. The same question can be solved with SQL only, SQL plus Python, or a different join path. History SQL is reference material for joins and filters; it is not executed as the answer query. The number, label, or decision is what an analyst would use.

`wildfire-hard-16` is the concrete case. The SQL-only path used 20 SQL calls and `105.7s`. The certified warm start used `1` SQL + `1` Python. Both returned `[6.326, 0.787]`. Matching generated SQL against a reference query would have treated those two correct paths as different answers.

| Score | Rule | Result |
|---|---|---|
| Strict label match | Output equals the printed benchmark label | **15 / 17** (Easy `5 / 5`, Hard `10 / 12`) |
| Verified accuracy | Output is correct against the raw tables, including the `wildfire-hard-18` dictionary inversion | **16 / 17 (94.1%)** |

Each task has one published output and one published latency: a single attempt. The repo has no repeated trials, Pass@k sweep, or confidence interval.

Setup: `deepseek-flash`, `reasoning_effort: max`, `enforce_schema_grounding=True` (`ffd0591` README). Guardrails are checked by `python -m pytest -q` (65 tests) on Python 3.10, 3.11, and 3.12 in CI.

The current tree has no KramaBench raw files, prompt transcripts, per-task tool traces, hardware notes, seed, temperature, retry count, token cost, or eval script under `scripts/`. Older eval scripts and `eval-artifacts/` were removed in `30bb345`. Until a harness is back, the README 17-task table is the source of truth. Re-running needs the original `wildfire` tables, the same model settings, and a frozen ontology state (empty for cold start; certified definitions for the `wildfire-hard-16` warm start).

## Results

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

Easy: **5 / 5** pass and strict match. Hard: **10 / 12** strict, **11 / 12** verified after counting `wildfire-hard-18`. Full suite: **15 / 17** strict, **16 / 17 (94.1%)** verified. Fastest: `wildfire-hard-10` at `4.3s`. Slowest: `wildfire-hard-18` at `135.9s`. These are wall-clock times. The repo does not record repeated-run variance, token cost, or suite-level total latency.

Two Pass rows miss the printed ground truth:

| Task | Ground truth | Output | Published result |
|---|---|---|---|
| `wildfire-easy-9` | `-0.0059` | `-0.0053` | Pass |
| `wildfire-hard-14` | `0.65` | `0.64` | Pass |

No numeric tolerance is published. Both rows sit in the 15 / 17 and 16 / 17 counts. Without stored traces I cannot split the deltas into rounding, filter boundary, or extraction.

## The miss and the dictionary inversion

`wildfire-hard-17` asked for mean NOAA station elevation. Ground truth `4,830.9`. Output `3,330.9` in `26.2s`. The README footnote says the agent computed a deduplicated mean from the RAWS observation table (`3,330.9 ft`, 2,900 stations) instead of the benchmark target table.

The SQL ran. The number is consistent for that RAWS population. The miss is table selection: “NOAA stations” is underspecified when more than one station-like table is loaded. Certified ontology can bind the station population, grain, and elevation column; this miss happened without that binding. `OntologyIndex.match_query` ranks by substring / synonym hits and boosts certified metrics by `+3`. `project_ontology_context` keeps at most 3 metrics and 5 tables in a 2,400-character budget. Two competing station tables are not surfaced as a conflict.

`wildfire-hard-18` is a dictionary bug. NOAA `noaa_wildfires_variabledescrip.csv` inverted the `0`/`1` coding of `dom_strat_ind_75` (`0` = `Full Suppression`, 5,633 rows; `1` = `Other`, 900 rows). The agent ignored the inverted dictionary, grounded on the raw string column `dominant_strategy_75_s`, and reported the true relationship in `135.9s`. I count this in 16 / 17 verified and leave it out of 15 / 17 strict. `join_graph.find_dictionary_tables` points the model at a dictionary table; here the dictionary was the wrong source. Dictionary hits need a value-count check against the raw column.

## Why `wildfire-hard-16` went from 105.7s to 10.5s

| Stage | Latency | Tool calls | SQL / Python | Gate blocks | Result |
|---|---:|---:|:---:|---:|:---:|
| Baseline (SQL-only, no ontology) | `105.7s` | — | 20 SQL / 0 Python | — | `[6.326, 0.787]` |
| Cold start (+ Python sandbox) | `43.7s` | 16 | 10 SQL / 5 Python | 1 | `[6.326, 0.787]` |
| Warm start (+ certified ontology) | `10.5s` | 4 | 1 SQL / 1 Python | 0 | `[6.326, 0.787]` |

An earlier `30bb345` README recorded `105.7s → 59.3s` and `20 → 11` SQL calls, with result `[6.3260, 0.7872]`. The three-stage table is the current comparison.

On a cold project, table names are not known semantics. With `enforce_schema_grounding=True`, a business `SELECT` is blocked until `DESCRIBE` or an ontology read. If `history/` is non-empty, one `rg` or history/ontology `read_file` is required unless every queried table is already certified. The agent still samples, reads join-graph hints, and tries joins. Each extra `DESCRIBE`, failed join, or gate rejection is another model round-trip. The SQL-only baseline sat at `105.7s` and 20 SQL calls because the contingency table and the test both had to be expressed in SQL, with repeated schema scans. The Python cold start still took `43.7s`, 16 tool calls, and one gate block.

After certification, `OntologyIndex.match_query` ranks certified entries first, `project_ontology_context` writes matched definitions into `<working_state>`, and `runtime.py` auto-grounds a certified table when its profile is cached and `detect_drift` finds no missing columns. The schema gate then skips those tables. History-first grounding is skipped when every queried table is already certified. The warm start used one SQL extract and one Python test: `10.5s`, 4 tool calls, 0 gate blocks. The chi-square definition did not change. The saved time is skipped schema scans and trial joins.

Working state pins inspected schemas so the model is told not to repeat `DESCRIBE`. Session compaction in `kernel/session.py` folds large tool payloads and keeps those pins. Remaining cold-start cost is first-time discovery. The 10× figure is this task only.

## Guardrails the 17-task table does not score

The 17-task write-up has no separate safety score. These controls live in code and are covered by the 65 pytest tests:

| Control | Where it lives | What it enforces |
|---|---|---|
| Read-only SQL AST guard | `src/dataagent/data/sql_guard.py` | Single `SELECT` / `WITH` or allow-listed metadata (`DESCRIBE`, `SHOW …`). Blocks writes, multi-statement SQL, `SELECT INTO`, locks, and file/system functions such as `read_csv` / `COPY`. Dialect-aware `LIMIT` wrap. |
| Impala metadata rules | `sql_guard.py`, `skills/impala_dialect.md` | Hive/Impala rejects bare `SHOW TABLES`; requires `SHOW TABLES IN <db>`. Large tables use `SHOW PARTITIONS` instead of `SELECT MAX(dt)`. |
| Join fan-out protection | `detect_join_fanout_risk`, `runtime.py` | Aggregation over a single-column join whose cached distinct ratio is `< 0.95` is blocked once per SQL signature, with a pre-aggregate hint. |
| Schema-first and history-first gates | `runtime.py` | Business SQL waits for `DESCRIBE` or ontology; if `history/` exists, one `rg` / history-or-ontology `read_file` is required unless every queried table is already certified. |
| Python sandbox | `src/dataagent/tools/python_runner.py` | AST denylist for shell, network, FFI, and `eval` / `exec`; secret-stripped environment; default 60s timeout; writes confined to `outputs/`. Code over 100,000 characters is rejected. |
| Certified ontology write protection | `sandbox.py`, `ontology/store.py` | Agent writes only `ontology/drafts/` or `outputs/`. `reviewed` / `certified` YAML cannot be overwritten. |
| Tool budgets | `kernel/loop.py`, `config.py` | Defaults: 40 tool calls, 25 business SQL calls, 15 Python calls per turn. Identical read-only calls in the same turn are short-circuited. `read_file` pages at most 500 lines. |

These are engineering guarantees, not a measured attack-success rate. The 17-task table attributes no miss to a dialect bug.

Warehouse edges that remain: `validate_readonly_sql` parses with the connector dialect and falls back to a generic parse; `wrap_limit` emits dialect-specific `LIMIT`. Impala wants backticks for Chinese identifiers (`skills/impala_dialect.md`). `detect_join_fanout_risk` only inspects simple single-column equality joins on `SUM` / `AVG` / non-distinct `COUNT`, and only with a profile cache. Composite keys, non-equality joins, and unprofiled tables are outside that check. First hit blocks once; a resubmit is allowed. Hitting the SQL or Python cap forces an answer from partial work.

If the assistant message has no tool calls and empty content, `kernel/loop.py` retries once with tools disabled. DeepSeek thinking mode raises `max_tokens` to at least 16,384 in `kernel/llm.py`. Latency is the only published proxy for long turns: `wildfire-hard-18` took `135.9s`; `wildfire-hard-5` took `75.3s`. Token counts are unpublished.

## What I'm fixing next

1. Restore an eval script under `scripts/` that runs the 17 tasks once each through `dataagent ask`, pins `deepseek-flash`, `reasoning_effort: max`, and `enforce_schema_grounding=True`, and writes the same columns as the table above. Join each score row to the session JSONL. `runtime.py` already records `certified_hits`. Also persist tool calls, gate blocks, SQL vs Python counts, latency split, and tokens if the provider returns them.

2. Fail a release check if verified accuracy on the frozen 17-task set drops, if `wildfire-hard-17` still picks the RAWS table with no ontology binding, or if the `wildfire-hard-16` warm start exceeds `10.5s` / 4 calls. Keep pytest as the guardrail check; run the live eval as a separate credentialed job.

3. For `wildfire-hard-17`, certify a station definition that names the elevation population and records the RAWS observation table as a different grain (2,900 stations on the published miss). Use existing `grain`, `population`, and `invariants` (`domain` / `lineage`). Change `OntologyIndex.match_query` so two matching station tables are both projected.

4. After a dictionary conflict like `wildfire-hard-18`, record the checked coding as a certified `domain` invariant. Do not trust `find_dictionary_tables` without a value-count check.

5. When `run_sql` returns a guard or engine error, feed the dialect (`duckdb` vs `hive`), `skills/impala_dialect.md`, and the fan-out rewrite hint into the next tool call. Keep `sql_guard.py` as the hard stop.

6. Run `OntologyIndex.detect_drift` at session start for certified tables, and skip the warm-start shortcut when certified columns are missing.

7. For numbers reported outside the session, recompute with a second plan (alternate table, distinct grain, or SQL vs Python) before marking the answer verified. `wildfire-hard-17` needed this: two station populations, two means, no agreement check.

8. Log the exact filter SQL and rounding on `wildfire-easy-9` and `wildfire-hard-14`.

Cheaper-model routing waits until traces exist. Without them I cannot tell whether a latency win came from skipping discovery or from a weaker decode.

## What this write-up does not claim

No Pass@k, no multi-seed average, no other KramaBench domains. The 10× path is `wildfire-hard-16` only. Pytest success is not KramaBench accuracy. Where the README only records the final answer and latency, the notes stay at that grain.
