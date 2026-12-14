"""Pure-Python offline relevance-ranked rg-style search confined to allowed workspace roots."""

from __future__ import annotations

import fnmatch
import json
import math
import os
import re
import time
from dataclasses import dataclass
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

_HIGH_SIGNAL_LINE_RE = re.compile(
    r"(?i)\b(where|case\s+when|join|from|select|group\s+by|in\s*\(|metric:|formula_hint:|"
    r"numerator:|denominator:|filters:|definition:|lessons:)\b|口径|定义|规则|通过率|转化率|^\s*#{1,3}\s+"
)
_YEAR_RE = re.compile(r"(20\d{2})")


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


def _file_authority_score(rel_path: str) -> float:
    """Rank files by semantic authority & recency so golden definitions beat noisy caches."""
    low = rel_path.lower()
    if low.startswith("ontology/certified/"):
        return 30.0
    if low.startswith("ontology/drafts/"):
        return 22.0
    if low.startswith("history/"):
        base = 12.0
        if "knowledge_base" in low or "glossary" in low or low.endswith(".md"):
            base += 13.0
        years = _YEAR_RE.findall(low)
        if years:
            latest_yr = max(int(y) for y in years)
            # Mild recency boost (e.g. 2026 > 2025 > 2024)
            base += max(0.0, min(6.0, (latest_yr - 2022) * 1.5))
        return base
    if low.startswith("skills/"):
        return 14.0
    if low.startswith("ontology/_cache/"):
        return 2.0
    return 8.0


def _extract_query_terms(pattern: str, regex: bool) -> list[str]:
    """Split alternation patterns like '自营|通过率|定价' into distinct scoring terms."""
    raw_parts = pattern.split("|") if regex else [pattern]
    terms: list[str] = []
    for part in raw_parts:
        cleaned = re.sub(r"[\\^$?*+()\[\]{}]", "", part).strip()
        if len(cleaned) >= 2:
            terms.append(cleaned.lower())
    return list(dict.fromkeys(terms))


_COMMENTED_SQL_RE = re.compile(r"^--\s*(?:select|from|where|and|or|left\s+join|inner\s+join|join|group\s+by)\b", re.IGNORECASE)


def _score_hit(
    rel_path: str,
    line_text: str,
    terms: list[str],
    term_idf: dict[str, float],
    file_auth: float,
    filename_matched: bool,
) -> float:
    score = file_auth
    if filename_matched:
        score += 12.0
    low_line = line_text.lower()
    # IDF-weighted term scoring: rare specific terms beat ubiquitous words, and multi-term co-occurrence jumps to top
    if terms:
        matched_terms = [t for t in terms if t in low_line]
        score += sum(term_idf.get(t, 1.0) * 5.0 for t in matched_terms)
        if len(matched_terms) >= 2:
            score += (len(matched_terms) - 1) * 6.0
    else:
        score += 4.0
    # High-signal SQL / definition / Markdown heading line boost
    if _HIGH_SIGNAL_LINE_RE.search(line_text):
        score += 8.0
    # Only penalize commented-out dead SQL code, NOT Chinese business comments explaining a metric
    stripped = line_text.lstrip()
    if _COMMENTED_SQL_RE.match(stripped):
        score -= 6.0
    return score


