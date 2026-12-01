# Report historical KPI snapshots

Type: task
Status: completed
Blocked by:
Claimed by: root

## Target and textual goal

Provide the owner a CLI that reads authorized, downloaded [stored envelopes](../map.md#shared-wire-and-storage-contract) from a file or tree and produces selected UTC date or chronological daily as-of KPI comparisons using the existing aggregation. Keep the original local raw snapshot `report` command unchanged. An owner can use Azure CLI with Entra login to download from the private container. The sender and the HTTPS receiver expose no reader operation.

## Proof and role boundaries

- Test role owns `tests/test_kpi_history.py`. Prove RED for distinct sources, archived and current copies, same-day supersession and conflict, quiet-source carry-forward, selected date filtering, expiration cutoff, and exact cumulative counts across days without summing snapshots. Include malformed and oversized envelopes and safe local traversal. Use fixed UTC time in reliability checks.
- Implementation role owns separate `scripts/kpi_history.py` and historical operator usage documentation if separately assigned. Reuse current reporting and validation logic. Output selected days, contributing source counts and metrics. Report no interval percentile or event-level history that the snapshot data does not support.
- Evaluation role independently verifies owner history CLI from representative downloaded envelopes and enabled applicable shared gates. Actual Entra download and historical comparison are repeated in [deployment](04-azure-delivery.md).

## Evidence

Record source fingerprint, executable checks, expected states, coverage and retained receipts when executed.

Independent current-package local HTTPS, retry and historical proof: `C:/jtmp/kiss-kpi-intake-component-eval-final-20261127/receipt.json`. Integrated source `06daa7ce1640ea19b0f03d3abe6c9be339cf63080efed0f5d76a1bce8ac87aab`, package `4d27007bf6d6c2a147ecd8df4e2f58a252e350a2214cbed31562683c8fb89cba`, 838 passed/7 skipped. Fresh Sonar 10/10, analysis `2999dd25-7e98-4f57-bd2c-29f58e19890d` `.sonar-evidence/kpi-eval-intake-030-final/sonar-kpi.json`. Azure live proof belongs to Deploy and verify the private Azure-backed intake.
