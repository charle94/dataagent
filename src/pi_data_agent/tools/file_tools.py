"""Confined file tools for the question-answering agent: read_file, list_dir, write_file.

- read_file / list_dir: only inside the configured history code directory and the
  current session/project working directory. Text files only; secrets (.env,
  key files) are refused and key-looking values are masked.
- write_file: only inside <project_dir>/outputs. Data files, history code,
  ontology/catalog, config and program code can never be written.
- No shell / terminal / PowerShell is exposed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READABLE_SUFFIXES = {".sql", ".py", ".txt", ".md", ".hql", ".hive", ".yaml", ".yml", ".json", ".csv"}
DATA_SUFFIXES = {".csv", ".parquet", ".pq", ".sqlite", ".db", ".duckdb"}
PROGRAM_SUFFIXES = {".py", ".pyc", ".pyo", ".sh", ".bat", ".cmd", ".ps1", ".exe", ".dll", ".so", ".jar", ".js", ".ts"}
WRITABLE_SUFFIXES = {".txt", ".md", ".csv", ".json", ".sql", ".yaml", ".yml"}
OUTPUT_DIR_NAME = "outputs"

READ_DEFAULT_LINES = 400
READ_MAX_LINES = 2000
READ_MAX_CHARS = 20000
READ_MAX_FILE_BYTES = 20 * 1024 * 1024
WRITE_MAX_CHARS = 200_000
LIST_MAX_ENTRIES = 300

_SECRET_NAME = re.compile(r"(?i)(^\.env(\..*)?$|\.env$|secret|credential|^id_rsa|\.pem$|\.key$|\.p12$|\.pfx$)")
_SECRET_ASSIGN = re.compile(
    r"(?i)((?:api[_-]?key|apikey|secret|token|password|passwd|authorization)\"?\s*[:=]\s*\"?)([^\"'\s,}]{6,})"
)
_SECRET_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")


class FileToolError(ValueError):
    pass


@dataclass
class Root:
    label: str
    path: Path  # resolved


def _within(root: Path, p: Path) -> bool:
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def read_roots(project_dir: str | Path | None, history_dir: str | Path | None) -> list[Root]:
    roots: list[Root] = []
    if project_dir:
        p = Path(project_dir)
        if p.is_dir():
            roots.append(Root("session", p.resolve()))
    if history_dir:
        h = Path(history_dir)
        if h.is_dir():
            real = h.resolve()
            if not any(real == r.path for r in roots):
                roots.append(Root("history", real))
    return roots


def output_root(project_dir: str | Path) -> Path:
    return Path(project_dir).resolve() / OUTPUT_DIR_NAME


def _clean(raw: Any) -> str:
    if raw is None:
        raise FileToolError("path 不能为空")
    s = str(raw).strip()
    if not s:
        raise FileToolError("path 不能为空")
    if "\x00" in s:
        raise FileToolError("path 含非法字符")
    return s


def _is_abs(s: str) -> bool:
    return Path(s).is_absolute() or bool(re.match(r"^[A-Za-z]:[\\/]", s)) or s.startswith(("//", "\\\\"))


def _split_label(s: str) -> tuple[str | None, str]:
    norm = s.replace("\\", "/")
    for label in ("history", "session"):
        prefix = label + ":"
        if norm.lower().startswith(prefix):
            rest = norm[len(prefix):]
            while rest.startswith("/"):
                rest = rest[1:]
            return label, rest or "."
    return None, norm


def resolve_readable(raw: Any, roots: list[Root], *, want_dir: bool = False) -> tuple[Root, Path]:
    """Resolve a model-supplied path to a real path inside one of the readable roots."""
    s = _clean(raw)
    if not roots:
        raise FileToolError("没有可读取的目录")
    label, rest = _split_label(s)
    cands = [r for r in roots if label is None or r.label == label]
    if not cands:
        raise FileToolError("目录 %s 未配置" % label)
    if _is_abs(rest):
        try:
            real = Path(rest).resolve(strict=False)
        except (OSError, RuntimeError) as e:
            raise FileToolError("path 无法解析") from e
        for r in cands:
            if _within(r.path, real):
                if not real.exists():
                    raise FileToolError("文件不存在: %s" % s)
                return r, real
        raise FileToolError("拒绝访问：绝对路径不在允许读取的目录内（历史代码目录、当前会话工作目录）: %s" % s)
    found: list[tuple[Root, Path]] = []
    escaped = False
    for r in cands:
        try:
            real = (r.path / rest).resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        if not _within(r.path, real):
            escaped = True
            # a relative path with .. may still land inside another readable root
            real2 = real
        else:
            real2 = real
        if real2.exists():
            for r2 in roots:
                if _within(r2.path, real2) and (label is None or r2.label == label):
                    if not any(real2 == f[1] for f in found):
                        found.append((r2, real2))
                    break
    if not found:
        if escaped:
            raise FileToolError("拒绝访问：path 越出了允许读取的目录（不允许 .. 越界或指向目录外的符号链接）: %s" % s)
        raise FileToolError("文件不存在: %s（相对路径相对于会话工作目录；历史代码目录中的文件可用 history:文件名）" % s)
    return found[0]


def _is_secret_name(p: Path) -> bool:
    return bool(_SECRET_NAME.search(p.name))


def mask_secrets(text: str) -> str:
    text = _SECRET_ASSIGN.sub(lambda m: m.group(1) + "***", text)
    text = _SECRET_TOKEN.sub("sk-***", text)
    for name in ("DEEPSEEK_API_KEY", "PI_DATA_AGENT_API_KEY", "OPENAI_API_KEY"):
        val = os.environ.get(name)
        if val and len(val) >= 8:
            text = text.replace(val, "***")
    return text


def _looks_binary(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return True
    try:
        data[:8192].decode("utf-8")
        return False
    except UnicodeDecodeError:
        # tolerate a multibyte char cut at the boundary
        try:
            data[:8192].decode("utf-8", errors="strict")
        except UnicodeDecodeError as e:
            return e.start < len(data[:8192]) - 4
        return False


def _int(v: Any, default: int, lo: int, hi: int) -> int:
    if v is None or v == "":
        return default
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _display(root: Root, real: Path) -> str:
    rel = real.relative_to(root.path).as_posix()
    return rel if root.label == "session" else "history:" + rel


def read_file(
    raw_path: Any,
    project_dir: str | Path | None,
    history_dir: str | Path | None,
    offset: Any = 1,
    limit: Any = None,
) -> dict[str, Any]:
    try:
        roots = read_roots(project_dir, history_dir)
        root, real = resolve_readable(raw_path, roots)
        if real.is_dir():
            raise FileToolError("path 是目录，请用 list_dir: %s" % raw_path)
        if not real.is_file():
            raise FileToolError("不是普通文件: %s" % raw_path)
        if _is_secret_name(real) or _is_secret_name(Path(str(raw_path))):
            raise FileToolError("拒绝读取：该文件可能包含密钥或环境变量等机密信息")
        suf = real.suffix.lower()
        if suf not in READABLE_SUFFIXES:
            raise FileToolError("拒绝读取：只支持文本文件 %s，该文件后缀为 %s" % (", ".join(sorted(READABLE_SUFFIXES)), suf or "(无)"))
        size = real.stat().st_size
        if size > READ_MAX_FILE_BYTES:
            raise FileToolError("文件过大（%d 字节），拒绝读取" % size)
        data = real.read_bytes()
        if _looks_binary(data):
            raise FileToolError("拒绝读取：二进制文件")
        text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines = lines[:-1]
        total = len(lines)
        start = _int(offset, 1, 1, max(total, 1))
        n = _int(limit, READ_DEFAULT_LINES, 1, READ_MAX_LINES)
        chunk: list[str] = []
        chars = 0
        idx = start - 1
        while idx < total and len(chunk) < n:
            ln = lines[idx]
            if len(ln) > 2000:
                ln = ln[:2000] + " …(本行已截断)"
            if chars + len(ln) + 1 > READ_MAX_CHARS and chunk:
                break
            chunk.append(ln)
            chars += len(ln) + 1
            idx += 1
        end = start - 1 + len(chunk)
        body = mask_secrets("\n".join("%6d| %s" % (start + i, ln) for i, ln in enumerate(chunk)))
        more = end < total
        header = "文件 %s（共 %d 行，显示第 %d-%d 行）" % (_display(root, real), total, start if chunk else 0, end)
        if more:
            header += "；还有后续内容，可用 offset=%d 继续读取" % (end + 1)
        return {"ok": True, "path": _display(root, real), "total_lines": total, "start": start, "end": end, "truncated": more, "text": header + "\n" + body}
    except FileToolError as e:
        return {"ok": False, "error": str(e)}
    except OSError as e:
        return {"ok": False, "error": "读取失败: %s" % e.__class__.__name__}


def list_dir(raw_path: Any, project_dir: str | Path | None, history_dir: str | Path | None) -> dict[str, Any]:
    try:
        roots = read_roots(project_dir, history_dir)
        s = "" if raw_path is None else str(raw_path).strip()
        if s in ("", ".", "./"):
            targets = [(r, r.path) for r in roots]
        else:
            targets = [resolve_readable(s, roots, want_dir=True)]
        out: list[str] = []
        count = 0
        truncated = False
        for root, real in targets:
            if not real.is_dir():
                raise FileToolError("path 不是目录: %s" % s)
            out.append("[%s] %s" % (root.label, _display(root, real) if real != root.path else ("." if root.label == "session" else "history:.")))
            for dirpath, dirnames, filenames in os.walk(real, followlinks=False):
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not d.startswith(".") and _within(root.path, (Path(dirpath) / d).resolve(strict=False))
                )
                depth = len(Path(dirpath).resolve().relative_to(real).parts)
                if depth >= 4:
                    dirnames[:] = []
                for fn in sorted(filenames):
                    fp = Path(dirpath) / fn
                    try:
                        fr = fp.resolve(strict=True)
                    except (OSError, RuntimeError):
                        continue
                    if not _within(root.path, fr) or not fr.is_file():
                        continue
                    if fn.startswith(".") or _is_secret_name(fp):
                        continue
                    if count >= LIST_MAX_ENTRIES:
                        truncated = True
                        break
                    kind = "" if fp.suffix.lower() in READABLE_SUFFIXES else "（不可读取）"
                    out.append("  %s%s" % (_display(root, fp), kind))
                    count += 1
                if truncated:
                    break
        if truncated:
            out.append("…（条目过多，已截断）")
        return {"ok": True, "entries": count, "text": "\n".join(out)}
    except FileToolError as e:
        return {"ok": False, "error": str(e)}
    except OSError as e:
        return {"ok": False, "error": "列目录失败: %s" % e.__class__.__name__}


def _protected_reason(target: Path, project: Path, history_dir: str | Path | None) -> str | None:
    suf = target.suffix.lower()
    if suf in DATA_SUFFIXES and suf != ".csv":
        return "数据源文件"
    if suf in PROGRAM_SUFFIXES:
        return "程序代码"
    name = target.name.lower()
    if name in {"pi-data-agent.yaml", "pi-data-agent.yml"}:
        return "配置文件"
    if _is_secret_name(target):
        return "机密文件"
    ont = project / "ontology"
    if _within(ont, target):
        return "本体/目录文件"
    if history_dir:
        try:
            if _within(Path(history_dir).resolve(), target):
                return "历史代码"
        except (OSError, RuntimeError):
            pass
    for sub in ("data", "uploads", "drivers"):
        if _within(project / sub, target):
            return "数据源/上传文件"
    return None


def write_file(
    raw_path: Any,
    content: Any,
    project_dir: str | Path,
    history_dir: str | Path | None = None,
    overwrite: Any = True,
) -> dict[str, Any]:
    try:
        s = _clean(raw_path)
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise FileToolError("content 必须是字符串")
        if len(content) > WRITE_MAX_CHARS:
            raise FileToolError("内容过大：%d 字符，上限 %d 字符" % (len(content), WRITE_MAX_CHARS))
        project = Path(project_dir).resolve()
        out = output_root(project)
        if out.is_symlink():
            raise FileToolError("拒绝写入：outputs 目录是符号链接")
        label, rest = _split_label(s)
        if label is not None:
            raise FileToolError("拒绝写入：只能写入会话输出目录 outputs/")
        if _is_abs(rest):
            cand = Path(rest)
        else:
            norm = rest
            # accept 'outputs/x' as well as 'x'
            if norm == OUTPUT_DIR_NAME or norm.startswith(OUTPUT_DIR_NAME + "/"):
                cand = project / norm
            else:
                cand = out / norm
        # reject symlinked parent components inside outputs
        real_out = out.resolve(strict=False)
        if real_out != out:
            raise FileToolError("拒绝写入：outputs 目录解析后不在会话目录内")
        target = cand.resolve(strict=False)
        if not _within(out, target) or target == out:
            raise FileToolError("拒绝写入：只能写入会话输出目录 outputs/ 内（不允许 .. 越界、目录外的绝对路径或指向目录外的符号链接）: %s" % s)
        # if any existing component is a symlink, its resolved location must stay in outputs
        probe = cand if cand.is_absolute() else out / cand
        cur = Path(probe.anchor)
        for part in probe.parts[1:] if probe.is_absolute() else probe.parts:
            cur = cur / part
            if cur.is_symlink():
                rp = cur.resolve(strict=False)
                if not _within(out, rp):
                    raise FileToolError("拒绝写入：路径中的符号链接指向输出目录之外: %s" % s)
        if target.exists() and target.is_dir():
            raise FileToolError("path 是目录: %s" % s)
        reason = _protected_reason(target, project, history_dir)
        if reason:
            raise FileToolError("拒绝写入：目标是%s，不允许覆盖: %s" % (reason, s))
        suf = target.suffix.lower()
        if suf not in WRITABLE_SUFFIXES:
            raise FileToolError("拒绝写入：输出文件后缀只允许 %s" % ", ".join(sorted(WRITABLE_SUFFIXES)))
        if "\x00" in content:
            raise FileToolError("拒绝写入：内容包含二进制字符")
        ow = overwrite if isinstance(overwrite, bool) else str(overwrite).strip().lower() not in ("false", "0", "no")
        existed = target.exists()
        if existed and not ow:
            raise FileToolError("文件已存在且 overwrite=false: %s" % s)
        target.parent.mkdir(parents=True, exist_ok=True)
        # re-check after mkdir in case of races with symlinks
        if not _within(out, target.parent.resolve(strict=True)):
            raise FileToolError("拒绝写入：目录解析后越出输出目录")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(target), flags, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        rel = "outputs/" + target.relative_to(out).as_posix()
        return {
            "ok": True,
            "path": rel,
            "absolute_path": str(target),
            "bytes": len(content.encode("utf-8")),
            "overwritten": existed,
        }
    except FileToolError as e:
        return {"ok": False, "error": str(e)}
    except OSError as e:
        return {"ok": False, "error": "写入失败: %s" % e.__class__.__name__}
