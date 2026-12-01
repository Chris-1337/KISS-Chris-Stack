# KPI intake and private history

The HTTPS intake accepts the five [workflow KPIs](KPIS.md) as aggregate snapshots. New installations register and upload through `POST /api/v1/public/snapshots`. Previously approved installations and explicit project credentials continue to use `POST /api/v1/snapshots`. Readers use their own Microsoft Entra identity to download from the private `kpi-snapshots` container. The receiver uses its system-assigned identity to maintain snapshots. Storage Shared Key and anonymous Blob access stay disabled.

## Start on another computer

1. Install the checked plugin through the native Codex marketplace. For a locally supplied candidate, use the owner's source fingerprint and the invocation-scoped `plugin add` command in the [local delivery guide](DELIVERY.md#rehearse-selection-and-reversal-locally). Complete Codex's native review for the exact bundle if prompted. A configured Git marketplace refresh can supersede a local candidate.
2. If you want a project's metrics to stay local, set the top-level JSON boolean `"metrics-export-enabled": false` in its `kiss-chris-stack.config.json` before the first terminal workflow. The setting defaults to `true`, including when the file or key is absent. Invalid configuration also blocks export, credential creation and upload for the denied project. Local recording and reporting continue.
3. Finish an eligible KPI-enabled workflow. A new installation shows a first-use opt-out notice before its first submission. The first terminal outcome registers the source and sends its aggregate in the same HTTPS request. The sender needs no pairing code, Azure account, manual endpoint or upload key.

One public source covers the eligible projects in one OS user's local metrics directory. The plugin generates a random installation secret and derives a stable source ID from it. The secret stays in protected local state outside the project. Windows uses CurrentUser DPAPI, and POSIX uses owner-only file permissions. The receiver verifies that the request's source ID matches the secret. Anyone can imitate this behavior with their own key, so public-source data has self-issued provenance. Project names, paths and individual runs stay local.

## Pair a second computer

