"""Read-only rg-style search over the configured history query code directory.

The agent gets this as the `rg` tool so the LLM can look up business 口径 in
historical query code when the first-pass local retrieval is not enough.
History code is 口径 reference only; it is never used to stitch SQL.

Implementation notes:
- Pure Python by default, so no ripgrep binary is needed (Windows 10 offline
  package included). If an `rg` binary is on PATH it can be used as an
  optional accelerator (PI_DATA_AGENT_RG_ENGINE=auto|rg); both engines share the
  same Python file enumeration, confinement checks, context rendering, limits
  and output format, so results are the same.
- Confined to the history directory: rejects path traversal, absolute paths
  outside it, symlinks that resolve outside it, and files that are not history
  code files (same suffixes the history corpus indexes).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .corpus import CODE_SUFFIXES, _read_ipynb

DEFAULT_CONTEXT_LINES = 3
MAX_CONTEXT_LINES = 10
DEFAULT_MAX_MATCHES = 20
HARD_MAX_MATCHES = 50
MAX_OUTPUT_CHARS = 12000
MAX_LINE_CHARS = 300
MAX_PATTERN_CHARS = 200
MAX_GLOB_CHARS = 100
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FILES = 5000
TIME_BUDGET_SECONDS = 5.0
RG_TIMEOUT_SECONDS = 10.0


class RgSearchError(ValueError):
    """Rejected request (bad pattern, path outside history dir, ...)."""


@dataclass
class RgOptions:
    pattern: str
    regex: bool = False
    glob: str | None = None
    path: str | None = None
    context_lines: int = DEFAULT_CONTEXT_LINES
    max_matches: int = DEFAULT_MAX_MATCHES
    ignore_case: bool = False


@dataclass
class _FileEntry:
    rel: str
    real: Path
    is_ipynb: bool


@dataclass
class RgResult:
    ok: bool
    text: str
    engine: str = "python"
    match_count: int = 0
    files_searched: int = 0
    truncated: bool = False
    error: str | None = None
    matches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ok": self.ok,
            "engine": self.engine,
            "match_count": self.match_count,
            "files_searched": self.files_searched,
            "truncated": self.truncated,
            "output": self.text,
        }
        if self.error:
            d["error"] = self.error
        return d


def _is_within(root: Path, p: Path) -> bool:
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_root(history_dir: str | Path | None) -> Path:
    if not history_dir:
        raise RgSearchError("未配置历史代码目录，rg 不可用")
    root = Path(history_dir)
    try:
        real = root.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise RgSearchError("历史代码目录不存在: %s" % history_dir) from e
    if not real.is_dir():
        raise RgSearchError("历史代码目录不是目录: %s" % history_dir)
    return real


def _resolve_subpath(root: Path, raw: str | None) -> Path:
    """Resolve an optional path/file filter given by the model, confined to root."""
    if raw is None or str(raw).strip() in ("", ".", "./"):
        return root
    s = str(raw).strip().replace("\\", "/")
    if "\x00" in s:
        raise RgSearchError("path 含非法字符")
    # tolerate a leading history-dir label the model may echo back
    for prefix in ("history_code/", "./history_code/"):
        if s.startswith(prefix) and not (root / s).exists():
            s = s[len(prefix):]
    p = Path(s)
    looks_absolute = p.is_absolute() or bool(re.match(r"^[A-Za-z]:[\\/]", s)) or s.startswith("//")
    if looks_absolute:
        cand = Path(s)
    else:
        cand = root / s
    try:
        real = cand.resolve(strict=False)
    except (OSError, RuntimeError) as e:
        raise RgSearchError("path 无法解析: %s" % raw) from e
    if not _is_within(root, real):
        raise RgSearchError("拒绝访问：path 必须位于历史代码目录内（不允许 .. 越界、目录外的绝对路径或指向目录外的符号链接）: %s" % raw)
    if not real.exists():
        raise RgSearchError("path 在历史代码目录内不存在: %s" % raw)
    return real


def _check_glob(glob: str | None) -> str | None:
    if glob is None:
        return None
    g = str(glob).strip().replace("\\", "/")
    if not g:
        return None
    if len(g) > MAX_GLOB_CHARS:
        raise RgSearchError("glob 过长（最多 %d 字符）" % MAX_GLOB_CHARS)
    if "\x00" in g or ".." in g.split("/") or g.startswith("/") or re.match(r"^[A-Za-z]:", g):
        raise RgSearchError("glob 只能是相对历史代码目录的文件名模式，例如 *.sql 或 **/*.py")
    return g


def _glob_ok(rel: str, glob: str | None) -> bool:
    if not glob:
        return True
    name = rel.rsplit("/", 1)[-1]
    if "/" not in glob:
        return fnmatch.fnmatchcase(name, glob)
    g = glob[3:] if glob.startswith("**/") else glob
    if fnmatch.fnmatchcase(rel, glob) or fnmatch.fnmatchcase(rel, g):
        return True
    # '**/x' should also match 'x' at top level
    return glob.startswith("**/") and fnmatch.fnmatchcase(name, g)


def _is_code_file(name: str) -> bool:
    if name.startswith("."):
        return False
    return Path(name).suffix.lower() in CODE_SUFFIXES


def list_history_files(history_dir: str | Path, subpath: str | None = None, glob: str | None = None) -> tuple[Path, list[_FileEntry]]:
    """Enumerate searchable history code files under the confined root.

    Skips hidden files, non-code suffixes, files larger than MAX_FILE_BYTES and
    any file/dir (including via symlink) whose real path leaves the root.
    """
    root = _resolve_root(history_dir)
    base = _resolve_subpath(root, subpath)
    g = _check_glob(glob)
    entries: list[_FileEntry] = []

    def add(p: Path) -> None:
        try:
            real = p.resolve(strict=True)
        except (OSError, RuntimeError):
            return
        if not _is_within(root, real) or not real.is_file():
            return
        if not _is_code_file(p.name) or not _is_code_file(real.name):
            return
        try:
            if real.stat().st_size > MAX_FILE_BYTES:
                return
        except OSError:
            return
        rel = p.relative_to(root).as_posix() if _is_within(root, p) else real.relative_to(root).as_posix()
        if not _glob_ok(rel, g):
            return
        entries.append(_FileEntry(rel=rel, real=real, is_ipynb=real.suffix.lower() == ".ipynb"))

    if base.is_file():
        # explicit single file: must be a history code file inside root
        if not _is_code_file(base.name):
            raise RgSearchError("path 不是历史代码文件（只允许 %s）: %s" % (", ".join(sorted(CODE_SUFFIXES)), subpath))
        add(base)
        return root, entries

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        keep = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            dp = Path(dirpath) / d
            try:
                if not _is_within(root, dp.resolve(strict=True)):
                    continue
            except (OSError, RuntimeError):
                continue
            keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            add(Path(dirpath) / fn)
            if len(entries) >= MAX_FILES:
                break
        if len(entries) >= MAX_FILES:
            break
    entries.sort(key=lambda e: e.rel)
    return root, entries


def _read_lines(e: _FileEntry) -> list[str]:
    if e.is_ipynb:
        raw = _read_ipynb(e.real)
    else:
        raw = e.real.read_text(encoding="utf-8", errors="replace")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    return raw.split("\n")


def _compile(opts: RgOptions) -> re.Pattern[str]:
    pat = opts.pattern
    if not isinstance(pat, str) or not pat.strip():
        raise RgSearchError("pattern 不能为空")
    if len(pat) > MAX_PATTERN_CHARS:
        raise RgSearchError("pattern 过长（最多 %d 字符）" % MAX_PATTERN_CHARS)
    if "\n" in pat or "\x00" in pat:
        raise RgSearchError("pattern 不能包含换行")
    src = pat if opts.regex else re.escape(pat)
    flags = re.IGNORECASE if opts.ignore_case else 0
    try:
        return re.compile(src, flags)
    except re.error as e:
        raise RgSearchError("正则表达式无效: %s（如需按字面搜索请设 regex=false）" % e) from e


def _clamp_int(v: Any, default: int, lo: int, hi: int) -> int:
    if v is None or v == "":
        return default
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _as_bool(v: Any, default: bool = False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("true", "1", "yes", "y"):
        return True
    if s in ("false", "0", "no", "n", ""):
        return False
    return default


def normalize_options(params: dict[str, Any] | None) -> RgOptions:
    p = params or {}
    pattern = p.get("pattern")
    if pattern is None:
        pattern = p.get("query") or p.get("keyword") or ""
    return RgOptions(
        pattern=str(pattern),
        regex=_as_bool(p.get("regex"), False),
        glob=(str(p["glob"]) if p.get("glob") not in (None, "") else None),
        path=(str(p["path"]) if p.get("path") not in (None, "") else None),
        context_lines=_clamp_int(p.get("context_lines"), DEFAULT_CONTEXT_LINES, 0, MAX_CONTEXT_LINES),
        max_matches=_clamp_int(p.get("max_matches"), DEFAULT_MAX_MATCHES, 1, HARD_MAX_MATCHES),
        ignore_case=_as_bool(p.get("ignore_case"), False),
    )


def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + " …(本行已截断)"
    return line


def _render(
    opts: RgOptions,
    per_file: list[tuple[str, list[str], list[int]]],
    total_matches: int,
    files_searched: int,
    engine: str,
    stopped_early: str | None,
) -> RgResult:
    ctx = opts.context_lines
    header = [
        "rg 搜索历史代码：pattern=%s（%s%s）%s%s"
        % (
            json.dumps(opts.pattern, ensure_ascii=False),
            "正则" if opts.regex else "字面",
            "，忽略大小写" if opts.ignore_case else "",
            ("，glob=%s" % opts.glob) if opts.glob else "",
            ("，path=%s" % opts.path) if opts.path else "",
        )
    ]
    shown = sum(len(m) for _, _, m in per_file)
    body: list[str] = []
    matches_meta: list[dict[str, Any]] = []
    truncated = False
    size = 0
    for rel, lines, match_lines in per_file:
        if not match_lines:
            continue
        block: list[str] = ["", "== %s" % rel]
        mset = set(match_lines)
        # merge overlapping context windows
        windows: list[list[int]] = []
        for ln in match_lines:
            s = max(1, ln - ctx)
            e = min(len(lines), ln + ctx)
            if windows and s <= windows[-1][1] + 1:
                windows[-1][1] = max(windows[-1][1], e)
            else:
                windows.append([s, e])
        first = True
        for s, e in windows:
            if not first:
                block.append("--")
            first = False
            for i in range(s, e + 1):
                mark = ":" if i in mset else "-"
                block.append("%6d%s %s" % (i, mark, _clip(lines[i - 1])))
        for ln in match_lines:
            matches_meta.append({"path": rel, "line": ln})
        chunk = "\n".join(block)
        if size + len(chunk) > MAX_OUTPUT_CHARS:
            truncated = True
            # include as many lines as fit
            room = MAX_OUTPUT_CHARS - size
            if room > 200:
                body.append(chunk[:room])
            break
        body.append(chunk)
        size += len(chunk)
    if stopped_early:
        truncated = True
    if total_matches == 0:
        header.append("没有匹配。可换关键词（同义词、表名、字段名、状态值）或设 regex=true 再搜；已搜索 %d 个历史代码文件。" % files_searched)
    else:
        header.append(
            "匹配 %d 行，分布在 %d 个文件；已搜索 %d 个历史代码文件。':' 为匹配行，'-' 为上下文行。"
            % (total_matches, sum(1 for _, _, m in per_file if m), files_searched)
        )
        if shown < total_matches:
            truncated = True
            header.append("只显示前 %d 处匹配（max_matches=%d，上限 %d）；可加 glob/path 缩小范围。" % (shown, opts.max_matches, HARD_MAX_MATCHES))
        if stopped_early:
            header.append(stopped_early)
    text = "\n".join(header + body)
    if len(text) > MAX_OUTPUT_CHARS + 600:
        text = text[: MAX_OUTPUT_CHARS + 600] + "\n…(输出超过长度上限，已截断)"
        truncated = True
    elif truncated and total_matches:
        text += "\n…(输出已截断)"
    text += "\n（历史代码仅用于理解业务口径，不要照抄或拼接为 SQL。）"
    return RgResult(
        ok=True,
        text=text,
        engine=engine,
        match_count=total_matches,
        files_searched=files_searched,
        truncated=truncated,
        matches=matches_meta,
    )


def _python_match(rx: re.Pattern[str], entries: list[_FileEntry]) -> tuple[list[tuple[str, list[str], list[int]]], int, str | None]:
    per_file: list[tuple[str, list[str], list[int]]] = []
    total = 0
    deadline = time.monotonic() + TIME_BUDGET_SECONDS
    stopped = None
    for e in entries:
        try:
            lines = _read_lines(e)
        except Exception:  # noqa: BLE001
            continue
        hits: list[int] = []
        for i, line in enumerate(lines, start=1):
            if rx.search(line):
                hits.append(i)
                total += 1
        per_file.append((e.rel, lines, hits))
        if time.monotonic() > deadline:
            stopped = "搜索超过时间上限，后续文件未搜索完。"
            break
    return per_file, total, stopped


def rg_binary() -> str | None:
    return shutil.which("rg")


def _rg_match(rx_opts: RgOptions, root: Path, entries: list[_FileEntry], binary: str) -> tuple[list[tuple[str, list[str], list[int]]], int, str | None] | None:
    """Optional accelerator: use the rg binary only to find matching line numbers.

    Context, limits and rendering are done in Python exactly as for the fallback,
    and .ipynb files (searched as extracted cell text) are always matched in Python.
    Returns None if rg fails, so the caller can fall back.
    """
    plain = [e for e in entries if not e.is_ipynb]
    hits_by_rel: dict[str, list[int]] = {}
    if plain:
        cmd = [binary, "--json", "--no-config", "--no-ignore", "--hidden", "--color", "never"]
        if not rx_opts.regex:
            cmd.append("--fixed-strings")
        if rx_opts.ignore_case:
            cmd.append("--ignore-case")
        cmd += ["-e", rx_opts.pattern, "--"]
        rel_args = [os.path.relpath(e.real, root) for e in plain]
        try:
            proc = subprocess.run(
                cmd + rel_args,
                cwd=str(root),
                capture_output=True,
                timeout=RG_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode not in (0, 1):
            return None
        real_to_rel = {str(e.real): e.rel for e in plain}
        for raw in proc.stdout.decode("utf-8", errors="replace").splitlines():
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if obj.get("type") != "match":
                continue
            data = obj.get("data") or {}
            p = ((data.get("path") or {}).get("text"))
            if p is None:
                continue
            real = str((root / p).resolve())
            rel = real_to_rel.get(real)
            if rel is None:
                continue
            hits_by_rel.setdefault(rel, []).append(int(data.get("line_number") or 0))
    per_file: list[tuple[str, list[str], list[int]]] = []
    total = 0
    py_rx = _compile(rx_opts)
    for e in entries:
        try:
            lines = _read_lines(e)
        except Exception:  # noqa: BLE001
            continue
        if e.is_ipynb:
            hits = [i for i, line in enumerate(lines, start=1) if py_rx.search(line)]
        else:
            hits = sorted(set(h for h in hits_by_rel.get(e.rel, []) if h > 0))
        total += len(hits)
        per_file.append((e.rel, lines, hits))
    return per_file, total, None


def _select_engine(engine: str | None) -> str:
    mode = (engine or os.environ.get("PI_DATA_AGENT_RG_ENGINE") or "python").strip().lower()
    if mode in ("auto", "rg") and rg_binary():
        return "rg"
    return "python"


def search_history_code(
    history_dir: str | Path | None,
    params: dict[str, Any] | RgOptions | None,
    engine: str | None = None,
) -> RgResult:
    """Run a confined rg-style search. Never raises for bad input; returns ok=False."""
    opts = params if isinstance(params, RgOptions) else normalize_options(params)
    try:
        rx = _compile(opts)
        opts.glob = _check_glob(opts.glob)
        root, entries = list_history_files(history_dir, opts.path, opts.glob)
    except RgSearchError as e:
        return RgResult(ok=False, text="rg 错误: %s" % e, error=str(e))

    chosen = _select_engine(engine)
    res = None
    if chosen == "rg":
        binary = rg_binary()
        if binary:
            res = _rg_match(opts, root, entries, binary)
        if res is None:
            chosen = "python"
    if res is None:
        res = _python_match(rx, entries)
    per_file, total, stopped = res

    # apply match cap in file order
    capped: list[tuple[str, list[str], list[int]]] = []
    remaining = opts.max_matches
    for rel, lines, hits in per_file:
        if not hits:
            continue
        take = hits[: max(0, remaining)]
        remaining -= len(take)
        if take:
            capped.append((rel, lines, take))
    return _render(opts, capped, total, len(entries), chosen, stopped)
