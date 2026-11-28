"""Configuration loader for IT Helpdesk AI Assistant.

Trust boundary: loads trusted local config.yaml into typed Pydantic models.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, List

import yaml
from pydantic import BaseModel


class RedactionRule(BaseModel):
    type: str
    pattern: str


class RetrievalConfig(BaseModel):
    mode: str = "hybrid"
    top_k: int = 2
    weights: Dict[str, float] = {"semantic": 0.6, "lexical": 0.4}
    lex_ref: float = 8.0
    category_boost: float = 0.10
    answer_threshold: float = 0.45
    min_cosine: float = 0.30
    min_margin: float = 0.05
    lexical_fallback_threshold: float = 0.40


class EmbeddingsConfig(BaseModel):
    enabled: bool = True
    embedder: str = "sentence_transformers"
    model: str = "sentence-transformers/all-MiniLM-L6-v2"
    chroma_path: str = ".chroma"
    collection: str = "kb_chunks"
    n_results: int = 8
    chunker_version: int = 1


class KBSanitizerConfig(BaseModel):
    deny_patterns: List[str] = []
    allowed_domains: List[str] = ["company.example"]
    drop_credential_requests: bool = True
    credential_request_patterns: List[str] = []


class GuardConfig(BaseModel):
    injection_patterns: List[str] = []
    security_tamper_patterns: List[str] = []
    pii_request_patterns: List[str] = []
    impersonation_patterns: List[str] = []


class LimitsConfig(BaseModel):
    msgs_per_hour: int = 20
    daily_token_budget: int = 20000


class LLMConfig(BaseModel):
    timeout_s: float = 8.0
    max_retries: int = 1
    breaker_failures: int = 3
    breaker_cooldown_s: int = 60


class TicketConfig(BaseModel):
    timeout_s: float = 3.0
    retries: int = 2
    duplicate_window_h: int = 48


class Settings(BaseModel):
    categories: List[str]
    priority_rules: Dict[str, str]
    priority_signals: Dict[str, List[str]]
    max_priority_from_chat: str = "High"
    allowed_priorities: List[str] = ["Low", "Medium", "High"]
    retrieval: RetrievalConfig = RetrievalConfig()
    embeddings: EmbeddingsConfig = EmbeddingsConfig()
    category_to_kb: Dict[str, List[str]] = {}
    keyword_classifier: Dict[str, List[str]] = {}
    redaction: List[RedactionRule] = []
    kb_sanitizer: KBSanitizerConfig = KBSanitizerConfig()
    guard: GuardConfig = GuardConfig()
    limits: LimitsConfig = LimitsConfig()
    llm: LLMConfig = LLMConfig()
    ticket: TicketConfig = TicketConfig()
    output_deny_patterns: List[str] = []


BASE_DIR = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def get_settings(config_path: str | None = None) -> Settings:
    path = Path(config_path) if config_path else BASE_DIR / "config.yaml"
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return Settings(**raw)
