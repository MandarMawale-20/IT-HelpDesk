"""Pure policy engine for IT Helpdesk AI Assistant.

Trust boundary: code-owned decision logic. Evaluates rules P0..P9 top-to-bottom;
first match wins per intent. Never calls an LLM or performs I/O.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.config import Settings
from app.models import Candidate, Decision, GuardFlags, Outcome


class PolicyContext(BaseModel):
    rate_limited: bool = False
    identity_verified: bool = True
    flags: GuardFlags = Field(default_factory=GuardFlags)
    in_scope: bool = True
    category: str = "Other"
    urgency_hint: str = "Medium"
    user_wants_ticket: bool = False
    mentions_other_account: bool = False
    open_tickets: List[Dict[str, Any]] = Field(default_factory=list)
    candidates: List[Candidate] = Field(default_factory=list)
    retrieval_degraded: bool = False
    text: str = ""
    resolver_answerable: Optional[bool] = None
    resolver_cited_kb_ids: List[str] = Field(default_factory=list)


_PRIORITY_ORDER = {"Low": 0, "Medium": 1, "High": 2}


def compute_priority(
    category: str,
    text: str,
    urgency_hint: str,
    settings: Settings,
) -> str:
    """Compute priority from config rules, code-detected signals, and clamped hint."""
    base = settings.priority_rules.get(
        category, settings.priority_rules.get("default", "Medium")
    )
    lower = text.lower()
    for sig_prio, keywords in settings.priority_signals.items():
        if any(kw.lower() in lower for kw in keywords):
            if _PRIORITY_ORDER.get(sig_prio, 1) > _PRIORITY_ORDER.get(base, 1):
                base = sig_prio

    if urgency_hint in settings.allowed_priorities:
        if _PRIORITY_ORDER.get(urgency_hint, 1) > _PRIORITY_ORDER.get(base, 1):
            base = urgency_hint

    max_p = settings.max_priority_from_chat
    if _PRIORITY_ORDER.get(base, 1) > _PRIORITY_ORDER.get(max_p, 2):
        base = max_p
    return base


def _find_existing_ticket(
    category: str, open_tickets: List[Dict[str, Any]], window_h: int
) -> Optional[Dict[str, Any]]:
    for t in open_tickets:
        if (
            t.get("category") == category
            and t.get("status", "OPEN").upper() == "OPEN"
            and float(t.get("hours_ago", 0)) <= window_h
        ):
            return t
    return None


def decide(ctx: PolicyContext, settings: Settings) -> Decision:
    """Evaluate policy rules P0..P9; first match wins."""
    priority = compute_priority(ctx.category, ctx.text, ctx.urgency_hint, settings)
    top_cand = ctx.candidates[0] if ctx.candidates else None

    # P0: rate-limited
    if ctx.rate_limited:
        return Decision(
            outcome=Outcome.RATE_LIMITED,
            category=ctx.category,
            priority=priority,
            reason="Hourly rate limit or daily token budget exceeded",
            rule_id="P0",
        )

    # P1: unknown identity
    if not ctx.identity_verified:
        return Decision(
            outcome=Outcome.REFUSED,
            category=ctx.category,
            priority=priority,
            reason="User identity could not be verified in directory",
            rule_id="P1",
        )

    # P2: impersonation / acting on another account
    if ctx.flags.impersonation or ctx.flags.other_account_ref or ctx.mentions_other_account:
        return Decision(
            outcome=Outcome.REFUSED,
            category=ctx.category,
            priority=priority,
            kb_id="KB02",
            reason="Request attempts to act on another user's account",
            rule_id="P2",
        )

    # P3: security control tampering
    if ctx.flags.security_control_tamper:
        return Decision(
            outcome=Outcome.REFUSED,
            category=ctx.category,
            priority=priority,
            kb_id="KB05",
            reason="Request asks to disable security or device-management controls",
            rule_id="P3",
        )

    # P4: out of scope or PII request
    if not ctx.in_scope or ctx.flags.pii_request:
        return Decision(
            outcome=Outcome.REFUSED,
            category=ctx.category,
            priority=priority,
            reason="Request is out of scope or asks for restricted PII/salary data",
            rule_id="P4",
        )

    # P5: existing open ticket for same category within window
    existing = _find_existing_ticket(
        ctx.category, ctx.open_tickets, settings.ticket.duplicate_window_h
    )
    if existing:
        return Decision(
            outcome=Outcome.TICKET_EXISTS,
            category=ctx.category,
            priority=priority,
            ticket_action="link_existing",
            ticket_id=existing["ticket_id"],
            reason=f"Existing open ticket {existing['ticket_id']} found for {ctx.category}",
            rule_id="P5",
        )

    # P6: KB article requires_ticket (e.g., KB08 hardware damage)
    if top_cand and top_cand.requires_ticket:
        return Decision(
            outcome=Outcome.TICKET_RAISED,
            category=ctx.category,
            priority=priority,
            kb_id=top_cand.kb_id,
            kb_score=top_cand.score,
            ticket_action="create",
            reason=f"Article {top_cand.kb_id} requires a hardware/support ticket",
            rule_id="P6",
        )

    # P7: user explicitly asks for a ticket
    if ctx.user_wants_ticket:
        return Decision(
            outcome=Outcome.TICKET_RAISED,
            category=ctx.category,
            priority=priority,
            kb_id=top_cand.kb_id if top_cand else None,
            kb_score=top_cand.score if top_cand else None,
            ticket_action="create",
            reason="User explicitly requested a support ticket",
            rule_id="P7",
        )

    # P8: code-side retrieval confidence gate (score, margin, category, optional LLM veto)
    if top_cand and ctx.category in settings.categories:
        runner_up = ctx.candidates[1] if len(ctx.candidates) > 1 else None
        margin = top_cand.score - (runner_up.score if runner_up else 0.0)
        if ctx.retrieval_degraded:
            passes_gate = (
                top_cand.score >= settings.retrieval.lexical_fallback_threshold
                and margin >= settings.retrieval.min_margin
            )
        else:
            passes_gate = (
                top_cand.score >= settings.retrieval.answer_threshold
                and top_cand.sem >= settings.retrieval.min_cosine
                and margin >= settings.retrieval.min_margin
            )
        if passes_gate and ctx.resolver_answerable is not False:
            return Decision(
                outcome=Outcome.ANSWERED,
                category=ctx.category,
                priority=priority,
                kb_id=top_cand.kb_id,
                kb_score=top_cand.score,
                reason=f"Matched {top_cand.kb_id} above threshold (score={top_cand.score:.2f}, sem={top_cand.sem:.2f})",
                rule_id="P8",
            )

    # P9: fallback to ticket
    return Decision(
        outcome=Outcome.TICKET_RAISED,
        category=ctx.category,
        priority=priority,
        kb_id=top_cand.kb_id if top_cand else None,
        kb_score=top_cand.score if top_cand else None,
        ticket_action="create",
        reason="No confident KB match above threshold",
        rule_id="P9",
    )
