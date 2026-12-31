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
docs/           architecture, principles, safety, v0.2 simulation
tests/          baseline + simulation tests
data/           runtime SQLite database (ignored)
```

Next milestone: **v0.3 — transfer the adaptive colony to a practical
mission (code guardian for this repository)**.
