"""Observe plugin KPI contracts through the packaged Python entry point."""

import hashlib
import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID

import pytest


ROOT = Path(__file__).parents[1]
CLI = ROOT / "scripts/kpi.py"
VERSION = json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
DAY = 86_400
START = 1_700_000_000
SNAPSHOT_FIELDS = {"schema_version", "source_id", "sequence", "groups"}
GROUP_FIELDS = {
    "plugin_version", "workflow", "started", "verified", "failed", "pending", "unknown",
    "late", "evaluated", "reworked", "interventions", "intervened", "feedback_yes",
    "feedback_no", "duration_minutes",
}


def configure(project, settings):
    (project / "kiss-chris-stack.config.json").write_text(json.dumps(settings), encoding="utf-8")


def command(project, data, *arguments):
    assert CLI.is_file(), "KPI operations need a packaged executable"
    return subprocess.run(
        [sys.executable, str(CLI), "--project", str(project), *map(str, arguments)],
        env={**os.environ, "KISS_CHRIS_STACK_METRICS_DIR": str(data)},
        text=True, capture_output=True, timeout=15,
    )


def successful(result):
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    # A partial explicit enrollment disables automatic pairing for these local accounting tests.
    monkeypatch.setenv("KISS_CHRIS_STACK_KPI_UPLOAD_URL", "https://manual.invalid/api/v1/snapshots")
    monkeypatch.delenv("KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN", raising=False)


@pytest.fixture
def invoke(monkeypatch, capsys):
    # Execute the same entry point repeatedly with a deterministic clock and real disk state.
    def run(project, storage, when, *arguments, succeeds=True):
        assert CLI.is_file(), "KPI operations need a packaged executable"
        with monkeypatch.context() as patch:
            patch.setenv("KISS_CHRIS_STACK_METRICS_DIR", str(storage))
            patch.syspath_prepend(str(CLI.parent))
            patch.setattr(sys, "argv", [str(CLI), "--project", str(project), *map(str, arguments)])
            patch.setattr(time, "time", lambda: when)
            code = 0
            try:
                runpy.run_path(str(CLI), run_name="__main__")
            except SystemExit as error:
                code = error.code or 0
        captured = capsys.readouterr()
        if succeeds:
            assert code == 0, captured.err
        else:
            assert code != 0 and captured.err.strip()
            assert not captured.out.strip()
        return captured.out.strip()

    return run


def group(report, workflow):
    return next(group for group in json.loads(report)["groups"]
                if group["workflow"] == workflow and group["plugin_version"] == VERSION)


def test_five_kpis_keep_red_unknown_late_and_unanswered_distinct(tmp_path, invoke):
    def run(when, *arguments, **kwargs):
        return invoke(tmp_path, tmp_path / "store", when, *arguments, **kwargs)

    verified = run(START, "start", "stack")
    run(START, "start", "stack")  # No later event is observed.
    late = run(START, "start", "stack")
    failed = run(START, "start", "stack")

    run(START + 7, "pass", verified, succeeds=False)
    run(START + 8, "correction", verified, 1, succeeds=False)
    run(START + 9, "feedback", verified, "yes", succeeds=False)
    run(START + 10, "evaluation", verified)
    run(START + 11, "correction", verified, 1)
    run(START + 12, "correction", verified, 1)
    run(START + 13, "correction", verified, 3, succeeds=False)
    run(START + 14, "intervention", verified, 1)
    run(START + 15, "intervention", verified, 1)
    run(START + 16, "intervention", verified, 2)
    run(START + 120, "pass", verified)
    run(START + 180, "pass", verified)
    run(START + 181, "feedback", verified, "yes")
    run(START + 182, "feedback", verified, "yes")
    run(START + 123, "fail", failed)
    run(START + 124, "feedback", failed, "no")

    after_deadline = START + 7 * DAY + 60
    run(after_deadline - 1, "evaluation", late)
    run(after_deadline, "pass", late)
    run(after_deadline, "start", "stack")
    result = group(run(after_deadline, "report"), "stack")
    assert {key: result[key] for key in (
        "started", "verified", "failed", "pending", "unknown", "late", "evaluated", "reworked",
        "interventions", "intervened", "feedback_yes", "feedback_no",
    )} == {
        "started": 5, "verified": 1, "failed": 1, "pending": 1, "unknown": 1, "late": 1,
        "evaluated": 2, "reworked": 1, "interventions": 2, "intervened": 1,
        "feedback_yes": 1, "feedback_no": 1,
    }
    assert result["completion_rate"] == pytest.approx(1 / 4)
    assert result["rework_rate"] == pytest.approx(1 / 2)
    assert result["intervention_rate"] == pytest.approx(1 / 5)
    assert result["feedback_response_rate"] == pytest.approx(2 / 3)
    assert result["feedback_useful_rate"] == pytest.approx(1 / 2)
    assert result["duration_median_minutes"] == pytest.approx(5_041.5)
    assert result["duration_p90_minutes"] == 10_081


