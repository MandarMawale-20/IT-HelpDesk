# AI_LOG.md — Engineering & AI Mistake Log

### 1. PowerShell `&&` operator in Windows PowerShell 5.1
- **What happened:** Used `&&` to chain commands in Windows PowerShell 5.1, causing a parser error.
- **Why it's wrong:** Windows PowerShell 5.1 does not support `&&` (introduced in PowerShell 7).
- **Fix:** Replaced with `; if ($LASTEXITCODE -eq 0) { ... }`.

### 2. WindowsApps `python.exe` App Execution Alias
- **What happened:** Running `python -m venv .venv` resolved to `WindowsApps\python.exe` (Microsoft Store stub) instead of `pythoncore-3.14-64\python.exe`.
- **Why it's wrong:** The Store stub fails in non-interactive/sandboxed contexts.
- **Fix:** Invoked the explicit interpreter path `C:\Users\zycus\AppData\Local\Python\pythoncore-3.14-64\python.exe`.

### 3. PyTorch DLL load failure without VC++ Redistributable
- **What happened:** `sentence-transformers` / `torch` failed to load on Windows without VC++ Redistributable.
- **Why it's wrong:** Would crash retrieval if not handled.
- **Fix:** `KBVectorStore` raises `VectorStoreUnavailable`, and `Retriever` cleanly degrades to BM25-only (`DEGRADED`).

### 4. Quarantined KB07 still appearing in retrieval
- **What happened:** Initially KB07 was sanitised at load time and still indexed/retrieved.
- **Why it's wrong:** Per updated policy, quarantined articles must be flagged on the dashboard and excluded from retrieval entirely.
- **Fix:** Excluded `quarantined=True` articles from `KBVectorStore` and `Retriever`.
