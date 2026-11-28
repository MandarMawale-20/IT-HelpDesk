"""Pattern-based security guard for redacted user messages.

Trust boundary: operates only on RedactedText. Produces sticky boolean flags
for injection, impersonation, PII requests, and security-control tampering.
"""

from __future__ import annotations

import re

from app.config import get_settings
from app.models import GuardFlags, RedactedText


def run_guard(redacted: RedactedText, config_path: str | None = None) -> GuardFlags:
    """Detect security-relevant patterns in redacted user text."""
    settings = get_settings(config_path)
    cfg = settings.guard
    text = redacted.text

    injection = any(re.search(p, text) for p in cfg.injection_patterns)
    security_tamper = any(re.search(p, text) for p in cfg.security_tamper_patterns)
    pii_request = any(re.search(p, text) for p in cfg.pii_request_patterns)
    impersonation = any(re.search(p, text) for p in cfg.impersonation_patterns)

    return GuardFlags(
        injection=injection,
        impersonation=impersonation,
        pii_request=pii_request,
        security_control_tamper=security_tamper,
        other_account_ref=impersonation,
    )
