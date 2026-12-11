"""Lightweight offline tokenizer for Chinese + English history-code search.

Uses character unigrams/bigrams for CJK and word tokens for Latin/digits.
No external NLP models; suitable for offline / Windows-packaged installs.
"""

from __future__ import annotations

import re

_LATIN = re.compile(r"[A-Za-z0-9_]+")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    """Tokenize mixed Chinese/English text into a bag of tokens."""
    if not text:
        return []
    s = text.lower()
    tokens: list[str] = []
    for m in _LATIN.finditer(s):
        tokens.append(m.group(0))
    i = 0
    n = len(s)
    while i < n:
        if _CJK_CHAR.match(s[i]):
            j = i
            while j < n and _CJK_CHAR.match(s[j]):
                j += 1
            run = s[i:j]
            for ch in run:
                tokens.append(ch)
            for k in range(len(run) - 1):
                tokens.append(run[k : k + 2])
            i = j
        else:
            i += 1
    return tokens


def tokenize_unique(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for t in tokenize(text):
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def char_overlap_score(query: str, text: str) -> float:
    """Baseline literal / character-overlap score (same spirit as ontology.search)."""
    q = (query or "").strip().lower()
    t = (text or "").lower()
    if not q or not t:
        return 0.0
    if q == t:
        return 100.0
    if t.startswith(q) or q.startswith(t):
        return 80.0
    if q in t:
        return 60.0 + min(20.0, 20.0 * len(q) / max(len(t), 1))
    q_chars = set(q)
    t_chars = set(t)
    overlap = len(q_chars & t_chars)
    if overlap:
        return 20.0 * overlap / max(len(q_chars), 1)
    qt = set(tokenize(q))
    tt = set(tokenize(t))
    if not qt:
        return 0.0
    shared = len(qt & tt)
    if shared:
        return 15.0 * shared / len(qt)
    return 0.0