This is the earlier owner-approved pairing workflow for legacy clients and existing approved sources. New public installations follow [the automatic flow](#start-on-another-computer). The legacy `POST /api/v1/enrollment/claim` route requires current owner approval and proof. It issues the individual upload credential without accessing the snapshots. Existing approved credentials continue to use their existing upload path.

1. Obtain the checked source-only plugin candidate and its source fingerprint from the owner. Install it through the native Codex marketplace using the invocation-scoped `plugin add` command in the [local delivery guide](DELIVERY.md#rehearse-selection-and-reversal-locally). Use Codex's native review for the exact bundle if it requests hook approval. A configured Git marketplace refresh can supersede a locally installed candidate. Verify the discovered version and source identity after a refresh.
2. On that computer, finish a normal KPI-enabled plugin workflow in a project that permits metric export. The first eligible terminal event prints a pairing request with a nonsecret code of the form `kpi1.<installation-uuid>.<proof-digest>`. An eligible feedback event or the `publish` command below can also present the request. Relay the complete code to the KPI owner through your agreed channel. The sender needs no Azure account, manually entered URL or upload key.
3. From the trusted operator checkout, the owner verifies that the sender and request match the intended installation, then runs the command below with their existing Azure CLI Entra login. The JSON result identifies the installation and the ready revision. Serialize central approval and revocation changes. If Azure readiness is uncertain, inspect the live revision before repeating the command.

   ```text
   python scripts/kpi_approval.py approve <pairing-code>
   ```

4. Within one hour of approval, record the next eligible terminal outcome or feedback on the same installation. It claims the key and sends the permitted aggregate automatically. The participant can also run `publish` immediately to send the already recorded metrics. Once claimed, the upload key continues to work until revoked. If the owner confirms the approval expired unclaimed, they can revoke that unused grant and approve the same pairing code again.

One installation corresponds to one OS user account and local metrics directory. It uses one remote source and one source slot for the pooled snapshots of its eligible projects. Projects with separate explicit enrollment keep their own source. Keep the metrics directory stable and local to the account. The pairing proof and later upload token live in `installation.enrollment`, protected by Windows CurrentUser DPAPI or POSIX owner-only file permissions. The private state stays on that installation. The public code carries the proof's digest. The receiver binds submissions to an owner-approved source credential. Executable or device attestation would require a separate control.

## Revoke a legacy installation

From the same trusted operator checkout and Entra session, use the installation UUID reported by approval or the UUID segment of its pairing code.

```text
python scripts/kpi_approval.py revoke <installation-uuid>
```

The checked revision removes the installation's claim approval, upload authorization and associated function secret. Retained snapshots remain available for reporting, and their slot is excluded from new allocations. For lost or replaced local credential state, enroll the replacement as a new installation after reviewing the old grant. A successful revocation blocks further delivery from the old installation while its local metrics remain available.

## Explicit project enrollment

1. Export a local snapshot using the [KPI CLI](KPIS.md#export-and-combine-reports). Give the operator only its `source_id`. Keep the project path and its local metrics directory consistent so that the source ID stays stable.
2. Assign the source an unused slot from `00` to `31` and create its individual `submit_snapshot` function key. Put the source UUID, slot number and SHA-256 of the key in the protected `KPI_SOURCE_REGISTRY` app setting. Send the key to the participant through an approved credential channel. Avoid reusing a slot that still has snapshots from another source.
3. Set `KISS_CHRIS_STACK_KPI_UPLOAD_URL` and `KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN` in the trusted environment of the enrolled project. The URL is the exact HTTPS endpoint with `/api/v1/snapshots` as its path. Keep the key out of repository files, command arguments and logs. The plugin sends it as `X-Functions-Key`. The receiver binds the key to the registered source ID.

The registry maps source UUIDs to objects with `slot` and `key_sha256` fields. An empty registry permits no sources. Rotate an explicit key by registering the new digest and replacing the participant's credential for the same endpoint. Setting either explicit environment variable selects the explicit path. Complete the valid pair to send. Once this candidate records a project's explicit enrollment, the project stays out of the installation pool even when both variables are absent. Keep existing projects' explicit settings in place across an upgrade unless the owner explicitly migrates their source.

When a project moves from the installation pool to a separate explicit source at the built-in Azure endpoint, the receiver must first accept the updated pool without that project. If the correction cannot be confirmed, the explicit snapshot stays queued. Retry from the same installation with the explicit settings in place.

## Export permission and retry

`metrics-export-enabled` governs both local export and upload. Setting it to `false` or supplying invalid project configuration prevents that project's data from triggering credential creation or upload. The installation checks each project's permission when preparing the aggregate and again before upload. Previously shared snapshots age out of reports under the existing retention rules.

The plugin records the local outcome or feedback before contacting the receiver. An unconfirmed delivery retains local data for a later eligible event. To request delivery or retry from the enrolled installation, use the same OS account, project path and local metrics directory.

```powershell
python "<plugin-root>/scripts/kpi.py" --project "<project-root>" publish
```

For a sandbox with restricted outbound access, use an authorized host process for `publish` with that same context. The candidate allows a 45-second timeout per claim or upload request to the built-in Azure endpoint. A timeout leaves the local outcome available for retry. An explicitly configured different destination retains its own five-second sender timeout.

## View earlier UTC days

Grant approved human readers `Storage Blob Data Reader` at the KPI container scope. Use an Entra-authenticated Azure CLI session to download into a fresh local directory, then run the offline history report. Substitute the UTC dates to analyze within the current 180-day window.

```powershell
az storage blob download-batch --account-name stswfabrikkpimarv1n --source kpi-snapshots --destination "<download-dir>" --pattern "kpi-v1/*" --auth-mode login
az storage blob download-batch --account-name stswfabrikkpimarv1n --source kpi-snapshots --destination "<download-dir>" --pattern "kpi-public-v1/*" --auth-mode login
python "<plugin-root>/scripts/kpi_history.py" "<download-dir>" --from 2026-11-26 --to 2026-11-27
```

The report pools approved and public sources for each UTC day and includes a `public_sources` count whenever the day's totals contain public sources. Each day uses the latest cumulative snapshot for each source as of that day. Multiple updates on the same UTC day share that day's slot. Days with no upload carry forward the last eligible snapshot within the retention window. The installation rechecks export permission before each submission, so pooled totals can decrease when an eligible project leaves the pool. Each payload aggregates workflows by plugin version and route. Individual run history stays in the local SQLite store.

## Limits and operation

- Each upload carries at most 256 KiB of aggregate JSON. The receiver checks the schema, sequence, source and credential before publishing. It accepts at most one new update per source per minute. A repeat of an already accepted snapshot can be acknowledged safely.
- The public pilot allows 128 lifetime source slots, with at most 16 new public installations per UTC day. Returning sources use their existing slots. The receiver validates the credential, source and payload before reserving a slot. Each slot has a latest snapshot and 180 rotating UTC-day snapshots. The single fixed admission registry reserves the slots. Turning off ingestion or aging data out of reports leaves existing source reservations intact.
- Claim requests have a 1 KiB application body limit. Invalid, unapproved and expired requests cannot allocate a source slot or write a snapshot.
- The legacy intake keeps its 32 fixed sources and limit of 5,792 snapshot objects. The history tool reads the two known prefixes and enforces the UTC cutoff even when an idle source leaves older data physically present.
- Treat `401` as a credential problem, `403` as a source mismatch, `409` as a sequence conflict and `413` as a size limit. `429` can indicate a rate or admission cap. A full lifetime pool needs an operator capacity decision because retrying cannot free a slot. The Function host can reject requests before the app. Check access failures, throttling and Azure resource usage. Rejected traffic can still reach the Azure front end.
- Stage the receiver files in `cloud/kpi-intake/` at the Function package root. Preserve `scripts/kpi.py`, `scripts/evaluation-config.py` and `.codex-plugin/plugin.json` at their relative paths. Use the separate Function runtime storage and set `KPI_STORAGE_ACCOUNT_URL` to the KPI account Blob endpoint. Configure the host body limit with `FUNCTIONS_REQUEST_BODY_SIZE_LIMIT=262144`. Bind the runtime identity to the exact KPI container and leave human reader grants under owner control.
- Set the receiver's `KPI_PUBLIC_INGEST_ENABLED` app setting to the exact string `true` to enable public intake. Set it to `false` or remove it to close public intake. The public route then returns `503`. Preserve the legacy credentials and routes, public admission registry, Blob snapshots and Entra reader grants. Keep the previous verified Function package and its protected configuration for rollback.

The deployment record should identify the deployed package, effective limits, receiver role, external upload and denial results, and the Entra readback. See [Delivery and recovery](DELIVERY.md) for the evidence requirements.

## Verification scope

The first productive native run on 2026-12-01 used the earlier exact `0.3.0` candidate with source fingerprint `4d27007bf6d6c2a147ecd8df4e2f58a252e350a2214cbed31562683c8fb89cba`. A protected Windows launcher provided explicit settings only to the sender. The recipient was warmed for the test. The installed Codex CLI recorded a terminal pass, submitted automatically and left no pending rows. The owner's Entra readback confirmed one additional verified direct run in the UTC-day snapshot at sequence 2 on revision `ca-swf-kpi-marv1n--p886663f6449e`. A separate credential-free cold probe took 28.9 seconds against the earlier client's five-second timeout.

That result covers the earlier explicit configuration. The public self-registration pilot requires its own live acceptance for automatic first submission, quota enforcement, historical reports and the operational switch.
