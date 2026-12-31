# Principles

1. **No module is EVE.** EVE is the governed interaction of the colony
   over time.
2. **No claims of consciousness, sentience, or human emotion.**
   Internal states are engineering mechanisms and must have measurable
   causal effects on behavior. Example in v0.1: the Memory Zooid's
   prior-stimuli count measurably changes the Reasoning Zooid's
   response ("I have seen this before"), and anyone can verify the
   count against the SQLite log.
3. **Typed communication only.** Zooids never call each other
   directly; they publish and subscribe to typed events.
4. **Everything is observable and replayable.** Every event is
   persisted before it is acted on.
5. **Governance before action.** Reasoning proposes; the Critic
   decides; Action executes only what was approved.