@dataclass
class _FileHits:
    rel: str
    lines: list[str]
    scored_hits: list[tuple[float, int]]  # (score, 1-based line_no)
    best_score: float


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
    """Search allowed roots with relevance ranking, per-file diversity, and Top-Files index."""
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
            rx = re.compile(re.escape(pattern), flags)
    else:
        rx = re.compile(re.escape(pattern), flags)

    terms = _extract_query_terms(pattern, regex)
    explicit_path = bool(path and path.strip() not in ("", ".", "./"))

    targets: list[tuple[NamedRoot, Path]] = []
    if explicit_path:
        try:
            targets = [resolve_read_path(path or "", roots)]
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
            kept_dirs = []
            for d in sorted(dirnames):
                if d.startswith("."):
                    continue
                if not explicit_path and d in ("_cache", "_archive"):
                    continue
                if is_within(root.path, (Path(dirpath) / d).resolve(strict=False)):
                    kept_dirs.append(d)
            dirnames[:] = kept_dirs
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if fn.startswith(".") or is_secret_name(fp) or fp.suffix.lower() not in READABLE_SUFFIXES:
                    continue
                if not explicit_path and fn.upper().startswith("DEPRECATED"):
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

    # Pre-sort candidate files by authority so even under tight time budget, high-authority files scan first
    if not explicit_path:
        files.sort(key=lambda item: (-_file_authority_score(item[0]), item[0]))

    deadline = time.monotonic() + TIME_BUDGET_SECONDS
    raw_matched: list[tuple[str, list[str], list[int]]] = []
    term_doc_freq: dict[str, int] = {t: 0 for t in terms}
    total_matches = 0
    timed_out = False

    for rel, fp in files:
        if time.monotonic() > deadline:
            timed_out = True
            break
        try:
            lines = _read_text_lines(fp)
        except OSError:
            continue
        hit_lines = [i for i, ln in enumerate(lines, start=1) if rx.search(ln)]
        if not hit_lines:
            continue
        total_matches += len(hit_lines)
        if terms:
            joined_low = "\n".join(lines[i - 1].lower() for i in hit_lines)
            for t in terms:
                if t in joined_low:
                    term_doc_freq[t] += 1
        raw_matched.append((rel, lines, hit_lines))

    # Compute IDF weights across matched corpus so rare specific terms outweigh generic ones
    n_docs = max(len(files), len(raw_matched), 1)
    term_idf = {t: math.log(1.0 + n_docs / (1.0 + df)) for t, df in term_doc_freq.items()}

    matched_files: list[_FileHits] = []
    for rel, lines, hit_lines in raw_matched:
        file_auth = _file_authority_score(rel)
        fname_matched = bool(rx.search(rel.rsplit("/", 1)[-1]))
        scored = [
            (_score_hit(rel, lines[i - 1], terms, term_idf, file_auth, fname_matched), i)
            for i in hit_lines
        ]
        scored.sort(key=lambda x: (-x[0], x[1]))
        matched_files.append(_FileHits(rel=rel, lines=lines, scored_hits=scored, best_score=scored[0][0]))

    if total_matches == 0:
        scope = path or "工作区"
        return True, f"在 {scope} 中未找到匹配 `{pattern}` 的内容（已扫描 {len(files)} 个文件）。", 0

    # Rank matched files by best hit score (tie-break by hit count)
    matched_files.sort(key=lambda fh: (-fh.best_score, -len(fh.scored_hits), fh.rel))

    # Per-file diversity cap so 1 noisy file never hogs all slots when multiple files match
    num_files = len(matched_files)
    per_file_cap = cap if num_files <= 2 else max(2, min(4, cap // max(3, min(num_files, 8))))

    selected_by_file: list[tuple[_FileHits, list[int]]] = []
    shown_matches = 0
    for fh in matched_files:
        if shown_matches >= cap:
            break
        budget = min(per_file_cap, cap - shown_matches)
        picked_lines = sorted(ln for _sc, ln in fh.scored_hits[:budget])
        if picked_lines:
            selected_by_file.append((fh, picked_lines))
            shown_matches += len(picked_lines)

    truncated = (shown_matches < total_matches) or timed_out

    header_lines = [
        f"共匹配 {total_matches} 处（跨 {num_files} 个文件，按相关度展示 Top {shown_matches} 处；已搜 {len(files)} 个文件）："
    ]
    if truncated:
        header_lines.append("[已按相关度优先展示高信号命中行；如需看某文件完整上下文请直接 read_file 或缩小 path/glob]")
    if num_files >= 2:
        top_idx = ", ".join(f"{fh.rel}({len(fh.scored_hits)})" for fh in matched_files[:8])
        header_lines.append(f"高相关命中文件 Top {min(num_files, 8)}: {top_idx}")

    blocks: list[str] = []
    out_chars = sum(len(h) + 1 for h in header_lines)

    # Adaptive context window: tighten context lines when many files matched so all Top files fit inside char budget
    eff_ctx = ctx if len(selected_by_file) <= 3 else (min(ctx, 2) if len(selected_by_file) <= 6 else min(ctx, 1))

    for fh, take in selected_by_file:
        windows: list[list[int]] = []
        for ln in take:
            s = max(1, ln - eff_ctx)
            e = min(len(fh.lines), ln + eff_ctx)
            if windows and s <= windows[-1][1] + 1:
                windows[-1][1] = max(windows[-1][1], e)
            else:
                windows.append([s, e])

        hit_set = set(take)
        file_block = [f"== {fh.rel}（共 {len(fh.scored_hits)} 处命中，展示最高相关 {len(take)} 处）"]
        for wi, (s, e) in enumerate(windows):
            if wi > 0:
                file_block.append("--")
            for idx in range(s, e + 1):
                mark = ":" if idx in hit_set else "-"
                txt = fh.lines[idx - 1]
                if len(txt) > MAX_LINE_CHARS:
                    txt = txt[:MAX_LINE_CHARS] + " …"
                file_block.append(f"{idx:5d}{mark} {txt}")
        chunk = "\n".join(file_block)
        if out_chars + len(chunk) > MAX_OUTPUT_CHARS:
            truncated = True
            break
        blocks.append(chunk)
        out_chars += len(chunk) + 2

    has_hist_hit = any(fh.rel.startswith("history/") for fh, _ in selected_by_file)
    footer = ""
    if has_hist_hit:
        top_hist = [fh.rel for fh, _ in selected_by_file if fh.rel.startswith("history/")][:2]
        footer = f"\n\n[口径收敛提示] 命中历史代码/文档（{', '.join(top_hist)}），写业务 SQL 前请先用 `read_file` 精读确认过滤条件与来源表。"
    body = "\n".join(header_lines) + "\n\n" + "\n\n".join(blocks) + footer
    return True, mask_secrets(body), total_matches
