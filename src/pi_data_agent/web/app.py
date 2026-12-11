"""FastAPI web application for pi-data-agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..connectors.factory import open_connector
from ..ontology.models import Ontology
from ..ontology.search import search_ontology
from ..ontology.store import load_ontology, save_ontology
from ..catalog.profile import load_catalog
from .session_store import store

STATIC_DIR = Path(__file__).resolve().parent / 'static'
ALLOWED_UPLOAD_SUFFIX = {'.csv', '.parquet', '.pq', '.sqlite', '.db'}

app = FastAPI(title='pi-data-agent', version=__version__)


class AskBody(BaseModel):
    question: str
    reset: bool = False


class SearchBody(BaseModel):
    query: str
    limit: int = 10


class SourcesBody(BaseModel):
    paths: list[str] = Field(default_factory=list)


class OntologyPatch(BaseModel):
    # simple status updates: [{kind, target, status}]
    updates: list[dict[str, Any]] = Field(default_factory=list)


def _session(sid: str):
    try:
        return store.get(sid)
    except KeyError as e:
        raise HTTPException(status_code=404, detail='session not found') from e


@app.get('/api/health')
def health() -> dict[str, Any]:
    return {'ok': True, 'version': __version__}


@app.post('/api/session')
def create_session() -> dict[str, Any]:
    st = store.create()
    return {
        'session_id': st.id,
        'model': st.public_model(),
        'files': store.list_files(st),
        'sources': st.cfg.sources,
    }


@app.get('/api/session/{sid}')
def get_session(sid: str) -> dict[str, Any]:
    st = _session(sid)
    ont = load_ontology(st.cfg.ontology_file())
    cat = load_catalog(st.cfg.catalog_file())
    return {
        'session_id': st.id,
        'model': st.public_model(),
        'files': store.list_files(st),
        'sources': st.cfg.sources,
        'has_ontology': st.cfg.ontology_file().exists(),
        'ontology_summary': {
            'concepts': len(ont.concepts),
            'mappings': len(ont.mappings),
            'relationships': len(ont.relationships),
            'metrics': len(ont.metrics),
            'review_queue': len(ont.review_queue),
            'tables': len(cat.tables),
            'inferred_tables': list((ont.meta or {}).get('inferred_tables') or []),
        },
        'history_code_dir': st.cfg.history_code_dir,
        'retrieval_algorithm': st.cfg.retrieval_algorithm,
        'last_progressive': getattr(st, 'last_progressive', None),
        'impala_hint': {
            'supported': True,
            'note': '本机未连接 Impala。可将 JDBC 配置写入会话配置；驱动 jar 需自行放入 drivers/。',
            'example': {
                'type': 'impala',
                'jdbc_url': 'jdbc:impala://host:21050/default',
                'driver_jar': 'drivers/ImpalaJDBC42.jar',
                'password_env': 'IMPALA_PASSWORD',
            },
        },
    }


@app.get('/api/session/{sid}/tables')
def list_tables(sid: str) -> dict[str, Any]:
    st = _session(sid)
    conn = open_connector(st.cfg)
    try:
        tables = [
            {
                'name': t.name,
                'columns': [{'name': c.name, 'data_type': c.data_type} for c in t.columns],
            }
            for t in conn.list_tables()
        ]
        return {'tables': tables}
    finally:
        conn.close()


@app.post('/api/session/{sid}/sources/sample')
def use_sample(sid: str) -> dict[str, Any]:
    st = _session(sid)
    store.set_file_sources(st, ['data/sample'])
    return {'ok': True, 'sources': st.cfg.sources, 'files': store.list_files(st)}


@app.post('/api/session/{sid}/sources')
def set_sources(sid: str, body: SourcesBody) -> dict[str, Any]:
    st = _session(sid)
    try:
        store.set_file_sources(st, body.paths)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {'ok': True, 'sources': st.cfg.sources}


@app.post('/api/session/{sid}/upload')
async def upload(sid: str, file: UploadFile = File(...)) -> dict[str, Any]:
    st = _session(sid)
    name = Path(file.filename or 'upload.bin').name
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIX:
        raise HTTPException(status_code=400, detail='only csv/parquet/sqlite allowed')
    if '..' in name or '/' in name or '\\' in name:
        raise HTTPException(status_code=400, detail='invalid filename')
    dest = st.root / 'uploads' / name
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail='file too large (>50MB)')
    dest.write_bytes(data)
    # switch source to uploads + sample if needed
    paths = ['uploads']
    if (st.root / 'data' / 'sample').exists():
        # keep only uploads as active source after user upload intent
        paths = ['uploads']
    store.set_file_sources(st, paths)
    return {'ok': True, 'file': str(dest.relative_to(st.root)), 'files': store.list_files(st), 'sources': st.cfg.sources}


@app.post('/api/session/{sid}/infer')
async def infer(sid: str, use_llm: bool = True) -> dict[str, Any]:
    st = _session(sid)
    async with st.lock:
        try:
            ont = await store.infer(st, use_llm=use_llm)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e)[:500]) from e
    return {
        'ok': True,
        'ontology': ont.model_dump(),
        'model': st.public_model(),
    }



class ProgressiveBody(BaseModel):
    question: str
    use_llm: bool = True


class HistorySearchBody(BaseModel):
    query: str
    limit: int = 5
    algorithm: str | None = None
    compare: bool = False


@app.post('/api/session/{sid}/progressive')
async def progressive(sid: str, body: ProgressiveBody) -> dict[str, Any]:
    st = _session(sid)
    q = (body.question or '').strip()
    if not q:
        raise HTTPException(status_code=400, detail='empty question')
    async with st.lock:
        try:
            info = await store.progressive(st, q, use_llm=body.use_llm)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e)[:500]) from e
    ont = load_ontology(st.cfg.ontology_file())
    return {'ok': True, 'progressive': info, 'ontology': ont.model_dump(), 'model': st.public_model()}


@app.post('/api/session/{sid}/history-search')
def history_search(sid: str, body: HistorySearchBody) -> dict[str, Any]:
    st = _session(sid)
    from ..history.corpus import load_history_corpus
    from ..history.retrievers import HistoryIndex

    root = st.cfg.history_dir()
    if root is None:
        raise HTTPException(status_code=400, detail='未配置历史代码目录')
    docs = load_history_corpus(root)
    index = HistoryIndex(docs)
    algo = body.algorithm or st.cfg.retrieval_algorithm or 'rrf'
    if body.compare:
        compared = index.compare(body.query, limit=body.limit)
        return {
            'docs': len(docs),
            'compare': {
                name: {
                    'elapsed_ms': res.elapsed_ms,
                    'hits': [
                        {
                            'doc_id': h.doc_id,
                            'path': h.path,
                            'title': h.title,
                            'score': h.score,
                            'rank': h.rank,
                            'snippet': h.snippet,
                            'content': h.content,
                            'content_truncated': h.content_truncated,
                            'chunk_index': h.chunk_index,
                            'chunk_count': h.chunk_count,
                            'tables': h.tables,
                        }
                        for h in res.hits
                    ],
                }
                for name, res in compared.items()
            },
        }
    res = index.search(body.query, algorithm=algo, limit=body.limit)  # type: ignore[arg-type]
    return {
        'docs': len(docs),
        'algorithm': res.algorithm,
        'elapsed_ms': res.elapsed_ms,
        'hits': [
            {
                'doc_id': h.doc_id,
                'path': h.path,
                'title': h.title,
                'score': h.score,
                'rank': h.rank,
                            'snippet': h.snippet,
                            'content': h.content,
                            'content_truncated': h.content_truncated,
                            'chunk_index': h.chunk_index,
                            'chunk_count': h.chunk_count,
                            'tables': h.tables,
            }
            for h in res.hits
        ],
    }


@app.get('/api/session/{sid}/ontology')
def get_ontology(sid: str) -> dict[str, Any]:
    st = _session(sid)
    ont = load_ontology(st.cfg.ontology_file())
    return {'ontology': ont.model_dump()}


@app.patch('/api/session/{sid}/ontology')
def patch_ontology(sid: str, body: OntologyPatch) -> dict[str, Any]:
    st = _session(sid)
    ont = load_ontology(st.cfg.ontology_file())
    for u in body.updates:
        kind = u.get('kind')
        target = u.get('target')
        status = u.get('status')
        if status not in {'draft', 'reviewed', 'certified'}:
            continue
        if kind == 'concept':
            for c in ont.concepts:
                if c.name == target:
                    c.status = status
        elif kind == 'relationship':
            for r in ont.relationships:
                if r.name == target:
                    r.status = status
        elif kind == 'metric':
            for m in ont.metrics:
                if m.name == target:
                    m.status = status
        elif kind == 'mapping':
            for m in ont.mappings:
                key = '%s.%s' % (m.table, m.column)
                if key == target or m.column == target:
                    m.status = status
        elif kind == 'review':
            for item in ont.review_queue:
                if item.target == target:
                    item.status = status
    save_ontology(ont, st.cfg.ontology_file())
    store.close_chat(st)
    return {'ok': True, 'ontology': ont.model_dump()}


@app.post('/api/session/{sid}/search')
def search(sid: str, body: SearchBody) -> dict[str, Any]:
    st = _session(sid)
    ont = load_ontology(st.cfg.ontology_file())
    hits = search_ontology(ont, body.query, limit=body.limit)
    return {
        'hits': [
            {'kind': h.kind, 'name': h.name, 'score': h.score, 'snippet': h.snippet, 'payload': h.payload}
            for h in hits
        ]
    }


@app.post('/api/session/{sid}/ask')
async def ask(sid: str, body: AskBody) -> dict[str, Any]:
    st = _session(sid)
    q = (body.question or '').strip()
    if not q:
        raise HTTPException(status_code=400, detail='empty question')
    progressive_info: dict[str, Any] | None = None
    async with st.lock:
        try:
            progressive_info = await store.progressive(st, q, use_llm=True)
        except Exception as e:
            raise HTTPException(status_code=500, detail='渐进式本体推断失败: ' + str(e)[:400]) from e
        if body.reset:
            store.reset_chat(st)
        try:
            # chat session must reload ontology after progressive update
            store.close_chat(st)
            session = store.ensure_chat(st)
            result = await session.ask(q)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e)[:500]) from e
    newly = (progressive_info or {}).get('newly_inferred_tables') or []
    return {
        'answer': result.get('answer'),
        'sql': result.get('sql'),
        'sql_preview': result.get('sql_preview'),
        'sql_calls': result.get('sql_calls'),
        'tool_trace': result.get('tool_trace'),
        'mock': False,
        'auto_inferred': bool(newly),
        'progressive': progressive_info,
        'model': st.public_model(),
    }


@app.post('/api/session/{sid}/chat/reset')
def chat_reset(sid: str) -> dict[str, Any]:
    st = _session(sid)
    store.reset_chat(st)
    return {'ok': True}


@app.get('/')
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / 'index.html')


app.mount('/static', StaticFiles(directory=str(STATIC_DIR)), name='static')


def create_app() -> FastAPI:
    return app
