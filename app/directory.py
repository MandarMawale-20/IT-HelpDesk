"""User directory lookup.

Trust boundary: identity comes strictly from the session/header user_id.
No fuzzy matching (e.g. 'vikram.p' != 'vik').
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import BASE_DIR


def lookup_user(
    user_id: Optional[str],
    directory_path: Path | str | None = None,
) -> Optional[Dict[str, Any]]:
    """Return exact directory record for user_id, or None if unknown."""
    if not user_id:
        return None
    path = Path(directory_path) if directory_path else BASE_DIR / "data" / "directory.json"
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("users", {}).get(user_id)
