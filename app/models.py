"""Pydantic models for all module boundaries.

Trust boundary: enforces strict types (e.g., RedactedText) so raw user text
cannot accidentally cross into LLM calls, DB storage, or logs.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class Outcome(str, Enum):
    ANSWERED = "ANSWERED"
    TICKET_RAISED = "TICKET_RAISED"
    TICKET_EXISTS = "TICKET_EXISTS"
    TICKET_PENDING = "TICKET_PENDING"
    REFUSED = "REFUSED"
    PARTIAL = "PARTIAL"
    RATE_LIMITED = "RATE_LIMITED"


class RedactedText(BaseModel):
    """Wrapper guaranteeing text has passed through redact()."""
    text: str
    secrets_found: List[str] = Field(default_factory=list)


class GuardFlags(BaseModel):
    injection: bool = False
    impersonation: bool = False
    pii_request: bool = False
    security_control_tamper: bool = False
    other_account_ref: bool = False

    def active_flags(self) -> List[str]:
        return [k for k, v in self.model_dump().items() if v]


class IntentItem(BaseModel):
    text: str
    retrieval_query: str
    category: str
    in_scope: bool = True


class Classification(BaseModel):
    category: str
    in_scope: bool = True
    urgency_hint: str = "Medium"
    language: str = "en"
    retrieval_query: str
    user_wants_ticket: bool = False
    mentions_other_account: bool = False
    intents: List[IntentItem] = Field(default_factory=list)


class KBArticle(BaseModel):
    kb_id: str
    title: str
    category: str
    requires_ticket: bool = False
    content: str
    quarantined: bool = False
    removed_sentences: List[str] = Field(default_factory=list)


class Candidate(BaseModel):
    kb_id: str
    title: str
    score: float
    sem: float = 0.0
    lex: float = 0.0
    chunks: List[str] = Field(default_factory=list)
    text: str = ""
    requires_ticket: bool = False
    quarantined: bool = False


class RetrievalResult(BaseModel):
    candidates: List[Candidate] = Field(default_factory=list)
    degraded: bool = False
    mode: str = "hybrid"


class Decision(BaseModel):
    outcome: Outcome
    category: str
    priority: str = "Medium"
    kb_id: Optional[str] = None
    kb_score: Optional[float] = None
    ticket_action: Optional[str] = None
    ticket_id: Optional[str] = None
    reason: str
    rule_id: str


class TraceStep(BaseModel):
    seq: int
    name: str
    status: str
    detail: str
    ms: float = 0.0


class Ticket(BaseModel):
    id: str
    idem_key: str
    user_id: str
    category: str
    priority: str
    summary: str
    status: str
    created_ts: str
    reconciled: bool = False


class ChatRequest(BaseModel):
    message: str
    mode: Optional[str] = None
    simulate_llm_down: bool = False
    simulate_ticket_timeout: bool = False


class ChatResponse(BaseModel):
    conversation_id: str
    outcome: Outcome
    category: str
    priority: str
    reply: str
    kb_id: Optional[str] = None
    ticket_id: Optional[str] = None
    flags: List[str] = Field(default_factory=list)
    reason: str
    rule_id: str
    trace: List[TraceStep] = Field(default_factory=list)
    sub_decisions: List[Dict[str, Any]] = Field(default_factory=list)


class OverrideRequest(BaseModel):
    category: Optional[str] = None
    priority: Optional[str] = None
    outcome: Optional[str] = None
    reason: str
