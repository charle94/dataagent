"""In-memory session store with isolated project dirs."""

from __future__ import annotations

import asyncio
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent_runtime import DataAgentSession, open_session
from ..catalog.profile import build_catalog, load_catalog, save_catalog
from ..config import ModelConfig, ProjectConfig, save_config
from ..connectors.factory import open_connector
from ..llm.openai_compat import make_llm_fn
from ..ontology.infer import infer_ontology
from ..ontology.models import Ontology
from ..ontology.search import search_ontology
from ..ontology.store import load_ontology, save_ontology
from ..ontology.progressive import progressive_infer
from ..history.retrievers import DEFAULT_ALGORITHM

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
SAMPLE_DATA = PACKAGE_ROOT / 'examples' / 'sample_data'
WEB_ROOT = Path('/workspace/pi-data-agent/web-data')


def default_model_config() -> ModelConfig:
    return ModelConfig(
        base_url='https://api.deepseek.com',
        api_key_env='DEEPSEEK_API_KEY',
        model='deepseek-flash',
        reasoning_effort='max',
        thinking_enabled=True,
        max_tokens=65536,
        timeout_seconds=600.0,
    )


@dataclass
class SessionState:
    id: str
    root: Path
    cfg: ProjectConfig
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    chat_session: DataAgentSession | None = None
    created_at: float = 0.0
    last_progressive: dict[str, Any] | None = None

    def public_model(self) -> dict[str, Any]:
        m = self.cfg.model
        return {
            'base_url': m.base_url,
            'model': m.model,
            'api_key_env': m.api_key_env,
            'api_key_configured': bool(m.resolve_api_key()),
            'reasoning_effort': m.reasoning_effort,
            'thinking_enabled': m.thinking_enabled,
            'max_tokens': m.max_tokens,
            'timeout_seconds': m.timeout_seconds,
        }


class SessionStore:
    def __init__(self, root: Path | None = None):
        self.root = root or WEB_ROOT
        self.root.mkdir(parents=True, exist_ok=True)
        self._sessions: dict[str, SessionState] = {}
        self._guard = threading.Lock()

    def create(self) -> SessionState:
        sid = uuid.uuid4().hex
        path = self.root / sid
        path.mkdir(parents=True, exist_ok=True)
        (path / 'data').mkdir(exist_ok=True)
        (path / 'ontology').mkdir(exist_ok=True)
        (path / 'uploads').mkdir(exist_ok=True)
        (path / 'drivers').mkdir(exist_ok=True)
        # default to sample data copy
        sample_dest = path / 'data' / 'sample'
        if SAMPLE_DATA.exists() and not sample_dest.exists():
            shutil.copytree(SAMPLE_DATA, sample_dest)
        hist = None
        pkg_hist = PACKAGE_ROOT / 'examples' / 'history_code'
        if pkg_hist.exists():
            hist = str(pkg_hist)
        cfg = ProjectConfig(
            project_dir=str(path),
            sources=[{'type': 'files', 'paths': ['data/sample']}],
            model=default_model_config(),
            history_code_dir=hist,
            retrieval_algorithm='rrf',
        )
        save_config(cfg, path / 'pi-data-agent.yaml')
        st = SessionState(id=sid, root=path, cfg=cfg)
        with self._guard:
            self._sessions[sid] = st
        return st

    def get(self, sid: str) -> SessionState:
        with self._guard:
            st = self._sessions.get(sid)
        if st is None:
            # revive from disk if present
            path = self.root / sid
            if not path.exists():
                raise KeyError(sid)
            from ..config import load_config
            cfg = load_config(path / 'pi-data-agent.yaml', project_dir=path)
            cfg.model = default_model_config()
            st = SessionState(id=sid, root=path, cfg=cfg)
            with self._guard:
                self._sessions[sid] = st
        return st

    def close_chat(self, st: SessionState) -> None:
        if st.chat_session is not None:
            try:
                st.chat_session.conn.close()
            except Exception:
                pass
            st.chat_session = None

    def reset_chat(self, st: SessionState) -> None:
        self.close_chat(st)

    def ensure_chat(self, st: SessionState) -> DataAgentSession:
        if st.chat_session is None:
            st.chat_session = open_session(st.cfg, use_mock=False)
        return st.chat_session

    def list_files(self, st: SessionState) -> list[dict[str, Any]]:
        files = []
        for base_name in ('data', 'uploads'):
            base = st.root / base_name
            if not base.exists():
                continue
            for p in sorted(base.rglob('*')):
                if p.is_file() and p.suffix.lower() in {'.csv', '.parquet', '.pq', '.sqlite', '.db'}:
                    files.append({
                        'path': str(p.relative_to(st.root)),
                        'name': p.name,
                        'size': p.stat().st_size,
                    })
        return files

    def set_file_sources(self, st: SessionState, paths: list[str]) -> None:
        # only allow paths under session root
        safe = []
        for raw in paths:
            p = (st.root / raw).resolve()
            if not str(p).startswith(str(st.root.resolve())):
                raise ValueError('path escapes session root')
            if not p.exists():
                raise FileNotFoundError(raw)
            safe.append(str(p.relative_to(st.root)))
        st.cfg.sources = [{'type': 'files', 'paths': safe or ['data/sample']}]
        save_config(st.cfg, st.root / 'pi-data-agent.yaml')
        self.close_chat(st)

    async def infer(self, st: SessionState, use_llm: bool = True) -> Ontology:
        self.close_chat(st)
        conn = open_connector(st.cfg)
        try:
            catalog = build_catalog(conn, sample_rows=st.cfg.limits.profile_sample_rows)
            save_catalog(catalog, st.cfg.catalog_file())
            llm = make_llm_fn(st.cfg.model) if use_llm else None
            ontology = await infer_ontology(conn, catalog, llm=llm)
            save_ontology(ontology, st.cfg.ontology_file())
            return ontology
        finally:
            conn.close()

    async def progressive(self, st: SessionState, question: str, use_llm: bool = True) -> dict:
        """Run progressive ontology inference for a question; update ontology on disk."""
        self.close_chat(st)
        conn = open_connector(st.cfg)
        try:
            if st.cfg.catalog_file().exists():
                catalog = load_catalog(st.cfg.catalog_file())
            else:
                catalog = build_catalog(conn, sample_rows=st.cfg.limits.profile_sample_rows)
                save_catalog(catalog, st.cfg.catalog_file())
            ontology = load_ontology(st.cfg.ontology_file()) if st.cfg.ontology_file().exists() else Ontology()
            llm = make_llm_fn(st.cfg.model) if use_llm else None
            algo = st.cfg.retrieval_algorithm or DEFAULT_ALGORITHM
            result = await progressive_infer(
                conn,
                catalog,
                ontology,
                question=question,
                history_dir=st.cfg.history_dir(),
                llm=llm,
                algorithm=algo,  # type: ignore[arg-type]
            )
            save_ontology(result.ontology, st.cfg.ontology_file())
            payload = result.public_dict()
            st.last_progressive = payload  # type: ignore[attr-defined]
            return payload
        finally:
            conn.close()


store = SessionStore()

