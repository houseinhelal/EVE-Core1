# Workstream B — memory / perception / planning / tools (v0.34)

Audit findings fixed in code (stdlib only, zero budget):

## Memory (`eve/memory_system.py`)
- Real layers, validated per kind: `working` (session, legacy
  `short`), `episodic`, `semantic` (+ legacy `long`), `procedural`,
  `goal`, `self`. Recall searches all persistent layers + the
  session's working notes; `layers=[...]` narrows it.
- Provenance is mandatory (`source` non-empty) plus a JSON
  `provenance` record; `provenance_of(id)`, access count/last-access
  tracked on recall. Old DBs migrate in place.
- Dedup: exact normalized text per layer on write;
  `consolidate()` merges cross-layer duplicates (keeper = highest
  confidence/newest, losers superseded for audit) and can expire
  working notes by TTL.
- Contradictions: same-subject newer-wins within a layer on write;
  `contradictions()` additionally reports cross-layer same-subject
  disagreements and negation pairs for owner review. Lexical
  flagging, not semantic proof.
- Export/import: plain JSON (`eve-memory-export` v1), validated,
  rejected entries named; embeddings are not exported.
- Delete is a hard row delete (previously a soft flag kept the text
  on disk); `forget_subject` also removes superseded rows;
  `purge_deleted()` cleans legacy soft-deleted rows.
- Fixed: duplicate-write result leaked the stored embedding.

## Perception / research (`eve/research.py`, `eve/zooids/perception.py`)
- Declared source registry (`source_registry()`): ar/en Wikipedia +
  DuckDuckGo instant answers only, with licence/limits stated.
  Nothing else is a source EVE has; no scraping, no paid/keyed APIs.
- Results carry `perception` accounting (attempted/answered/hosts).
- Same text syndicated under another URL no longer counts as a
  second independent source.
- Research turns are recorded as episodic events with provenance in
  the conversation engine; excerpts are never promoted to facts.
- Perception zooid emits structured lexical percepts (language,
  numbers, URLs, question/command cues, modality) — declared
  lexical, not understanding.

## Planning (`eve/reasoning.py`)
- Checkpoint/resume: atomic JSON checkpoint (`checkpoint_path`
  during execute, final state always saved), validated restore,
  done steps never re-run. Conversation plan round-trip now uses
  the same validated restore (plan_id/slots/missing preserved).
- Cancel: `cancel(plan)` / `cancel_event`, state `cancelled`,
  pending steps stay pending; explicit `resume=True` continues.
- Retry: bounded exponential backoff (`retry_delay_s`, injectable
  sleeper; default 0 = historical immediate retry).
- Fixed: repeated `needs_input` exhausted the attempt budget and
  wrongly replanned the step; blocked steps now get fresh attempts
  on resume, and the conversation keeps the pending plan on
  `needs_input` instead of discarding it.
- Dependencies resolve by step id (unknown dependency fails
  honestly instead of indexing the wrong step / crashing).
- Verify unchanged in spirit: done only on real ok, non-empty,
  slot-complete, non-example results.

## Tools (`eve/orchestrator.py`)
- `TOOL_SPECS`: declared permissions + risk for all 21 tools;
  `validate_registry()` catches declaration drift.
- `run_tool` validates before dispatch (unknown tool, non-string /
  oversized argument) and enforces `allowed_permissions` when the
  caller supplies it (default keeps owner-initiated local use).
- Every result reports `permissions`, `risk`, measured
  `duration_ms`; `self_check` reports registry validity, total
  time and the slowest tool.

## Honest limits
- No embeddings unless a local embedding model is really installed;
  otherwise declared lexical TF-IDF + synonyms.
- Contradiction/consolidation heuristics are lexical; they flag,
  they do not prove.
- Permission enforcement is opt-in per caller; the sidebar/chat
  default remains owner-initiated unrestricted local use, with the
  declaration always reported.
- Cancel is cooperative (checked between steps/retries); a tool
  already running is not killed.
- Research recency is unknown from the fetched payloads and is
  stated as such in every result.
