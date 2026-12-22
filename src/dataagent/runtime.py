"""Assemble the pi-agent-core style DataAgent with 5 atomic tools and OGDA-inspired guardrails."""

from __future__ import annotations

import json
import re

from pathlib import Path
from typing import Any, AsyncIterator

from .config import ProjectConfig
from .data.base import DataConnector
from .data.factory import open_connector
from .data.join_graph import (
    JoinEdge,
    discover_sample_joins,
    extract_history_joins,
    find_dictionary_tables,
)
from .data.sql_guard import detect_join_fanout_risk, validate_readonly_sql
from .kernel.llm import LLMProvider, OpenAICompatLLM
from .kernel.loop import AgentLoop, HookDecision
from .kernel.session import SessionLog
from .kernel.types import AgentEvent, ToolCall, ToolResult
from .ontology import OntologyIndex, OntologyValidationError, project_ontology_context
from .prompts.playbook import PromptSections, build_system_prompt
from .skills import SkillRegistry, SkillSpec
from .tools.core_tools import ToolRuntime, build_core_tools

_DESCRIBE_RE = re.compile(r"^\s*(?:describe|desc)\s+[`\"']?([\w.\-]+)[`\"']?", re.IGNORECASE)
_ONTOLOGY_TABLE_RE = re.compile(r"(?:^|/)ontology/(?:certified|drafts|_cache)/table_(.+)\.ya?ml$", re.IGNORECASE)
_ONTOLOGY_METRIC_RE = re.compile(r"(?:^|/)ontology/drafts/metric_(.+)\.ya?ml$", re.IGNORECASE)


