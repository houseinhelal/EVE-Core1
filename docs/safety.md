# Safety — v0.1 boundaries

v0.1 deliberately has no powers beyond appending text to an internal
outbox. The Critic gate enforces this on every proposal:

- **No self-modification.** Proposals flagged `self_modification`
  are rejected.
- **No uncontrolled external action.** Proposals flagged `external`
  (shell commands, file deletion, sending messages, ...) are rejected.
- **Allow-listed action kinds only:** `respond`, `store_note`, `noop`.
- **Minimum confidence:** proposals below 0.5 are rejected.
- **No empty responses.**

Every rejection is recorded as `critic.rejected` + `action.blocked`
events with reasons, so blocked attempts are as observable as
executed ones. Widening these boundaries is a deliberate, reviewed
change to `eve/zooids/critic.py` — never a side effect.
