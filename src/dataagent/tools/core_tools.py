"""5 atomic tools: run_sql, run_python, rg, read_file, write_file."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import ProjectConfig
from ..data.base import DataConnector
from ..data.cache import DatasetCache
from ..data.profile_cache import TableProfileCache
from ..data.sql_guard import validate_readonly_sql, wrap_limit
from ..kernel.types import ToolResult, ToolSpec
from ..ontology import OntologyStore, OntologyValidationError
from .python_runner import run_python_sandboxed
from .rg_engine import run_rg
from .sandbox import (
    READABLE_SUFFIXES,
    NamedRoot,
    SandboxError,
    is_secret_name,
    is_within,
    mask_secrets,
    resolve_read_path,
    resolve_write_path,
)

READ_MAX_CHARS = 20_000
READ_MAX_BYTES = 10 * 1024 * 1024
WRITE_MAX_CHARS = 200_000


_SIMPLE_DESCRIBE_RE = re.compile(
    r"^\s*(?:describe|desc)\s+(?:(?:formatted|extended)\s+)?([`\"']?[\w\-]+[`\"']?(?:\.[`\"']?[\w\-]+[`\"']?)?)\s*$",
    re.IGNORECASE,
)
_SHOW_PARTITIONS_RE = re.compile(r"^\s*show\s+partitions\s+[`\"']?([\w.\-]+)[`\"']?\s*$", re.IGNORECASE)


def _rotate_cache_dir(cache_dir: Path, keep: int = 30) -> None:
    try:
        files = sorted(cache_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


@dataclass
class ToolRuntime:
    cfg: ProjectConfig
    conn: DataConnector
    cache: DatasetCache = field(default_factory=DatasetCache)
    known_tables: set[str] = field(default_factory=set)
    profile_cache: TableProfileCache | None = None
    ontology_store: OntologyStore | None = None
    skip_table_discovery: bool = False

    def __post_init__(self) -> None:
        if not self.known_tables and not self.skip_table_discovery:
            self.known_tables = {t.lower() for t in self.conn.list_table_names()}
        if self.profile_cache is None:
            ttl = 86400.0 if self.conn.dialect == "hive" else 3600.0
            self.profile_cache = TableProfileCache(
                cache_dir=self.cfg.ontology_path() / "_cache",
                ttl_seconds=ttl,
            )
        if self.ontology_store is None:
            self.ontology_store = OntologyStore(
                ontology_root=self.cfg.ontology_path(),
                dialect=self.conn.dialect,
            )

    def read_roots(self) -> list[NamedRoot]:
        roots: list[NamedRoot] = []
        candidates: list[tuple[str, Path | None]] = [
            ("ontology", self.cfg.ontology_path()),
            ("history", self.cfg.history_path()),
            ("skills", self.cfg.skills_path()),
            ("outputs", self.cfg.outputs_path()),
        ]
        # Expose configured local files directories as read-only data/ root (for Excel / encrypted Excel reading)
        data_dirs: list[Path] = []
        default_data_dir = self.cfg.root_path() / "data"
        if default_data_dir.is_dir():
            data_dirs.append(default_data_dir)
        for src in self.cfg.sources:
            if src.type == "files":
                for raw_p in src.paths:
                    rp = self.cfg.resolve_path(raw_p)
                    if rp is None:
                        continue
                    d = rp if rp.is_dir() else rp.parent
                    if d.is_dir() and d not in data_dirs:
                        data_dirs.append(d)
        for idx, d in enumerate(data_dirs):
            lbl = "data" if idx == 0 else f"data_{idx + 1}"
            candidates.append((lbl, d))
        seen: set[Path] = set()
        for label, p in candidates:
            if p is not None and p.is_dir():
                real = p.resolve()
                if real not in seen:
                    roots.append(NamedRoot(label=label, path=real))
                    seen.add(real)
        return roots


def _looks_binary(data: bytes) -> bool:
    sample = data[:8192]
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError as e:
        return e.start < len(sample) - 4


def _read_path_sync(roots: list[NamedRoot], raw_path: str, offset: int, limit: int) -> ToolResult:
    if raw_path.strip() in ("", ".", "./"):
        lines = ["可用工作区目录："]
        for r in roots:
            count = sum(1 for _ in r.path.rglob("*") if _.is_file() and not _.name.startswith("."))
            lines.append(f"- {r.label}/ ({count} 个文件)")
        return ToolResult(content="\n".join(lines))

    try:
        root, real = resolve_read_path(raw_path, roots)
    except SandboxError as e:
        return ToolResult(content=str(e), is_error=True)

    # Directory listing handled seamlessly inside read_file (no extra list_dir tool needed)
    if real.is_dir():
        entries: list[str] = [f"目录 {root.label}/{real.relative_to(root.path).as_posix() if real != root.path else ''}:"]
        shown = 0
        for dirpath, dirnames, filenames in os.walk(real, followlinks=False):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".") and is_within(root.path, (Path(dirpath) / d).resolve(strict=False))
            )
            depth = len(Path(dirpath).resolve().relative_to(real).parts)
            if depth >= 3:
                dirnames[:] = []
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if fn.startswith(".") or is_secret_name(fp):
                    continue
                try:
                    fr = fp.resolve(strict=True)
                    if not is_within(root.path, fr) or not fr.is_file():
                        continue
                except OSError:
                    continue
                rel = f"{root.label}/{fr.relative_to(root.path).as_posix()}"
                entries.append(f"  {rel}")
                shown += 1
                if shown >= 200:
                    entries.append("  …（条目过多已截断）")
                    return ToolResult(content="\n".join(entries))
        if shown == 0:
            entries.append("  (空目录)")
        return ToolResult(content="\n".join(entries))

    if is_secret_name(real):
        return ToolResult(content="拒绝读取：可能包含密钥或环境变量文件", is_error=True)
    if real.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        rel_hint = f"{root.label}/{real.relative_to(root.path).as_posix()}"
        return ToolResult(
            content=(
                f"Excel 文件 `{rel_hint}` 为二进制格式，不能用 read_file 直接按文本读取。"
                f"请改用 `run_python` 调用 `list_excel_sheets('{rel_hint}', password=...)` "
                f"或 `read_excel('{rel_hint}', password=...)`（支持普通与加密 Excel）。"
            ),
            is_error=True,
        )
    if real.suffix.lower() not in READABLE_SUFFIXES:
        return ToolResult(
            content=f"拒绝读取：不支持的后缀 {real.suffix or '(无)'}，仅支持文本文件",
            is_error=True,
        )
    if real.stat().st_size > READ_MAX_BYTES:
        return ToolResult(content="拒绝读取：文件超过 10MB 上限", is_error=True)

    data = real.read_bytes()
    if _looks_binary(data):
        return ToolResult(content="拒绝读取：检测到二进制内容", is_error=True)

    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    total = len(lines)
    start = max(1, min(offset, max(total, 1)))
    max_lines = max(1, min(limit, 500))

    chunk: list[str] = []
    chars = 0
    idx = start - 1
    while idx < total and len(chunk) < max_lines:
        ln = lines[idx]
        if len(ln) > 1500:
            ln = ln[:1500] + " …"
        if chars + len(ln) + 1 > READ_MAX_CHARS and chunk:
            break
        chunk.append(f"{idx + 1:5d}| {ln}")
        chars += len(ln) + 1
        idx += 1

    end = start - 1 + len(chunk)
    rel = f"{root.label}/{real.relative_to(root.path).as_posix()}"
    header = f"文件 {rel}（共 {total} 行，显示 {start}-{end} 行）"
    if end < total:
        header += f"；可用 offset={end + 1} 继续读取"
    return ToolResult(content=header + "\n" + mask_secrets("\n".join(chunk)))


def _write_path_sync(
    cfg: ProjectConfig, raw_path: str, content: str, overwrite: bool
) -> ToolResult:
    if not isinstance(content, str):
        return ToolResult(content="content 必须是字符串", is_error=True)
    if len(content) > WRITE_MAX_CHARS or "\x00" in content:
        return ToolResult(content="内容非法或超过 200,000 字符上限", is_error=True)

    outputs_root = cfg.outputs_path()
    drafts_root = cfg.ontology_path() / "drafts"
    try:
        zone, base, target = resolve_write_path(raw_path, outputs_root, drafts_root)
    except SandboxError as e:
        return ToolResult(content=str(e), is_error=True)

    if target.exists() and target.is_dir():
        return ToolResult(content=f"目标是目录而非文件: {raw_path}", is_error=True)
    existed = target.exists()
    if existed and not overwrite:
        return ToolResult(content=f"文件已存在且 overwrite=false: {raw_path}", is_error=True)

    target.parent.mkdir(parents=True, exist_ok=True)
    if not is_within(base, target.parent.resolve(strict=True)):
        return ToolResult(content="拒绝写入：父目录解析后越界", is_error=True)

    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(target), flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    rel = f"{zone}/{target.relative_to(base).as_posix()}"
    return ToolResult(
        content=f"已写入 {rel}（{len(content.encode('utf-8'))} 字节）",
        meta={"path": rel, "overwritten": existed},
    )


def build_core_tools(rt: ToolRuntime) -> list[ToolSpec]:
    """Build the 4 minimalist atomic tools."""

    async def exec_run_sql(args: dict[str, Any]) -> ToolResult:
        sql = str(args.get("sql") or "").strip()
        export_file = args.get("export_file") or args.get("export_csv")
        dialect = rt.conn.dialect

        guard = validate_readonly_sql(sql, dialect=dialect)
        if not guard.ok:
            return ToolResult(content=f"SQL 安全拦截: {guard.error}", is_error=True)

        # Only enforce local known_tables pre-check on single-DB local engines (e.g. DuckDB/SQLite).
        # On multi-DB warehouses like Impala (dialect='hive'), SHOW TABLES only lists the default DB,
        # so cross-DB tables (dwd.*/dws.*/dim.*/ods.*) must be validated by Impala itself.
        if not guard.is_metadata_query and dialect != "hive" and rt.known_tables:
            unknown = [
                t
                for t in guard.tables
                if t.lower() not in rt.known_tables
                and t.split(".")[-1].lower() not in rt.known_tables
            ]
            if unknown:
                return ToolResult(
                    content=(
                        f"未知表名: {', '.join(unknown)}。"
                        f"当前可用表: {', '.join(sorted(rt.known_tables))}"
                    ),
                    is_error=True,
                )

        # Deterministic O(1) TableProfileCache for simple DESCRIBE <table>
        if guard.is_metadata_query and rt.profile_cache is not None:
            m_desc = _SIMPLE_DESCRIBE_RE.match(guard.sql)
            if m_desc:
                tbl_name = m_desc.group(1).replace("`", "").replace('"', "").replace("'", "").strip()
                prof, perr = await asyncio.to_thread(
                    rt.profile_cache.get_or_profile,
                    rt.conn,
                    tbl_name,
                    rt.cfg.limits.sql_timeout_seconds,
                )
                if perr:
                    return ToolResult(
                        content=f"SQL 执行报错: {perr}\n执行语句: {guard.sql}\n请根据报错修正 SQL 后重试。",
                        is_error=True,
                        meta={"sql": guard.sql},
                    )
                assert prof is not None
                rt.known_tables.add(tbl_name.lower())
                rt.known_tables.add(tbl_name.split(".")[-1].lower())
                return ToolResult(
                    content=prof.to_markdown(),
                    meta={
                        "is_profile": True,
                        "table": prof.table,
                        "signature": prof.to_compact_signature(),
                        "from_cache": prof.from_cache,
                        "sql": guard.sql,
                        "row_count": len(prof.columns),
                    },
                )

        is_show_parts = bool(_SHOW_PARTITIONS_RE.match(guard.sql))
        exec_sql = (
            guard.sql
            if guard.is_metadata_query
            else wrap_limit(guard.sql, rt.cfg.limits.max_sql_rows, dialect=dialect)
        )
        fetch_cap = 5000 if is_show_parts else rt.cfg.limits.max_sql_rows
        res = await asyncio.to_thread(
            rt.conn.execute,
            exec_sql,
            fetch_cap,
            rt.cfg.limits.sql_timeout_seconds,
        )
        if res.error:
            err_low = res.error.lower()
            extra_hint = ""
            if any(k in err_low for k in ("timeout", "exceeded", "admission", "memory limit")):
                extra_hint = (
                    "\n【Impala 性能引导】触发查询超时或资源池队列/内存上限："
                    "1) 查分区表最新分区请直接执行 `SHOW PARTITIONS <db>.<table>`（毫秒级元数据，严禁用 SELECT MAX(dt) / WHERE dt IN (...) 扫表）；"
                    "2) 大表查询必须锁定单一精确分区 `WHERE dt='...'`；"
                    "3) 避免单条 SQL 对多张大表全量 JOIN，先按主键预聚合或缩小时间范围。"
                )
            elif "authorizationexception" in err_low and "default" in err_low:
                extra_hint = (
                    "\n【权限引导】当前账号无 default 库权限，请指定库名（如 `SHOW TABLES IN dws`），或先用 `rg` 搜索 history/ 与 ontology/。"
                )
            return ToolResult(
                content=f"SQL 执行报错: {res.error}\n执行语句: {exec_sql}{extra_hint}\n请根据报错修正 SQL 后重试。",
                is_error=True,
                meta={"sql": exec_sql},
            )

        did = rt.cache.put(res)
        cache_rel_path: str | None = None
        if not guard.is_metadata_query and res.rows:
            try:
                ds_dir = rt.cfg.outputs_path() / "_cache"
                ds_dir.mkdir(parents=True, exist_ok=True)
                ds_file = ds_dir / f"{did}.csv"
                rt.cache.export_csv(did, ds_file)
                _rotate_cache_dir(ds_dir, keep=30)
                cache_rel_path = f"outputs/_cache/{did}.csv"
            except Exception:
                cache_rel_path = None

        exported_note = ""
        if export_file:
            try:
                raw_name = Path(str(export_file)).name
                if not raw_name or ".." in raw_name or is_secret_name(Path(raw_name)):
                    raise SandboxError(f"非法导出文件名: {export_file}")
                out_root = rt.cfg.outputs_path().resolve()
                dest = (out_root / raw_name).resolve(strict=False)
                if not is_within(out_root, dest) or dest == out_root:
                    raise SandboxError(f"导出路径越界: {export_file}")
                suf = dest.suffix.lower()
                if suf == ".xlsx":
                    await asyncio.to_thread(rt.cache.export_excel, did, dest)
                else:
                    if suf != ".csv":
                        dest = dest.with_suffix(".csv")
                    await asyncio.to_thread(rt.cache.export_csv, did, dest)
                exported_note = f"\n已导出全量结果至: outputs/{dest.relative_to(out_root).as_posix()}"
            except Exception as e:
                exported_note = f"\n导出文件失败: {e}"

        if is_show_parts and res.rows:
            # Impala SHOW PARTITIONS returns ascending partitions + trailing 'Total' row;
            # surface total count, earliest partition, and the latest 25 partitions directly.
            part_rows = [r for r in res.rows if r and str(r[0]).strip().lower() != "total"]
            total_parts = len(part_rows)
            tail_rows = part_rows[-25:]
            first_val = str(part_rows[0][0]) if part_rows else ""
            last_val = str(part_rows[-1][0]) if part_rows else ""
            from ..data.base import QueryResult as _QR
            tail_qr = _QR(columns=res.columns, rows=tail_rows, sql=exec_sql, truncated=total_parts > 25, elapsed_ms=res.elapsed_ms)
            md = (
                f"共检测到 {total_parts} 个分区（最早: `{first_val}`，最新: `{last_val}`；以下展示最新 {len(tail_rows)} 个分区）：\n\n"
                + tail_qr.to_markdown(max_rows=30)
            )
        else:
            preview_cap = max(rt.cfg.limits.preview_rows, 200) if guard.is_metadata_query else rt.cfg.limits.preview_rows
            md = res.to_markdown(max_rows=preview_cap)
        body = (
            f"dataset_id: {did} | 行数: {len(res.rows)} | 耗时: {res.elapsed_ms:.1f}ms"
            f"{exported_note}\nSQL: `{exec_sql}`\n\n{md}"
        )
        return ToolResult(
            content=body,
            meta={
                "dataset_id": did,
                "sql": exec_sql,
                "row_count": len(res.rows),
                "columns": list(res.columns),
                "cache_path": cache_rel_path,
            },
        )

    async def exec_rg(args: dict[str, Any]) -> ToolResult:
        pattern = str(args.get("pattern") or "")
        ok, text, count = await asyncio.to_thread(
            run_rg,
            rt.read_roots(),
            pattern,
            args.get("path"),
            bool(args.get("regex", True)),
            args.get("glob"),
            int(args.get("context_lines", 3)),
            int(args.get("max_matches", 20)),
            bool(args.get("ignore_case", True)),
        )
        return ToolResult(content=text, is_error=not ok, meta={"match_count": count})

    async def exec_read_file(args: dict[str, Any]) -> ToolResult:
        raw_path = str(args.get("path") or ".")
        offset = int(args.get("offset") or 1)
        limit = int(args.get("limit") or 200)
        return await asyncio.to_thread(_read_path_sync, rt.read_roots(), raw_path, offset, limit)

    async def exec_write_file(args: dict[str, Any]) -> ToolResult:
        raw_path = str(args.get("path") or "")
        content = "" if args.get("content") is None else str(args.get("content"))
        overwrite = bool(args.get("overwrite", True))
        norm = raw_path.replace("\\", "/").lstrip("./")
        if (
            rt.ontology_store is not None
            and norm.lower().startswith("ontology/drafts/")
            and Path(norm).suffix.lower() in {".yaml", ".yml"}
        ):
            def _upsert() -> ToolResult:
                try:
                    target, meta = rt.ontology_store.upsert_draft(norm, content, overwrite=overwrite)
                except (SandboxError, OntologyValidationError) as exc:
                    return ToolResult(content=str(exc), is_error=True)
                size_bytes = target.stat().st_size if target.exists() else len(content.encode("utf-8"))
                if meta.get("merged") and meta.get("lessons_preserved", 0) > 0:
                    msg = (
                        f"已增量合并写入 {meta['path']}（{size_bytes} 字节；"
                        f"保留已有 {meta['lessons_preserved']} 条 lessons，当前共 {meta['total_lessons']} 条）"
                    )
                else:
                    msg = f"已写入 {meta['path']}（{size_bytes} 字节）"
                return ToolResult(content=msg, meta=meta)

            return await asyncio.to_thread(_upsert)
        return await asyncio.to_thread(_write_path_sync, rt.cfg, raw_path, content, overwrite)

    async def exec_run_python(args: dict[str, Any]) -> ToolResult:
        code = str(args.get("code") or "")
        res = await asyncio.to_thread(
            run_python_sandboxed,
            code,
            rt.cfg.outputs_path(),
            rt.read_roots(),
            rt.cfg.limits.python_timeout_seconds,
        )
        parts: list[str] = []
        if res.stdout.strip():
            parts.append(res.stdout.strip())
        if res.stderr.strip():
            parts.append(f"[stderr]\n{res.stderr.strip()}")
        if res.created_files:
            parts.append("已生成/更新文件:\n" + "\n".join(f"- {f}" for f in res.created_files))
        if not res.ok:
            if res.error and res.error not in "\n".join(parts):
                parts.insert(0, f"Python 执行失败: {res.error}")
            return ToolResult(
                content="\n\n".join(parts) or f"Python 执行失败: {res.error}",
                is_error=True,
                meta={"created_files": res.created_files},
            )
        return ToolResult(
            content="\n\n".join(parts) or "Python 执行完成（无标准输出）。",
            meta={"created_files": res.created_files},
        )

    tools: list[ToolSpec] = [
        ToolSpec(
            name="run_sql",
            description=(
                "执行只读 SQL（支持 SELECT / WITH CTE / DESCRIBE / SHOW PARTITIONS <db>.<table> / SHOW TABLES IN <db>）。"
                "可用于查看表结构、抽样探测字段分布、验证跨表 join 以及执行业务计算与特征宽表抽取。"
                "结果自动缓存并返回 dataset_id 与前 20 行预览；如需导出全量 CSV 或 Excel(.xlsx) 可传 export_file 文件名。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "只读 SQL 语句"},
                    "export_file": {
                        "type": "string",
                        "description": "可选，将全量结果导出到 outputs/ 下的文件名，支持 .xlsx（格式化 Excel）和 .csv",
                    },
                    "export_csv": {
                        "type": "string",
                        "description": "可选（兼容参数），导出到 outputs/ 下的 CSV 文件名",
                    },
                },
                "required": ["sql"],
            },
            execute=exec_run_sql,
        ),
        ToolSpec(
            name="rg",
            description=(
                "离线全文/正则搜索工作区文本（覆盖 ontology/ 本体、history/ 历史查询代码、skills/ 手册、outputs/）。"
                "用于快速查找已有业务口径、历史计算逻辑或概念定义。历史代码仅用于理解口径，不可直接拼接执行。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "搜索关键词或正则表达式"},
                    "path": {"type": "string", "description": "可选目录或文件，如 ontology/、history/、skills/"},
                    "regex": {"type": "boolean", "description": "是否按正则匹配，默认 true（支持 | 或运算）"},
                    "glob": {"type": "string", "description": "可选文件名模式，如 *.sql、*.yaml"},
                    "context_lines": {"type": "integer", "description": "上下文行数，默认 3"},
                    "max_matches": {"type": "integer", "description": "最大匹配数，默认 20"},
                    "ignore_case": {"type": "boolean", "description": "忽略大小写，默认 true"},
                },
                "required": ["pattern"],
            },
            execute=exec_rg,
        ),
        ToolSpec(
            name="read_file",
            description=(
                "读取文件或列出目录内容（支持 ontology/、history/、skills/、outputs/）。"
                "传目录路径（如 '.'、'ontology'、'history'、'skills'）时列出文件；传文件路径时按行分页读取。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件或目录路径"},
                    "offset": {"type": "integer", "description": "起始行号（从 1 开始，默认 1）"},
                    "limit": {"type": "integer", "description": "读取行数（默认 200，最多 500）"},
                },
                "required": ["path"],
            },
            execute=exec_read_file,
        ),
        ToolSpec(
            name="write_file",
            description=(
                "受控写入文本文件。仅允许写入两个位置："
                "1) ontology/drafts/<文件名>.yaml（沉淀新推断或用户确认的业务本体草稿，绝不覆盖 reviewed/certified 本体）；"
                "2) outputs/<文件名>（保存分析报告、SQL 或数据摘要）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "目标路径，如 ontology/drafts/loans.yaml 或 outputs/report.md"},
                    "content": {"type": "string", "description": "写入内容"},
                    "overwrite": {"type": "boolean", "description": "已存在时是否覆盖，默认 true"},
                },
                "required": ["path", "content"],
            },
            execute=exec_write_file,
        ),
    ]
    if rt.cfg.limits.enable_python:
        tools.append(
            ToolSpec(
                name="run_python",
                description=(
                    "在受限离线 Python 沙箱中运行数据分析、机器学习/风控建模（scikit-learn、scipy、pandas、numpy、matplotlib）、"
                    "读取普通或带密码的 Excel，以及输出多 Sheet 格式化 Excel(.xlsx)。"
                    "已预置工作区辅助函数：load_dataset(dataset_id) 加载 run_sql 缓存的 DataFrame；"
                    "list_excel_sheets(path, password=None) 与 read_excel(path, password=None, sheet_name=0) 读取 data/ 或 outputs/ 下的普通/加密 Excel；"
                    "save_excel(df_or_dict, filename) 保存单表或多 Sheet 格式化 .xlsx 到 outputs/；save_csv(df, filename) 保存 CSV。"
                    "禁止网络访问与系统命令。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "code": {
                            "type": "string",
                            "description": "要执行的 Python 代码（使用 print() 输出关键指标与摘要，大文件用 save_excel/save_csv 落盘）",
                        },
                    },
                    "required": ["code"],
                },
                execute=exec_run_python,
            )
        )
    return tools
