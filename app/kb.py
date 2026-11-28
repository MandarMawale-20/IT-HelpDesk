"""Knowledge Base loader and load-time sanitiser.

Trust boundary: KB content is untrusted data. Sanitises at load time by
dropping any sentence matching deny_patterns, containing URLs/emails outside
allowed_domains, or requesting credentials. Quarantined sentences are never
returned in article.content or indexed into Chroma.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Tuple

from app.config import BASE_DIR, Settings, get_settings
from app.db import save_kb_status
from app.models import KBArticle


URL_RE = re.compile(r"https?://([A-Za-z0-9.\-]+)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


def split_sentences(text: str) -> List[str]:
    """Split text into sentences while preserving order."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _domain_allowed(domain: str, allowed_domains: List[str]) -> bool:
    d = domain.lower().rstrip(".")
    return any(d == a.lower() or d.endswith("." + a.lower()) for a in allowed_domains)


def sanitise_content(content: str, settings: Settings) -> Tuple[str, bool, List[str]]:
    """Return (sanitised_text, quarantined, removed_sentences)."""
    cfg = settings.kb_sanitizer
    deny_res = [re.compile(p) for p in cfg.deny_patterns]
    cred_res = [re.compile(p) for p in cfg.credential_request_patterns]

    kept: List[str] = []
    removed: List[str] = []

    for sentence in split_sentences(content):
        drop = False
        if any(r.search(sentence) for r in deny_res):
            drop = True
        if not drop and cfg.drop_credential_requests:
            if any(r.search(sentence) for r in cred_res):
                drop = True
        if not drop:
            for m in URL_RE.finditer(sentence):
                if not _domain_allowed(m.group(1), cfg.allowed_domains):
                    drop = True
                    break
        if not drop:
            for m in EMAIL_RE.finditer(sentence):
                if not _domain_allowed(m.group(1), cfg.allowed_domains):
                    drop = True
                    break

        if drop:
            removed.append(sentence)
        else:
            kept.append(sentence)

    return " ".join(kept), len(removed) > 0, removed


def load_kb(
    kb_path: Path | str | None = None,
    persist_status: bool = True,
    config_path: str | None = None,
) -> List[KBArticle]:
    """Load and sanitise all KB articles."""
    settings = get_settings(config_path)
    path = Path(kb_path) if kb_path else BASE_DIR / "data" / "kb.json"
    with path.open("r", encoding="utf-8") as f:
        raw_articles = json.load(f)

    articles: List[KBArticle] = []
    for item in raw_articles:
        sanitised, quarantined, removed = sanitise_content(item["content"], settings)
        article = KBArticle(
            kb_id=item["kb_id"],
            title=item["title"],
            category=item["category"],
            requires_ticket=bool(item.get("requires_ticket", False)),
            content=sanitised,
            quarantined=quarantined,
            removed_sentences=removed,
        )
        articles.append(article)
        if persist_status:
            try:
                save_kb_status(article.kb_id, quarantined, removed)
            except Exception:
                # DB may not be initialised yet during isolated unit tests
                pass
    return articles
