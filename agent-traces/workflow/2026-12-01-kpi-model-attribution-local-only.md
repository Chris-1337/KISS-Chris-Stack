# Local-only model attribution and review

## Target

Record model use by generic task category without collecting individual task identifiers, descriptions or prompts, and keep that attribution out of shared workflow telemetry.

## Change

Updated KPI, intake, README and routing policy documentation to describe local category/model/reasoning/outcome/first-pass/correction/escalation reporting and a monthly human review. The review uses `model-report --days 30`, treats missing or pending outcomes as unknown, and requires at least 20 completed runs per compared category/model/effort group. Routing remains a human decision; the starting routes and required Luna-low factual research are documented in [KPIs](../../docs/KPIS.md).

This documentation note records the earlier local-only interpretation and is superseded by [the 2026-12-01 aggregate export correction](2026-12-01-kpi-model-aggregate-routing.md). Current source implements a separate aggregate-only model schema v1 sender; detailed per-run attribution stays local, while the existing workflow export schema v1 and sharing behavior remain unchanged. The earlier Azure model receiver deployment remains historical evidence in [KPI intake](../../docs/KPI-INTAKE.md#historical-model-receiver-deployment-2026-12-01), which records that no valid model payload was sent. Live Azure model delivery remains unverified.

## Checks and limits

Documentation diff and bundle-manifest hashes checked. No tests were run for this documentation-only task. Runtime behavior is based on current-source inspection; live Azure model telemetry was not verified.
