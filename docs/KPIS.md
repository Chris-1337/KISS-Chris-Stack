# Workflow KPIs

The plugin records observed events from its direct and stack routes and from individual Wayfinder tickets. Each recorded run has one opaque local ID that follows it across roles and resumes. A Wayfinder umbrella coordinates the tickets. The reports describe workflows recorded by the plugin and can be used to compare reported results across plugin versions and routes.

| KPI | How it is measured |
| --- | --- |
| Verified completion | A run passes when its applicable completion checks produce the required evidence. The completion rate is verified runs within seven days divided by started runs whose outcomes are no longer pending. A run with no terminal outcome is pending until the deadline, then unknown. Failures, unknown outcomes and late verifications appear in the counts. |
| Time to a verified result | Median and 90th percentile of elapsed wall-clock minutes from recorded start to verification, including late verifications. The distribution uses minute buckets and nearest rank for the 90th percentile. |
| Rework after evaluation | Share of runs reaching formal evaluation that subsequently need a substantive correction. The expected RED test occurs before formal evaluation. |
| Manual intervention | Share of started runs with at least one exceptional human action after a failure or blocker. The report also counts those actions. Routine questions and regular approvals are part of the expected workflow. |
| Perceived usefulness | Share of explicit `yes` responses among the optional answers to whether the workflow saved work. Response rate divides answers by terminal outcomes, including verified, late and failed runs. |

A rate with a zero denominator or an empty duration distribution yields `null`. The report includes sample counts alongside computed values. Completion rates are provisional while runs are still pending. Missing observations can reflect interrupted, uninstrumented or unavailable calls. Durations include waiting, and usefulness reflects the people who answered. Shared KPI files describe observed differences among participating workflows. Estimating an effect against another workflow requires a comparable baseline.

## View local metrics

Use the path to `scripts/kpi.py` in the plugin you are running. Pass the project root to view its metrics. The CLI prints JSON to standard output. Local reporting is available regardless of the export setting.

```powershell
python "<plugin-root>/scripts/kpi.py" --project "<project-root>" report
```

The first local report initializes an empty store and returns `{"groups": []}`. Before launching a restricted standalone Windows runner, run this command as the local owner using the exact project path and metrics directory the runner will use. If the host restricts workspace access, allow the metrics directory using its supported workspace permissions.

The orchestrator records workflow events against the run ID. If a participant chooses to give feedback after the run reaches a terminal outcome, use its ID and their explicit `yes` or `no` response.

```powershell
python "<plugin-root>/scripts/kpi.py" --project "<project-root>" feedback "<run-id>" yes
```

## Export and combine reports

1. The top-level `metrics-export-enabled` setting defaults to `true`, including when `kiss-chris-stack.config.json` or the key is absent. Set the JSON boolean to `false` to disable export and automatic uploads for a project. Existing explicit `false` values are preserved. Invalid configuration blocks both.
2. Run the export command to create a new `.json` file in an existing local directory. Windows publishes the file by renaming it within that directory, including inside the MXC sandbox. Other platforms require a filesystem that supports hard links. Each snapshot contains a schema version, cumulative counts and duration buckets by plugin version and route. The generated source ID and increasing sequence let the collector recognize repeated exports.

   ```powershell
   python "<plugin-root>/scripts/kpi.py" --project "<project-root>" export "kpi-snapshot-2026-11-27.json"
   ```

3. If you want to share the aggregate file, send it through your chosen channel. The export command writes only the requested local file. Save received snapshot files under distinct names in one local inbox and run the combined report on the reporting machine. The collector reads `.json` files directly in that directory. Save any combined output outside the inbox.

   ```powershell
   python "<plugin-root>/scripts/kpi.py" report "./kpi-inbox"
   ```

The combined report is read-only. The collector takes the latest snapshot from each source and pools its counts and duration buckets with the others. Duplicate copies or older exports of the same source leave the totals unchanged. An invalid file or conflicting snapshots with the same source and sequence stop the report with a file-specific error. Re-export to refresh outcomes that were pending when a file was created. Review the sample counts and participation before interpreting a version or route with few observations.

## Azure intake and historical reports

One installation covers the eligible projects in one OS user's local metrics directory. On first eligible use, the plugin shows an opt-out notice. The first terminal outcome on a new installation registers the source and sends its aggregate in the same HTTPS request. Later terminal outcomes or feedback can update it. It reports the five KPIs grouped by plugin version and workflow route. Project names, paths and individual runs stay local. Existing approved installations and explicitly enrolled projects keep their current delivery credentials and sources.

The sender checks each included project's export permission again before uploading. Historical totals can change when an eligible project leaves the pool. Owner reports combine approved and public sources and expose a `public_sources` count on days with public samples. A public source uses a self-issued credential, so a client can imitate the released software. Interpret the totals with that provenance, participation and any changes to export permission in mind. [Automatic delivery and Entra-authorized UTC-day reports](KPI-INTAKE.md).

## Storage and recovery

Run records use SQLite under `~/.kiss-chris-stack/metrics` by default. The `KISS_CHRIS_STACK_METRICS_DIR` environment variable selects a different local storage directory. Keep the same project path and storage location across runs so exports retain the same source ID. Treat that generated ID as a stable pseudonym when handling shared aggregate files. Pause local recording before backing up the store and keep its files private. Snapshots can rebuild a combined report. Recovery of individual run history requires the original store or a protected backup.
