"""Local offline retrieval algorithms for history code +口径.

Algorithms (no LLM in retrieval path):
- literal: character/substring overlap baseline (same spirit as ontology.search)
- bm25: BM25F over fields (code body, extracted tables, filename)
- tfidf: field-weighted TF-IDF cosine similarity
- rrf: Reciprocal Rank Fusion of the above three

Field weighting: the code body (including comments / 口径说明) carries the most
weight; extracted table names help a little; the filename/title helps but is
weighted lowest, so a misleading filename does not outrank matching code.

Default is chosen by offline eval (see scripts/eval_history_retrieval.py).
"""

from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal, Sequence

from .corpus import HistoryDoc
from .tokenize import char_overlap_score, tokenize

AlgorithmName = Literal["literal", "bm25", "tfidf", "rrf"]
DEFAULT_ALGORITHM: AlgorithmName = "rrf"

# Field weights (BM25F-style). Body > tables > filename.
FIELD_WEIGHTS: dict[str, float] = {"body": 1.0, "tables": 0.4, "name": 0.3}
# Per-field length normalisation (BM25F b_f). Filenames are short, so weaker.
FIELD_B: dict[str, float] = {"body": 0.75, "tables": 0.3, "name": 0.3}
FIELDS = ("body", "tables", "name")

# Max characters of a matched chunk passed on as 口径参考 (line breaks kept).
CONTENT_CHAR_CAP = 6000
# Short preview for compact display.
PREVIEW_CHARS = 240
# RRF fusion weights for (literal, bm25, tfidf). The character-overlap literal
# baseline is kept at weight 1; TF-IDF cosine
# performed best on the expanded simulated eval set.
RRF_WEIGHTS: dict[str, float] = {"literal": 1.0, "bm25": 1.0, "tfidf": 2.0}
# At most this many chunks of the same file in one result list (None = no cap).
MAX_CHUNKS_PER_FILE: int | None = 2


@dataclass
class RetrievalHit:
    doc_id: str
    score: float
    rank: int
    path: str
    title: str
    snippet: str
    tables: list[str]
    algorithm: str
    doc: HistoryDoc | None = None
    content: str = ""
    content_truncated: bool = False
    content_chars: int = 0
    chunk_index: int = 1
    chunk_count: int = 1


@dataclass
class RetrievalResult:
    algorithm: str
    hits: list[RetrievalHit]
    elapsed_ms: float
    meta: dict = field(default_factory=dict)


def _snippet(text: str, limit: int = PREVIEW_CHARS) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[: limit - 1] + "…"


