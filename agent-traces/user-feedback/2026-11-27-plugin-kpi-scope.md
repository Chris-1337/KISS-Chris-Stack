# Plugin KPI scope and participation

## Date and context

2026-11-27, discussion of how to measure the effect of KISS-Chris-Stack on development work.

## Scope

This repository's workflow KPIs and shared reporting.

## Observed and requested behavior

The earlier proposal relied on participants working with both Standard Codex and Codex with the plugin where possible. The user explained that they cannot require this comparison and that software-factory integration is premature. They then requested all five observable plugin KPIs, a boolean project export permission and a way to combine shared reports locally.

The user later requested export permission enabled by default, clear documentation of that default, a local installation and a complete export into the owner inbox. They also requested a standalone sandbox CLI check to inform future factory compatibility.

After the local export worked, the user clarified that aggregate snapshots from other computers and Codex installations should arrive automatically at a common destination. They authorized creating Azure Blob Storage in the resource group `software-fabrik` and confirmed that external senders must be able to submit snapshots without access to the Azure tenant.

The user then required submission to be limited to enrolled plugin installations, no downloads for external senders, and Entra reads limited to the owner and any explicitly designated group. They requested controls against abusive traffic and storage exhaustion.

On 2026-12-01, the user chose one central owner approval per installation. The participant installs the plugin and relays a nonsecret pairing code. Subsequent delivery should require no Azure account, manual URL entry or upload key on that computer.

## Prevention action

Measure the plugin workflows participants already run. Verify all five metrics on observed workflow events, an explicitly permitted file export and the local aggregation of shared snapshots. State the limits of an observational report when interpreting plugin impact.

Verify that omitted configuration inherits `true` and existing explicit `false` blocks local export and automatic upload for that project. Independently check the installed flow and the standalone sandbox CLI under its configured permissions.

For a future automatic delivery goal, use an authenticated HTTPS receiver with enrollment per installation, aggregate-schema and sequence validation, size, rate and retained-storage limits, and a dedicated managed identity scoped to write to the target. Verify owner receipt, retry and duplicate handling. Omit external download endpoints and use Entra Storage Blob Data Reader for owner and approved group reads. Authorization for the storage setup and synthetic tests covers those actions. Deploying a receiver or enabling ongoing transmissions requires its own authorization.

Verify the next native eligible event claims after one operator approval and uploads through the operating system's protected state. Test an unapproved request, revocation, project opt-out, explicit settings precedence, a second eligible project in the same installation and Entra-only historical reads. Keep local recording available during a network failure. Bind these tests to the delivered candidate and document the second-computer steps. [KPI intake guide](../../docs/KPI-INTAKE.md)

For model attribution, record only generic task categories, model, reasoning effort, outcome, first-pass/correction state and escalation target/count. Do not retain per-task identifiers, descriptions or prompts. Keep all model attribution local; do not change workflow schema v1, its sender, or sharing behavior to include model/category detail. Review local `model-report --days 30` monthly, compare passed/first-pass/corrected/escalated counts only after each compared category/model/effort group reaches 20 completed runs, and label smaller groups insufficient. Keep routing human-reviewed; never automate model changes.

## Verification

