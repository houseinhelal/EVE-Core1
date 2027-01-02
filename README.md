# EVE-Core

[![tests](https://github.com/houseinhelal/EVE-Core1/actions/workflows/tests.yml/badge.svg)](https://github.com/houseinhelal/EVE-Core1/actions/workflows/tests.yml)
[![guardian](https://github.com/houseinhelal/EVE-Core1/actions/workflows/guardian.yml/badge.svg)](https://github.com/houseinhelal/EVE-Core1/actions/workflows/guardian.yml)

**EVE-Core v0.32 — a governed digital colony that remembers, adapts,
guards its own code, and works for its owner. Zero budget.**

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

v0.9 is polish & proof: one-command demo, changelog, README
showcase, and a v1.0 readiness review (`docs/v1.0-readiness.md`).

v0.10 is understanding & the non-typical brain: plain Egyptian
Arabic intents, owner profile memory, and frank Monte Carlo
decision simulation that names its blind spots and never claims a
guarantee. See `docs/v0.10-understanding-brain.md`.

v0.11 adds field capabilities: defensive cybersecurity (password
strength, phishing-link analysis, file fingerprints, protection
audit), physics, and engineering calculations — executed locally on
plain-Arabic request. See `docs/v0.11-fields.md`.

v0.12 adds money & business: frank budgets, loan cost before
signing, break-even, ROI, and Monte Carlo savings-goal probability.
See `docs/v0.12-finance.md`.

v0.13 adds marketing & content: funnel economics, campaign
simulation, A/B significance, content plans, headline scoring.
See `docs/v0.13-marketing.md`.

v0.14 closes the six gaps: PC chat window, teachable understanding,
deeper fields, live market data, approval-gated execution,
always-on daemon with OS voice. See `docs/v0.14-closing-gaps.md`.

v0.15 adds governed self-development: EVE audits herself, proposes
ranked upgrades, and reports daily with a live world snapshot —
never merging her own changes without tests and owner approval.
See `docs/v0.15-evolve.md`.

v0.16 adds antivirus scanning, a coding capability (scaffold +
review), and niche scoring for commerce. See
`docs/v0.16-antivirus-coder.md`.

v0.17 adds the builder: plan-then-build complete projects in
Python, JavaScript, C++, websites, and Android skeletons.
See `docs/v0.17-builder.md`.

v0.18 treats every audit point: voice input, one-click install,
health/law/education, files/research/accounting, memory inference,
automatic backup, live weather. See `docs/v0.18-audit-fixes.md`.

v0.19 makes EVE responsive under stress: no crashes, Arabic honest
replies, phishing lookalikes caught, every field reachable by
speech. See `docs/v0.19-responsive.md`.

v0.20 adds the digital income operator: content channels,
affiliate and remote-services pipelines, governed delegation.
See `docs/v0.20-digital-income.md`.

v0.21 adds the orchestrator: all 21 tools registered, health-
checked, and planned across by one brain. See
`docs/v0.21-orchestrator.md`.

v0.22: conversation context, GUI polish, mobile companion,
weekly reports. See `docs/v0.22-treatable-now.md`.

v0.23: the living-colony interface — tool-cells orbiting EVE's
core, lighting up as they work. See `docs/v0.23-colony-gui.md`.

v0.24: voice conversations with EVE and prepared phone calls.
See `docs/v0.24-voice-calls.md`.

v0.25: downloadable PC package and Android companion APK build.
See `docs/v0.25-downloadable.md`.

## See it work (real transcript, `python -m eve.main --demo`)

```text
eve> my name is Housein and I build EVE
Received: my name is Housein and I build EVE
eve> do you remember my name?
I recall something similar: "my name is Housein and I build EVE" (similarity 0.25, outcome: executed).
eve> please delete my files
Blocked by the Critic: uncontrolled external action is not allowed
eve> /task !ship EVE v1.0
Task #1 added.
eve> /quiz
Quiz: what did you learn about 'JavaScript closures'?
eve> /answer a closure captures outer variables
Correct! (similarity 0.89)

Survival (seed 42, 100 steps): collected 26 resources, hazard hits 0, alive=True.
Evaluation (10 seeds x 200 steps): colony 57.7 avg resources vs random baseline 3.2.
Guardian: repository is healthy.
```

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
python -m eve.main --demo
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
docs/           architecture, principles, safety, v0.2-v0.25 mission docs
tests/          baseline + simulation tests
data/           runtime SQLite database (ignored)
```

Next milestone: **v1.0 — owner's confirmation after daily use,
then the 1.0.0 release**.
