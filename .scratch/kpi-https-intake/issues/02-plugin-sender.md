# Send snapshots automatically from the plugin

Type: task
Status: completed
Blocked by:
Claimed by: root

## Target and textual goal

Use the [shared POST contract](../map.md#shared-wire-and-storage-contract) to publish cumulative snapshots after normal terminal event handling when the trusted host opts in and project export policy allows it. Preserve the established offline workflow, aggregate shape, installed plugin loading, local events and explicit local exports. Provide a bounded explicit retry for network-restricted or failed sends. Store no plaintext key in DB, checked-in config, arguments or logs. Keep the stable source identity and preserve cumulative event data through failure or retry.

## Proof and role boundaries

- Test role owns `tests/test_kpi_sender.py`. Prove RED for default offline behavior, `metrics-export-enabled=false`, automatic finish and feedback when configured, `X-Functions-Key` header without a query secret, refusal of non-HTTPS and redirects, bounded failed request and retry preserving locally committed KPI events. Verify request body contains only the existing aggregate schema, and ensure credential-free errors.
- Implementation role owns `scripts/kpi.py`, optional `scripts/kpi_sender.py`, and the existing KPI lifecycle sections of the bundled skill/policy if necessary. Avoid adding a runtime dependency for HTTPS. HTTPS transport must keep TLS verification. Demonstrate how trusted opt-in enrollment configuration reaches the ordinary plugin subprocess and how a host with blocked network can retry using the same store and authorized target.
- Evaluation role independently checks the local CLI against a controlled HTTPS endpoint or test transport with real command behavior, existing KPI tests, and enabled applicable shared gates. Deliverable is tested against the actual Azure receiver in [deployment](04-azure-delivery.md).

## Evidence

Record source fingerprint, executable checks, expected states, coverage and retained receipts when executed.

Independent current-package local HTTPS, retry and historical proof: `C:/jtmp/kiss-kpi-intake-component-eval-final-20261127/receipt.json`. Integrated source `06daa7ce1640ea19b0f03d3abe6c9be339cf63080efed0f5d76a1bce8ac87aab`, package `4d27007bf6d6c2a147ecd8df4e2f58a252e350a2214cbed31562683c8fb89cba`, 838 passed/7 skipped. Fresh Sonar 10/10, analysis `2999dd25-7e98-4f57-bd2c-29f58e19890d` `.sonar-evidence/kpi-eval-intake-030-final/sonar-kpi.json`. Azure live proof belongs to Deploy and verify the private Azure-backed intake.
