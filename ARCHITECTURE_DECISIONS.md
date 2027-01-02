# Architecture Decisions (locked)

1. Neural Bus = message bus between Zooids, NOT a learned neural network. No false claims.
2. One central brain (Desktop hosts); Android thin client + offline queue. No separate JS brain.
3. LLM via Model Provider Layer; local Ollama default; external provider only explicit activation; offline mode declared.
4. SQLite memory layered; embeddings when available, TF-IDF honest fallback.
5. Internal safe work autonomous; external/money/publish/accounts/contracts scoped owner approval.
6. Self-improvement: proposal→sandbox test→owner approval→apply+backup→rollback. Never auto-apply.
7. Stage-gate: closed stages reopen only for proven material defect (security/data/core function/acceptance break).
8. Zero budget, stdlib, 8GB RAM, no merge/release without owner final approval.
