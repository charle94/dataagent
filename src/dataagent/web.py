"""Lightweight Starlette + Uvicorn web server for DataAgent (100% offline-ready, SSE streaming)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .config import DEFAULT_CONFIG_NAME, ProjectConfig, load_config, save_config, save_local_secret
from .data.base import DataConnector
from .data.factory import open_connector
from .data.profile_cache import TableProfileCache
from .kernel.llm import LLMProvider, OpenAICompatLLM
from .kernel.loop import AgentLoop
from .kernel.session import SessionLog
from .ontology import OntologyIndex, OntologyStore, OntologyValidationError
from .runtime import DataAgent
from .skills import SkillRegistry
from .tools.sandbox import SandboxError
from .setup_mode import (
    build_setup_agent,
    fetch_available_models,
    infer_model_settings,
    normalize_base_url,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _safe_session_id(raw: str | None) -> str:
    if raw and _SAFE_ID_RE.match(raw):
        return raw
    return f"s_{uuid.uuid4().hex[:10]}"


def _list_ontology_files(cfg: ProjectConfig) -> dict[str, list[dict[str, str]]]:
    onto_root = cfg.ontology_path()
    result: dict[str, list[dict[str, str]]] = {"certified": [], "drafts": []}
    for bucket in ("certified", "drafts"):
        sub = onto_root / bucket
        if not sub.is_dir():
            continue
        for p in sorted(sub.rglob("*")):
            if p.is_file() and p.suffix.lower() in {".yaml", ".yml", ".md"}:
                result[bucket].append(
                    {
                        "name": p.name,
                        "path": p.relative_to(onto_root).as_posix(),
                        "bucket": bucket,
                    }
                )
    return result


def _count_history_files(cfg: ProjectConfig) -> int:
    h = cfg.history_path()
    if not h or not h.is_dir():
        return 0
    return sum(1 for p in h.rglob("*") if p.is_file() and not p.name.startswith("."))


def _list_sessions(cfg: ProjectConfig) -> list[dict[str, Any]]:
    sdir = cfg.sessions_path()
    if not sdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(sdir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
        sid = p.stem
        title = "新对话"
        msg_count = 0
        try:
            log = SessionLog(path=p)
            msg_count = len(log.messages)
            for m in log.messages:
                if m.role == "user" and m.content.strip():
                    title = m.content.strip().splitlines()[0][:40]
                    break
        except Exception:
            pass
        out.append(
            {
                "id": sid,
                "title": title,
                "message_count": msg_count,
                "updated_at": p.stat().st_mtime,
            }
        )
    return out


@dataclass
class SessionRun:
    """Decoupled background execution state for a running chat/setup turn.

    Runs in an independent asyncio.Task so browser refresh or tab switching
    never cancels an in-flight agent turn. Reconnecting clients replay buffered
    events and seamlessly subscribe to remaining live events.
    """

    session_id: str
    mode: str
    user_message: str
    started_at: float = field(default_factory=time.time)
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    task: asyncio.Task[None] | None = None
    subscribers: set[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=set)

    def publish(self, payload: dict[str, Any] | None) -> None:
        if payload is not None:
            ev_type = payload.get("type")
            # Coalesce consecutive streaming text/reasoning deltas in replay buffer
            # so re-attaching after refresh is instant while live subscribers get raw deltas.
            if (
                ev_type in {"text_delta", "reasoning_delta"}
                and self.events
                and self.events[-1].get("type") == ev_type
            ):
                prev_data = self.events[-1].get("data")
                cur_delta = (payload.get("data") or {}).get("delta") or ""
                if isinstance(prev_data, dict):
                    prev_data["delta"] = str(prev_data.get("delta") or "") + str(cur_delta)
            else:
                self.events.append(
                    {
                        "type": ev_type,
                        "data": dict(payload.get("data") or {}),
                        "session_id": payload.get("session_id"),
                        "mode": payload.get("mode"),
                    }
                )
        for q in list(self.subscribers):
            try:
                q.put_nowait(payload)
            except Exception:
                pass


class WebRuntimeState:
    """Holds shared DataConnector, per-session DataAgent instances, setup loops, and background runs."""

    def __init__(
        self,
        cfg: ProjectConfig,
        conn: DataConnector | None = None,
        llm_factory: Callable[[ProjectConfig], LLMProvider] | None = None,
    ):
        self.cfg = cfg
        self.root = cfg.root_path()
        self.conn: DataConnector | None = conn
        self.conn_error: str | None = None
        if self.conn is None:
            try:
                self.conn = open_connector(cfg)
            except Exception as e:
                self.conn_error = str(e)
        self.cached_tables: list[str] = []
        self._tables_loaded: bool = False
        if self.conn is not None:
            try:
                self.cached_tables = self.conn.list_table_names()
                self._tables_loaded = True
            except Exception:
                self.cached_tables = []
        self.llm_factory = llm_factory
        self.llm: LLMProvider = (
            llm_factory(cfg) if llm_factory else OpenAICompatLLM(cfg.model)
        )
        self.agents: dict[str, DataAgent] = {}
        self.setup_loops: dict[str, AgentLoop] = {}
        self.active_runs: dict[str, SessionRun] = {}

    def get_agent(self, session_id: str) -> DataAgent:
        sid = _safe_session_id(session_id)
        if sid not in self.agents:
            if self.conn is None:
                self.conn = open_connector(self.cfg)
                self.conn_error = None
            # Pass cached table names so creating a new session never blocks the event loop
            # on Impala's serial JDBC lock while another session is running a query.
            self.agents[sid] = DataAgent(
                cfg=self.cfg,
                conn=self.conn,
                llm=self.llm,
                session_id=sid,
                persist_session=True,
                known_tables=set(self.cached_tables),
            )
        return self.agents[sid]

    def start_run(
        self,
        sid: str,
        mode: str,
        message: str,
        stream_iter: AsyncIterator[Any],
    ) -> SessionRun:
        run = SessionRun(session_id=sid, mode=mode, user_message=message)
        self.active_runs[sid] = run

        async def _runner() -> None:
            try:
                async for ev in stream_iter:
                    run.publish(
                        {
                            "type": ev.type,
                            "data": ev.data,
                            "session_id": sid,
                            "mode": mode,
                        }
                    )
                    # Hot-reload data source automatically after apply_config writes dataagent.yaml
                    if (
                        mode == "setup"
                        and ev.type == "tool_end"
                        and ev.data.get("tool") == "apply_config"
                        and not ev.data.get("is_error")
                    ):
                        await asyncio.to_thread(self.reload_source)
            except asyncio.CancelledError:
                run.publish(
                    {
                        "type": "cancelled",
                        "data": {"reason": "用户已手动停止"},
                        "session_id": sid,
                        "mode": mode,
                    }
                )
            except Exception as e:
                run.publish(
                    {
                        "type": "error",
                        "data": {"error": str(e)},
                        "session_id": sid,
                        "mode": mode,
                    }
                )
            finally:
                run.done = True
                run.publish(None)
                if self.active_runs.get(sid) is run:
                    del self.active_runs[sid]

        run.task = asyncio.create_task(_runner())
        return run

    async def stop_run(self, sid: str) -> bool:
        run = self.active_runs.get(sid)
        if run is None:
            return False
        if run.task is not None and not run.task.done():
            run.task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=2.0)
            except Exception:
                pass
        return True

    def get_setup_loop(self, session_id: str) -> AgentLoop:
        sid = _safe_session_id(session_id)
        if sid not in self.setup_loops:
            self.setup_loops[sid] = build_setup_agent(self.root, self.cfg, llm=self.llm)
        return self.setup_loops[sid]

    def reload_source(self) -> tuple[bool, list[str], str | None]:
        """Reload dataagent.yaml and reconnect data source cleanly."""
        cfg_path = self.root / DEFAULT_CONFIG_NAME
        if cfg_path.is_file():
            self.cfg = load_config(path=cfg_path, project_dir=self.root)
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
        self.agents.clear()
        try:
            self.conn = open_connector(self.cfg)
            tables = self.conn.list_table_names()
            self.cached_tables = tables
            self._tables_loaded = True
            self.conn_error = None
            return True, tables, None
        except Exception as e:
            self.conn = None
            self.conn_error = str(e)
            return False, [], str(e)

    async def reload_llm(self) -> None:
        old_llm = self.llm
        self.llm = (
            self.llm_factory(self.cfg)
            if self.llm_factory
            else OpenAICompatLLM(self.cfg.model)
        )
        for ag in self.agents.values():
            ag.llm = self.llm
            ag.loop.llm = self.llm
        for sl in self.setup_loops.values():
            sl.llm = self.llm
        try:
            await old_llm.aclose()
        except Exception:
            pass

    async def aclose(self) -> None:
        for run in list(self.active_runs.values()):
            if run.task is not None and not run.task.done():
                run.task.cancel()
        self.active_runs.clear()
        try:
            await self.llm.aclose()
        except Exception:
            pass
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass


def create_web_app(
    cfg: ProjectConfig,
    conn: DataConnector | None = None,
    llm_factory: Callable[[ProjectConfig], LLMProvider] | None = None,
) -> Starlette:
    state = WebRuntimeState(cfg=cfg, conn=conn, llm_factory=llm_factory)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await state.aclose()

    async def index(_request: Request) -> Response:
        html_file = STATIC_DIR / "index.html"
        if not html_file.is_file():
            return HTMLResponse("<h1>index.html missing</h1>", status_code=500)
        return HTMLResponse(html_file.read_text(encoding="utf-8"))

    async def api_status(_request: Request) -> Response:
        tables: list[str] = []
        dialect = "disconnected"
        if state.conn is not None:
            dialect = state.conn.dialect
            if dialect == "hive" and (state._tables_loaded or state.active_runs):
                tables = list(state.cached_tables)
            else:
                try:
                    tables = await asyncio.to_thread(state.conn.list_table_names)
                    state.cached_tables = tables
                    state._tables_loaded = True
                except Exception as e:
                    state.conn_error = str(e)
        cached_profs = TableProfileCache(cache_dir=state.cfg.ontology_path() / "_cache").load_all_cached()
        cached_table_keys: set[str] = set()
        merged_tables: list[str] = list(tables)
        existing_low = {t.lower() for t in merged_tables}
        for prof in cached_profs.values():
            pt = prof.table.strip()
            if not pt:
                continue
            pt_low = pt.lower()
            pt_short = pt_low.split(".")[-1]
            cached_table_keys.add(pt_low)
            cached_table_keys.add(pt_short)
            if pt_low not in existing_low and pt_short not in existing_low:
                merged_tables.append(pt)
                existing_low.add(pt_low)
        onto = _list_ontology_files(state.cfg)
        onto_idx = OntologyIndex(state.cfg.ontology_path())
        coverage = onto_idx.coverage_stats(set(merged_tables))
        return JSONResponse(
            {
                "dialect": dialect,
                "conn_error": state.conn_error,
                "tables": merged_tables,
                "cached_tables": sorted(cached_table_keys),
                "history_count": _count_history_files(state.cfg),
                "ontology": {
                    "certified_count": len(onto["certified"]),
                    "drafts_count": len(onto["drafts"]),
                    "coverage": coverage,
                },
                "model": {
                    "base_url": state.cfg.model.base_url,
                    "model": state.cfg.model.model,
                    "provider_style": state.cfg.model.provider_style,
                    "thinking_enabled": state.cfg.model.thinking_enabled,
                    "reasoning_effort": state.cfg.model.reasoning_effort,
                    "api_key_env": state.cfg.model.api_key_env,
                    "has_api_key": bool(state.cfg.model.resolve_api_key()),
                },
                "workspace": {
                    "project_dir": str(state.cfg.root_path()),
                    "outputs_dir": state.cfg.outputs_dir,
                    "outputs_path": str(state.cfg.outputs_path()),
                },
            }
        )

    async def api_source_reload(_request: Request) -> Response:
        ok, tables, err = await asyncio.to_thread(state.reload_source)
        return JSONResponse(
            {
                "ok": ok,
                "dialect": state.conn.dialect if state.conn else "disconnected",
                "tables": tables,
                "error": err,
            },
            status_code=200 if ok else 400,
        )

    async def api_models(request: Request) -> Response:
        body = await request.json()
        base_url = normalize_base_url(str(body.get("base_url") or state.cfg.model.base_url))
        api_key = (body.get("api_key") or "").strip() or state.cfg.model.resolve_api_key()
        try:
            models = await asyncio.to_thread(fetch_available_models, base_url, api_key)
            return JSONResponse({"base_url": base_url, "models": models})
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def api_update_model(request: Request) -> Response:
        body = await request.json()
        base_url = normalize_base_url(str(body.get("base_url") or state.cfg.model.base_url))
        model_id = str(body.get("model") or state.cfg.model.model).strip()
        if not base_url or not model_id:
            return JSONResponse({"error": "base_url 和 model 不能为空"}, status_code=400)

        inferred = infer_model_settings(base_url, model_id)
        provider_style = body.get("provider_style") or inferred["provider_style"]
        thinking_enabled = (
            bool(body["thinking_enabled"])
            if "thinking_enabled" in body and body["thinking_enabled"] is not None
            else inferred["thinking_enabled"]
        )
        reasoning_effort = (
            body["reasoning_effort"]
            if "reasoning_effort" in body
            else inferred["reasoning_effort"]
        )
        if not thinking_enabled:
            reasoning_effort = None

        api_key = (body.get("api_key") or "").strip()
        state.cfg.model.base_url = base_url
        state.cfg.model.model = model_id
        state.cfg.model.provider_style = provider_style
        state.cfg.model.thinking_enabled = thinking_enabled
        state.cfg.model.reasoning_effort = reasoning_effort
        state.cfg.model.api_key_env = inferred["api_key_env"]
        state.cfg.model.api_key = None

        if api_key:
            save_local_secret(state.root, state.cfg.model.api_key_env, api_key)

        new_outputs_dir = (body.get("outputs_dir") or "").strip()
        if new_outputs_dir and new_outputs_dir != state.cfg.outputs_dir:
            state.cfg.outputs_dir = new_outputs_dir
            state.cfg.outputs_path().mkdir(parents=True, exist_ok=True)
            state.agents.clear()

        cfg_path = state.root / DEFAULT_CONFIG_NAME
        orig_dir = state.cfg.project_dir
        state.cfg.project_dir = "."
        save_config(state.cfg, cfg_path)
        state.cfg.project_dir = orig_dir

        await state.reload_llm()
        return JSONResponse(
            {
                "ok": True,
                "model": {
                    "base_url": state.cfg.model.base_url,
                    "model": state.cfg.model.model,
                    "provider_style": state.cfg.model.provider_style,
                    "thinking_enabled": state.cfg.model.thinking_enabled,
                    "reasoning_effort": state.cfg.model.reasoning_effort,
                    "has_api_key": bool(state.cfg.model.resolve_api_key()),
                },
            }
        )

    def _sse_response_for_run(run: SessionRun, replay: bool = False) -> StreamingResponse:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        backlog: list[dict[str, Any]] = []
        if replay:
            backlog.append(
                {
                    "type": "run_meta",
                    "data": {
                        "user_message": run.user_message,
                        "started_at": run.started_at,
                    },
                    "session_id": run.session_id,
                    "mode": run.mode,
                }
            )
            backlog.extend(list(run.events))
        if not run.done:
            run.subscribers.add(q)

        async def event_gen() -> AsyncIterator[str]:
            try:
                for item in backlog:
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                if not run.done:
                    while True:
                        ev = await q.get()
                        if ev is None:
                            break
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                # Browser refresh/disconnect only removes this SSE subscriber;
                # the decoupled background SessionRun.task keeps running!
                run.subscribers.discard(q)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def api_sessions_list(_request: Request) -> Response:
        sessions = _list_sessions(state.cfg)
        by_id = {s["id"]: s for s in sessions}
        for s in sessions:
            s["running"] = s["id"] in state.active_runs
        # Include brand-new running chat sessions whose first turn hasn't flushed to disk yet
        for sid, run in state.active_runs.items():
            if run.mode == "chat" and sid not in by_id:
                title = (run.user_message.strip().splitlines()[0][:40] if run.user_message.strip() else "新对话")
                sessions.insert(
                    0,
                    {
                        "id": sid,
                        "title": title,
                        "message_count": 1,
                        "updated_at": run.started_at,
                        "running": True,
                    },
                )
        return JSONResponse({"sessions": sessions})

    async def api_sessions_create(_request: Request) -> Response:
        sid = f"s_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        return JSONResponse({"id": sid})

    async def api_session_get(request: Request) -> Response:
        sid = _safe_session_id(request.path_params.get("session_id"))
        path = state.cfg.sessions_path() / f"{sid}.jsonl"
        run = state.active_runs.get(sid)
        if not path.is_file():
            return JSONResponse(
                {
                    "id": sid,
                    "messages": [],
                    "running": run is not None,
                    "active_user_message": run.user_message if run else None,
                    "started_at": run.started_at if run else None,
                }
            )
        log = SessionLog(path=path)
        return JSONResponse(
            {
                "id": sid,
                "messages": [m.model_dump() for m in log.messages],
                "running": run is not None,
                "active_user_message": run.user_message if run else None,
                "started_at": run.started_at if run else None,
            }
        )

    async def api_session_delete(request: Request) -> Response:
        sid = _safe_session_id(request.path_params.get("session_id"))
        await state.stop_run(sid)
        if sid in state.agents:
            state.agents[sid].reset()
            del state.agents[sid]
        if sid in state.setup_loops:
            state.setup_loops[sid].reset()
            del state.setup_loops[sid]
        path = state.cfg.sessions_path() / f"{sid}.jsonl"
        if path.is_file():
            path.unlink()
        return JSONResponse({"ok": True})

    async def api_chat_stream(request: Request) -> Response:
        body = await request.json()
        message = str(body.get("message") or "").strip()
        raw_images = body.get("images") or []
        images: list[dict[str, str]] = []
        if isinstance(raw_images, list):
            for item in raw_images[:4]:
                if not isinstance(item, dict):
                    continue
                data_url = str(item.get("data_url") or "").strip()
                if not data_url.startswith("data:image/") or ";base64," not in data_url:
                    continue
                if len(data_url) > 12 * 1024 * 1024:
                    return JSONResponse({"error": "单张图片过大（上限约 8MB）"}, status_code=400)
                images.append(
                    {
                        "name": str(item.get("name") or "image.png")[:120],
                        "data_url": data_url,
                    }
                )
        if not message and not images:
            return JSONResponse({"error": "消息或图片不能同时为空"}, status_code=400)
        if not message and images:
            message = "请识别并分析这张图片中的内容。"
        sid = _safe_session_id(body.get("session_id"))
        mode = str(body.get("mode") or "chat").strip().lower()

        if sid in state.active_runs and not state.active_runs[sid].done:
            return JSONResponse({"error": "当前会话正在运行中，请使用中途纠偏或等待完成"}, status_code=409)

        if mode == "setup":
            loop = state.get_setup_loop(sid)
            stream_iter = loop.run_turn(message, images=images)
        else:
            try:
                agent = state.get_agent(sid)
            except Exception as e:
                return JSONResponse(
                    {"error": f"数据源未就绪（可先切换到顶部「配置向导」完成 Impala/Kerberos 配置）: {e}"},
                    status_code=500,
                )
            stream_iter = agent.stream(message, images=images)

        run = state.start_run(sid=sid, mode=mode, message=message, stream_iter=stream_iter)
        return _sse_response_for_run(run, replay=False)

    async def api_chat_events(request: Request) -> Response:
        sid = _safe_session_id(request.path_params.get("session_id"))
        run = state.active_runs.get(sid)
        if run is None:
            async def empty_gen() -> AsyncIterator[str]:
                yield "data: [DONE]\n\n"
            return StreamingResponse(empty_gen(), media_type="text/event-stream")
        return _sse_response_for_run(run, replay=True)

    async def api_chat_stop(request: Request) -> Response:
        body = await request.json()
        sid = _safe_session_id(body.get("session_id"))
        stopped = await state.stop_run(sid)
        return JSONResponse({"ok": True, "stopped": stopped})

    async def api_chat_steer(request: Request) -> Response:
        body = await request.json()
        sid = _safe_session_id(body.get("session_id"))
        mode = str(body.get("mode") or "chat").strip().lower()
        hint = str(body.get("message") or "").strip()
        if not hint:
            return JSONResponse({"ok": False})
        if mode == "setup" and sid in state.setup_loops:
            state.setup_loops[sid].steer(hint)
            return JSONResponse({"ok": True})
        if sid in state.agents:
            state.agents[sid].loop.steer(hint)
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False})

    async def api_ontology_list(_request: Request) -> Response:
        return JSONResponse(_list_ontology_files(state.cfg))

    async def api_ontology_file(request: Request) -> Response:
        rel = (request.query_params.get("path") or "").strip()
        onto_root = state.cfg.ontology_path().resolve()
        target = (onto_root / rel).resolve()
        if not str(target).startswith(str(onto_root)) or not target.is_file():
            return JSONResponse({"error": "文件不存在或无权访问"}, status_code=404)
        return JSONResponse({"path": rel, "content": target.read_text(encoding="utf-8", errors="replace")})

    async def api_ontology_save(request: Request) -> Response:
        body = await request.json()
        rel = str(body.get("path") or "").strip()
        content = body.get("content")
        if not rel or not isinstance(content, str):
            return JSONResponse({"error": "path 和 content 不能为空"}, status_code=400)
        dialect = state.conn.dialect if state.conn is not None else "duckdb"
        store = OntologyStore(state.cfg.ontology_path(), dialect=dialect)
        try:
            saved = await asyncio.to_thread(store.save_human_edit, rel, content)
            rel_out = saved.relative_to(state.cfg.ontology_path().resolve()).as_posix()
            return JSONResponse({"ok": True, "path": rel_out})
        except (OntologyValidationError, SandboxError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_ontology_certify(request: Request) -> Response:
        body = await request.json()
        rel = str(body.get("path") or "").strip()
        content = body.get("content")
        if not rel:
            return JSONResponse({"error": "path 不能为空"}, status_code=400)
        dialect = state.conn.dialect if state.conn is not None else "duckdb"
        store = OntologyStore(state.cfg.ontology_path(), dialect=dialect)
        phys_cols: list[str] | None = None
        m_tbl = re.search(r"table_([^/]+)\.ya?ml$", rel, re.IGNORECASE)
        if m_tbl:
            pc = TableProfileCache(cache_dir=state.cfg.ontology_path() / "_cache")
            prof = pc.get(m_tbl.group(1))
            if prof is not None:
                phys_cols = [col for col, _ in prof.columns]
        try:
            _dest, meta = await asyncio.to_thread(
                store.promote_to_certified,
                rel,
                content if isinstance(content, str) else None,
                phys_cols,
            )
            return JSONResponse({"ok": True, **meta})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except (OntologyValidationError, SandboxError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_table_detail(request: Request) -> Response:
        """Strictly cache-only table schema inspector (never executes live SQL against DB)."""
        raw_name = (request.path_params.get("table_name") or "").strip()
        if not raw_name:
            return JSONResponse({"error": "表名不能为空"}, status_code=400)
        short_tbl = raw_name.split(".")[-1].lower()
        dialect = state.conn.dialect if state.conn is not None else "unknown"

        pc = TableProfileCache(cache_dir=state.cfg.ontology_path() / "_cache")
        prof = pc.get(short_tbl) or pc.get(raw_name.lower())

        onto_root = state.cfg.ontology_path()
        onto_status = None
        onto_path = None
        if (onto_root / "certified" / f"table_{short_tbl}.yaml").is_file():
            onto_status = "certified"
            onto_path = f"certified/table_{short_tbl}.yaml"
        elif (onto_root / "drafts" / f"table_{short_tbl}.yaml").is_file():
            onto_status = "draft"
            onto_path = f"drafts/table_{short_tbl}.yaml"

        if prof is None:
            return JSONResponse(
                {
                    "table": raw_name,
                    "dialect": dialect,
                    "cached": False,
                    "row_count": None,
                    "column_count": 0,
                    "columns": [],
                    "ontology_status": onto_status,
                    "ontology_path": onto_path,
                    "message": "该表尚未探查缓存。为保护数仓性能，点击表名不会主动触发查库；在对话中查询过该表后会自动缓存字段结构。",
                }
            )

        samples_map = {
            k.lower(): [str(x) for x in v[:4]]
            for k, v in (getattr(prof, "samples", None) or {}).items()
        }
        comments_map = {
            k.lower(): str(v)
            for k, v in (getattr(prof, "comments", None) or {}).items()
        }
        cols = [
            {
                "name": str(col_name),
                "type": str(col_type),
                "comment": comments_map.get(str(col_name).lower(), ""),
                "samples": ", ".join(samples_map.get(str(col_name).lower(), [])),
            }
            for col_name, col_type in (prof.columns or [])
        ]
        return JSONResponse(
            {
                "table": prof.table or raw_name,
                "dialect": dialect,
                "cached": True,
                "row_count": getattr(prof, "row_count", None),
                "column_count": len(cols),
                "columns": cols,
                "ontology_status": onto_status,
                "ontology_path": onto_path,
            }
        )

    async def api_skills_list(_request: Request) -> Response:
        reg = SkillRegistry(state.cfg.skills_path(), state.cfg.root_path())
        return JSONResponse({"skills": [s.to_dict() for s in reg.list_skills(include_disabled=True)]})

    async def api_skills_file(request: Request) -> Response:
        rel = (request.query_params.get("path") or "").strip()
        reg = SkillRegistry(state.cfg.skills_path(), state.cfg.root_path())
        try:
            content = reg.read_raw(rel)
            return JSONResponse({"path": rel, "content": content})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def api_skills_save(request: Request) -> Response:
        body = await request.json()
        rel = str(body.get("path") or "").strip()
        content = body.get("content")
        if not rel or not isinstance(content, str):
            return JSONResponse({"error": "path 和 content 不能为空"}, status_code=400)
        reg = SkillRegistry(state.cfg.skills_path(), state.cfg.root_path())
        try:
            saved = reg.save_skill_content(rel, content)
            rel_out = saved.relative_to(reg.skills_dir).as_posix()
            return JSONResponse({"ok": True, "path": rel_out})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_skills_toggle(request: Request) -> Response:
        body = await request.json()
        name = str(body.get("name") or "").strip()
        enabled = bool(body.get("enabled", True))
        reg = SkillRegistry(state.cfg.skills_path(), state.cfg.root_path())
        try:
            spec = reg.set_enabled(name, enabled)
            return JSONResponse({"ok": True, "skill": spec.to_dict()})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def api_data_upload(request: Request) -> Response:
        body = await request.json()
        raw_files = body.get("files") or []
        if not isinstance(raw_files, list) or not raw_files:
            return JSONResponse({"error": "未提供要上传的文件"}, status_code=400)

        data_exts = {".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".json", ".jsonl"}
        sql_exts = {".sql"}
        skill_exts = {".md", ".zip"}
        uploaded: list[dict[str, str]] = []
        installed_skills: list[str] = []
        skipped: list[str] = []
        need_reload = False

        for item in raw_files[:20]:
            if not isinstance(item, dict):
                continue
            orig_name = Path(str(item.get("name") or "")).name
            safe_name = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", orig_name).strip("._")
            if not safe_name:
                continue
            ext = Path(safe_name).suffix.lower()

            b64 = str(item.get("content_base64") or "").strip()
            if "," in b64 and b64.lower().startswith("data:"):
                b64 = b64.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(b64, validate=True)
            except Exception:
                skipped.append(orig_name)
                continue
            if len(raw_bytes) > 50 * 1024 * 1024:
                return JSONResponse({"error": f"文件 {orig_name} 超过 50MB 限制"}, status_code=400)

            if ext in skill_exts:
                reg = SkillRegistry(state.cfg.skills_path(), state.cfg.root_path())
                try:
                    names = reg.install_from_bytes(safe_name, raw_bytes)
                    installed_skills.extend(names)
                    uploaded.append({"name": safe_name, "target": "skills", "path": f"skills/{safe_name}"})
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
                continue

            if ext in data_exts:
                target_dir = state.cfg.root_path() / "data"
                for src in state.cfg.sources:
                    if src.type == "files" and src.paths:
                        cand = state.cfg.resolve_path(src.paths[0])
                        if cand is not None and (cand.is_dir() or not cand.suffix):
                            target_dir = cand
                            break
                bucket = "data"
                need_reload = True
            elif ext in sql_exts:
                target_dir = state.cfg.history_path() or (state.cfg.root_path() / "history")
                bucket = "history"
                need_reload = True
            else:
                skipped.append(orig_name)
                continue

            target_dir.mkdir(parents=True, exist_ok=True)
            dest = (target_dir / safe_name).resolve()
            if not str(dest).startswith(str(target_dir.resolve())):
                continue
            dest.write_bytes(raw_bytes)
            uploaded.append({"name": safe_name, "target": bucket, "path": f"{bucket}/{safe_name}"})

        if not uploaded:
            return JSONResponse(
                {"error": "没有可识别的数据、SQL 或技能文件（支持 .csv/.xlsx/.parquet/.tsv/.json/.sql/.md/.zip）", "skipped": skipped},
                status_code=400,
            )

        if need_reload:
            _ok, tables, conn_err = await asyncio.to_thread(state.reload_source)
        else:
            tables = state.conn.tables() if state.conn is not None and hasattr(state.conn, "tables") else []
            conn_err = state.conn_error
        return JSONResponse(
            {
                "ok": True,
                "uploaded": uploaded,
                "installed_skills": installed_skills,
                "skipped": skipped,
                "tables": tables,
                "conn_error": conn_err,
            }
        )

    async def api_output_download(request: Request) -> Response:
        name = (request.path_params.get("filename") or "").replace("\\", "/").lstrip("/")
        if name.lower().startswith("outputs/"):
            name = name[len("outputs/"):].lstrip("/")
        out_root = state.cfg.outputs_path().resolve()
        target = (out_root / name).resolve()
        if not str(target).startswith(str(out_root)) or not target.is_file():
            return JSONResponse({"error": "导出文件不存在"}, status_code=404)
        force_dl = request.query_params.get("download") == "1"
        if not force_dl and target.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}:
            return FileResponse(target)
        return FileResponse(target, filename=target.name)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/status", api_status, methods=["GET"]),
        Route("/api/source/reload", api_source_reload, methods=["POST"]),
        Route("/api/data/upload", api_data_upload, methods=["POST"]),
        Route("/api/models", api_models, methods=["POST"]),
        Route("/api/config/model", api_update_model, methods=["POST"]),
        Route("/api/sessions", api_sessions_list, methods=["GET"]),
        Route("/api/sessions", api_sessions_create, methods=["POST"]),
        Route("/api/sessions/{session_id}", api_session_get, methods=["GET"]),
        Route("/api/sessions/{session_id}", api_session_delete, methods=["DELETE"]),
        Route("/api/chat/stream", api_chat_stream, methods=["POST"]),
        Route("/api/chat/events/{session_id}", api_chat_events, methods=["GET"]),
        Route("/api/chat/stop", api_chat_stop, methods=["POST"]),
        Route("/api/chat/steer", api_chat_steer, methods=["POST"]),
        Route("/api/ontology", api_ontology_list, methods=["GET"]),
        Route("/api/ontology/file", api_ontology_file, methods=["GET"]),
        Route("/api/ontology/save", api_ontology_save, methods=["POST"]),
        Route("/api/ontology/certify", api_ontology_certify, methods=["POST"]),
        Route("/api/tables/{table_name:path}", api_table_detail, methods=["GET"]),
        Route("/api/skills", api_skills_list, methods=["GET"]),
        Route("/api/skills/file", api_skills_file, methods=["GET"]),
        Route("/api/skills/save", api_skills_save, methods=["POST"]),
        Route("/api/skills/toggle", api_skills_toggle, methods=["POST"]),
        Route("/api/outputs/{filename:path}", api_output_download, methods=["GET"]),
    ]
    return Starlette(routes=routes, lifespan=lifespan)
