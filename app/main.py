"""FastAPI application routes for IT Helpdesk AI Assistant.

Trust boundary: routes only; no business logic.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse

from app.config import BASE_DIR, get_settings
from app.db import DEFAULT_DB_PATH, get_connection, get_conversation, init_db, list_conversations
from app.directory import lookup_user
from app.kb import load_kb
from app.models import ChatRequest, ChatResponse, OverrideRequest
from app.pipeline import run_pipeline
from app.redact import RedactionLogFilter
from app.retrieval import Retriever
from app.vector_store import KBVectorStore, VectorStoreUnavailable


logging.basicConfig(level=logging.INFO)
for handler in logging.getLogger().handlers:
    handler.addFilter(RedactionLogFilter())

app = FastAPI(title="IT Helpdesk AI Assistant")

_SETTINGS = get_settings()
init_db(DEFAULT_DB_PATH)
_ARTICLES = load_kb(persist_status=True)
try:
    _VECTOR_STORE: Optional[KBVectorStore] = KBVectorStore(_SETTINGS, _ARTICLES)
except VectorStoreUnavailable:
    _VECTOR_STORE = None

_RETRIEVER = Retriever(_ARTICLES, _SETTINGS, vector_store=_VECTOR_STORE)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "app" / "static" / "index.html")


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "vector_store": "ready" if _VECTOR_STORE is not None else "degraded_lexical",
        "kb_articles": len(_ARTICLES),
    }


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest, x_user: Optional[str] = Header(default=None)) -> ChatResponse:
    return run_pipeline(
        req=req,
        user_id=x_user,
        retriever=_RETRIEVER,
        articles=_ARTICLES,
        settings=_SETTINGS,
        db_path=DEFAULT_DB_PATH,
    )


@app.get("/conversations")
def api_list_conversations(outcome: Optional[str] = None, flag: Optional[str] = None) -> list:
    return list_conversations(outcome=outcome, flag=flag, db_path=DEFAULT_DB_PATH)


@app.get("/conversations/{conv_id}")
def api_get_conversation(conv_id: str) -> dict:
    conv = get_conversation(conv_id, db_path=DEFAULT_DB_PATH)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@app.post("/conversations/{conv_id}/override")
def api_override(
    conv_id: str,
    body: OverrideRequest,
    x_user: Optional[str] = Header(default=None),
) -> dict:
    user_rec = lookup_user(x_user)
    if not user_rec or user_rec.get("role") != "agent":
        raise HTTPException(status_code=403, detail="Agent role required for override")
    if not body.reason.strip():
        raise HTTPException(status_code=400, detail="Override reason is required")

    conv = get_conversation(conv_id, db_path=DEFAULT_DB_PATH)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection(DEFAULT_DB_PATH)
    try:
        for field in ("category", "priority", "outcome"):
            new_val = getattr(body, field)
            if new_val and new_val != conv.get(field):
                conn.execute(
                    f"UPDATE conversations SET {field} = ?, overridden = 1 WHERE id = ?",
                    (new_val, conv_id),
                )
                conn.execute(
                    """
                    INSERT INTO audit_log (id, ts, conversation_id, actor, action, field, old_value, new_value, reason)
                    VALUES (?, ?, ?, ?, 'override', ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4())[:12],
                        now,
                        conv_id,
                        x_user,
                        field,
                        str(conv.get(field)),
                        new_val,
                        body.reason.strip(),
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    return {"status": "updated", "conversation_id": conv_id}


@app.get("/audit")
def api_audit() -> list:
    conn = get_connection(DEFAULT_DB_PATH)
    try:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY ts DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.get("/tickets")
def api_tickets() -> list:
    conn = get_connection(DEFAULT_DB_PATH)
    try:
        rows = conn.execute("SELECT * FROM tickets ORDER BY created_ts DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.get("/kb")
def api_kb() -> list:
    return [
        {
            "kb_id": a.kb_id,
            "title": a.title,
            "category": a.category,
            "requires_ticket": a.requires_ticket,
            "quarantined": a.quarantined,
            "removed_sentences": a.removed_sentences,
            "content": a.content,
        }
        for a in _ARTICLES
    ]
