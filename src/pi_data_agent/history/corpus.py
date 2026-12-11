"""Scan local history query code into searchable documents.

History code is reference material for the LLM to understand business口径.
It is NOT used to stitch or generate SQL. Table names extracted via sqlglot
are only used to decide which tables a question may involve.

Documents are split into coherent chunks: one SQL statement together with the
comment block that precedes it (口径说明 usually lives in those comments).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

CODE_SUFFIXES = {".sql", ".py", ".ipynb", ".txt", ".md", ".hql", ".hive"}
SQL_SUFFIXES = {".sql", ".hql", ".hive", ".txt", ".md"}

# Chunks longer than this are split further on blank lines (keeping comments attached).
MAX_CHUNK_CHARS = 6000


@dataclass
class HistoryDoc:
    doc_id: str
    path: str
    title: str
    text: str
    tables: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def searchable_text(self) -> str:
        parts = [self.title, self.text, " ".join(self.tables)]
        return "\n".join(p for p in parts if p)

    def filename_field(self) -> str:
        """Filename / path text (low-weight ranking field)."""
        stem = Path(self.path).stem
        parent = str(Path(self.path).parent)
        parts = [stem.replace("_", " ").replace("-", " ")]
        if parent and parent != ".":
            parts.append(parent.replace("/", " "))
        return " ".join(parts)

    def body_field(self) -> str:
        """Code body including comments. Chunk titles derived from comments are
        already inside the body, so they are not repeated here."""
        return self.text


def _extract_tables_sqlglot(sql: str) -> list[str]:
    tables: set[str] = set()
    try:
        import sqlglot
        from sqlglot import exp

        for dialect in (None, "hive", "spark", "duckdb", "mysql"):
            try:
                trees = sqlglot.parse(sql, read=dialect) if dialect else sqlglot.parse(sql)
            except Exception:
                continue
            for tree in trees:
                if tree is None:
                    continue
                for t in tree.find_all(exp.Table):
                    name = t.name
                    if name:
                        tables.add(name)
                # CTE names are not physical tables
                for cte in tree.find_all(exp.CTE):
                    alias = cte.alias_or_name
                    if alias:
                        tables.discard(alias)
            if tables:
                break
    except Exception:
        pass
    if not tables:
        pat = re.compile(r"(?i)\b(?:from|join)\s+([\'\"\[]?)([A-Za-z_][\w.]*)\1")
        for m in pat.finditer(sql):
            name = m.group(2).split(".")[-1]
            if name.lower() not in {"select", "where", "on", "as"}:
                tables.add(name)
    return sorted(tables)


def _read_ipynb(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    chunks: list[str] = []
    for cell in data.get("cells") or []:
        src = cell.get("source") or []
        if isinstance(src, list):
            text = "".join(src)
        else:
            text = str(src)
        if text.strip():
            chunks.append(text)
    return "\n\n".join(chunks)


def _is_comment_line(line: str, markers: tuple[str, ...]) -> bool:
    s = line.strip()
    return bool(s) and any(s.startswith(m) for m in markers)


def _split_statements(text: str) -> list[str]:
    """Split SQL text on statement-terminating ';' that are outside strings and comments.

    The ';' stays at the end of its statement. Line structure is preserved.
    """
    stmts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if quote:
            buf.append(ch)
            if ch == quote:
                if nxt == quote:  # escaped quote
                    buf.append(nxt)
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and nxt == "-":
            j = text.find("\n", i)
            j = n if j < 0 else j
            buf.append(text[i:j])
            i = j
            continue
        if ch == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            buf.append(text[i:j])
            i = j
            continue
        if ch == ";":
            buf.append(ch)
            i += 1
            # keep a trailing comment on the same line with its own statement
            j = i
            while j < n and text[j] in " 	":
                j += 1
            if text.startswith("--", j):
                k = text.find("\n", j)
                k = n if k < 0 else k
                buf.append(text[i:k])
                i = k
            stmts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf)
    if tail.strip():
        stmts.append(tail)
    elif tail and stmts:
        stmts[-1] += tail
    return stmts


def _heading(comment_lines: list[str], markers: tuple[str, ...]) -> str | None:
    for ln in comment_lines:
        s = ln.strip()
        for m in markers:
            if s.startswith(m):
                s = s[len(m):]
                break
        s = s.strip().strip("#").strip()
        if s:
            return s[:80]
    return None


def _attach_leading_comments(stmt: str, markers: tuple[str, ...]) -> tuple[list[str], str]:
    """Separate the leading comment block of a statement piece from the rest."""
    lines = stmt.split("\n")
    lead: list[str] = []
    k = 0
    while k < len(lines) and (not lines[k].strip() or _is_comment_line(lines[k], markers)):
        lead.append(lines[k])
        k += 1
    return lead, "\n".join(lines[k:])


def _split_long(chunk: str, markers: tuple[str, ...]) -> list[str]:
    if len(chunk) <= MAX_CHUNK_CHARS:
        return [chunk]
    paras = re.split(r"\n\s*\n", chunk)
    out: list[str] = []
    cur = ""
    pending_comment = ""
    for p in paras:
        p_lines = [ln for ln in p.split("\n") if ln.strip()]
        comment_only = bool(p_lines) and all(_is_comment_line(ln, markers) for ln in p_lines)
        if comment_only:
            pending_comment = (pending_comment + "\n\n" + p).strip("\n")
            continue
        piece = (pending_comment + "\n\n" + p).strip("\n") if pending_comment else p
        pending_comment = ""
        if cur and len(cur) + len(piece) + 2 > MAX_CHUNK_CHARS:
            out.append(cur)
            cur = piece
        else:
            cur = (cur + "\n\n" + piece) if cur else piece
    if pending_comment:
        cur = (cur + "\n\n" + pending_comment) if cur else pending_comment
    if cur:
        out.append(cur)
    # hard split any still-huge piece on line boundaries
    final: list[str] = []
    for c in out:
        while len(c) > MAX_CHUNK_CHARS * 2:
            cut = c.rfind("\n", 0, MAX_CHUNK_CHARS)
            cut = cut if cut > 0 else MAX_CHUNK_CHARS
            final.append(c[:cut])
            c = c[cut:].lstrip("\n")
        if c.strip():
            final.append(c)
    return final or [chunk]


def _split_sql_chunks(text: str, path: Path) -> list[tuple[str, str]]:
    markers = ("--", "#", "//") if path.suffix.lower() in {".txt", ".md"} else ("--",)
    if path.suffix.lower() == ".md":
        markers = ("--",)
    pieces = _split_statements(text)
    # A statement piece may begin with the comments that FOLLOWED the previous
    # statement's ';' on the same line; keep them in order (they precede this statement).
    raw_chunks: list[str] = []
    trailing_comments: list[str] = []
    for piece in pieces:
        lead, rest = _attach_leading_comments(piece, markers)
        if not rest.strip():
            # comment-only piece (e.g. trailing notes at end of file): attach to previous chunk
            if raw_chunks:
                raw_chunks[-1] = raw_chunks[-1].rstrip() + "\n" + piece.strip("\n")
            else:
                trailing_comments.append(piece)
            continue
        body = piece
        if trailing_comments:
            body = "\n".join(trailing_comments) + "\n" + body
            trailing_comments = []
        raw_chunks.append(body.strip("\n"))
    if trailing_comments and not raw_chunks:
        raw_chunks.append("\n".join(trailing_comments).strip("\n"))
    chunks: list[tuple[str, str]] = []
    expanded: list[str] = []
    for c in raw_chunks:
        expanded.extend(_split_long(c, markers))
    multi = len(expanded) > 1
    for i, c in enumerate(expanded):
        if not c.strip():
            continue
        if not multi:
            chunks.append((path.stem, c.strip()))
            continue
        lead, _ = _attach_leading_comments(c, markers)
        head = _heading(lead, markers)
        if head is None:
            m = re.search(r"(?:--|#)\s*(.+)", c)
            head = m.group(1).strip()[:80] if m else None
        title = "%s: %s" % (path.stem, head) if head else "%s#%d" % (path.stem, i + 1)
        chunks.append((title, c.strip()))
    return chunks


def _py_heading(block: str) -> str | None:
    for ln in block.split("\n"):
        s = ln.strip()
        if s.startswith("#"):
            h = s.lstrip("#").strip()
            if h:
                return h[:80]
        m = re.match(r"^(?:async\s+)?(?:def|class)\s+(\w+)", s)
        if m:
            return m.group(1)
    return None


def _split_py_chunks(text: str, path: Path) -> list[tuple[str, str]]:
    """Long Python files: split at top-level def/class, keeping the comment lines
    directly above a def/class with that def/class. Blocks are packed up to
    MAX_CHUNK_CHARS; a single oversized block is split on line boundaries."""
    if len(text) <= MAX_CHUNK_CHARS or not text.strip():
        return [(path.stem, text.strip())] if text.strip() else []
    lines = text.split("\n")
    blocks: list[str] = []
    cur: list[str] = []
    for ln in lines:
        if re.match(r"^(?:async\s+def|def|class)\s", ln) and any(x.strip() for x in cur):
            head: list[str] = []
            while cur and cur[-1].strip().startswith("#"):
                head.insert(0, cur.pop())
            if any(x.strip() for x in cur):
                blocks.append("\n".join(cur).strip("\n"))
            cur = list(head)
        cur.append(ln)
    if any(x.strip() for x in cur):
        blocks.append("\n".join(cur).strip("\n"))
    packed: list[str] = []
    buf = ""
    for b in blocks:
        if buf and len(buf) + len(b) + 2 > MAX_CHUNK_CHARS:
            packed.append(buf)
            buf = b
        else:
            buf = (buf + "\n\n" + b) if buf else b
    if buf:
        packed.append(buf)
    expanded: list[str] = []
    for c in packed:
        while len(c) > MAX_CHUNK_CHARS * 2:
            cut = c.rfind("\n", 0, MAX_CHUNK_CHARS)
            cut = cut if cut > 0 else MAX_CHUNK_CHARS
            expanded.append(c[:cut])
            c = c[cut:].lstrip("\n")
        if c.strip():
            expanded.append(c)
    multi = len(expanded) > 1
    out: list[tuple[str, str]] = []
    for i, c in enumerate(expanded):
        head = _py_heading(c) if multi else None
        title = ("%s: %s" % (path.stem, head)) if head else (
            "%s#%d" % (path.stem, i + 1) if multi else path.stem
        )
        out.append((title, c.strip()))
    return out


def load_history_corpus(root: str | Path) -> list[HistoryDoc]:
    root_p = Path(root)
    if not root_p.exists():
        return []
    docs: list[HistoryDoc] = []
    idx = 0
    for path in sorted(root_p.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in CODE_SUFFIXES:
            continue
        if path.name.startswith("."):
            continue
        rel = str(path.relative_to(root_p))
        try:
            if path.suffix.lower() == ".ipynb":
                raw = _read_ipynb(path)
            else:
                raw = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if not raw.strip():
            continue
        raw = raw.replace("\r\n", "\n").replace("\r", "\n")
        suf = path.suffix.lower()
        if suf in SQL_SUFFIXES:
            pieces = _split_sql_chunks(raw, path)
        elif suf == ".py":
            pieces = _split_py_chunks(raw, path)
        else:
            pieces = _split_sql_chunks(raw, path)
        n_pieces = len(pieces)
        for ci, (title, chunk) in enumerate(pieces):
            tables = _extract_tables_sqlglot(chunk)
            doc_id = "h%d" % idx
            idx += 1
            docs.append(
                HistoryDoc(
                    doc_id=doc_id,
                    path=rel,
                    title=title,
                    text=chunk.strip(),
                    tables=tables,
                    meta={
                        "suffix": suf,
                        "bytes": len(chunk.encode("utf-8")),
                        "chunk_index": ci + 1,
                        "chunk_count": n_pieces,
                    },
                )
            )
    return docs


def tables_from_docs(docs: Iterable[HistoryDoc]) -> list[str]:
    out: set[str] = set()
    for d in docs:
        out.update(d.tables)
    return sorted(out)
