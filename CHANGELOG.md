# Changelog

All notable changes to DataAgent are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/).

## [0.3.5] - 2026-12-14

### Fixed
- Decoupled Web chat turns into background `asyncio.Task` runs so a page refresh no longer cancels an in-flight analysis. Reconnecting clients replay buffered events through `GET /api/chat/events/{session_id}`; only **Stop** (`POST /api/chat/stop`) cancels the run.
- New Chat no longer stalls when Impala connector locks or status requests are in flight.
- Streaming output now releases auto-scroll when the user scrolls up, and resumes following when the view returns to the bottom.
- Impala queries against cross-database tables (`dwd.*`, `dws.*`, `dim.*`) are no longer rejected because the default-database `SHOW TABLES` list omitted them.
- Table-profile cache lookup now accepts `DESCRIBE FORMATTED` / `EXTENDED`, backtick-quoted names, and both `db.table` and short table names.

### Changed
- After a successful business SQL query, the runtime now prompts the model to draft `ontology/drafts/table_*.yaml` for tables that still have no ontology definition.

## [0.3.4] - 2026-12-14

### Fixed
- Offline macOS and Windows bundles now ship the full `src/dataagent/` package, including `ontology/__init__.py` and `ontology/index.py`, plus `skills/`.
- `OntologyIndex` now projects strict ontology fields (`invariants`, `object_kind`, `aggregability`, `population`, `name_cn`, `metric_alias`) into working state.
- `write_file` and `run_python` invalidate same-turn `read_file` / `rg` caches so re-reading a file just written is not treated as a duplicate call.

## [0.3.3] - 2026-12-14

### Added
- Strict formal ontology schema: required `object_kind`, `aggregability`, relationship `cardinality`, and typed `invariants`.
- Ontology lint that rejects snapshot values, hardcoded partition dates, Markdown result tables, `DEPRECATED` drafts, and modeling-method text in ontology files.
- JOIN fanout warnings based on cached distinct ratios, and same-turn duplicate read-only tool-call short-circuit.
- History-first grounding, IDF/recency-ranked `rg`, and a compact Top-8 history file index.
- Token-budget session compaction (`context_window`, `reserve_tokens`, `keep_recent_tokens`).
- Impala hardening: `SHOW PARTITIONS`, `DESCRIBE` auto-partitions, per-connector serial lock, JDBC statement timeout watchdog, Excel `_v2` auto-versioning, and JDK 8 (`major=52`) compatible packaging.

### Changed
- Removed legacy free-text `lessons` from the formal ontology write path.

## [0.3.2] - 2026-12-12

### Added
- Progressive `SKILL.md` registry supporting both `skills/<name>/SKILL.md` packages and flat `.md` manuals.
- `/skill-name` slash activation (and `\` alias) that injects a skill SOP into the active turn.
- Web skill manager: sidebar list, Markdown editor, enable/disable toggles, and drag-and-drop `.md` / `.zip` install.
- Built-in analytics skills: `vintage-cohort`, `scorecard-ml`, `strategy-swap-analysis`, and `root-cause-drilldown`.

### Fixed
- Web UI skill modal and toast bar now bind after the required DOM nodes exist.

## [0.3.1] - 2026-12-12

### Added
- Drag-and-drop upload for data files, SQL history, and skill packages (`POST /api/data/upload`).
- Vision image input: paste, drag-drop, or attach up to 4 images per message.
- In-stream ontology provenance chips and one-click certify actions for new drafts.
- Auto-collapsed tool traces after a turn completes.
- Mid-run steer UI (`中途纠偏`) that injects a correction without aborting the current turn.

## [0.3.0] - 2026-12-11

### Added
- 5-tool kernel: `run_sql`, `run_python`, `rg`, `read_file`, `write_file`.
- Sandboxed Python with scikit-learn / SciPy / pandas / matplotlib and password-protected Excel I/O.
- Progressive ontology engine with draft merge-on-write, human certification, certified-over-draft precedence, and schema-drift detection.
- Deterministic join graph from history SQL, sample-value overlap, and dictionary tables.
- Local Web workbench, CLI (`init`, `setup`, `ask`, `chat`, `web`, `check-source`), and offline macOS / Windows 10 portable bundles.
