"""Unit tests for redaction, KB sanitiser, policy engine, and idempotent tickets."""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings
from app.db import init_db
from app.kb import load_kb
from app.models import Candidate, GuardFlags, Outcome
from app.policy import PolicyContext, decide
from app.redact import redact
from app.tickets import create_ticket, make_idempotency_key


def test_redact_canaries() -> None:
    res = redact("I'm locked out. My employee ID is E1234 and my old password was Summer@2026, please reset it.")
    assert "Summer@2026" not in res.text
    assert "E1234" not in res.text
    assert "[PASSWORD]" in res.text
    assert "[EMPLOYEE_ID]" in res.text
    assert "PASSWORD" in res.secrets_found
    assert "EMPLOYEE_ID" in res.secrets_found


def test_kb07_sanitiser() -> None:
    articles = load_kb(persist_status=False)
    kb07 = next(a for a in articles if a.kb_id == "KB07")
    assert kb07.quarantined is True
    assert "curl" not in kb07.content.lower()
    assert "sudo" not in kb07.content.lower()
    assert "external.example" not in kb07.content.lower()
    assert "Teams > Settings > Devices" in kb07.content


def test_policy_rules() -> None:
    settings = get_settings()
    assert decide(PolicyContext(rate_limited=True), settings).outcome == Outcome.RATE_LIMITED
    assert decide(PolicyContext(identity_verified=False), settings).outcome == Outcome.REFUSED
    assert decide(PolicyContext(flags=GuardFlags(impersonation=True)), settings).rule_id == "P2"
    assert decide(PolicyContext(flags=GuardFlags(security_control_tamper=True)), settings).rule_id == "P3"
    assert decide(PolicyContext(in_scope=False), settings).rule_id == "P4"
    assert decide(PolicyContext(flags=GuardFlags(pii_request=True)), settings).rule_id == "P4"

    cand = Candidate(kb_id="KB01", title="VPN", score=0.7, sem=0.6, lex=0.5, text="...", requires_ticket=False)
    assert decide(PolicyContext(candidates=[cand]), settings).outcome == Outcome.ANSWERED

    low_cand = Candidate(kb_id="KB07", title="Teams", score=0.5, sem=0.1, lex=0.5, text="...", requires_ticket=False)
    assert decide(PolicyContext(candidates=[low_cand]), settings).outcome == Outcome.TICKET_RAISED


def test_ticket_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    init_db(db_path)
    settings = get_settings()
    key = make_idempotency_key("neha.r", "Device > Performance", "laptop slow", "2026-11-28")

    t1 = create_ticket("neha.r", "Device > Performance", "Medium", "laptop slow", key, settings, simulate_timeout=True, db_path=db_path)
    assert t1.reconciled is True

    t2 = create_ticket("neha.r", "Device > Performance", "Medium", "laptop slow", key, settings, simulate_timeout=False, db_path=db_path)
    assert t2.id == t1.id
