"""Secret redaction module.

Trust boundary: first step of the pipeline. Accepts raw user text and returns
RedactedText containing only masked text and secret type names (never values).
Also provides a logging.Filter for defence-in-depth redaction of log records.
"""

from __future__ import annotations

import logging
import re
from typing import List

from app.config import get_settings
from app.models import RedactedText


def redact(raw_text: str, config_path: str | None = None) -> RedactedText:
    """Mask sensitive values using patterns from config.yaml."""
    settings = get_settings(config_path)
    text = raw_text
    found: List[str] = []

    for rule in settings.redaction:
        regex = re.compile(rule.pattern)

        def _replace(match: re.Match[str], rtype: str = rule.type) -> str:
            if rtype not in found:
                found.append(rtype)
            if match.lastindex and match.lastindex >= 1:
                full = match.group(0)
                secret = match.group(1)
                return full.replace(secret, f"[{rtype}]", 1)
            return f"[{rtype}]"

        text = regex.sub(_replace, text)

    return RedactedText(text=text, secrets_found=found)


class RedactionLogFilter(logging.Filter):
    """Defence-in-depth filter that redacts any log message before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg).text
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact(a).text if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact(v).text if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True
