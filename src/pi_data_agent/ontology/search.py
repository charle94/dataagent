"""Chinese-friendly lexical search over ontology (name / synonym / substring)."""

from __future__ import annotations

from dataclasses import dataclass

from .models import Ontology


@dataclass
class SearchHit:
    kind: str
    name: str
    score: float
    snippet: str
    payload: dict


def _score(query: str, text: str) -> float:
    q = query.strip().lower()
    t = (text or "").lower()
    if not q or not t:
        return 0.0
    if q == t:
        return 100.0
    if t.startswith(q) or q.startswith(t):
        return 80.0
    if q in t:
        return 60.0 + min(20.0, 20.0 * len(q) / max(len(t), 1))
    # character overlap for Chinese short queries
    overlap = len(set(q) & set(t))
    if overlap:
        return 20.0 * overlap / max(len(set(q)), 1)
    return 0.0


def search_ontology(ontology: Ontology, query: str, limit: int = 10) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for c in ontology.concepts:
        best = max([_score(query, c.name)] + [_score(query, s) for s in c.synonyms] + [_score(query, c.description)])
        if best > 0:
            hits.append(
                SearchHit(
                    "concept",
                    c.name,
                    best,
                    c.description or ",".join(c.synonyms),
                    c.model_dump(),
                )
            )
    for m in ontology.mappings:
        best = max(_score(query, m.concept), _score(query, m.column), _score(query, m.table), _score(query, m.description))
        if best > 0:
            hits.append(
                SearchHit(
                    "mapping",
                    f"{m.table}.{m.column}",
                    best * 0.9,
                    f"{m.concept}: {m.description}",
                    m.model_dump(),
                )
            )
    for r in ontology.relationships:
        best = max(
            _score(query, r.name),
            _score(query, r.left_table),
            _score(query, r.right_table),
            _score(query, f"{r.left_table}.{r.left_column}"),
            _score(query, f"{r.right_table}.{r.right_column}"),
        )
        if best > 0:
            hits.append(
                SearchHit(
                    "relationship",
                    r.name,
                    best * 0.85,
                    f"{r.left_table}.{r.left_column} -> {r.right_table}.{r.right_column}",
                    r.model_dump(),
                )
            )
    for metric in ontology.metrics:
        best = max(_score(query, metric.name), _score(query, metric.description), _score(query, metric.concept or ""))
        if best > 0:
            hits.append(
                SearchHit(
                    "metric",
                    metric.name,
                    best * 0.95,
                    metric.description or metric.sql[:120],
                    metric.model_dump(),
                )
            )
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:limit]