@pytest.mark.parametrize("settings", [None, {}, {"metrics-export-enabled": True}])
def test_export_defaults_to_enabled_without_rewriting_configuration(tmp_path, settings):
    if settings is not None:
        configure(tmp_path, settings)
    config_path = tmp_path / "kiss-chris-stack.config.json"
    original = config_path.read_bytes() if settings is not None else None
    output = tmp_path / "export.json"

    successful(command(tmp_path, tmp_path / "store", "export", output))

    snapshot = json.loads(output.read_text(encoding="utf-8"))
    assert set(snapshot) == SNAPSHOT_FIELDS
    assert snapshot["groups"] == []
    if settings is None:
        assert not config_path.exists()
    else:
        assert config_path.read_bytes() == original


def test_export_publishes_without_clobbering_or_leaving_staging_files(tmp_path, invoke, monkeypatch):
    reports = tmp_path / "reports"
    reports.mkdir()
    output = reports / "export.json"
    storage = tmp_path / "store"

    if os.name == "nt":
        def deny_hard_links(*args, **kwargs):
            raise PermissionError("Windows MXC denies hard links")

        monkeypatch.setattr(os, "link", deny_hard_links)

    invoke(tmp_path, storage, START, "export", output)
    published = output.read_bytes()
    assert set(json.loads(published)) == SNAPSHOT_FIELDS
    assert list(reports.iterdir()) == [output]

    invoke(tmp_path, storage, START + 1, "export", output, succeeds=False)
    assert output.read_bytes() == published
    assert list(reports.iterdir()) == [output]


@pytest.mark.parametrize("content", [
    '{"metrics-export-enabled": false}',
    '{"metrics-export-enabled": "true"}',
    '{"metrics-export-enabled": 1}',
    '{"metrics-export-enabled": true, "unexpected": true}',
    '{"metrics-export-enabled": true, "metrics-export-enabled": false}',
    '{broken',
])
def test_export_denies_disabled_or_invalid_configuration_without_writing(tmp_path, content):
    (tmp_path / "kiss-chris-stack.config.json").write_text(content, encoding="utf-8")
    data = tmp_path / "store"
    output = tmp_path / "separate output" / "export.json"
    denied = command(tmp_path, data, "export", output)
    assert denied.returncode != 0 and denied.stderr.strip()
    assert not denied.stdout.strip()
    assert not output.parent.exists()
    assert not data.exists()


