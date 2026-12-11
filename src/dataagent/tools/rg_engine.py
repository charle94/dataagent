"""Pure-Python offline rg-style search confined to allowed workspace roots."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from pathlib import Path

from .sandbox import (
    READABLE_SUFFIXES,
    NamedRoot,
    SandboxError,
    is_secret_name,
    is_within,
    mask_secrets,
    resolve_read_path,
)

MAX_OUTPUT_CHARS = 12000
MAX_LINE_CHARS = 300
MAX_FILE_BYTES = 5 * 1024 * 1024
TIME_BUDGET_SECONDS = 5.0


def _read_text_lines(p: Path) -> list[str]:
    if p.suffix.lower() == ".ipynb":
        try:
            nb = json.loads(p.read_text(encoding="utf-8"))
            cells = []
            for c in nb.get("cells") or []:
                src = c.get("source") or []
                cells.append("".join(src) if isinstance(src, list) else str(src))
            raw = "\n\n".join(cells)
        except Exception:
            return []
    else:
        raw = p.read_text(encoding="utf-8", errors="replace")
    return raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _glob_match(rel: str, glob: str | None) -> bool:
    if not glob:
        return True
    name = rel.rsplit("/", 1)[-1]
    if "/" not in glob:
        return fnmatch.fnmatchcase(name, glob)
    g = glob[3:] if glob.startswith("**/") else glob
    return fnmatch.fnmatchcase(rel, glob) or fnmatch.fnmatchcase(rel, g)


def run_rg(
    roots: list[NamedRoot],
    pattern: str,
    path: str | None = None,
    regex: bool = True,
    glob: str | None = None,
    context_lines: int = 3,
    max_matches: int = 20,
    ignore_case: bool = True,
) -> tuple[bool, str, int]:
    """Search allowed roots using pure Python (regex=True by default, matching real ripgrep)."""
    if not pattern or not pattern.strip():
        return False, "rg 错误: pattern 不能为空", 0
    if len(pattern) > 200 or "\n" in pattern or "\x00" in pattern:
        return False, "rg 错误: pattern 非法或过长", 0

    ctx = max(0, min(10, int(context_lines)))
    cap = max(1, min(50, int(max_matches)))
    flags = re.IGNORECASE if ignore_case else 0
    if regex:
        try:
            rx = re.compile(pattern, flags)
        except re.error:
            # Graceful fallback to literal match if model passes unescaped regex meta-chars
            rx = re.compile(re.escape(pattern), flags)
    else:
        rx = re.compile(re.escape(pattern), flags)

    targets: list[tuple[NamedRoot, Path]] = []
    if path and path.strip() not in ("", ".", "./"):
        try:
            targets = [resolve_read_path(path, roots)]
        except SandboxError as e:
            return False, f"rg 错误: {e}", 0
    else:
        targets = [(r, r.path) for r in roots if r.path.is_dir()]

    files: list[tuple[str, Path]] = []
    for root, base in targets:
        if base.is_file():
            if not is_secret_name(base) and base.suffix.lower() in READABLE_SUFFIXES:
                rel = f"{root.label}/{base.relative_to(root.path).as_posix()}"
                if _glob_match(rel, glob):
                    files.append((rel, base))
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".") and is_within(root.path, (Path(dirpath) / d).resolve(strict=False))
            )
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if fn.startswith(".") or is_secret_name(fp) or fp.suffix.lower() not in READABLE_SUFFIXES:
                    continue
                try:
                    real = fp.resolve(strict=True)
                    if not is_within(root.path, real) or not real.is_file():
                        continue
                    if real.stat().st_size > MAX_FILE_BYTES:
                        continue
                except OSError:
                    continue
                rel = f"{root.label}/{real.relative_to(root.path).as_posix()}"
                if _glob_match(rel, glob):
                    files.append((rel, real))

    deadline = time.monotonic() + TIME_BUDGET_SECONDS
    blocks: list[str] = []
    total_matches = 0
    shown_matches = 0
    out_chars = 0
    truncated = False

    for rel, fp in files:
        if time.monotonic() > deadline:
            truncated = True
            break
        try:
            lines = _read_text_lines(fp)
        except OSError:
            continue
        hits = [i for i, ln in enumerate(lines, start=1) if rx.search(ln)]
        if not hits:
            continue
        total_matches += len(hits)
        if shown_matches >= cap:
            truncated = True
            continue
        take = hits[: cap - shown_matches]
        shown_matches += len(take)

        windows: list[list[int]] = []
        for ln in take:
            s = max(1, ln - ctx)
            e = min(len(lines), ln + ctx)
            if windows and s <= windows[-1][1] + 1:
                windows[-1][1] = max(windows[-1][1], e)
            else:
                windows.append([s, e])

        hset = set(take)
        part = [f"\n== {rel}"]
        for wi, (s, e) in enumerate(windows):
            if wi > 0:
                part.append("--")
            for idx in range(s, e + 1):
                mark = ":" if idx in hset else "-"
                ln_txt = lines[idx - 1]
                if len(ln_txt) > MAX_LINE_CHARS:
                    ln_txt = ln_txt[:MAX_LINE_CHARS] + " …"
                part.append(f"{idx:5d}{mark} {ln_txt}")
        chunk = mask_secrets("\n".join(part))
        if out_chars + len(chunk) > MAX_OUTPUT_CHARS:
            truncated = True
            break
        blocks.append(chunk)
        out_chars += len(chunk)

    if total_matches == 0:
        return True, f"未匹配到 {pattern!r}（已搜索 {len(files)} 个文件）。可换同义词、字段名或表名再搜。", 0

    header = f"共匹配 {total_matches} 处（显示 {shown_matches} 处，已搜 {len(files)} 个文件）："
    if truncated:
        header += " [结果已截断，可加 path 或 glob 缩小范围]"
    return True, header + "\n".join(blocks), total_matches