def content_for_reference(text: str, limit: int = CONTENT_CHAR_CAP) -> tuple[str, bool]:
    """Full chunk text with line breaks preserved, capped for very large chunks."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if len(raw) <= limit:
        return raw, False
    cut = raw[:limit]
    nl = cut.rfind("\n")
    if nl >= int(limit * 0.6):
        cut = cut[:nl]
    return cut.rstrip() + "\n…（片段超过 %d 字符，已截断）" % limit, True


def _doc_fields(d: HistoryDoc) -> dict[str, str]:
    return {
        "body": d.body_field(),
        "tables": " ".join(d.tables),
        "name": d.filename_field(),
    }


class HistoryIndex:
    """In-memory index supporting literal / BM25(F) / TF-IDF / RRF with field weights."""

    def __init__(
        self,
        docs: Sequence[HistoryDoc],
        k1: float = 1.2,
        field_weights: dict[str, float] | None = None,
    ):
        self.docs = list(docs)
        self.by_id = {d.doc_id: d for d in self.docs}
        self.k1 = k1
        self.weights = dict(field_weights or FIELD_WEIGHTS)
        # per field: token counters, lengths, avg length
        self._tf: dict[str, list[Counter[str]]] = {f: [] for f in FIELDS}
        self._len: dict[str, list[int]] = {f: [] for f in FIELDS}
        self._avg: dict[str, float] = {f: 0.0 for f in FIELDS}
        self._df: Counter[str] = Counter()
        self._idf: dict[str, float] = {}
        self._tfidf_vecs: list[dict[str, float]] = []
        self._tfidf_norms: list[float] = []
        self._literal_fields: list[dict[str, str]] = []
        self._build()

    def _build(self) -> None:
        n = len(self.docs)
        if n == 0:
            return
        for d in self.docs:
            fields = _doc_fields(d)
            self._literal_fields.append(fields)
            seen: set[str] = set()
            for f in FIELDS:
                toks = tokenize(fields[f])
                c = Counter(toks)
                self._tf[f].append(c)
                self._len[f].append(len(toks))
                seen.update(c)
            self._df.update(seen)
        for f in FIELDS:
            self._avg[f] = (sum(self._len[f]) / n) or 1.0
        for term, df in self._df.items():
            self._idf[term] = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
        # Field-weighted TF-IDF: combine per-field length-normalised tf, then idf.
        for i in range(n):
            wtf: dict[str, float] = defaultdict(float)
            for f in FIELDS:
                w = self.weights.get(f, 0.0)
                if w <= 0 or not self._tf[f][i]:
                    continue
                b = FIELD_B[f]
                norm_len = 1 - b + b * self._len[f][i] / (self._avg[f] or 1.0)
                for term, c in self._tf[f][i].items():
                    wtf[term] += w * c / (norm_len or 1.0)
            vec: dict[str, float] = {}
            for term, c in wtf.items():
                idf = math.log((1.0 + n) / (1.0 + self._df[term])) + 1.0
                vec[term] = (1.0 + math.log(c)) * idf if c > 0 else 0.0
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self._tfidf_vecs.append(vec)
            self._tfidf_norms.append(norm)

    def _hits_from_scores(
        self, scores: dict[str, float], algorithm: str, limit: int
    ) -> list[RetrievalHit]:
        ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
        hits: list[RetrievalHit] = []
        per_file: dict[str, int] = {}
        for doc_id, score in ranked:
            if score <= 0 or len(hits) >= limit:
                continue
            if MAX_CHUNKS_PER_FILE is not None:
                pth = self.by_id[doc_id].path
                if per_file.get(pth, 0) >= MAX_CHUNKS_PER_FILE:
                    continue
                per_file[pth] = per_file.get(pth, 0) + 1
            i = len(hits)
            d = self.by_id[doc_id]
            content, truncated = content_for_reference(d.text)
            hits.append(
                RetrievalHit(
                    doc_id=doc_id,
                    score=float(score),
                    rank=i + 1,
                    path=d.path,
                    title=d.title,
                    snippet=_snippet(d.text),
                    tables=list(d.tables),
                    algorithm=algorithm,
                    doc=d,
                    content=content,
                    content_truncated=truncated,
                    content_chars=len(d.text),
                    chunk_index=int((d.meta or {}).get("chunk_index", 1)),
                    chunk_count=int((d.meta or {}).get("chunk_count", 1)),
                )
            )
        return hits

    def search_literal(self, query: str, limit: int = 10) -> RetrievalResult:
        t0 = time.perf_counter()
        scores: dict[str, float] = {}
        for i, d in enumerate(self.docs):
            fields = self._literal_fields[i]
            s = 0.0
            for f in FIELDS:
                if fields[f]:
                    s += self.weights.get(f, 0.0) * char_overlap_score(query, fields[f])
            if s > 0:
                scores[d.doc_id] = s
        hits = self._hits_from_scores(scores, "literal", limit)
        return RetrievalResult("literal", hits, (time.perf_counter() - t0) * 1000)

    def search_bm25(self, query: str, limit: int = 10) -> RetrievalResult:
        """BM25F: weighted pseudo term frequency across fields, then BM25 saturation."""
        t0 = time.perf_counter()
        q_terms = list(dict.fromkeys(tokenize(query)))
        scores: dict[str, float] = {}
        if q_terms and self.docs:
            for i, d in enumerate(self.docs):
                score = 0.0
                for term in q_terms:
                    wtf = 0.0
                    for f in FIELDS:
                        c = self._tf[f][i].get(term, 0)
                        if not c:
                            continue
                        b = FIELD_B[f]
                        norm_len = 1 - b + b * self._len[f][i] / (self._avg[f] or 1.0)
                        wtf += self.weights.get(f, 0.0) * c / (norm_len or 1.0)
                    if wtf <= 0:
                        continue
                    idf = self._idf.get(term, 0.0)
                    score += idf * wtf / (self.k1 + wtf)
                if score > 0:
                    scores[d.doc_id] = score
        hits = self._hits_from_scores(scores, "bm25", limit)
        return RetrievalResult("bm25", hits, (time.perf_counter() - t0) * 1000)

    def search_tfidf(self, query: str, limit: int = 10) -> RetrievalResult:
        t0 = time.perf_counter()
        q_tf = Counter(tokenize(query))
        scores: dict[str, float] = {}
        n = len(self.docs)
        if q_tf and n:
            q_vec: dict[str, float] = {}
            for term, c in q_tf.items():
                df = self._df.get(term, 0)
                idf = math.log((1.0 + n) / (1.0 + df)) + 1.0
                q_vec[term] = (1.0 + math.log(c)) * idf
            q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
            for i, d in enumerate(self.docs):
                vec = self._tfidf_vecs[i]
                dot = 0.0
                for term, qv in q_vec.items():
                    if term in vec:
                        dot += qv * vec[term]
                cos = dot / (q_norm * self._tfidf_norms[i])
                if cos > 0:
                    scores[d.doc_id] = cos
        hits = self._hits_from_scores(scores, "tfidf", limit)
        return RetrievalResult("tfidf", hits, (time.perf_counter() - t0) * 1000)

    def search_rrf(
        self,
        query: str,
        limit: int = 10,
        k: int = 60,
        candidate_limit: int = 50,
    ) -> RetrievalResult:
        t0 = time.perf_counter()
        parts = [
            self.search_literal(query, limit=candidate_limit),
            self.search_bm25(query, limit=candidate_limit),
            self.search_tfidf(query, limit=candidate_limit),
        ]
        fused: dict[str, float] = defaultdict(float)
        for part in parts:
            w = RRF_WEIGHTS.get(part.algorithm, 1.0)
            if w <= 0:
                continue
            for h in part.hits:
                fused[h.doc_id] += w / (k + h.rank)
        hits = self._hits_from_scores(dict(fused), "rrf", limit)
        elapsed = (time.perf_counter() - t0) * 1000
        return RetrievalResult(
            "rrf",
            hits,
            elapsed,
            meta={
                "weights": dict(RRF_WEIGHTS),
                "components": {
                    p.algorithm: {"elapsed_ms": p.elapsed_ms, "hit_count": len(p.hits)}
                    for p in parts
                }
            },
        )

    def search(
        self, query: str, algorithm: AlgorithmName = DEFAULT_ALGORITHM, limit: int = 10
    ) -> RetrievalResult:
        if algorithm == "literal":
            return self.search_literal(query, limit=limit)
        if algorithm == "bm25":
            return self.search_bm25(query, limit=limit)
        if algorithm == "tfidf":
            return self.search_tfidf(query, limit=limit)
        if algorithm == "rrf":
            return self.search_rrf(query, limit=limit)
        raise ValueError("unknown algorithm: %s" % algorithm)

    def compare(self, query: str, limit: int = 10) -> dict[str, RetrievalResult]:
        return {
            "literal": self.search_literal(query, limit=limit),
            "bm25": self.search_bm25(query, limit=limit),
            "tfidf": self.search_tfidf(query, limit=limit),
            "rrf": self.search_rrf(query, limit=limit),
        }


def hit_payload(h: RetrievalHit) -> dict:
    """Public dict for a hit: short preview + full chunk content (line breaks kept)."""
    return {
        "doc_id": h.doc_id,
        "path": h.path,
        "title": h.title,
        "score": h.score,
        "rank": h.rank,
        "snippet": h.snippet,
        "content": h.content,
        "content_truncated": h.content_truncated,
        "content_chars": h.content_chars,
        "chunk_index": h.chunk_index,
        "chunk_count": h.chunk_count,
        "tables": h.tables,
        "algorithm": h.algorithm,
    }


def hit_at_k(ranked_ids: Sequence[str], relevant: set[str], k: int) -> float:
    return 1.0 if any(doc_id in relevant for doc_id in ranked_ids[:k]) else 0.0


def mrr(ranked_ids: Sequence[str], relevant: set[str]) -> float:
    for i, doc_id in enumerate(ranked_ids):
        if doc_id in relevant:
            return 1.0 / (i + 1)
    return 0.0
