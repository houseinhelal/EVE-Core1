# Architecture Decisions (locked)

1. Neural Bus = message bus between Zooids, NOT a learned neural network. No false claims.
2. One central brain (Desktop hosts); Android thin client + offline queue. No separate JS brain.
3. LLM via Model Provider Layer; local Ollama default; external provider only explicit activation; offline mode declared.
4. SQLite memory layered; embeddings when available, TF-IDF honest fallback.
5. Internal safe work autonomous; external/money/publish/accounts/contracts scoped owner approval.
6. Self-improvement: proposal→sandbox test→owner approval→apply+backup→rollback. Never auto-apply.
7. Stage-gate: closed stages reopen only for proven material defect (security/data/core function/acceptance break).
8. Zero budget, stdlib, 8GB RAM, no merge/release without owner final approval.
9. Autonomous technology (owner decision 2027-01-02): EVE gradually builds
   her own tools/engines/algorithms via the governed SkillFactory +
   SelfDevPipeline (sandbox → tests → owner approval → backup/rollback, no
   permission expansion, license provenance). Anti-fake-independence: a
   renamed wrapper over an external engine is declared as an external
   dependency, never as internal. An internal component replaces an
   external one only when proven equal/better on the same benchmark
   (shadow run first, owner approval, one-step rollback). EVE Voice Core
   (Egyptian female identity, continuous conversation + barge-in,
   Windows/Android via the one central brain, local, no subscriptions) is
   the first application; today voice is honestly Win+H dictation + SAPI,
   and a local STT engine measured on the owner's device is required
   before claiming true microphone conversation. Building an engine is
   not training a model: internal models grow in measured phases
   (stdlib tokenizers/n-gram/TF-IDF/small classifiers first); LLM/STT/TTS
   training from scratch is beyond 8GB RAM/no-GPU/zero budget and is never
   promised. See docs/autonomous-technology.md,
   docs/internal-models-plan.md, docs/voice-core.md.
