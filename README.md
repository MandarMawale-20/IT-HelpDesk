# IT Helpdesk AI Assistant

## Architecture & Decision Flow
```
User Message -> redact() -> directory lookup (X-User) -> ratelimit -> guard()
  -> classify (Gemini REST / keyword fallback) -> retrieve (Chroma + BM25, excluding quarantined KB)
  -> policy.py (P0..P9 code-side gate) -> act (idempotent ticket | constrained reply + output guard)
  -> SQLite persist
```

## LLM vs. Code Split
- **LLM (Gemini REST)**: Intent classification, English `retrieval_query` extraction, and friendly reply wording from sanitized KB text.
- **Code**: Secret redaction, session identity, rate limiting, prompt-injection/impersonation guards, KB load-time quarantine, retrieval scoring + margin gate, priority lookup, idempotent ticket creation, and output URL/email/command verification.

## Run in 3 Commands
```powershell
pip install -r requirements.txt
# Set LLM_API_KEY in .env
uvicorn app.main:app --reload
```
Run tests & evaluation:
```powershell
pytest -q
python eval.py
```

## Known Limitations
- Regex redaction can miss unusual secret formats.
- 8-article KB cannot prove retrieval quality at scale.
- Single-turn only; mock directory and ticket backend.
