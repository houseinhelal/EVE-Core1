# Autonomous cycle (Workstream A)

`eve/autonomy.py` wires the existing cognitive modules into one
budgeted initiative loop. It is a scheduler plus bookkeeping over
local state — no consciousness claim, no network, stdlib only.

## Cycle

`observe -> review -> plan -> execute -> evaluate -> learn`, each
phase persisted in `autonomy_cycles`.

- Observe: TemporalSelf open tasks/decisions, BeliefLineage
  conflicts/staleness, SelfModel capabilities/limits, skill-factory
  skills, ContinuousRuntime status/kill switch, caller-supplied
  opportunities/evidence (absent input is reported absent).
- Review: due goals, stale/blocked/pending tasks, belief conflicts,
  stale beliefs, measured SelfAssessment weaknesses, and
  OpportunityRadar-scored opportunities become ranked initiatives,
  each with evidence-derived confidence in [0.05, 0.95] blended with
  its past success rate.
- Plan: selection under per-cycle action, wall-time, daily and
  per-goal budgets plus per-initiative/goal cooldowns. Every
  reviewed initiative gets a decision record (execute / deferred /
  blocked / awaiting_approval) with confidence, rationale and
  alternatives, mirrored into TemporalSelf decisions.
- Execute: internal handlers only. External acts (money, publish,
  contract, delete, send, accounts — English markers plus
  `reasoning.is_sensitive_step` for Arabic actual acts) become
  `ApprovalRequest(executed=False)` unless the owner approves that
  initiative fingerprint for that cycle. Unconfirmed capabilities
  block with a SkillFactory gap analysis; nothing is built or
  activated. Opportunities are scored by OpportunityRadar and, when
  a scenario is supplied, simulated by DigitalTwin — simulation,
  never spend or a profit promise. A goal with no registered
  handler is blocked honestly, never reported done.
- Evaluate: outcome counts, evidence-based SelfAssessment (no
  evidence -> no score), and Brier calibration of predicted
  confidence vs actual outcomes.
- Learn: outcomes are written back as superseding beliefs with
  lineage; failures back off exponentially and escalate to an
  owner-visible task after `max_attempts`.

## Recovery

Initiatives left `running` by a crash return to `pending` on
startup; `recover()` also resets stale in-progress temporal tasks
to `pending` and re-queues the runtime's running jobs. The runtime
kill switch stops the cycle before review/execute.

## Wiring

```python
from eve.autonomy import build_autonomy
cycle = build_autonomy("data")          # durable DBs + scheduled hourly
cycle.add_goal("مراجعة أسبوعية", handler="self_eval",
               interval_seconds=7 * 86400,
               payload={"evidence": {...}})
```

`build_autonomy` registers the cycle on ContinuousRuntime
(idempotent) under `autonomy_cycle`. `EveDaemon(db, autonomy=cycle)`
runs one cycle per tick. Handlers are registered with
`cycle.register_handler(name, fn)`; a handler receives the
initiative dict and returns a dict/str/bool.

## Limits

- Initiative sources are only what observe can see locally plus
  caller-supplied opportunities/evidence; there is no live market
  or web sensing in this loop.
- Confidence is a heuristic blend of source evidence and track
  record, calibrated after the fact — not a probability guarantee.
- Task follow-ups plan via ReasoningEngine decomposition; executing
  a task's steps remains with the reasoning engine/owner, and tasks
  are never auto-marked done by this loop.
