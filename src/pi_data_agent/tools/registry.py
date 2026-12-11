"""Agent tools registered into pi-agent-core."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pi_agent_core import AgentTool, AgentToolResult, AgentToolSchema, TextContent

from ..catalog.profile import Catalog, profile_column
from ..config import ProjectConfig
from ..connectors.base import DataConnector
from ..ontology.infer import find_join_path
from ..ontology.models import Ontology
from ..history.rg_search import search_history_code
from .file_tools import OUTPUT_DIR_NAME, list_dir, read_file, write_file
from ..ontology.search import search_ontology
from ..sql_guard import validate_readonly_sql, wrap_limit


@dataclass
class ToolContext:
    cfg: ProjectConfig
    conn: DataConnector
    ontology: Ontology
    catalog: Catalog
    sql_calls: int = 0
    final_answer: str | None = None
    final_sql: str | None = None
    last_executed_sql: str | None = None
    last_sql_error: str | None = None
    known_tables: set[str] = field(default_factory=set)
    rg_calls: int = 0
    rg_log: list[dict[str, Any]] = field(default_factory=list)
    file_log: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.known_tables:
            self.known_tables = {t.name.lower() for t in self.catalog.tables}


def _text(payload: Any) -> AgentToolResult:
    if isinstance(payload, str):
        text = payload
        details = None
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        details = payload
    return AgentToolResult(content=[TextContent(text=text)], details=details)


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> AgentToolSchema:
    return AgentToolSchema(type='object', properties=properties, required=required or [])


MAX_RG_CALLS_PER_QUESTION = 8


def history_rg_available(cfg: ProjectConfig) -> bool:
    root = cfg.history_dir()
    return root is not None and root.is_dir()


def build_tools(ctx: ToolContext) -> list[AgentTool]:
    async def get_schema(tool_call_id, params, cancel_event=None, on_update=None):
        table = (params or {}).get('table')
        if table:
            t = ctx.catalog.table(table)
            if not t:
                return _text({'error': 'unknown table: ' + table, 'tables': [x.name for x in ctx.catalog.tables]})
            return _text(t.model_dump())
        return _text({
            'tables': [
                {
                    'name': t.name,
                    'row_count': t.row_count,
                    'columns': [{'name': c.name, 'data_type': c.data_type} for c in t.columns],
                }
                for t in ctx.catalog.tables
            ]
        })

    async def profile_column_tool(tool_call_id, params, cancel_event=None, on_update=None):
        table = params['table']
        column = params['column']
        t = ctx.catalog.table(table)
        if t:
            for c in t.columns:
                if c.name == column:
                    return _text(c.model_dump())
        # live profile fallback
        info = None
        for tb in ctx.conn.list_tables():
            if tb.name.lower() == table.lower():
                for col in tb.columns:
                    if col.name == column:
                        info = col
                        break
        if info is None:
            return _text({'error': 'column not found'})
        prof = profile_column(ctx.conn, table, column, info.data_type, None, ctx.cfg.limits.profile_sample_rows, info.nullable)
        return _text(prof.model_dump())

    async def search_ontology_tool(tool_call_id, params, cancel_event=None, on_update=None):
        query = params.get('query') or ''
        limit = int(params.get('limit') or 10)
        hits = search_ontology(ctx.ontology, query, limit=limit)
        return _text([
            {'kind': h.kind, 'name': h.name, 'score': h.score, 'snippet': h.snippet, 'payload': h.payload}
            for h in hits
        ])

    async def find_join_path_tool(tool_call_id, params, cancel_event=None, on_update=None):
        left = params['left_table']
        right = params['right_table']
        path = find_join_path(ctx.ontology, left, right)
        if not path:
            return _text({'found': False, 'path': []})
        return _text({
            'found': True,
            'path': [
                {
                    'left_table': r.left_table,
                    'left_column': r.left_column,
                    'right_table': r.right_table,
                    'right_column': r.right_column,
                    'cardinality': r.cardinality,
                }
                for r in path
            ],
        })

    async def run_sql_tool(tool_call_id, params, cancel_event=None, on_update=None):
        if ctx.sql_calls >= ctx.cfg.limits.max_run_sql_per_question:
            return _text({'error': 'run_sql call limit reached'})
        sql = params.get('sql') or ''
        dialect = getattr(ctx.conn, 'dialect', 'duckdb')
        guard = validate_readonly_sql(sql, dialect=dialect)
        if not guard.ok:
            # retry with duckdb/generic
            if dialect != 'duckdb':
                guard = validate_readonly_sql(sql, dialect='duckdb')
            if not guard.ok:
                return _text({'error': guard.error, 'sql': sql})
        # validate table names when known
        unknown = []
        for tname in guard.tables or []:
            if ctx.known_tables and tname.lower() not in ctx.known_tables:
                # allow if matches ignoring case among known
                if not any(tname.lower() == k for k in ctx.known_tables):
                    unknown.append(tname)
        if unknown:
            return _text({
                'error': 'unknown tables: ' + ', '.join(unknown),
                'did_you_mean': sorted(ctx.known_tables),
            })
        limited = wrap_limit(guard.sql, ctx.cfg.limits.max_sql_rows, dialect='duckdb')
        ctx.sql_calls += 1
        ctx.last_executed_sql = limited
        result = ctx.conn.execute(
            limited,
            max_rows=ctx.cfg.limits.max_sql_rows,
            timeout_seconds=ctx.cfg.limits.sql_timeout_seconds,
        )
        if result.error:
            ctx.last_sql_error = result.error
            return _text({'error': result.error, 'sql': limited, 'hint': '请根据 error 修正 SQL 后再次调用 run_sql'})
        return _text({
            'sql': limited,
            'columns': result.columns,
            'rows': result.rows,
            'truncated': result.truncated,
            'text': result.to_text(max_rows=20),
        })

    async def submit_answer_tool(tool_call_id, params, cancel_event=None, on_update=None):
        answer = params.get('answer') or ''
        sql = params.get('sql')
        ctx.final_answer = answer
        ctx.final_sql = sql
        return _text({'submitted': True, 'answer': answer, 'sql': sql})

    async def rg_tool(tool_call_id, params, cancel_event=None, on_update=None):
        if ctx.rg_calls >= MAX_RG_CALLS_PER_QUESTION:
            return _text({'error': 'rg 调用次数已达上限（每题 %d 次），请根据已有结果作答' % MAX_RG_CALLS_PER_QUESTION})
        ctx.rg_calls += 1
        root = ctx.cfg.history_dir()
        res = search_history_code(root, params or {})
        p = params or {}
        ctx.rg_log.append({
            'pattern': p.get('pattern'),
            'regex': p.get('regex'),
            'glob': p.get('glob'),
            'path': p.get('path'),
            'ok': res.ok,
            'engine': res.engine,
            'match_count': res.match_count,
            'error': res.error,
        })
        return _text(res.text)

    def _hist():
        h = ctx.cfg.history_dir()
        return str(h) if h is not None else None

    async def read_file_tool(tool_call_id, params, cancel_event=None, on_update=None):
        p = params or {}
        res = read_file(p.get('path'), ctx.cfg.project_dir, _hist(), offset=p.get('offset'), limit=p.get('limit'))
        ctx.file_log.append({'tool': 'read_file', 'path': p.get('path'), 'ok': res.get('ok'), 'error': res.get('error')})
        return _text(res['text'] if res.get('ok') else {'error': res.get('error')})

    async def list_dir_tool(tool_call_id, params, cancel_event=None, on_update=None):
        p = params or {}
        res = list_dir(p.get('path'), ctx.cfg.project_dir, _hist())
        ctx.file_log.append({'tool': 'list_dir', 'path': p.get('path'), 'ok': res.get('ok'), 'error': res.get('error')})
        return _text(res['text'] if res.get('ok') else {'error': res.get('error')})

    async def write_file_tool(tool_call_id, params, cancel_event=None, on_update=None):
        p = params or {}
        res = write_file(
            p.get('path'),
            p.get('content'),
            ctx.cfg.project_dir,
            _hist(),
            overwrite=p.get('overwrite', True),
        )
        ctx.file_log.append({'tool': 'write_file', 'path': p.get('path'), 'ok': res.get('ok'), 'written': res.get('path'), 'error': res.get('error')})
        return _text(res)

    tools = [
        AgentTool(
            name='get_schema',
            description='获取数据表与列的 schema。可指定 table，不指定则返回全部表摘要。',
            label='get_schema',
            parameters=_schema({'table': {'type': 'string', 'description': '可选表名'}}),
            execute=get_schema,
        ),
        AgentTool(
            name='profile_column',
            description='查看某列的 profiling：空值率、distinct、样本、范围等。',
            label='profile_column',
            parameters=_schema(
                {
                    'table': {'type': 'string'},
                    'column': {'type': 'string'},
                },
                ['table', 'column'],
            ),
            execute=profile_column_tool,
        ),
        AgentTool(
            name='search_ontology',
            description='按名称/同义词/子串检索业务本体（概念、映射、关系、指标）。支持中文。',
            label='search_ontology',
            parameters=_schema(
                {
                    'query': {'type': 'string'},
                    'limit': {'type': 'integer'},
                },
                ['query'],
            ),
            execute=search_ontology_tool,
        ),
        AgentTool(
            name='find_join_path',
            description='查找两张表之间的 join 路径（基于已验证的本体关系）。',
            label='find_join_path',
            parameters=_schema(
                {
                    'left_table': {'type': 'string'},
                    'right_table': {'type': 'string'},
                },
                ['left_table', 'right_table'],
            ),
            execute=find_join_path_tool,
        ),
        AgentTool(
            name='run_sql',
            description='执行只读 SQL（仅 SELECT/WITH）。禁止写入、DDL、COPY、ATTACH、PRAGMA、read_csv/read_parquet。出错时请根据返回 error 修正后重试。',
            label='run_sql',
            parameters=_schema({'sql': {'type': 'string', 'description': '只读 SQL'}}, ['sql']),
            execute=run_sql_tool,
        ),
        AgentTool(
            name='submit_answer',
            description='提交最终中文答案。answer 为给用户的结论；sql 为得出该结论所依据的最终 SELECT。数据不足时也要调用并说明原因。',
            label='submit_answer',
            parameters=_schema(
                {
                    'answer': {'type': 'string'},
                    'sql': {'type': 'string'},
                },
                ['answer'],
            ),
            execute=submit_answer_tool,
        ),
    ]
    tools.append(
        AgentTool(
            name='read_file',
            description=(
                '读取文本文件。只能读取两个位置：当前会话/项目的工作目录，以及配置的历史查询代码目录；'
                '相对路径相对于会话工作目录，历史代码目录中的文件可用 history:相对路径 或该目录下的绝对路径。'
                '支持 .sql .py .txt .md .hql .hive .yaml .json .csv；拒绝二进制文件、.env 和密钥类文件。'
                '不允许 .. 越界、这两个目录以外的绝对路径或指向目录外的符号链接。'
                '大文件用 offset（起始行，从 1 开始）和 limit（行数）分段读取，单次返回有大小上限。'
                '历史代码只用于理解口径，不要照抄或拼接为 SQL。'
            ),
            label='read_file',
            parameters=_schema(
                {
                    'path': {'type': 'string', 'description': '文件路径'},
                    'offset': {'type': 'integer', 'description': '起始行号，从 1 开始，默认 1'},
                    'limit': {'type': 'integer', 'description': '读取行数，默认 400，最多 2000'},
                },
                ['path'],
            ),
            execute=read_file_tool,
        )
    )
    tools.append(
        AgentTool(
            name='list_dir',
            description=(
                '列出可读取目录中的文件：当前会话/项目的工作目录和历史查询代码目录。'
                '不传 path 时列出这两个目录；path 可为其中的子目录（历史代码目录用 history: 或 history:.）。'
                '不能列出这两个目录以外的位置。'
            ),
            label='list_dir',
            parameters=_schema({'path': {'type': 'string', 'description': '可选，要列出的目录'}}),
            execute=list_dir_tool,
        )
    )
    tools.append(
        AgentTool(
            name='write_file',
            description=(
                '把文本写入当前会话/项目的输出目录 outputs/（path 相对于 outputs/，也可写成 outputs/文件名）。'
                '只能在 outputs/ 内新建或覆盖文件；不能写到其他位置，也不能修改数据源文件（csv/parquet/sqlite）、'
                '历史代码、本体文件、配置文件或程序代码。不允许 .. 越界或符号链接逃逸。'
                '允许后缀：.txt .md .csv .json .sql .yaml .yml；内容上限 200000 字符。返回写入后的路径。'
                '仅在用户需要保存结果或用户要求写文件时使用。'
            ),
            label='write_file',
            parameters=_schema(
                {
                    'path': {'type': 'string', 'description': 'outputs/ 内的文件路径'},
                    'content': {'type': 'string', 'description': '要写入的文本内容'},
                    'overwrite': {'type': 'boolean', 'description': '文件已存在时是否覆盖，默认 true'},
                },
                ['path', 'content'],
            ),
            execute=write_file_tool,
        )
    )
    if history_rg_available(ctx.cfg):
        tools.append(
            AgentTool(
                name='rg',
                description=(
                    '在历史查询代码目录中做只读的 rg（ripgrep 风格）搜索，用于查找业务口径。'
                    '仅当提示中已给出的历史代码参考不足以理解口径、或口径对不上问题时才需要调用；可换关键词（同义词、表名、字段名、状态值）多次搜索。'
                    '返回匹配文件的相对路径、行号和前后若干行上下文（":" 为匹配行，"-" 为上下文行）。'
                    'pattern 默认按字面匹配；regex=true 时按 Python 正则匹配。glob 可限定文件，如 *.sql。'
                    'path 可限定历史代码目录内的子目录或文件，不能访问该目录以外的文件。'
                    '搜索结果只用于理解口径，不要照抄或拼接为 SQL。'
                ),
                label='rg',
                parameters=_schema(
                    {
                        'pattern': {'type': 'string', 'description': '要搜索的关键词或正则'},
                        'regex': {'type': 'boolean', 'description': '是否把 pattern 当作正则，默认 false（字面匹配）'},
                        'glob': {'type': 'string', 'description': '可选文件名模式，如 *.sql、*.py'},
                        'path': {'type': 'string', 'description': '可选，历史代码目录内的相对子目录或文件'},
                        'context_lines': {'type': 'integer', 'description': '匹配行前后的上下文行数，默认 3，最多 10'},
                        'max_matches': {'type': 'integer', 'description': '最多返回的匹配行数，默认 20，最多 50'},
                        'ignore_case': {'type': 'boolean', 'description': '是否忽略大小写，默认 false'},
                    },
                    ['pattern'],
                ),
                execute=rg_tool,
            )
        )
    return tools
