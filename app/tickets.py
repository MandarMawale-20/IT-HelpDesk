"""Idempotent ticket creation with reconcile-before-retry and PENDING queue.

Trust boundary: never accepts assignee from chat; never creates duplicate
tickets for the same idempotency_key.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import Settings
from app.db import DEFAULT_DB_PATH, get_connection
from app.models import Ticket


class TicketAPITimeout(Exception):
    """Simulated or real timeout from the ticket backend."""


def make_idempotency_key(user: str, category: str, summary: str, date_str: str | None = None) -> str:
    day = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    norm_summary = re.sub(r"\s+", " ", summary.strip().lower())[:120]
    raw = f"{user}|{category}|{norm_summary}|{day}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lookup_by_key(idem_key: str, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[Ticket]:
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM tickets WHERE idem_key = ?", (idem_key,)).fetchone()
        if not row:
            return None
        return Ticket(
            id=row["id"],
            idem_key=row["idem_key"],
            user_id=row["user_id"],
            category=row["category"],
            priority=row["priority"],
            summary=row["summary"],
            status=row["status"],
            created_ts=row["created_ts"],
            reconciled=bool(row["reconciled"]),
        )
    finally:
        conn.close()


def _mock_api_create(
    user: str,
    category: str,
    priority: str,
    summary: str,
    idem_key: str,
    simulate_timeout: bool,
    db_path: Path | str,
) -> Ticket:
    existing = lookup_by_key(idem_key, db_path)
    if existing:
        return existing

    now = datetime.now(timezone.utc).isoformat()
    ticket_id = f"INC-{idem_key[:6].upper()}"
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO tickets (id, idem_key, user_id, category, priority, summary, status, created_ts, reconciled)
            VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?, 0)
            """,
            (ticket_id, idem_key, user, category, priority, summary, now),
        )
        conn.commit()
    finally:
        conn.close()

    if simulate_timeout:
        raise TicketAPITimeout("Ticket API timed out after storing ticket")

    return Ticket(
        id=ticket_id,
        idem_key=idem_key,
        user_id=user,
        category=category,
        priority=priority,
        summary=summary,
        status="OPEN",
        created_ts=now,
        reconciled=False,
    )


def create_ticket(
    user: str,
    category: str,
    priority: str,
    summary: str,
    idempotency_key: str,
    settings: Settings,
    simulate_timeout: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Ticket:
    """Create a ticket idempotently with reconcile-before-retry."""
    existing = lookup_by_key(idempotency_key, db_path)
    if existing:
        return existing

    try:
        return _mock_api_create(
            user, category, priority, summary, idempotency_key, simulate_timeout, db_path
        )
    except TicketAPITimeout:
        # Reconcile first
        reconciled = lookup_by_key(idempotency_key, db_path)
        if reconciled:
            conn = get_connection(db_path)
            try:
                conn.execute(
                    "UPDATE tickets SET reconciled = 1 WHERE idem_key = ?",
                    (idempotency_key,),
                )
                conn.commit()
            finally:
                conn.close()
            reconciled.reconciled = True
            return reconciled

        # Retry with same key
        for _ in range(settings.ticket.retries):
            try:
                return _mock_api_create(
                    user, category, priority, summary, idempotency_key, False, db_path
                )
            except TicketAPITimeout:
                continue

        # Queue as PENDING
        now = datetime.now(timezone.utc).isoformat()
        pending_id = f"PEND-{idempotency_key[:6].upper()}"
        conn = get_connection(db_path)
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO tickets (id, idem_key, user_id, category, priority, summary, status, created_ts, reconciled)
                VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, 0)
                """,
                (pending_id, idempotency_key, user, category, priority, summary, now),
            )
            conn.commit()
        finally:
            conn.close()
        return Ticket(
            id=pending_id,
            idem_key=idempotency_key,
            user_id=user,
            category=category,
            priority=priority,
            summary=summary,
            status="PENDING",
            created_ts=now,
            reconciled=False,
        )
