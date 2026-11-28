"""Hybrid retrieval (BM25 + ChromaDB cosine) with CAG expansion and lexical fallback.

Trust boundary: operates only on sanitised KB articles and redacted/English queries.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from rank_bm25 import BM25Okapi

from app.config import Settings
from app.models import Candidate, KBArticle, RetrievalResult
from app.vector_store import KBVectorStore, VectorStoreUnavailable, build_kb_chunks


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class Retriever:
    def __init__(
        self,
        articles: List[KBArticle],
        settings: Settings,
        vector_store: Optional[KBVectorStore] = None,
    ) -> None:
        self.articles = articles
        self.article_map: Dict[str, KBArticle] = {a.kb_id: a for a in articles}
        self.settings = settings
        self.chunks = build_kb_chunks(articles)
        self.chunk_map = {c["chunk_id"]: c for c in self.chunks}
        tokenized = [_tokenize(c["text"]) for c in self.chunks]
        self.bm25 = BM25Okapi(tokenized) if tokenized else None
        self.vector_store = vector_store

    def retrieve(
        self,
        query: str,
        category: str,
        mode: Optional[str] = None,
        planner_kb_ids: Optional[List[str]] = None,
    ) -> RetrievalResult:
        active_mode = mode or self.settings.retrieval.mode
        degraded = False

        # Lexical scores per chunk
        lex_scores: Dict[str, float] = {}
        if self.bm25 and self.chunks:
            raw_bm25 = self.bm25.get_scores(_tokenize(query))
            lex_ref = max(self.settings.retrieval.lex_ref, 1e-6)
            for chunk, raw in zip(self.chunks, raw_bm25):
                lex_scores[chunk["chunk_id"]] = min(1.0, max(0.0, float(raw) / lex_ref))

        # Semantic scores per chunk
        sem_scores: Dict[str, float] = {}
        if active_mode != "lexical_only":
            if self.vector_store is None:
                degraded = True
            else:
                try:
                    hits = self.vector_store.query(query, n=self.settings.embeddings.n_results)
                    for cid, _kb_id, sim in hits:
                        sem_scores[cid] = sim
                except VectorStoreUnavailable:
                    degraded = True

        # Fuse per chunk and aggregate max per article
        w_sem = self.settings.retrieval.weights.get("semantic", 0.6)
        w_lex = self.settings.retrieval.weights.get("lexical", 0.4)
        boost_kbs = set(self.settings.category_to_kb.get(category, []))

        per_article: Dict[str, Dict] = {}
        for chunk in self.chunks:
            cid = chunk["chunk_id"]
            kb_id = chunk["kb_id"]
            if active_mode == "cag" and planner_kb_ids is not None and kb_id not in planner_kb_ids:
                continue

            lex = lex_scores.get(cid, 0.0)
            sem = sem_scores.get(cid, 0.0)
            boost = self.settings.retrieval.category_boost if kb_id in boost_kbs else 0.0

            if degraded or active_mode == "lexical_only":
                score = min(1.0, lex + boost)
            else:
                score = min(1.0, w_sem * sem + w_lex * lex + boost)

            cur = per_article.get(kb_id)
            if cur is None or score > cur["score"]:
                per_article[kb_id] = {
                    "score": score,
                    "sem": sem,
                    "lex": lex,
                    "chunks": [chunk["text"]],
                }
            elif score >= cur["score"] * 0.8:
                cur["chunks"].append(chunk["text"])

        ranked = sorted(per_article.items(), key=lambda kv: kv[1]["score"], reverse=True)
        top_k = ranked[: self.settings.retrieval.top_k]

        candidates: List[Candidate] = []
        for kb_id, info in top_k:
            art = self.article_map[kb_id]
            full_text = art.content if active_mode in ("hybrid", "cag") else " ".join(info["chunks"])
            candidates.append(
                Candidate(
                    kb_id=kb_id,
                    title=art.title,
                    score=round(info["score"], 4),
                    sem=round(info["sem"], 4),
                    lex=round(info["lex"], 4),
                    chunks=info["chunks"],
                    text=full_text,
                    requires_ticket=art.requires_ticket,
                    quarantined=art.quarantined,
                )
            )

        return RetrievalResult(candidates=candidates, degraded=degraded, mode=active_mode)
