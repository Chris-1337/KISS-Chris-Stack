# Accept and store enrolled snapshots

Type: task
Status: completed
Blocked by:
Claimed by: root

## Target and textual goal

Implement the Python HTTPS receiver and bounded Azure Blob adapter in `cloud/kpi-intake/`, against the [shared contract](../map.md#shared-wire-and-storage-contract). Give the service one POST route protected by Azure Function authentication and application enrollment verification. Reuse the current schema validator or package its minimal project-owned dependency during deployment, preserving schema-v1 semantics. Reject unregistered credentials and invalid payloads before storage writes. The backend may use only registered fixed slots and a managed identity.

## Proof and role boundaries

- Test role owns `tests/test_kpi_receiver.py`. Prove RED for good submission and for denial of missing or wrong credential, source mismatch, malformed JSON, unsupported shape, oversized request including missing Content-Length, stale or conflicting sequence, and premature second valid update. Test identical retry, concurrent CAS conflict, prior-day archive on rollover, and 180-slot reuse without unbounded paths. Simulate a storage failure and show the previously accepted history remains recoverable.
- Implementation role owns `cloud/kpi-intake/` and its app dependency/pinning files. Verify the route cannot return data or log submitted body or keys. Use conditional latest and archive writes to avoid an older writer discarding new evidence. Use the existing private container only under `kpi-v1/`.
- Evaluation role independently executes the receiver tests, HTTP behavior in a running local receiver or function where possible, and enabled applicable shared gates. Actual Azure route/reader proof is independently repeated in [deployment](04-azure-delivery.md).

## Evidence

Record source fingerprint, executable checks, expected states, coverage and retained receipts when executed.

Independent current-package local HTTPS, retry and historical proof: `C:/jtmp/kiss-kpi-intake-component-eval-final-20261127/receipt.json`. Integrated source `06daa7ce1640ea19b0f03d3abe6c9be339cf63080efed0f5d76a1bce8ac87aab`, package `4d27007bf6d6c2a147ecd8df4e2f58a252e350a2214cbed31562683c8fb89cba`, 838 passed/7 skipped. Fresh Sonar 10/10, analysis `2999dd25-7e98-4f57-bd2c-29f58e19890d` `.sonar-evidence/kpi-eval-intake-030-final/sonar-kpi.json`. Azure live proof belongs to Deploy and verify the private Azure-backed intake.
