"""Verify the owner CLI from downloaded cumulative KPI envelopes."""

import json
import runpy
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest


CLI = Path(__file__).resolve().parents[1] / "scripts/kpi_history.py"
TODAY = date(2026, 11, 27)
SOURCE_A = "00000000-0000-4000-8000-000000000001"
SOURCE_B = "00000000-0000-4000-8000-000000000002"
ZERO_COUNTS = dict.fromkeys(("failed", "pending", "unknown", "late", "reworked", "interventions",
                             "intervened", "feedback_yes", "feedback_no"), 0)


def envelope(day, source=SOURCE_A, sequence=1, count=1, version="0.2.2", workflow="direct"):
    group = dict(ZERO_COUNTS, plugin_version=version, workflow=workflow, started=count,
                 verified=count, evaluated=count, duration_minutes={"2": count})
    return {"received_at": f"{day}T13:00:00Z", "snapshot": {
        "schema_version": 1, "source_id": source, "sequence": sequence, "groups": [group],
    }}


def model_envelope(day, source=SOURCE_A, sequence=1, count=1, *, public=False):
    return {"received_at": f"{day}T13:00:00Z", "snapshot": {
        "schema_version": 1, "source_id": source, "sequence": sequence,
        "groups": [{
            "task_category": "feature", "model": "gpt-6.2-sol", "reasoning": "high",
            "started": count, "pending": 0, "completed": count, "passed": count,
            "failed": 0, "first_pass": count, "corrected": 0, "escalated": 0,
            "escalation_targets": [],
        }],
    }}


def write_blob(inbox, day, *, slot=0, latest=False, public=False, **values):
    filename = "latest.json" if latest else f"day-{day.toordinal() % 180:03d}.json"
    prefix = "kpi-public-v1" if public else "kpi-v1"
    width = 3 if public else 2
    path = inbox / prefix / f"{slot:0{width}d}" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(envelope(day, **values)), encoding="utf-8")
    return path


def write_model_blob(inbox, day, *, slot=0, latest=False, public=False, **values):
    filename = "latest.json" if latest else f"day-{day.toordinal() % 180:03d}.json"
    prefix = "kpi-public-model-v1" if public else "kpi-model-v1"
    width = 3 if public else 2
    path = inbox / prefix / f"{slot:0{width}d}" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model_envelope(day, **values)), encoding="utf-8")
    return path


@pytest.fixture
def owner_report(monkeypatch, capsys):
    def invoke(path, start=TODAY, end=TODAY, *, succeeds=True):
        assert CLI.is_file(), "Historical reports require the packaged owner CLI"
        with monkeypatch.context() as patch:
            patch.syspath_prepend(str(CLI.parent))
            patch.setattr(time, "time", lambda: datetime(2026, 11, 27, 17, tzinfo=timezone.utc).timestamp())
            patch.setattr(sys, "argv", [str(CLI), str(path), "--from", str(start), "--to", str(end)])
            code = 0
            try:
                runpy.run_path(str(CLI), run_name="__main__")
            except SystemExit as error:
                code = error.code or 0
        captured = capsys.readouterr()
        if succeeds:
            assert code == 0, captured.err
            return json.loads(captured.out)["days"]
        assert code != 0 and captured.err.strip()
        assert not captured.out.strip()
        return captured.err

    return invoke


def test_daily_as_of_history_reuses_cumulative_snapshots_and_carries_quiet_sources(tmp_path, owner_report):
    first = TODAY - timedelta(days=3)
    second = first + timedelta(days=1)
    quiet = second + timedelta(days=1)
    before = first - timedelta(days=1)
    write_blob(tmp_path, first, count=1)
    write_blob(tmp_path, second, sequence=2, count=3)
    write_blob(tmp_path, second, slot=1, latest=True, source=SOURCE_B, count=4, version="0.3.0", workflow="stack")
    write_blob(tmp_path, TODAY, sequence=3, count=5)
    write_blob(tmp_path, TODAY, latest=True, sequence=4, count=6)
    unrelated = tmp_path / "verification" / "fixture.json"
    unrelated.parent.mkdir()
    unrelated.write_text("not a historical envelope", encoding="utf-8")

    days = owner_report(tmp_path, before, TODAY)
    assert [day["day"] for day in days] == list(map(str, (before, first, second, quiet, TODAY)))
    assert [day["sources"] for day in days] == [0, 1, 2, 2, 2]
    assert [{(g["plugin_version"], g["workflow"]): g["started"] for g in row["groups"]} for row in days] == [
        {}, {("0.2.2", "direct"): 1}, {("0.2.2", "direct"): 3, ("0.3.0", "stack"): 4},
        {("0.2.2", "direct"): 3, ("0.3.0", "stack"): 4}, {("0.2.2", "direct"): 6, ("0.3.0", "stack"): 4},
    ]
    assert all(group["duration_p90_minutes"] == 2 for group in days[-1]["groups"])
    assert owner_report(tmp_path, quiet, quiet) == [days[-2]]


def test_older_snapshot_is_not_carried_into_the_retained_window(tmp_path, owner_report):
    oldest = TODAY - timedelta(days=179)
    write_blob(tmp_path, oldest - timedelta(days=1), latest=True)
    write_blob(tmp_path, oldest, slot=1, source=SOURCE_B, count=4)
    retained = owner_report(tmp_path, oldest, oldest)[0]
    assert retained["sources"] == 1
    assert retained["groups"][0]["verified"] == 4


