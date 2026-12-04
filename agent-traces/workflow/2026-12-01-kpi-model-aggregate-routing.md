# Model aggregate export and dispatch routing

The requested contract requires a separate privacy-safe model aggregate schema v1 and endpoints/prefixes, while retaining workflow schema v1 unchanged. Individual task details remain local. Implementation is present in `scripts/kpi.py`, `scripts/kpi_history.py` and `scripts/kpi_approval.py`: it queues model snapshots separately, posts them to `/api/v1/model-snapshots` and `/api/v1/public/model-snapshots`, and validates/pools model schema v1 under `kpi-model-v1/` and `kpi-public-model-v1/`. Workflow snapshot schema v1, its routes and sharing behavior remain unchanged.

The shared policy now routes actual dispatches: clear simple bugs/refactors/docs and other low-risk work to `gpt-6-luna` low; planning, architecture, complex/high-risk work to `gpt-6.2-sol` at the lowest adequate effort; visual/GUI work to `gpt-6.1-terra` medium; factual research to fresh `gpt-6-luna` low. Monthly reports inform human policy edits only.

## Verification and delivery

- Final current source fingerprint: `6cd7dc77cbfc3ecc49f21ab1f7d1e18a7448787f06dd4ccea9b833a515880e05`; release fingerprint: `882443bccfdf12176832ae43f31a6def5b6e43fc791ae1d7691e9accaed0ef7e`.
- Independent verification: full suite 934 passed, 9 skipped, with 2 SQLite test `ResourceWarning`s; focused approval tests 21 passed. All 148 bundle hashes matched.
- SonarQube task succeeded: analysis `a4c1f329-1865-4e52-8090-d7450bf49526` passed all 10 conditions.
- Authorized private-endpoint Azure acceptance succeeded. Owner Entra readback at `2026-12-01T17:43:33Z` verified `kpi-model-v1/00/latest.json` in `kpi-snapshots`, schema v1, with one aggregate group `feature / gpt-6.2-sol / high`: started 1, completed 1, passed 1, first-pass 1, pending/failed/corrected/escalated 0, and no escalation targets. No task text, run IDs or project paths were present. No source ID or run ID is recorded here.
- CLI/SQLite lifecycle verification and the Azure aggregate upload/readback remain passed. The port-8080 guard matches the current live revision; tests reject ports 80 and 8081, resolving the earlier compatibility concern.
- No Azure app settings, credentials or RBAC were changed. The package remains unpublished; no GitHub publication occurred.