class DataAgent:
    """High-level runtime wiring connector, 5 atomic tools, hooks, and multi-turn session."""

    def __init__(
        self,
        cfg: ProjectConfig,
        conn: DataConnector | None = None,
        llm: LLMProvider | None = None,
        session_id: str = "default",
        persist_session: bool = True,
        enforce_schema_grounding: bool = True,
        known_tables: set[str] | None = None,
    ):
        self.cfg = cfg
        self.conn = conn or open_connector(cfg)
        self.llm = llm or OpenAICompatLLM(cfg.model)
        self.tool_rt = ToolRuntime(
            cfg=cfg,
            conn=self.conn,
            known_tables={t.lower() for t in known_tables} if known_tables is not None else set(),
            skip_table_discovery=(known_tables is not None),
        )
        self.tools = build_core_tools(self.tool_rt)
        self.enforce_schema_grounding = enforce_schema_grounding

        session_file: Path | None = None
        if persist_session:
            session_file = cfg.sessions_path() / f"{session_id}.jsonl"
        self.session = SessionLog(path=session_file)
        self.audit_log: list[dict[str, Any]] = []
        # OGDA-inspired grounding + compaction-immune WorkingState
        self.inspected_tables: set[str] = set()
        self.pinned_schemas: dict[str, str] = {}
        self.pinned_datasets: list[str] = []
        self.pinned_pitfalls: list[str] = []
        self.ontology_store = self.tool_rt.ontology_store
        self.ontology_index = OntologyIndex(cfg.ontology_path())
        self.skill_registry = SkillRegistry(cfg.skills_path(), cfg.root_path())
        self._active_skill: SkillSpec | None = None
        self._last_user_query: str = ""
        self.certified_hits: int = 0
        self._turn_certified_entries: list[dict[str, str]] = []
        self._turn_new_drafts: list[str] = []
        self._turn_call_cache: set[str] = set()
        self._turn_fanout_warned: set[str] = set()
        self._turn_onto_reminded: set[str] = set()
        self._known_lower: dict[str, str] = {t.lower(): t for t in self.tool_rt.known_tables}
        self.history_joins: list[JoinEdge] = extract_history_joins(
            cfg.history_path(),
            cfg.ontology_path() / "_cache",
            dialect=self.conn.dialect,
        )

        self.prompt_sections: PromptSections = build_system_prompt(
            cfg=cfg,
            tables=sorted(self.tool_rt.known_tables),
            dialect=self.conn.dialect,
        )

        self.loop = AgentLoop(
            llm=self.llm,
            tools=self.tools,
            system_prompt_fn=self._render_prompt,
            session=self.session,
            before_tool_call=self._before_tool_call,
            after_tool_call=self._after_tool_call,
            max_tool_calls_per_turn=cfg.limits.max_tool_calls_per_turn,
            max_context_messages=cfg.limits.max_context_messages,
            compact_keep_recent=cfg.limits.compact_keep_recent,
            compaction_enabled=cfg.limits.compaction_enabled,
            context_window=cfg.limits.context_window,
            reserve_tokens=cfg.limits.reserve_tokens,
            keep_recent_tokens=cfg.limits.keep_recent_tokens,
        )
        # History-First Grounding Gate state (only active when history/ actually contains files)
        hist_dir = cfg.history_path()
        self._has_history_files: bool = bool(
            hist_dir is not None and hist_dir.is_dir() and any(p.is_file() for p in hist_dir.rglob("*"))
        )
        self._history_grounded: bool = False
        self._history_gate_warned: bool = False

    def _render_prompt(self) -> str:
        # Refresh workspace section dynamically so newly written ontology drafts appear immediately
        refreshed = build_system_prompt(
            cfg=self.cfg,
            tables=sorted(self.tool_rt.known_tables),
            dialect=self.conn.dialect,
        )
        self.prompt_sections.set("workspace", refreshed.sections["workspace"])
        ws_parts: list[str] = []
        all_profs = (
            self.tool_rt.profile_cache.load_all_cached()
            if self.tool_rt.profile_cache is not None
            else {}
        )
        physical_cols_by_table = {
            prof.table.lower(): [col for col, _ in prof.columns]
            for prof in all_profs.values()
        }
        # Evidence-based auto-grounding: if a [CERTIFIED] ontology entry matches this query AND its
        # physical table profile is already cached (with no missing-column drift), pin its physical
        # schema into <working_state> and mark it grounded so the gate never blocks a certified query.
        m_tables, m_metrics = self.ontology_index.match_query(
            self._last_user_query, self.inspected_tables, max_metrics=3
        )
        cert_candidate_tables: set[str] = set()
        seen_cert_paths = {x["path"] for x in self._turn_certified_entries}
        for e in m_tables:
            if e.status == "certified":
                cert_candidate_tables.add(e.name.lower())
                rel_p = f"certified/table_{e.name}.yaml"
                if rel_p not in seen_cert_paths:
                    self._turn_certified_entries.append({"name": e.name, "kind": "table", "path": rel_p})
                    seen_cert_paths.add(rel_p)
        for m in m_metrics:
            if m.status == "certified":
                rel_p = f"certified/metric_{m.name}.yaml"
                if rel_p not in seen_cert_paths:
                    self._turn_certified_entries.append({"name": m.name, "kind": "metric", "path": rel_p})
                    seen_cert_paths.add(rel_p)
                for t in m.tables:
                    cert_candidate_tables.add(t.lower())
        for tbl in sorted(cert_candidate_tables):
            prof = all_profs.get(tbl)
            if prof is None:
                continue
            drift = self.ontology_index.detect_drift(tbl, physical_cols_by_table.get(tbl, []))
            if drift is not None and drift.missing_columns:
                continue
            self.inspected_tables.add(tbl)
            if tbl not in self.pinned_schemas:
                self.pinned_schemas[tbl] = prof.to_compact_signature()

        onto_lines, hits = project_ontology_context(
            index=self.ontology_index,
            user_query=self._last_user_query,
            inspected_tables=self.inspected_tables,
            physical_columns_by_table=physical_cols_by_table,
            max_chars=2400,
        )
        self.certified_hits = hits
        if onto_lines:
            ws_parts.append("### 命中本体口径与避坑经验（certified 优先）")
            ws_parts.extend(onto_lines)
        if self.pinned_schemas:
            ws_parts.append("### 已探查表结构缓存（勿重复 DESCRIBE）")
            for sig in self.pinned_schemas.values():
                ws_parts.append(f"- {sig}")
        if self.inspected_tables:
            join_lines: list[str] = []
            for edge in self.history_joins:
                if edge.involves(self.inspected_tables):
                    join_lines.append(f"- {edge.format_line()}")
            if all_profs:
                for edge in discover_sample_joins(all_profs, self.inspected_tables, max_edges=5):
                    join_lines.append(f"- {edge.format_line()}")
            for src_tbl, dict_tbl in find_dictionary_tables(self.inspected_tables, self._known_lower):
                join_lines.append(f"- [字典表] `{src_tbl}` 存在同前缀字段说明表 `{dict_tbl}`，建议查阅其列定义")
            if join_lines:
                ws_parts.append("### 关联线索与字典表（确定性发现）")
                ws_parts.extend(join_lines[:10])
        if self.pinned_datasets:
            ws_parts.append("### 本会话已产出数据集句柄")
            for ds in self.pinned_datasets[-12:]:
                ws_parts.append(f"- {ds}")
        if self.pinned_pitfalls:
            ws_parts.append("### 本会话已遇报错（避免重踩）")
            for pf in self.pinned_pitfalls[-5:]:
                ws_parts.append(f"- {pf}")
        if ws_parts:
            self.prompt_sections.set("working_state", "<working_state>\n" + "\n".join(ws_parts) + "\n</working_state>")
        else:
            self.prompt_sections.sections.pop("working_state", None)
        if self._active_skill is not None:
            try:
                body = self.skill_registry.read_body(self._active_skill.name)
                self.prompt_sections.set(
                    "active_skill",
                    f"<active_skill name=\"{self._active_skill.name}\" path=\"skills/{self._active_skill.rel_path}\">\n"
                    f"用户已显式指定启用技能 `{self._active_skill.name}`，请严格按照以下 SOP 执行（并与已认证本体口径保持一致）：\n\n"
                    f"{body}\n</active_skill>",
                )
            except Exception:
                self.prompt_sections.sections.pop("active_skill", None)
        else:
            self.prompt_sections.sections.pop("active_skill", None)
        return self.prompt_sections.render()

    def _before_tool_call(self, tc: ToolCall, turn_state: dict[str, Any]) -> HookDecision:
        # NVIDIA-inspired duplicate identical read-only tool call short-circuit
        if tc.name in {"run_sql", "rg", "read_file"}:
            try:
                call_sig = f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True, ensure_ascii=False)}"
            except Exception:
                call_sig = ""
            if call_sig and call_sig in self._turn_call_cache:
                return HookDecision(
                    allow=False,
                    reason=(
                        f"重复调用短路：本轮已执行过完全相同的 `{tc.name}` 调用，"
                        "请直接复用上文已返回的结果，不要重复执行。"
                    ),
                )

        if tc.name == "run_sql":
            sql = str(tc.arguments.get("sql") or "")
            guard = validate_readonly_sql(sql, dialect=self.conn.dialect)
            is_meta = guard.ok and guard.is_metadata_query

            if not is_meta and turn_state["sql_calls"] >= self.cfg.limits.max_sql_calls_per_turn:
                return HookDecision(
                    allow=False,
                    reason=(
                        f"单轮数据 SQL 执行已达上限（{self.cfg.limits.max_sql_calls_per_turn} 次，不含 DESCRIBE/SHOW 元数据探测），"
                        "请基于已查到的数据整理结论。"
                    ),
                )
            # History-First Grounding Gate: when history/ has production scripts, ensure 1 rg/read check
            # before running the first blind business SELECT (exempt if all queried tables are already certified)
            if (
                self.enforce_schema_grounding
                and guard.ok
                and not is_meta
                and self._has_history_files
                and not self._history_grounded
                and not self._history_gate_warned
            ):
                all_certified = bool(guard.tables) and all(
                    (self.ontology_index.get_table(t.lower()) is not None
                     and self.ontology_index.get_table(t.lower()).status == "certified")
                    for t in guard.tables
                )
                if not all_certified:
                    self._history_gate_warned = True
                    return HookDecision(
                        allow=False,
                        reason=(
                            "【口径收敛门禁】工作区 `history/` 存在历史生产代码与口径文档，本会话尚未检索。"
                            "请先执行 1 次 `rg` 检索核心业务词（如产品/指标/口径）确认官方口径与底表来源后再执行业务 SQL；"
                            "若检索后确无历史口径，再次执行 SQL 将直接放行。"
                        ),
                    )
            # OGDA-inspired Schema-First Grounding Gate
            if self.enforce_schema_grounding and guard.ok and not is_meta:
                uninspected = [
                    self._known_lower[t.lower()]
                    for t in guard.tables
                    if t.lower() in self._known_lower and t.lower() not in self.inspected_tables
                ]
                if uninspected:
                    names = ", ".join(dict.fromkeys(uninspected))
                    return HookDecision(
                        allow=False,
                        reason=(
                            f"先验结构门禁拦截：本会话尚未查看表 `{names}` 的字段结构或本体定义。"
                            f"请先执行 `DESCRIBE {uninspected[0]}` 或用 `read_file` 读取其 `ontology/` 文件后再查询。"
                        ),
                    )
            # NVIDIA-inspired JOIN Fanout Check (warn once per SQL signature)
            if guard.ok and not is_meta and self.tool_rt.profile_cache is not None:
                sql_sig = " ".join(sql.split()).lower()
                if sql_sig not in self._turn_fanout_warned:
                    risk = detect_join_fanout_risk(sql, dialect=self.conn.dialect, profile_cache=self.tool_rt.profile_cache)
                    if risk is not None:
                        rtbl, rcol, ratio = risk
                        self._turn_fanout_warned.add(sql_sig)
                        return HookDecision(
                            allow=False,
                            reason=(
                                f"JOIN 扇出膨胀风险拦截：检测到聚合查询中关联表 `{rtbl}` 的连接列 `{rcol}` "
                                f"在画像抽样中非唯一（去重率 {ratio:.0%}），直接 JOIN 可能导致指标翻倍。"
                                "请先对右表按连接键预聚合（CTE/子查询），或确认基数安全后再次提交将直接放行。"
                            ),
                        )
            if not is_meta:
                turn_state["sql_calls"] += 1

        elif tc.name == "run_python":
            py_calls = turn_state.get("python_calls", 0)
            if py_calls >= self.cfg.limits.max_python_calls_per_turn:
                return HookDecision(
                    allow=False,
                    reason=(
                        f"单轮 Python 执行已达上限（{self.cfg.limits.max_python_calls_per_turn} 次），"
                        "请基于已有模型与统计结果整理最终结论。"
                    ),
                )
            turn_state["python_calls"] = py_calls + 1

        elif tc.name == "write_file" and self.enforce_schema_grounding:
            rel_path = str(tc.arguments.get("path") or "").replace("\\", "/").lstrip("./")
            m_tbl = _ONTOLOGY_TABLE_RE.search(rel_path)
            m_met = _ONTOLOGY_METRIC_RE.search(rel_path)
            if m_tbl:
                tbl = m_tbl.group(1).lower()
                if tbl in self._known_lower and tbl not in self.inspected_tables:
                    real_name = self._known_lower[tbl]
                    return HookDecision(
                        allow=False,
                        reason=(
                            f"本体写前验真拦截：尚未对表 `{real_name}` 执行 `DESCRIBE` 或抽样验证，"
                            "禁止凭猜测写入本体草稿。请先验证表结构后再写入。"
                        ),
                    )
            if (
                self.ontology_store is not None
                and rel_path.lower().startswith("ontology/drafts/")
                and Path(rel_path).suffix.lower() in {".yaml", ".yml"}
            ):
                raw_content = str(tc.arguments.get("content") or "")
                try:
                    self.ontology_store.validate_draft_yaml(rel_path, raw_content)
                except OntologyValidationError as exc:
                    return HookDecision(allow=False, reason=str(exc))
        return HookDecision(allow=True)

    def _after_tool_call(
        self, tc: ToolCall, result: ToolResult, turn_state: dict[str, Any]
    ) -> None:
        if not result.is_error:
            if tc.name in {"run_sql", "rg", "read_file"}:
                try:
                    call_sig = f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True, ensure_ascii=False)}"
                    self._turn_call_cache.add(call_sig)
                except Exception:
                    pass
            elif tc.name in {"write_file", "run_python"}:
                # Disk may have changed; invalidate cached read_file/rg signatures for this turn
                self._turn_call_cache = {
                    sig for sig in self._turn_call_cache if not sig.startswith(("read_file:", "rg:"))
                }
            if tc.name == "run_sql":
                sql = str(tc.arguments.get("sql") or "")
                meta = result.meta or {}
                if meta.get("is_profile") and meta.get("table"):
                    raw_tbl = str(meta["table"]).split(".")[-1].lower()
                    self.inspected_tables.add(raw_tbl)
                    if meta.get("signature"):
                        self.pinned_schemas[raw_tbl] = str(meta["signature"])
                else:
                    m = _DESCRIBE_RE.match(sql)
                    if m:
                        raw_tbl = m.group(1).split(".")[-1].lower()
                        self.inspected_tables.add(raw_tbl)
                    elif meta.get("dataset_id") and meta.get("cache_path"):
                        did = meta["dataset_id"]
                        rc = meta.get("row_count", 0)
                        cpath = meta["cache_path"]
                        short_sql = " ".join(sql.split())[:90]
                        self.pinned_datasets.append(f"{did} ({rc}行, {cpath}): {short_sql}")
                if turn_state.get("sql_calls", 0) == 12:
                    result.content = (result.content or "") + (
                        "\n\n[效率提示] 本轮已执行 12 次业务 SQL，建议抽取分析数据集后用单次 `run_python` "
                        "批量完成多维统计与敏感性检验，避免碎片化逐项探查。"
                    )
                # Proactive ontology drafting reminder: once per undocumented table per turn
                # after a successful business SELECT (when schema & data have both been verified).
                if not meta.get("is_profile") and not _DESCRIBE_RE.match(sql):
                    g_after = validate_readonly_sql(sql, dialect=self.conn.dialect)
                    if g_after.ok and not g_after.is_metadata_query and g_after.tables:
                        undoc: list[str] = []
                        for tname in g_after.tables:
                            t_short = tname.split(".")[-1].lower()
                            if not t_short or t_short in self._turn_onto_reminded:
                                continue
                            if self.ontology_index.get_table(t_short) is None:
                                self._turn_onto_reminded.add(t_short)
                                undoc.append(t_short)
                        if undoc:
                            target_t = undoc[0]
                            result.content = (result.content or "") + (
                                f"\n\n[本体沉淀提示] 表 `{', '.join(undoc)}` 在 `ontology/` 中尚无定义。"
                                f"请在给出最终回答前，调用 `write_file` 沉淀精简草稿 `ontology/drafts/table_{target_t}.yaml`"
                                "（必填字段：`name`, `status: draft`, `object_kind`[entity|event|snapshot|dimension|bridge], "
                                "`grain`, `primary_key`, `description`(≤240字), `columns`, "
                                "`invariants: [{type: key|domain|temporal|lineage|casting, rule: ...}]`；"
                                "严禁写 `lessons`、具体查询结果数字或硬编码分区日期）。"
                            )
            elif tc.name == "run_python":
                py_calls = turn_state.get("python_calls", 0)
                if py_calls >= 3:
                    result.content = (result.content or "") + (
                        f"\n\n[效率提示] 本轮已执行 {py_calls} 次统计脚本，请将剩余稳健性/敏感性检验"
                        "合并至下一次脚本一次性输出并收敛作答。"
                    )
            elif tc.name == "rg":
                self._history_grounded = True
            elif tc.name == "read_file":
                rel_rf = str(tc.arguments.get("path") or "").replace("\\", "/").lstrip("./").lower()
                if rel_rf.startswith(("history/", "ontology/")):
                    self._history_grounded = True
                rel_path = str(tc.arguments.get("path") or "").replace("\\", "/").lstrip("./")
                m = _ONTOLOGY_TABLE_RE.search(rel_path)
                if m:
                    raw_tbl = m.group(1).lower()
                    self.inspected_tables.add(raw_tbl)
                    if self.tool_rt.profile_cache is not None and raw_tbl not in self.pinned_schemas:
                        prof = self.tool_rt.profile_cache.get(raw_tbl)
                        if prof is not None:
                            self.pinned_schemas[raw_tbl] = prof.to_compact_signature()
            elif tc.name == "write_file":
                rel_path = str(tc.arguments.get("path") or "").replace("\\", "/").lstrip("./")
                if rel_path.lower().startswith("ontology/drafts/") and rel_path.lower().endswith((".yaml", ".yml")):
                    onto_rel = rel_path[len("ontology/"):]
                    if onto_rel not in self._turn_new_drafts:
                        self._turn_new_drafts.append(onto_rel)
        else:
            if tc.name == "run_sql":
                err_line = (result.content or "").splitlines()[0][:160]
                if err_line and err_line not in self.pinned_pitfalls:
                    self.pinned_pitfalls.append(err_line)

        self.audit_log.append(
            {
                "tool": tc.name,
                "args": {k: v for k, v in tc.arguments.items() if k != "content"},
                "is_error": result.is_error,
                "meta": result.meta,
            }
        )

    async def stream(
        self,
        user_input: str,
        images: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        matched_skill, effective_input = self.skill_registry.parse_slash_command(user_input)
        self._active_skill = matched_skill
        self._last_user_query = effective_input
        self._turn_certified_entries = []
        self._turn_new_drafts = []
        self._turn_call_cache = set()
        self._turn_fanout_warned = set()
        self._turn_onto_reminded = set()
        try:
            async for ev in self.loop.run_turn(effective_input, images=images):
                if ev.type == "turn_end":
                    ev.data["certified_hits"] = len(self._turn_certified_entries)
                    ev.data["certified_entries"] = list(self._turn_certified_entries)
                    ev.data["new_drafts"] = list(self._turn_new_drafts)
                    if matched_skill is not None:
                        ev.data["active_skill"] = {
                            "name": matched_skill.name,
                            "rel_path": matched_skill.rel_path,
                        }
                yield ev
        finally:
            self._active_skill = None

    async def ask(
        self,
        user_input: str,
        images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        answer = ""
        events: list[str] = []
        last_sql: str | None = None
        last_dataset_id: str | None = None
        turn_state: dict[str, Any] = {}

        async for ev in self.stream(user_input, images=images):
            events.append(ev.type)
            if ev.type == "tool_end" and ev.data.get("tool") == "run_sql" and not ev.data.get("is_error"):
                meta = ev.data.get("meta") or {}
                last_sql = meta.get("sql") or last_sql
                last_dataset_id = meta.get("dataset_id") or last_dataset_id
            elif ev.type == "turn_end":
                answer = ev.data.get("answer") or answer
                turn_state = ev.data.get("turn_state") or {}

        return {
            "answer": answer,
            "sql": last_sql,
            "dataset_id": last_dataset_id,
            "turn_state": turn_state,
            "events": events,
        }

    def reset(self) -> None:
        self.loop.reset()
        self.audit_log.clear()
        self.inspected_tables.clear()
        self.pinned_schemas.clear()
        self.pinned_datasets.clear()
        self.pinned_pitfalls.clear()
        self._last_user_query = ""
        self.certified_hits = 0

    async def aclose(self) -> None:
        await self.llm.aclose()
        self.conn.close()
