"""ChromaDB + local sentence-transformers wrapper.

Trust boundary: ONLY module allowed to import chromadb or sentence_transformers.
Indexes ONLY sanitised KB sentence chunks (never user text). Computes embeddings
locally and passes them explicitly. Rebuilds collection on fingerprint mismatch.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Tuple

from app.config import BASE_DIR, Settings
from app.kb import split_sentences
from app.models import KBArticle


class VectorStoreUnavailable(Exception):
    """Raised when ChromaDB or the local embedding model fails."""


def compute_kb_fingerprint(articles: List[KBArticle], settings: Settings) -> str:
    payload = {
        "model": settings.embeddings.model,
        "chunker_version": settings.embeddings.chunker_version,
        "articles": [
            {"kb_id": a.kb_id, "title": a.title, "content": a.content}
            for a in articles
        ],
    }
    raw = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_kb_chunks(articles: List[KBArticle]) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    for art in articles:
        if art.quarantined:
            continue
        for idx, sent in enumerate(split_sentences(art.content)):
            text = f"{art.title}: {sent}"
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            chunks.append(
                {
                    "chunk_id": f"{art.kb_id}__{idx}",
                    "kb_id": art.kb_id,
                    "title": art.title,
                    "category": art.category,
                    "chunk_idx": idx,
                    "content_hash": content_hash,
                    "text": text,
                }
            )
    return chunks


class KBVectorStore:
    def __init__(self, settings: Settings, articles: List[KBArticle]) -> None:
        self.settings = settings
        self.articles = articles
        self._client = None
        self._collection = None
        self._model = None
        self._init_store()

    def _init_store(self) -> None:
        if not self.settings.embeddings.enabled:
            raise VectorStoreUnavailable("Embeddings disabled in config")
        try:
            import chromadb
            from sentence_transformers import SentenceTransformer

            chroma_path = str(BASE_DIR / self.settings.embeddings.chroma_path)
            self._client = chromadb.PersistentClient(path=chroma_path)
            self._model = SentenceTransformer(self.settings.embeddings.model)

            fp = compute_kb_fingerprint(self.articles, self.settings)
            col_name = self.settings.embeddings.collection

            existing_cols = [c.name for c in self._client.list_collections()]
            if col_name in existing_cols:
                col = self._client.get_collection(col_name)
                if (col.metadata or {}).get("fingerprint") == fp:
                    self._collection = col
                    return
                self._client.delete_collection(col_name)

            col = self._client.create_collection(
                name=col_name,
                metadata={"hnsw:space": "cosine", "fingerprint": fp},
            )
            chunks = build_kb_chunks(self.articles)
            if chunks:
                texts = [c["text"] for c in chunks]
                embeddings = self._model.encode(texts, normalize_embeddings=True).tolist()
                col.add(
                    ids=[c["chunk_id"] for c in chunks],
                    documents=texts,
                    embeddings=embeddings,
                    metadatas=[
                        {
                            "kb_id": c["kb_id"],
                            "title": c["title"],
                            "category": c["category"],
                            "chunk_idx": c["chunk_idx"],
                            "content_hash": c["content_hash"],
                        }
                        for c in chunks
                    ],
                )
            self._collection = col
        except VectorStoreUnavailable:
            raise
        except Exception as exc:
            raise VectorStoreUnavailable(f"Vector store init failed: {exc}") from exc

    def query(self, text: str, n: int | None = None) -> List[Tuple[str, str, float]]:
        """Return list of (chunk_id, kb_id, cosine_sim)."""
        if self._collection is None or self._model is None:
            raise VectorStoreUnavailable("Vector store not initialized")
        try:
            n_results = n or self.settings.embeddings.n_results
            q_emb = self._model.encode([text], normalize_embeddings=True).tolist()
            res = self._collection.query(
                query_embeddings=q_emb,
                n_results=n_results,
                include=["metadatas", "distances"],
            )
            ids = (res.get("ids") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]

            out: List[Tuple[str, str, float]] = []
            for cid, meta, dist in zip(ids, metas, dists):
                cos_sim = max(0.0, min(1.0, 1.0 - float(dist)))
                out.append((cid, str(meta["kb_id"]), cos_sim))
            return out
        except Exception as exc:
            raise VectorStoreUnavailable(f"Vector store query failed: {exc}") from exc
