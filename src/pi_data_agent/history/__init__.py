"""History code corpus + local retrieval (no LLM in retrieval)."""

from .corpus import HistoryDoc, load_history_corpus, tables_from_docs
from .retrievers import (
    DEFAULT_ALGORITHM,
    AlgorithmName,
    HistoryIndex,
    RetrievalHit,
    RetrievalResult,
    hit_at_k,
    mrr,
)

__all__ = [
    "HistoryDoc",
    "load_history_corpus",
    "tables_from_docs",
    "DEFAULT_ALGORITHM",
    "AlgorithmName",
    "HistoryIndex",
    "RetrievalHit",
    "RetrievalResult",
    "hit_at_k",
    "mrr",
]
