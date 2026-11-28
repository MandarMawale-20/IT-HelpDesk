"""SQLite persistence layer for IT Helpdesk AI Assistant.

Trust boundary: stores only redacted messages, decisions, tickets, audit logs,
usage counters, and KB quarantine status. Raw user messages are never stored.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import BASE_DIR


DEFAULT_DB_PATH = BASE_DIR / "helpdesk.db"


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                ts TEXT NOT NULL,
                user_id TEXT NOT NULL,
                identity_verified INTEGER NOT NULL,
                redacted_message TEXT NOT NULL,
                language TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                outcome TEXT NOT NULL,
                reason TEXT NOT NULL,
                rule_id TEXT NOT NULL,
                kb_id TEXT,
                kb_score REAL,
                retrieval_mode TEXT NOT NULL,
                llm_status TEXT NOT NULL,
                ticket_id TEXT,
                ticket_status TEXT,
                flags TEXT NOT NULL,
                reply TEXT NOT NULL,
                sub_decisions TEXT NOT NULL,
                overridden INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS trace_steps (
                conversation_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                ms REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY,
                idem_key TEXT UNIQUE NOT NULL,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                summary TEXT NOT NULL,
                status TEXT NOT NULL,
                created_ts TEXT NOT NULL,
                reconciled INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id TEXT PRIMARY KEY,
                ts TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                field TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage (
                user_id TEXT NOT NULL,
                window_start TEXT NOT NULL,
                msg_count INTEGER NOT NULL DEFAULT 0,
                token_est INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, window_start)
            );

            CREATE TABLE IF NOT EXISTS kb_status (
                kb_id TEXT PRIMARY KEY,
                quarantined INTEGER NOT NULL DEFAULT 0,
                removed_sentences TEXT NOT NULL DEFAULT '[]'
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def save_conversation(
    row: Dict[str, Any],
    trace_steps: List[Dict[str, Any]],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO conversations (
                id, ts, user_id, identity_verified, redacted_message, language,
                category, priority, outcome, reason, rule_id, kb_id, kb_score,
                retrieval_mode, llm_status, ticket_id, ticket_status, flags,
                reply, sub_decisions, overridden
            ) VALUES (
                :id, :ts, :user_id, :identity_verified, :redacted_message, :language,
                :category, :priority, :outcome, :reason, :rule_id, :kb_id, :kb_score,
                :retrieval_mode, :llm_status, :ticket_id, :ticket_status, :flags,
                :reply, :sub_decisions, :overridden
            )
            """,
            row,
        )
        for step in trace_steps:
            conn.execute(
                """
                INSERT INTO trace_steps (conversation_id, seq, name, status, detail, ms)
                VALUES (:conversation_id, :seq, :name, :status, :detail, :ms)
                """,
                step,
            )
        conn.commit()
    finally:
        conn.close()


def save_kb_status(
    kb_id: str,
    quarantined: bool,
    removed_sentences: List[str],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO kb_status (kb_id, quarantined, removed_sentences)
            VALUES (?, ?, ?)
            ON CONFLICT(kb_id) DO UPDATE SET
                quarantined=excluded.quarantined,
                removed_sentences=excluded.removed_sentences
            """,
            (kb_id, int(quarantined), json.dumps(removed_sentences)),
        )
        conn.commit()
    finally:
        conn.close()


def list_conversations(
    outcome: Optional[str] = None,
    flag: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        query = "SELECT * FROM conversations ORDER BY ts DESC"
        rows = [dict(r) for r in conn.execute(query).fetchall()]
        if outcome:
            rows = [r for r in rows if r["outcome"] == outcome]
        if flag:
            rows = [r for r in rows if flag in json.loads(r["flags"])]
        return rows
    finally:
        conn.close()


def get_conversation(
    conv_id: str, db_path: Path | str = DEFAULT_DB_PATH
) -> Optional[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if not row:
            return None
        conv = dict(row)
        steps = conn.execute(
            "SELECT seq, name, status, detail, ms FROM trace_steps WHERE conversation_id = ? ORDER BY seq",
            (conv_id,),
        ).fetchall()
        conv["trace"] = [dict(s) for s in steps]
        return conv
    finally:
        conn.close()
