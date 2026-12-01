# Secure HTTPS KPI intake

## Destination

An enrolled external project can automatically submit cumulative KPI snapshots from the plugin without Azure credentials. Azure stores bounded UTC daily history. Only authorized Azure identities can read it. The owner can compare historical as-of KPI values through the existing snapshot formulas.

## Notes

- Baseline revision `b4a52f8ea77ba93015d1dd0e74a0e2aa857d260f`. The working tree contains the prior 0.2.2 changes. Preserve them and use a current-source fingerprint after integration.
- Authoritative tracker `.scratch`, verified by bundled 0.2.2 setup in this task. Live and SonarQube gates are enabled. `plan-mode` is off. Each child uses a textual, unregistered goal under the root's native umbrella goal. Root claims every independent open ticket before dispatch.
- User authorized deployment in `software-fabrik`, Germany West Central, and tests with synthetic snapshots. Existing private Blob container `stswfabrikkpimarv1n/kpi-snapshots` has anonymous and Shared Key access disabled. Preserve its settings and files outside `kpi-v1/`.
- Four distinct identities matter. The publishing plugin has one enrolled source key, Azure Functions has a managed writer identity, the owner or explicitly granted people have Entra reader access, and deployment operator duties do not confer enrolled publisher access.

## Decisions so far

- [Accept and store enrolled snapshots](issues/01-receiver.md) owns the receiving API, schema validation, authentication, write bounds, and Azure Blob adapter. Stable shared wire contract below.
- [Send snapshots automatically from the plugin](issues/02-plugin-sender.md) owns opt-in publishing from ordinary terminal event handling and explicit local retry without changing existing KPI data.
- [Report historical KPI snapshots](issues/03-history.md) owns UTC daily as-of comparison with the existing cumulative aggregation. Its UI is a CLI and requires no new Azure data API.
- [Deploy and verify the private Azure-backed intake](issues/04-azure-delivery.md) integrates and deploys only after the three independently testable components pass.
- [Prepare the isolated Azure runtime](issues/05-azure-foundation.md) is an independent control-plane task. It leaves the app empty and grants no KPI data access while the product goes through its quality gate.

- [Host the same secured Function on Container Apps Consumption if Flex fails](issues/06-aca-hosting-fallback.md) is owner-approved conditionally. Package and secure hosting preparation can proceed while Flex is observed. No fallback Azure resources are authorized to start until Flex diagnostics are terminal and still failing.

### Shared wire and storage contract

- `POST /api/v1/snapshots` accepts the unchanged schema-v1 JSON emitted by `scripts/kpi.py`. Send exactly one `X-Functions-Key` header with the generated enrollment credential. Azure's function-level route rejects unauthorized keys before invoking code. Application code additionally verifies the SHA-256 key digest and requires the enrolled source UUID. Keys in URL query strings are unsupported. The receiver exposes only this POST route.
- `KPI_SOURCE_REGISTRY` is JSON keyed by the existing canonical snapshot `source_id`, with values `{"slot": <integer 0–31>, "key_sha256": <64 lowercase hex characters>}`. Keys, slots, and source IDs are unique. `KPI_STORAGE_ACCOUNT_URL` supplies the Azure Blob account URL. `KISS_CHRIS_STACK_KPI_UPLOAD_URL` and `KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN` provide trusted, opt-in host configuration for the plugin. Store no plaintext keys in this tracker, application source, project config, telemetry, or evidence.
- Application success is 200 or 202. Invalid shape and encoding yield 400, absent or invalid authentication yields 401, key/source mismatch yields 403, conflicting or stale sequences yield 409, bodies exceeding 256 KiB yield 413, and excess accepted update frequency yields 429. Azure front-door rejection can have its own documented status. Use a maximum of 32 source slots and one committed update per source per minute. Retry of identical accepted sequence and content succeeds without writing again.
- Blob paths are `kpi-v1/{slot:02d}/latest.json` and `kpi-v1/{slot:02d}/day-{utc_date.toordinal() % 180:03d}.json`. Store `{"received_at": <server ISO UTC timestamp>, "snapshot": <unchanged schema-v1 body>}`. The archive contains the final accepted snapshot for its UTC receipt day. Latest CAS and guards on the recycled archive slot preserve sequence across concurrency and rollover. One latest plus 180 fixed day slots per enrolled source yields at most 5,792 records and about 1.42 GiB payload plus bounded envelope overhead. Historical access filters out expired receipt dates. Retain old enrollment slots until their retained history can be recycled without co-mingling sources.
- Historical comparison aggregates cumulative **as-of** values. It selects the highest valid snapshot per source and observed day, carries the latest retained prior snapshot for a quiet source as of a later day, and reports the number of included sources. Counts and percentiles are computed using the existing KPI rules. Adding snapshots across days would double-count data. These aggregates cannot reconstruct detailed runs or interval-specific duration distributions.

## Not yet specified

Final deployed resource names and exact Azure host/runtime provisioning are release preflight decisions. Whether an independent, already-authorized Entra principal without a data grant is available for a live negative read remains to be verified. The latter must stay explicit if no test principal is available.

## Out of scope

Third-party enrollments or sharing credentials with people who have not opted in, public plugin publication, exposing a web download route, moving existing blobs, reconstructing raw event history, client attestation, and unlimited retention. Existing subscription administrators retain their Azure management rights.
