# Test warning and platform-skip verification

## Change

`tests/test_kpi.py` now closes both SQLite connections with `closing` while preserving their transaction contexts. Existing tests and platform skips were preserved; skips remain on inapplicable operating systems, and the affected cases were run on their intended OS.

## Evidence

- The evaluator's tested source/working-tree fingerprint before this evidence-only trace update was `77bd1e7991535f6b4625106d5622fc03bd50eecc17595d894ddf5309e61a809b`; it was unchanged before and after SonarQube analysis. The trace was added afterward.
- Full Windows suite command: `pytest tests -q -rs -W error::ResourceWarning`; 934 passed, 9 OS-capability skips, zero warnings. The evaluation receipt also confirms the full coverage run.
- All 10 previously Windows-skipped Node instances passed on Linux.
- Full runner-like Linux equivalent: `pytest tests -q -rs -W error::ResourceWarning -p no:cacheprovider`; using Python 3.13, Node 24, PowerShell and unprivileged UID 942, it passed with 1 Windows-only ACL skip and zero warnings. The valid container used both non-root execution and `pwsh`; the initial root/no-PowerShell attempt had an invalid environment and is not counted as evidence.
- Focused `tests/test_kpi.py`: 18 passed.
- SonarQube analysis `a5e63a74-3384-4b61-a767-fc95b81003d7` passed all 10 gate conditions.
- Diff, release and bundle-hash checks passed. No actual GitHub Actions run was performed.

## Limits

These are local Windows and runner-like Linux results. They do not establish an executed GitHub Actions workflow. No source, tests, configuration, manifest or Azure resources were changed for this documentation trace.
