# Architecture — EVE-Core v0.1

EVE is a colony of specialized Zooids. No module is EVE; EVE is the
governed interaction of the colony over time.

## One governed cycle

```text
stimulus.received      (colony)
  -> perception.created   (PerceptionZooid: normalize, keywords)
  -> memory.recalled      (MemoryZooid: prior-stimuli count from SQLite)
  -> action.proposed      (ReasoningZooid: proposes, never executes)
  -> critic.approved      (CriticZooid: the gate)
     or critic.rejected
  -> action.executed      (ActionZooid: appends to the outbox)
     or action.blocked    (nothing changes, but it is recorded)
```

Every step is a typed `Event` on the Neural Bus, sharing one
`correlation_id`, and is persisted to SQLite **before** any Zooid
reacts to it (persistence subscribes to all events and all-handlers
run first). The full history can be replayed with
`python -m eve.main --replay`, and the outbox can be rebuilt from the
log alone (`Colony.rebuild_outbox`).

## Components

- `eve/core/events.py` — `EventType` vocabulary and the immutable `Event`.
- `eve/core/bus.py` — Neural Bus: typed, synchronous, fail-fast pub/sub.
- `eve/core/state.py` — shared state: goals, key/value facts, outbox.
- `eve/core/memory.py` — append-only SQLite event log.
- `eve/core/colony.py` — wires the Zooids together, runs cycles, replays.
- `eve/zooids/` — perception, memory, reasoning, critic, action.
- `eve/main.py` — command-line entry point.

Runtime dependencies: Python standard library only. `pytest` is the
only development dependency (tests also run under `unittest`).