Independent evaluation of the initial KPI implementation verified all five KPIs through the live plugin CLI, explicit export permission and local consolidation of snapshots from separate stores. A separate Codex Desktop check recorded one verified direct run. The [initial goal evidence](../workflow/2026-11-27-plugin-kpis.md#current-source-evidence) binds those results and the green SonarQube analysis to the evaluated source. The effect on participants' development work remains unverified.

Independent evaluation of version `0.2.1` verified the revised default, retained `false` opt-outs, local installation, one synthetic verified export in the real inbox, the Windows `codex exec` sandbox flow and the raw Linux Codex sandbox flow under WSL. The separate raw Windows sandbox entry point was unavailable, and reload of the skill in an existing Codex Desktop session remains unverified. [Upgrade goal evidence](../workflow/2026-11-27-kpi-default-and-local-install.md#criterion-evidence)

The historical Azure test verified a single-blob synthetic write without an Azure login, denied external readback and writes to a second blob, and matched the owner's downloaded hash. The bootstrap roles and delegation keys were then removed. At that stage, the owner's read returned HTTP 200, a conditional write using that read-only identity returned 403, and an anonymous read returned 409. [Storage evidence](../workflow/2026-11-27-kpi-azure-storage.md)

The 2026-12-01 productive native proof used the earlier exact `0.3.0` sender, protected explicit settings and a warmed receiver. The owner's Entra readback measured a one-run increment with no local pending row. Pairing without manual settings on a second installation and the candidate's cold-start handling require separate evidence. [Verification scope](../../docs/KPI-INTAKE.md#verification-scope)

2026-12-01, the user requested model-effect measurement by task category only, with no individual task descriptions. The initially implemented follow-on model routes and Blob namespaces are historical; current source keeps model reporting local and does not send model attribution. No valid model payload was sent and no Azure model telemetry was established. The monthly review threshold and human-only routing decision are recorded above.

2026-12-01 correction (superseded by the later 2026-12-01 correction at the end of this file): detailed per-task attribution stays local, and the workflow sender/export remains schema v1 without model/category details. The later correction requires a separate aggregate-only model report; it does not permit individual details.

## History

2026-11-27, the plugin-only scope replaces the proposed participant comparison as the starting point for this feature. Shared reporting uses voluntary aggregate exports.

2026-11-27, the default changes from `false` to `true` for the project export permission. The request adds sandbox compatibility verification; factory implementation remains outside this task.

2026-11-27, automatic delivery to a shared target becomes the desired direction for cross-computer reporting. The current manual export remains the verified implementation.

2026-11-27, the user authorizes dedicated Blob Storage in `software-fabrik` and confirms that the intake must accommodate external senders without Azure tenant access. A limited synthetic write validates the storage boundary. Automatic client delivery remains a future change.

2026-11-27, the user limits future intake to enrolled plugin installations and requests no external downloads, explicit Entra readers, and abuse and storage limits. Direct external writes are closed while the authenticated receiver remains pending.

2026-12-01, the participant experience changes to one centrally approved pairing code for each OS user installation, with no Azure sign-in, URL or key configuration on the sending computer.

2026-12-01, the user supersedes the pairing requirement for new installations. Enabled projects should send the five existing aggregate KPIs automatically on the first eligible terminal workflow. Show the default and opt-out on first use. A new participant supplies no approval code, Azure sign-in, URL or upload key. Preserve existing approved credentials, explicit project destinations, history and Entra-only downloads. The public pilot uses protected self-issued credentials and fixed admission, rate and storage limits. Public samples can be imitated and need clear provenance in the pooled report.

For this change, verify first-use notice and delivery without user credentials, `false` and invalid configurations without credential creation or upload, existing approved and explicit compatibility, both public admission bounds, the operational switch and the owner's daily report over both prefixes. The deployed pilot and exact installed candidate passed live enrollment, opt-out and Entra history checks from an isolated profile on the same machine. The source-bound suite verified the remaining configuration, quota and switch checks. Scoped cleanup preserved the original data and access. [Public intake evidence](../workflow/2026-11-27-kpi-azure-storage.md#public-first-use-kpi-pilot-2026-12-01)


2026-12-01 correction: export the privacy-safe model aggregate schema v1 as a required separate report, with no individual task identifiers, descriptions, prompts, run IDs or project paths; keep workflow schema v1 unchanged. Actual worker dispatch must follow the operational model policy in the shared stack policy, including the correct model and effort in the assignment. Monthly KPI reports only inform human edits and never alter routing automatically. Prevention: review both aggregate privacy boundaries and the dispatched model/effort; do not claim Azure model payload delivery without evaluation of current source. Historical receiver deployment facts remain historical.