def test_public_history_counts_retries_once_and_preserves_coincident_legacy_source(tmp_path, owner_report):
    first = TODAY - timedelta(days=2)
    next_day = first + timedelta(days=1)
    write_blob(tmp_path, first, latest=True, count=2)
    write_blob(tmp_path, next_day, public=True, count=3)
    write_blob(tmp_path, TODAY, public=True, sequence=2, count=4)
    write_blob(tmp_path, TODAY, public=True, sequence=2, count=4, latest=True)

    legacy, combined, updated = owner_report(tmp_path, first, TODAY)
    assert legacy["sources"] == 1 and "public_sources" not in legacy
    assert legacy["groups"][0]["verified"] == 2
    assert [day["sources"] for day in (combined, updated)] == [2, 2]
    assert [day["public_sources"] for day in (combined, updated)] == [1, 1]
    assert [day["groups"][0]["verified"] for day in (combined, updated)] == [5, 6]


def test_public_history_uses_three_digit_slots_and_independent_retention(tmp_path, owner_report):
    oldest = TODAY - timedelta(days=179)
    write_blob(tmp_path, oldest - timedelta(days=1), public=True, count=8, latest=True)
    write_blob(tmp_path, oldest, public=True, slot=127, source=SOURCE_B, count=4)
    write_blob(tmp_path, oldest, public=True, slot=128, count=16, latest=True)

    [retained] = owner_report(tmp_path, oldest, oldest)
    assert retained["sources"] == retained["public_sources"] == 1
    assert retained["groups"][0]["verified"] == 4


def test_model_history_pools_separate_sources_and_carries_latest_counts(tmp_path, owner_report):
    first = TODAY - timedelta(days=2)
    second = first + timedelta(days=1)
    quiet = second + timedelta(days=1)
    write_blob(tmp_path, first, count=1)
    write_model_blob(tmp_path, first, count=2)
    write_model_blob(tmp_path, second, public=True, source=SOURCE_B, count=3)
    write_model_blob(tmp_path, TODAY, count=4, sequence=2)

    days = owner_report(tmp_path, first, TODAY)
    assert [row["sources"] for row in days] == [1, 1, 1]
    assert [row["model_sources"] for row in days] == [1, 2, 2]
    assert [row.get("public_model_sources", 0) for row in days] == [0, 1, 1]
    assert [row["groups"][0]["verified"] for row in days] == [1, 1, 1]
    assert [row["model_groups"][0]["completed"] for row in days] == [2, 5, 7]
    assert [row["model_groups"][0]["task_category"] for row in days] == ["feature"] * 3


@pytest.mark.parametrize("start,end", [
    (TODAY - timedelta(days=180), TODAY),
    (TODAY, TODAY + timedelta(days=1)),
    (TODAY, TODAY - timedelta(days=1)),
])
def test_requested_days_must_be_in_retention_and_chronological(tmp_path, owner_report, start, end):
    write_blob(tmp_path, TODAY, latest=True)
    owner_report(tmp_path, start, end, succeeds=False)


def test_identical_copies_count_once_but_reused_sequence_with_different_content_fails(tmp_path, owner_report):
    write_blob(tmp_path, TODAY, count=2)
    latest = write_blob(tmp_path, TODAY, count=2, latest=True)
    day = owner_report(tmp_path)[0]
    assert day["sources"] == 1
    assert day["groups"][0]["verified"] == 2

    latest.write_text(json.dumps(envelope(TODAY, count=3)), encoding="utf-8")
    owner_report(tmp_path, succeeds=False)


def test_owner_can_analyze_one_downloaded_envelope(tmp_path, owner_report):
    path = tmp_path / "received snapshot.json"
    path.write_text(json.dumps(envelope(TODAY, count=2)), encoding="utf-8")
    day = owner_report(path)[0]
    assert day["sources"] == 1
    assert day["groups"][0]["verified"] == 2


@pytest.mark.parametrize("invalid", ["raw snapshot", "untrusted field", "duplicate key", "wrong slot", "oversize", "local time"])
def test_rejects_invalid_history_envelopes_without_partial_output(tmp_path, owner_report, invalid):
    path = write_blob(tmp_path, TODAY)
    payload = envelope(TODAY)
    if invalid == "raw snapshot":
        content = json.dumps(payload["snapshot"])
    elif invalid == "untrusted field":
        content = json.dumps(dict(payload, source_hint="private"))
    elif invalid == "duplicate key":
        content = '{"received_at":null,' + json.dumps(payload)[1:]
    elif invalid == "wrong slot":
        path = path.rename(path.with_name(f"day-{(TODAY.toordinal() + 1) % 180:03d}.json"))
        content = json.dumps(payload)
    elif invalid == "oversize":
        content = json.dumps(payload) + " " * (256 * 1024 + 4096)
    else:
        content = json.dumps(dict(payload, received_at=f"{TODAY}T13:00:00"))
    path.write_text(content, encoding="utf-8")
    owner_report(tmp_path, succeeds=False)


def test_history_does_not_follow_links_in_the_downloaded_prefix(tmp_path, owner_report):
    inbox = tmp_path / "inbox"
    external = tmp_path / "outside" / "kpi-v1"
    write_blob(external.parent, TODAY, latest=True)
    inbox.mkdir()
    try:
        (inbox / "kpi-v1").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("This host does not permit test symlink creation")
    owner_report(inbox, succeeds=False)