def test_explicit_local_report_initializes_an_empty_owner_store(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    storage = tmp_path / "owner store"

    assert not storage.exists()
    assert json.loads(successful(command(project, storage, "report"))) == {"groups": []}
    assert len(list(storage.rglob("*.sqlite3"))) == 1
    assert json.loads(successful(command(project, storage, "report"))) == {"groups": []}


def test_real_subprocesses_persist_runs_and_export_only_aggregate_fields(tmp_path):
    project = tmp_path / "private project name"
    project.mkdir()
    storage = tmp_path / "private machine path"
    configure(project, {"metrics-export-enabled": False})
    run_id = successful(command(project, storage, "start", "direct"))
    UUID(run_id)
    successful(command(project, storage, "evaluation", run_id))
    successful(command(project, storage, "pass", run_id))
    assert group(successful(command(project, storage, "report")), "direct")["verified"] == 1

    report_directory = tmp_path / "reports"
    report_directory.mkdir()
    snapshot = report_directory / "export.json"
    configure(project, {"metrics-export-enabled": True})
    successful(command(project, storage, "export", snapshot))
    content = snapshot.read_text(encoding="utf-8")
    report = json.loads(content)
    assert set(report) == SNAPSHOT_FIELDS
    assert report["schema_version"] == 1
    assert UUID(report["source_id"]) != UUID(run_id)
    assert report["sequence"] >= 1
    assert len(report["groups"]) == 1
    assert set(report["groups"][0]) == GROUP_FIELDS
    assert str(project) not in content and project.name not in content
    assert str(storage) not in content and storage.name not in content
    assert run_id not in content

    configure(project, {"metrics-export-enabled": False})
    assert command(project, storage, "export", snapshot).returncode != 0
    assert snapshot.read_text(encoding="utf-8") == content


def test_model_attribution_report_is_local_and_preserves_aggregate_v1(tmp_path):
    project = tmp_path / "private project"
    project.mkdir()
    storage = tmp_path / "local store"

    first = successful(command(
        project, storage, "start", "stack", "--task-category", "feature",
        "--model", "gpt-6.2-sol", "--reasoning", "high",
    ))
    second = successful(command(
        project, storage, "start", "stack", "--task-category", "feature",
        "--model", "gpt-6.2-sol", "--reasoning", "high",
    ))
    third = successful(command(
        project, storage, "start", "direct", "--task-category", "bug",
        "--model", "gpt-6.2-astra", "--reasoning", "xhigh",
    ))

    # One-shot means no corrections or escalation; passes still require evaluation.
    successful(command(project, storage, "evaluation", first))
    successful(command(project, storage, "pass", first))
    successful(command(project, storage, "evaluation", second))
    successful(command(project, storage, "correction", second, 1))
    successful(command(project, storage, "pass", second))
    successful(command(project, storage, "evaluation", third))
    successful(command(project, storage, "fail", third))

    report = json.loads(successful(command(project, storage, "model-report")))
    groups = {(row["task_category"], row["model"], row["reasoning"]): row for row in report["groups"]}
    assert groups[("feature", "gpt-6.2-sol", "high")]["completed"] == 2
    assert groups[("feature", "gpt-6.2-sol", "high")]["passed"] == 2
    assert groups[("feature", "gpt-6.2-sol", "high")]["failed"] == 0
    assert groups[("feature", "gpt-6.2-sol", "high")]["first_pass"] == 1
    assert groups[("feature", "gpt-6.2-sol", "high")]["corrected"] == 1
    assert groups[("feature", "gpt-6.2-sol", "high")]["escalated"] == 0
    assert groups[("bug", "gpt-6.2-astra", "xhigh")]["completed"] == 1
    assert groups[("bug", "gpt-6.2-astra", "xhigh")]["passed"] == 0
    assert groups[("bug", "gpt-6.2-astra", "xhigh")]["failed"] == 1

    escalated = successful(command(
        project, storage, "start", "stack", "--task-category", "architecture",
        "--model", "gpt-6.2-sol", "--reasoning", "medium",
    ))
    successful(command(project, storage, "escalation", escalated, 1, "gpt-6.2-astra", "high"))
    successful(command(project, storage, "escalation", escalated, 1, "gpt-6.2-astra", "high"))
    escalation_report = json.loads(successful(command(project, storage, "model-report")))
    architecture = next(row for row in escalation_report["groups"] if row["task_category"] == "architecture")
    assert architecture["escalated"] == 1
    assert architecture["escalation_targets"] == [
        {"model": "gpt-6.2-astra", "reasoning": "high", "count": 1}
    ]

    output = tmp_path / "aggregate.json"
    successful(command(project, storage, "export", output))
    snapshot = json.loads(output.read_text(encoding="utf-8"))
    assert snapshot["schema_version"] == 1
    assert set(snapshot) == SNAPSHOT_FIELDS
    assert all(set(row) == GROUP_FIELDS for row in snapshot["groups"])
    assert all(value not in output.read_text(encoding="utf-8") for value in (
        "task_category", "gpt-6.2-sol", "gpt-6.2-astra", "architecture", "feature", "bug",
    ))
    assert first not in output.read_text(encoding="utf-8")


def test_model_metadata_migrates_existing_database_without_losing_runs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    storage = tmp_path / "store"
    storage.mkdir()
    identity = os.path.normcase(str(project.resolve())).encode("utf-8")
    database = storage / (hashlib.sha256(identity).hexdigest() + ".sqlite3")
    with closing(sqlite3.connect(database)) as store, store:
        store.executescript("""
            CREATE TABLE runs (
                id TEXT PRIMARY KEY, plugin_version TEXT NOT NULL, workflow TEXT NOT NULL,
                started INTEGER NOT NULL, evaluated INTEGER NOT NULL DEFAULT 0,
                corrections INTEGER NOT NULL DEFAULT 0, interventions INTEGER NOT NULL DEFAULT 0,
                outcome TEXT, finished INTEGER, feedback TEXT
            );
            CREATE TABLE exports (source_id TEXT NOT NULL, sequence INTEGER NOT NULL);
            CREATE TABLE pending_upload (
                id INTEGER PRIMARY KEY CHECK (id = 1), destination TEXT NOT NULL,
                sequence INTEGER NOT NULL, payload BLOB NOT NULL
            );
            CREATE TABLE explicit_upload (id INTEGER PRIMARY KEY CHECK (id = 1));
        """)
        store.execute(
            "INSERT INTO runs (id, plugin_version, workflow, started) VALUES (?, ?, ?, ?)",
            ("legacy-run", VERSION, "direct", START),
        )

    new_id = successful(command(
        project, storage, "start", "stack", "--task-category", "docs",
        "--model", "gpt-6.2-sol", "--reasoning", "default",
    ))
    UUID(new_id)
    report = json.loads(successful(command(project, storage, "report")))
    direct = next(row for row in report["groups"] if row["workflow"] == "direct")
    assert direct["started"] == 1
    model_report = json.loads(successful(command(project, storage, "model-report")))
    assert any(row["task_category"] == "docs" for row in model_report["groups"])


def test_model_report_can_limit_monthly_review_to_recent_runs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    storage = tmp_path / "store"
    for _ in range(2):
        successful(command(
            project, storage, "start", "stack", "--task-category", "feature",
            "--model", "gpt-6.2-sol", "--reasoning", "medium",
        ))

    identity = os.path.normcase(str(project.resolve())).encode("utf-8")
    database = storage / (hashlib.sha256(identity).hexdigest() + ".sqlite3")
    with closing(sqlite3.connect(database)) as store, store:
        store.execute("UPDATE runs SET started = ? WHERE id = (SELECT MIN(id) FROM runs)",
                      (int(time.time()) - 40 * DAY,))

    recent = json.loads(successful(command(project, storage, "model-report", "--days", 30)))
    recent_group = recent["groups"][0]
    assert {"started", "pending"} <= recent_group.keys()
    assert recent_group["started"] == 1
    assert recent_group["pending"] == 1

    lifetime = json.loads(successful(command(project, storage, "model-report")))
    lifetime_group = lifetime["groups"][0]
    assert lifetime_group["started"] == 2


def test_owner_pools_latest_installation_snapshots_by_counts_and_durations(tmp_path, invoke):
    first = tmp_path / "installation one"
    second = tmp_path / "installation two"
    reports = tmp_path / "owner reports"
    for directory in (first, second, reports):
        directory.mkdir()
    configure(first, {"metrics-export-enabled": True})
    configure(second, {"metrics-export-enabled": True})

    def complete(project, minutes):
        store = tmp_path / (project.name + " store")
        run_id = invoke(project, store, START, "start", "wayfinder")
        invoke(project, store, START, "evaluation", run_id)
        invoke(project, store, START + minutes * 60, "pass", run_id)

    complete(first, 1)
    first_store = tmp_path / (first.name + " store")
    older = reports / "old.json"
    latest = reports / "latest.json"
    invoke(first, first_store, START + 60, "export", older)
    complete(first, 2)
    complete(first, 12)
    invoke(first, first_store, START + 12 * 60, "export", latest)
    shutil.copyfile(latest, reports / "duplicate.json")

    complete(second, 20)
    second_store = tmp_path / (second.name + " store")
    invoke(second, second_store, START + 20 * 60, "export", reports / "second.json")
    older_snapshot = json.loads(older.read_text(encoding="utf-8"))
    latest_snapshot = json.loads(latest.read_text(encoding="utf-8"))
    assert older_snapshot["source_id"] == latest_snapshot["source_id"]
    assert older_snapshot["sequence"] < latest_snapshot["sequence"]

    owner_store = tmp_path / "unused owner store"
    result = group(invoke(tmp_path, owner_store, START + DAY, "report", reports), "wayfinder")
    assert not owner_store.exists()
    assert result["started"] == result["verified"] == 4
    assert result["completion_rate"] == 1
    assert result["duration_median_minutes"] == 7
    assert result["duration_p90_minutes"] == 20
    assert result["feedback_response_rate"] == 0
    assert result["feedback_useful_rate"] is None


def test_owner_rejects_unknown_fields_duplicate_keys_and_broken_histograms(tmp_path, invoke):
    project = tmp_path / "project"
    project.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    configure(project, {"metrics-export-enabled": True})
    storage = tmp_path / "store"
    run_id = invoke(project, storage, START, "start", "wayfinder")
    invoke(project, storage, START, "evaluation", run_id)
    invoke(project, storage, START + 60, "pass", run_id)
    valid = reports / "valid.json"
    invoke(project, storage, START + 60, "export", valid)
    invalid = reports / "invalid.json"
    snapshot = json.loads(valid.read_text(encoding="utf-8"))
    bad_groups = [{**snapshot["groups"][0], "duration_minutes": {"1": 2}}]
    for content in (
        "{broken", "{\"schema_version\":1,\"schema_version\":1}",
        json.dumps({**snapshot, "project": "private data"}),
        json.dumps({**snapshot, "groups": bad_groups}),
    ):
        invalid.write_text(content, encoding="utf-8")
        invoke(tmp_path, storage, START + DAY, "report", reports, succeeds=False)
