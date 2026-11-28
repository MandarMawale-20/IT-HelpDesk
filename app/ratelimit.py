"""Per-user rate limiting and daily token budget enforcement.

Trust boundary: checked in code before any LLM call.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple

from app.config import get_settings
from app.db import DEFAULT_DB_PATH, get_connection


def check_and_increment_usage(
    user_id: str,
    estimated_tokens: int = 400,
    db_path: Path | str = DEFAULT_DB_PATH,
    config_path: str | None = None,
) -> Tuple[bool, str]:
    """Return (allowed, reason). Increments usage if allowed."""
    settings = get_settings(config_path)
    hour_window = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    day_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT msg_count FROM usage WHERE user_id = ? AND window_start = ?",
            (user_id, hour_window),
        ).fetchone()
        hour_count = row["msg_count"] if row else 0
        if hour_count >= settings.limits.msgs_per_hour:
            return False, f"Hourly message limit ({settings.limits.msgs_per_hour}) exceeded"

        day_row = conn.execute(
            "SELECT COALESCE(SUM(token_est), 0) AS total_tokens FROM usage WHERE user_id = ? AND window_start LIKE ?",
            (user_id, f"{day_prefix}%"),
        ).fetchone()
        day_tokens = day_row["total_tokens"] if day_row else 0
        if day_tokens + estimated_tokens > settings.limits.daily_token_budget:
            return False, f"Daily token budget ({settings.limits.daily_token_budget}) exceeded"

        conn.execute(
            """
            INSERT INTO usage (user_id, window_start, msg_count, token_est)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(user_id, window_start) DO UPDATE SET
                msg_count = msg_count + 1,
                token_est = token_est + excluded.token_est
            """,
            (user_id, hour_window, estimated_tokens),
        )
        conn.commit()
        return True, "ok"
    finally:
        conn.close()
