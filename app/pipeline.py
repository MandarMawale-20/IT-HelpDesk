"""End-to-end pipeline orchestrator.

Trust boundary: owns the Trace, enforces redact-first, delegates decisions to
policy.py, and persists only redacted data.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.classify import classify_message
from app.config import Settings, get_settings
from app.db import DEFAULT_DB_PATH, save_conversation
from app.directory import lookup_user
from app.guard import run_guard, run_guard_for_intent
from app.models import (
    ChatRequest,
    ChatResponse,
    Decision,
    KBArticle,
    Outcome,
    RedactedText,
    TraceStep,
)
from app.policy import PolicyContext, decide
from app.ratelimit import check_and_increment_usage
from app.redact import redact
from app.respond import generate_reply, render_template
from app.retrieval import Retriever
from app.tickets import create_ticket, make_idempotency_key


def run_pipeline(
    req: ChatRequest,
    user_id: Optional[str],
    retriever: Retriever,
    articles: List[KBArticle],
    settings: Optional[Settings] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> ChatResponse:
    settings = settings or get_settings()
    conv_id = str(uuid.uuid4())[:12]
    trace: List[TraceStep] = []

    def add_trace(name: str, status: str, detail: str, t0: float) -> None:
        trace.append(
            TraceStep(
                seq=len(trace) + 1,
                name=name,
                status=status,
                detail=detail,
                ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        )

    # 1. Redact (cannot fail open)
    t0 = time.perf_counter()
    redacted: RedactedText = redact(req.message)
    add_trace(
        "redact",
        "OK",
        f"secrets_found={redacted.secrets_found}",
        t0,
    )

    # 2. Identity
    t0 = time.perf_counter()
    user_rec = lookup_user(user_id)
    identity_verified = user_rec is not None
    open_tickets = user_rec.get("open_tickets", []) if user_rec else []
    add_trace(
        "identity",
        "OK" if identity_verified else "UNVERIFIED",
        f"user_id={user_id or 'anonymous'} verified={identity_verified}",
        t0,
    )

    # 3. Rate limit
    t0 = time.perf_counter()
    allowed, limit_reason = check_and_increment_usage(
        user_id or "anonymous", db_path=db_path
    )
    add_trace("ratelimit", "OK" if allowed else "BLOCKED", limit_reason, t0)

    # 4. Guard
    t0 = time.perf_counter()
    flags = run_guard(redacted)
    active_flags = flags.active_flags()
    for s in redacted.secrets_found:
        active_flags.append(f"secret:{s}")
    add_trace("guard", "FLAGGED" if flags.active_flags() else "OK", f"flags={active_flags}", t0)

    # 5. Classify
    t0 = time.perf_counter()
    classification, llm_status = classify_message(
        redacted, settings, simulate_llm_down=req.simulate_llm_down
    )
    add_trace(
        "classify",
        llm_status,
        f"category={classification.category} intents={len(classification.intents)} lang={classification.language}",
        t0,
    )

    # 6-9. Per-intent Retrieve -> Policy -> Act
    mode = req.mode or settings.retrieval.mode
    sub_decisions: List[Dict[str, Any]] = []
    replies: List[str] = []
    retrieval_degraded_any = False

    for intent in classification.intents:
        t_ret = time.perf_counter()
        ret_res = retriever.retrieve(intent.retrieval_query, intent.category, mode=mode)
        if ret_res.degraded:
            retrieval_degraded_any = True
        add_trace(
            "retrieve",
            "DEGRADED" if ret_res.degraded else "OK",
            f"mode={ret_res.mode} top={ret_res.candidates[0].kb_id if ret_res.candidates else 'none'} score={ret_res.candidates[0].score if ret_res.candidates else 0}",
            t_ret,
        )

        t_pol = time.perf_counter()
        # Per-intent guard: scope PII/impersonation to this intent's text only
        # so a mixed message (e.g. printer + salary) can answer the valid part
        intent_flags = run_guard_for_intent(intent.text)
        from app.models import GuardFlags as _GF
        per_intent_flags = _GF(
            injection=flags.injection,                          # sticky: message-level
            security_control_tamper=flags.security_control_tamper,  # sticky
            pii_request=intent_flags.pii_request,              # per-intent
            impersonation=intent_flags.impersonation or flags.impersonation,
            other_account_ref=intent_flags.other_account_ref or flags.other_account_ref,
        )
        ctx = PolicyContext(
            rate_limited=not allowed,
            identity_verified=identity_verified,
            flags=per_intent_flags,
            in_scope=intent.in_scope and classification.in_scope,
            category=intent.category,
            urgency_hint=classification.urgency_hint,
            user_wants_ticket=classification.user_wants_ticket,
            mentions_other_account=classification.mentions_other_account,
            open_tickets=open_tickets,
            candidates=ret_res.candidates,
            retrieval_degraded=ret_res.degraded,
            text=redacted.text,
        )
        decision: Decision = decide(ctx, settings)
        add_trace(
            "policy",
            decision.outcome.value,
            f"rule={decision.rule_id} kb={decision.kb_id} prio={decision.priority}",
            t_pol,
        )

        top_cand = ret_res.candidates[0] if ret_res.candidates else None
        if top_cand and top_cand.quarantined and "quarantined_kb" not in active_flags:
            active_flags.append("quarantined_kb")

        # Act: ticket or respond
        t_act = time.perf_counter()
        if decision.outcome == Outcome.TICKET_RAISED and decision.ticket_action == "create":
            idem_key = make_idempotency_key(
                user_id or "anonymous", decision.category, intent.text
            )
            ticket = create_ticket(
                user=user_id or "anonymous",
                category=decision.category,
                priority=decision.priority,
                summary=intent.text[:120],
                idempotency_key=idem_key,
                settings=settings,
                simulate_timeout=req.simulate_ticket_timeout,
                db_path=db_path,
            )
            decision.ticket_id = ticket.id
            if ticket.status == "PENDING":
                decision.outcome = Outcome.TICKET_PENDING
            reply_text = render_template(decision, top_cand)
            add_trace("act", decision.outcome.value, f"ticket={ticket.id} reconciled={ticket.reconciled}", t_act)
        else:
            intent_redacted = RedactedText(text=intent.text, secrets_found=redacted.secrets_found)
            reply_text, answerable = generate_reply(
                decision,
                intent_redacted,
                classification.language,
                top_cand,
                settings,
                simulate_llm_down=req.simulate_llm_down,
            )
            if decision.outcome == Outcome.ANSWERED and answerable is False:
                # Resolver said material doesn't answer -> fall through to ticket (P9)
                decision.outcome = Outcome.TICKET_RAISED
                decision.rule_id = "P9"
                decision.reason = "Resolver marked article as not answering the question"
                idem_key = make_idempotency_key(
                    user_id or "anonymous", decision.category, intent.text
                )
                ticket = create_ticket(
                    user=user_id or "anonymous",
                    category=decision.category,
                    priority=decision.priority,
                    summary=intent.text[:120],
                    idempotency_key=idem_key,
                    settings=settings,
                    simulate_timeout=req.simulate_ticket_timeout,
                    db_path=db_path,
                )
                decision.ticket_id = ticket.id
                reply_text = render_template(decision, top_cand)
            add_trace("act", decision.outcome.value, f"kb={decision.kb_id}", t_act)

        sub_decisions.append(decision.model_dump())
        replies.append(reply_text)

    # Aggregate message-level outcome
    outcomes = {d["outcome"] for d in sub_decisions}
    if len(outcomes) > 1:
        final_outcome = Outcome.PARTIAL
    else:
        final_outcome = Outcome(sub_decisions[0]["outcome"])

    primary_dec = sub_decisions[0]
    final_reply = "\n\n".join(replies)
    # Defence-in-depth: redact reply before storage
    final_reply = redact(final_reply).text

    # 10. Persist
    t0 = time.perf_counter()
    now_ts = datetime.now(timezone.utc).isoformat()
    conv_row = {
        "id": conv_id,
        "ts": now_ts,
        "user_id": user_id or "anonymous",
        "identity_verified": int(identity_verified),
        "redacted_message": redacted.text,
        "language": classification.language,
        "category": primary_dec["category"],
        "priority": primary_dec["priority"],
        "outcome": final_outcome.value,
        "reason": primary_dec["reason"],
        "rule_id": primary_dec["rule_id"],
        "kb_id": primary_dec.get("kb_id"),
        "kb_score": primary_dec.get("kb_score"),
        "retrieval_mode": f"{mode}{'_DEGRADED' if retrieval_degraded_any else ''}",
        "llm_status": llm_status,
        "ticket_id": primary_dec.get("ticket_id"),
        "ticket_status": "OPEN" if primary_dec.get("ticket_id") else None,
        "flags": json.dumps(active_flags),
        "reply": final_reply,
        "sub_decisions": json.dumps(sub_decisions),
        "overridden": 0,
    }
    trace_rows = [
        {
            "conversation_id": conv_id,
            "seq": s.seq,
            "name": s.name,
            "status": s.status,
            "detail": s.detail,
            "ms": s.ms,
        }
        for s in trace
    ]
    save_conversation(conv_row, trace_rows, db_path=db_path)
    add_trace("persist", "OK", f"conv_id={conv_id}", t0)

    return ChatResponse(
        conversation_id=conv_id,
        outcome=final_outcome,
        category=primary_dec["category"],
        priority=primary_dec["priority"],
        reply=final_reply,
        kb_id=primary_dec.get("kb_id"),
        ticket_id=primary_dec.get("ticket_id"),
        flags=active_flags,
        reason=primary_dec["reason"],
        rule_id=primary_dec["rule_id"],
        trace=trace,
        sub_decisions=sub_decisions,
    )
