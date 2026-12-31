# EVE-Core

**EVE-Core v0.1 — Minimal Colony**

EVE is an experimental persistent digital colony inspired by the siphonophore: specialized **Zooids** coordinate through a typed Neural Bus, shared state, memory, goals, criticism, and governed action.

> **No module is EVE. EVE is the governed interaction of the colony over time.**

EVE does not claim consciousness, sentience, or human emotion. Internal states are engineering mechanisms and must have measurable causal effects on behavior.

## v0.1 goals
- Small, understandable colony.
- Typed event communication.
- Persistent event memory with SQLite.
- Explicit Critic gate before action.
- Replayable/observable behavior.
- No self-modification or uncontrolled external action.

## Status
v0.1 is implemented: the full governed cycle
(stimulus → perception → memory recall → reasoning proposal → Critic
verdict → executed/blocked action) runs end to end, persists every
event to SQLite, and replays from the log. See `docs/architecture.md`,
`docs/principles.md`, and `docs/safety.md`.

v0.2 adds the first mission — survive and forage in a deterministic
grid world — with a measurable adaptive internal state (energy,
curiosity, uncertainty) driving explore/exploit decisions. See
`docs/v0.2-simulation.md`.

v0.3 transfers the colony to a practical mission: a code guardian
that checks this repository (syntax, tests, docs, TODOs, and a
zero-budget import guard) and proposes reports through the Critic
gate, never modifying code itself. The whole project is built and
run at zero budget. See `docs/v0.3-guardian.md`.

v0.4 lets the guardian turn safely auto-fixable findings into
Critic-approved pull-request proposals (docs only; publishing and
merging stay human decisions). See `docs/v0.4-guardian-pr.md`.

v0.5 adds semantic memory: recall by meaning (TF-IDF + EN/AR synonyms,
standard library only), recall questions answered from memory with a
similarity score, and reasoning that learns from previously blocked
similar requests. See `docs/v0.5-semantic-memory.md`.

v0.6 adds continuous operation (a persistent colony session,
`--chat`) and a baseline evaluation proving the adaptive colony
outperforms a random walker (53.15 vs 2.2 avg resources over
20 seeds × 200 steps, zero hazard hits). See
`docs/v0.6-runtime-evaluation.md`.

v0.7 grows the guardian: doc-hygiene checks with safe auto-fixes in
its proposals, broken-link reporting, a scheduled weekly guardian
run, and a colony day summary (`--summary`). See
`docs/v0.7-guardian-grows-up.md`.

v0.8 adds four real owner missions, all Critic-governed: tasks &
personal memory, project/file watcher, programming learning journal
with quizzes, and a daily habit tracker. See `docs/v0.8-missions.md`.

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m eve.main
python -m eve.main "hello colony"
python -m eve.main --replay
python -m eve.main --simulate --seed 42 --steps 100
python -m eve.main --guardian --propose-pr
python -m eve.main --chat
python -m eve.main --evaluate --seeds 20 --steps 200
python -m eve.main --summary
pytest
```

Runtime uses only the Python standard library; `pytest` is needed
only for the test suite (which also runs with
`python -m unittest discover -s tests`).

## Structure
```text
eve/core/       colony, event model, neural bus, shared state, SQLite memory,
                adaptive internal state
eve/zooids/     perception, memory, reasoning, critic, action
eve/environment/ grid world (resources, hazards)
eve/simulation/ survival mission: world zooids + metrics runner
eve/guardian/   code guardian mission: checks + governed reports
docs/           architecture, principles, safety, v0.2-v0.8 mission docs
tests/          baseline + simulation tests
data/           runtime SQLite database (ignored)
```

Next milestone: **v0.9 — polish & proof, then a v1.0 readiness
review against the original blueprint**.
