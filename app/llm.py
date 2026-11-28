"""Wrapped Gemini REST client with RedactedText type guard, 1 retry, and circuit breaker.

Trust boundary: accepts ONLY RedactedText for user content. Never accepts raw str
for user messages, and never sends user name or department.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Optional

import httpx
from dotenv import load_dotenv

from app.config import Settings
from app.models import RedactedText

load_dotenv()


class LLMUnavailable(Exception):
    """Raised when LLM is disabled, unconfigured, timed out, or breaker is open."""


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, cooldown_s: int = 60) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self.failures = 0
        self.open_until = 0.0

    def allow(self) -> bool:
        if self.failures < self.failure_threshold:
            return True
        if time.monotonic() >= self.open_until:
            self.failures = 0
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.open_until = time.monotonic() + self.cooldown_s


_BREAKER = CircuitBreaker()


def call_llm_json(
    system_prompt: str,
    user_redacted: RedactedText,
    extra_user_context: str = "",
    settings: Optional[Settings] = None,
    simulate_down: bool = False,
) -> Dict[str, Any]:
    """Call Gemini REST generateContent API expecting JSON. Accepts only RedactedText."""
    if not isinstance(user_redacted, RedactedText):
        raise TypeError("llm.py only accepts RedactedText, never raw str")

    if simulate_down:
        raise LLMUnavailable("Simulated LLM outage")

    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key or api_key == "your-api-key-here":
        raise LLMUnavailable("LLM_API_KEY not configured")

    if not _BREAKER.allow():
        raise LLMUnavailable("LLM circuit breaker open")

    model = os.getenv("LLM_MODEL", "gemini-2.0-flash").strip()
    timeout_s = settings.llm.timeout_s if settings else 8.0
    max_retries = settings.llm.max_retries if settings else 1
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    user_content = f"{extra_user_context}\n<user_message>\n{user_redacted.text}\n</user_message>".strip()
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }

    last_exc: Optional[Exception] = None
    for _attempt in range(max_retries + 1):
        try:
            with httpx.Client(timeout=timeout_s) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Gemini did not return a JSON object")
                _BREAKER.record_success()
                return parsed
        except Exception as exc:
            last_exc = exc

    _BREAKER.record_failure()
    raise LLMUnavailable(f"Gemini REST call failed: {last_exc}") from last_exc
