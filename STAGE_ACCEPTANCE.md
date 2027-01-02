# Stage Acceptance (stage-gate, closed stages reopen only for material defect)

| Stage | Acceptance | Evidence | Status |
|---|---|---|---|
| 0 Baseline | inventory, PR#34 superseded/#36 reviewed, tests green, decisions locked | 392 tests OK; ARCHITECTURE_DECISIONS.md | CLOSED |
| 1 Central Intelligence | one brain, switchable LLM provider, context/memory/planning/tools, offline declared | v0.28+v0.29 modules+tests; real-model NOT RUN (no model here) | CLOSED* |
| 2 Memory/Cognitive | semantic+TF-IDF fallback, Belief Lineage, Temporal Self, Self-Model/Assessment, restart restore | eve/belief.py, temporal.py, self_model.py; test_cognitive | CLOSED |
| 3 Self-Improvement | Skill Factory sandbox tests, approval activation, version/rollback, self_dev pipeline | eve/skill_factory.py, self_dev.py | CLOSED |
| 4 Platform/Identity | registry, scoped permissions, hashed tokens, revoke, OAuth/PKCE prep, account creation refused w/o approval | eve/platform_integration.py; test_runtime_platform | CLOSED |
| 5 Business | Digital Twin, Opportunity Radar, Business/Client/Financial/Growth, own/client separation, approval gates | eve/business_engines.py; test_business_engines | CLOSED |
| 6 Runtime/Android | continuous runtime, recovery, kill switch, audit, backup/rollback; Android thin client pairing/sync; first-run wizard, autostart, easy updates | eve/continuous_runtime.py, first_run.py, installer.iss Run key | CLOSED* |
| 7 Final Acceptance | full regression, E2E understand→plan→tools→sandbox skill→evaluate→restart, benchmark separated, docs | full suite; offline benchmark 100/100 structure; real-model NOT RUN | CLOSED* |

\* Honest exceptions: real-model quality/latency and Windows/Android device verdict require owner's device + model download (~2.9GB via wizard). Installer alone is NOT standalone intelligence. Sync needs PC on + same Wi-Fi. No merge/release without owner final approval.
