#!/usr/bin/env python3
"""Record local workflow KPIs and combine explicitly permitted aggregate exports."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[1]
CONFIG = runpy.run_path(str(ROOT / "scripts/evaluation-config.py"))
EXPORT_SETTING = "metrics-export-enabled"
CONFIG_FILE = "kiss-chris-stack.config.json"
WORKFLOWS = ("direct", "stack", "wayfinder")
TASK_CATEGORIES = ("plan", "architecture", "bug", "refactor", "feature", "test", "docs", "research",
                   "visual", "operations", "other")
REASONING_EFFORTS = ("default", "low", "medium", "high", "xhigh", "max", "ultra")
DAY_SECONDS = 24 * 60 * 60
HORIZON = 7 * DAY_SECONDS
MAX_MODEL_REPORT_DAYS = 3650
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 256 * 1024
UPLOAD_ACTIONS = ("pass", "fail", "feedback", "publish")
UPLOAD_FAILURES = (OSError, HTTPException, ValueError, RecursionError, sqlite3.Error)
UPLOAD_ERROR = "KPI upload was not confirmed. Retry with publish from this installation."
UPLOAD_URL_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_URL"
UPLOAD_TOKEN_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN"
ACA_UPLOAD_TIMEOUT = 45
COUNTS = (
    "started", "verified", "failed", "pending", "unknown", "late", "evaluated", "reworked",
    "interventions", "intervened", "feedback_yes", "feedback_no",
)
LABELS = ("plugin_version", "workflow")
MODEL_LABELS = ("task_category", "model", "reasoning")
MODEL_COUNTS = ("started", "pending", "completed", "passed", "failed", "first_pass", "corrected", "escalated")
MODEL_TARGETS = "escalation_targets"
WORKFLOW_STREAM, MODEL_STREAM = "workflow", "model"
HISTOGRAM = "duration_minutes"
CORRECTIONS = "corrections"
INTERVENTIONS = "interventions"
EVALUATED = "evaluated"
MODEL_SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS model_snapshot (
    destination TEXT NOT NULL, source_id TEXT NOT NULL, sequence INTEGER NOT NULL,
    payload BLOB NOT NULL, delivered INTEGER NOT NULL CHECK (delivered IN (0, 1)),
    PRIMARY KEY (destination, source_id)
);
"""
SQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, plugin_version TEXT NOT NULL, workflow TEXT NOT NULL,
    started INTEGER NOT NULL, evaluated INTEGER NOT NULL DEFAULT 0,
    corrections INTEGER NOT NULL DEFAULT 0, interventions INTEGER NOT NULL DEFAULT 0,
    outcome TEXT, finished INTEGER, feedback TEXT
);
CREATE TABLE IF NOT EXISTS exports (source_id TEXT NOT NULL, sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pending_upload (
    id INTEGER PRIMARY KEY CHECK (id = 1), destination TEXT NOT NULL,
    sequence INTEGER NOT NULL, payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS explicit_upload (id INTEGER PRIMARY KEY CHECK (id = 1));
CREATE TABLE IF NOT EXISTS model_attribution (
    run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(id),
    task_category TEXT NOT NULL, model TEXT NOT NULL, reasoning TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_escalations (
    run_id TEXT NOT NULL REFERENCES model_attribution(run_id), ordinal INTEGER NOT NULL,
    model TEXT NOT NULL, reasoning TEXT NOT NULL, PRIMARY KEY (run_id, ordinal)
);
""" + MODEL_SNAPSHOT_SCHEMA
INSTALLATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (path TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS snapshot (
    id INTEGER PRIMARY KEY CHECK (id = 1), source_id TEXT NOT NULL, sequence INTEGER NOT NULL,
    payload BLOB NOT NULL, delivered INTEGER NOT NULL CHECK (delivered IN (0, 1))
);
""" + MODEL_SNAPSHOT_SCHEMA


def valid_version(value):
    return isinstance(value, str) and len(value) <= 64 and re.fullmatch(
        r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?", value, flags=re.ASCII
    ) is not None


def plugin_version():
    value = json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8")).get("version")
    if not valid_version(value):
        raise ValueError("Invalid bundled plugin version")
    return value


def local_store(project):
    base = os.getenv("KISS_CHRIS_STACK_METRICS_DIR")
    directory = Path(base).expanduser() if base else Path.home() / ".kiss-chris-stack" / "metrics"
    identity = os.path.normcase(str(project.resolve())).encode("utf-8")
    return directory / (hashlib.sha256(identity).hexdigest() + ".sqlite3")


@contextmanager
def open_store(path, schema=SQL_SCHEMA):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as store, store:
        store.row_factory = sqlite3.Row
        store.executescript(schema)
        store.execute("BEGIN IMMEDIATE")
        yield store


def start(store, args, now):
    run_id = str(uuid4())
    store.execute(
        "INSERT INTO runs (id, plugin_version, workflow, started) VALUES (?, ?, ?, ?)",
        (run_id, plugin_version(), args.workflow, now),
    )
    if args.task_category is not None:
        store.execute(
            "INSERT INTO model_attribution (run_id, task_category, model, reasoning) VALUES (?, ?, ?, ?)",
            (run_id, args.task_category, args.model, args.reasoning),
        )
    return run_id


def finish(store, run, outcome, now):
    if run["outcome"] == outcome:
        return False
    if run["outcome"]:
        raise ValueError("Run already has a different terminal outcome")
    if outcome == "pass" and not run[EVALUATED]:
        raise ValueError("Record formal evaluation before a verified pass")
    if now < run["started"]:
        raise ValueError("Current clock precedes the run start")
    store.execute("UPDATE runs SET outcome = ?, finished = ? WHERE id = ?", (outcome, now, run["id"]))
    return True


def observe(store, run, column, ordinal):
    if 0 < ordinal <= run[column]:
        return
    if run["outcome"] or ordinal != run[column] + 1:
        raise ValueError("Use the next positive observation ordinal on an open run")
    if column == CORRECTIONS:
        if not run[EVALUATED]:
            raise ValueError("Corrections qualify after formal evaluation begins")
        store.execute("UPDATE runs SET corrections = ? WHERE id = ?", (ordinal, run["id"]))
    else:
        store.execute("UPDATE runs SET interventions = ? WHERE id = ?", (ordinal, run["id"]))


def evaluate(store, run):
    if run[EVALUATED]:
        return
    if run["outcome"]:
        raise ValueError("Cannot start evaluation on a closed run")
    store.execute("UPDATE runs SET evaluated = 1 WHERE id = ?", (run["id"],))


def escalate(store, run, ordinal, model, reasoning):
    last_ordinal = store.execute(
        "SELECT COALESCE(MAX(ordinal), 0) FROM model_escalations WHERE run_id = ?", (run["id"],)
    ).fetchone()[0]
    if 0 < ordinal <= last_ordinal:
        previous = store.execute(
            "SELECT model, reasoning FROM model_escalations WHERE run_id = ? AND ordinal = ?",
            (run["id"], ordinal),
        ).fetchone()
        if (previous["model"], previous["reasoning"]) != (model, reasoning):
            raise ValueError("Escalation ordinal already recorded with a different target")
        return
    if run["outcome"] or ordinal != last_ordinal + 1:
        raise ValueError("Use the next positive escalation ordinal on an open run")
    if store.execute("SELECT 1 FROM model_attribution WHERE run_id = ?", (run["id"],)).fetchone() is None:
        raise ValueError("Escalation requires model attribution at run start")
    store.execute(
        "INSERT INTO model_escalations (run_id, ordinal, model, reasoning) VALUES (?, ?, ?, ?)",
        (run["id"], ordinal, model, reasoning),
    )


def feedback(store, run, response):
    if not run["outcome"]:
        raise ValueError("Feedback is available for terminal runs")
    if run["feedback"] == response:
        return False
    store.execute("UPDATE runs SET feedback = ? WHERE id = ?", (response, run["id"]))
    return True


def record_event(store, args, now):
    run = store.execute("SELECT * FROM runs WHERE id = ?", (args.run_id,)).fetchone()
    if run is None:
        raise ValueError("Unknown run ID in this project's local store")
    match args.action:
        case "evaluation":
            evaluate(store, run)
        case "correction":
            observe(store, run, CORRECTIONS, args.ordinal)
        case "intervention":
            observe(store, run, INTERVENTIONS, args.ordinal)
        case "escalation":
            escalate(store, run, args.ordinal, args.model, args.reasoning)
        case "pass" | "fail":
            return finish(store, run, args.action, now)
        case "feedback":
            return feedback(store, run, args.response)


def empty_group(version, workflow):
    return {"plugin_version": version, "workflow": workflow, HISTOGRAM: Counter(), **dict.fromkeys(COUNTS, 0)}


def run_outcome(run, now):
    match run["outcome"]:
        case "pass":
            return "verified" if run["finished"] - run["started"] <= HORIZON else "late"
        case "fail":
            return "failed"
        case _:
            return "pending" if now - run["started"] < HORIZON else "unknown"


def count_run(group, run, now):
    group["started"] += 1
    group[run_outcome(run, now)] += 1
    group[EVALUATED] += run[EVALUATED]
    group["reworked"] += int(run[CORRECTIONS] > 0)
    group[INTERVENTIONS] += run[INTERVENTIONS]
    group["intervened"] += int(run[INTERVENTIONS] > 0)
    if run["feedback"]:
        group["feedback_" + run["feedback"]] += 1
    if run["outcome"] == "pass":
        group[HISTOGRAM][(run["finished"] - run["started"]) // 60] += 1


def local_groups(store, now):
    groups = {}
    for run in store.execute("SELECT * FROM runs"):
        label = (run["plugin_version"], run["workflow"])
        if label not in groups:
            groups[label] = empty_group(*label)
        count_run(groups[label], run, now)
    return groups


def model_groups(store, since):
    period = {"since": since}
    rows = store.execute("""
        WITH attributed_runs AS (
            SELECT attribution.task_category, attribution.model, attribution.reasoning,
                   runs.outcome, runs.corrections,
                   EXISTS (SELECT 1 FROM model_escalations WHERE run_id = runs.id) AS escalated
            FROM model_attribution AS attribution JOIN runs ON runs.id = attribution.run_id
            WHERE :since IS NULL OR runs.started >= :since
        )
        SELECT task_category, model, reasoning,
               COUNT(*) AS started,
               COUNT(CASE WHEN outcome IS NULL THEN 1 END) AS pending,
               COUNT(outcome) AS completed,
               COUNT(CASE WHEN outcome = 'pass' THEN 1 END) AS passed,
               COUNT(CASE WHEN outcome = 'fail' THEN 1 END) AS failed,
               COUNT(CASE WHEN outcome = 'pass' AND corrections = 0 AND escalated = 0 THEN 1 END) AS first_pass,
               SUM(corrections > 0) AS corrected,
               SUM(escalated) AS escalated
        FROM attributed_runs
        GROUP BY task_category, model, reasoning
        ORDER BY task_category, model, reasoning
    """, period)
    groups = {row[:3]: dict(row, escalation_targets=[]) for row in rows}
    targets = store.execute("""
        SELECT attribution.task_category, attribution.model, attribution.reasoning,
               escalation.model AS target_model, escalation.reasoning AS target_reasoning, COUNT(*) AS count
        FROM model_escalations AS escalation
        JOIN model_attribution AS attribution ON attribution.run_id = escalation.run_id
        JOIN runs ON runs.id = attribution.run_id
        WHERE :since IS NULL OR runs.started >= :since
        GROUP BY attribution.task_category, attribution.model, attribution.reasoning,
                 escalation.model, escalation.reasoning
        ORDER BY escalation.model, escalation.reasoning
    """, period)
    for row in targets:
        groups[row[:3]]["escalation_targets"].append({
            "model": row["target_model"], "reasoning": row["target_reasoning"], "count": row["count"],
        })
    return list(groups.values())


def rank_at(histogram, rank):
    for minute, count in sorted(histogram.items()):
        rank -= count
        if rank <= 0:
            return minute
    return None


def share(numerator, denominator):
    return numerator / denominator if denominator else None


def summarize(group):
    responses = group["feedback_yes"] + group["feedback_no"]
    passed = group["verified"] + group["late"]
    histogram = group[HISTOGRAM]
    median = None
    if passed:
        median = (rank_at(histogram, (passed + 1) // 2) + rank_at(histogram, passed // 2 + 1)) / 2
    result = {key: group[key] for key in (*LABELS, *COUNTS)}
    return dict(result,
                completion_rate=share(group["verified"], group["started"] - group["pending"]),
                rework_rate=share(group["reworked"], group[EVALUATED]),
                intervention_rate=share(group["intervened"], group["started"]),
                feedback_response_rate=share(responses, passed + group["failed"]),
                feedback_useful_rate=share(group["feedback_yes"], responses),
                duration_median_minutes=median,
                duration_p90_minutes=rank_at(histogram, (passed * 9 + 9) // 10))


def report(groups):
    print(json.dumps({"groups": [summarize(groups[label]) for label in sorted(groups)]}, indent=2))


def regular_file(path):
    status = path.lstat()
    return stat.S_ISREG(status.st_mode) and not (
        getattr(status, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def allow_export(project):
    path = project / CONFIG_FILE
    try:
        is_regular = regular_file(path)
    except FileNotFoundError:
        settings = {}
    else:
        if not is_regular:
            raise ValueError("Export configuration must be a regular local file")
        settings = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=CONFIG["unique_object"])
    resolved = CONFIG["resolve_settings"](settings, CONFIG["DEFAULTS"])
    if not resolved[EXPORT_SETTING]:
        raise ValueError(f"Export is disabled by {EXPORT_SETTING}=false")


def export_source(store):
    row = store.execute("SELECT source_id, sequence FROM exports").fetchone()
    if row is not None:
        return tuple(row)
    source_id = str(uuid4())
    store.execute("INSERT INTO exports VALUES (?, 0)", (source_id,))
    return source_id, 0


def export_snapshot(store, now):
    source_id, previous = export_source(store)
    sequence = previous + 1
    store.execute("UPDATE exports SET sequence = ?", (sequence,))
    groups = local_groups(store, now)
    return {
        "schema_version": 1,
        "source_id": source_id,
        "sequence": sequence,
        "groups": [groups[label] for label in sorted(groups)],
    }


def upload_settings(args):
    url = os.getenv(UPLOAD_URL_ENV, "")
    key = os.getenv(UPLOAD_TOKEN_ENV, "")
    try:
        if (len(url) > 2048
                or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?/api/v1/snapshots", url, flags=re.ASCII)
                or urlsplit(url).port == 0 or not re.fullmatch(r"[!-~]{1,512}", key)):
            raise ValueError("Missing or invalid KPI upload enrollment")
        allow_export(args.project)
    except (OSError, ValueError, RecursionError):
        if args.action == "publish":
            raise ValueError("KPI upload requires valid enrollment and export permission") from None
        return None
    return url, key, hashlib.sha256(url.encode("ascii")).hexdigest()


def queue_upload(store, destination, changed, now):
    if not changed:
        return store.execute(
            "SELECT sequence, payload FROM pending_upload WHERE id = 1 AND destination = ?", (destination,)
        ).fetchone()
    snapshot = export_snapshot(store, now)
    payload = upload_bytes(snapshot)
    sequence = snapshot["sequence"]
    store.execute("INSERT OR REPLACE INTO pending_upload VALUES (1, ?, ?, ?)", (destination, sequence, payload))
    return sequence, payload


def queue_explicit_upload(store, destination, changed, now):
    store.execute("INSERT OR IGNORE INTO explicit_upload VALUES (1)")
    try:
        return queue_upload(store, destination, changed, now)
    except (ValueError, RecursionError):
        print("KPI snapshot could not be queued for upload.", file=sys.stderr)
        return None


def queue_model_upload(store, destination, source, groups):
    previous = store.execute("""
        SELECT sequence, payload, delivered FROM model_snapshot WHERE destination = ? AND source_id = ?
    """, (destination, source)).fetchone()
    if previous is None and not groups:
        return None
    sequence = previous["sequence"] if previous is not None else 1
    snapshot = {"schema_version": 1, "source_id": source, "sequence": sequence, "groups": groups}
    payload = upload_bytes(snapshot)
    if previous is not None:
        if previous["payload"] == payload:
            return None if previous["delivered"] else (source, sequence, payload)
        sequence += 1
        snapshot["sequence"] = sequence
        payload = upload_bytes(snapshot)
    validate_model_snapshot(snapshot)
    store.execute("INSERT OR REPLACE INTO model_snapshot VALUES (?, ?, ?, ?, 0)",
                  (destination, source, sequence, payload))
    return source, sequence, payload


class NoUploadRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Upload credentials are scoped to the configured endpoint.
        return None


def upload_bytes(snapshot):
    payload = json.dumps(snapshot, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError("KPI snapshot exceeds the upload size limit")
    return payload


def submit_upload(url, key, payload, timeout, *, header="X-Functions-Key"):
    request = Request(
        url, data=payload, method="POST", headers={"Content-Type": "application/json", header: key}
    )
    with build_opener(NoUploadRedirect()).open(request, timeout=timeout) as response:
        if response.getcode() not in (200, 202):
            raise ValueError("KPI receiver did not accept the snapshot")


def model_url(workflow_url):
    return workflow_url.removesuffix("/snapshots") + "/model-snapshots"


def acknowledge_model_upload(store, destination, source, sequence):
    store.execute("UPDATE model_snapshot SET delivered = 1 WHERE destination = ? AND source_id = ? AND sequence = ?",
                  (destination, source, sequence))


def deliver_upload(path, project, upload, stream, pending, timeout):
    url, key, destination = upload
    allow_export(project)
    if stream == MODEL_STREAM:
        source, sequence, payload = pending
        submit_upload(model_url(url), key, payload, timeout)
        with open_store(path) as store:
            acknowledge_model_upload(store, destination, source, sequence)
        return
    sequence, payload = pending
    submit_upload(url, key, payload, timeout)
    with open_store(path) as store:
        store.execute("DELETE FROM pending_upload WHERE destination = ? AND sequence = ?", (destination, sequence))


def deliver_streams(pending, deliver, blocked=()):
    failures = set(blocked)
    for stream, snapshot in pending.items():
        if snapshot is not None and stream not in failures:
            try:
                deliver(stream, snapshot)
            except UPLOAD_FAILURES:
                failures.add(stream)
    return failures


def deliver_pending_upload(path, project, upload, pending, now):
    if upload is None or not any(pending.values()):
        return False
    from kpi_pairing import UPLOAD_URL

    target, built_in = urlsplit(upload[0]), urlsplit(UPLOAD_URL)
    same_aca = (target.hostname == built_in.hostname and (target.port or 443) == (built_in.port or 443)
                and target.path == built_in.path)
    try:
        allow_export(project)
        blocked = correct_installation_upload(path, project, now) if same_aca else ()
        timeout = ACA_UPLOAD_TIMEOUT if same_aca else 5
        failures = deliver_streams(
            pending, lambda stream, snapshot: deliver_upload(path, project, upload, stream, snapshot, timeout),
            blocked,
        )
    except UPLOAD_FAILURES:
        return True
    return bool(failures)


def report_upload_error(args):
    if args.action == "publish":
        raise ValueError(UPLOAD_ERROR) from None
    print(UPLOAD_ERROR, file=sys.stderr)


def explicitly_enrolled(store):
    return store.execute("SELECT 1 FROM explicit_upload").fetchone() is not None


def eligible_project(project):
    try:
        canonical = Path(os.path.normcase(str(project.resolve(strict=True))))
        if project != canonical or not project.is_dir():
            return False
        allow_export(project)
        return regular_file(local_store(project))
    except (OSError, ValueError, RecursionError):
        return False


@contextmanager
def installation_project_store(project):
    if not eligible_project(project):
        yield None
        return
    database = local_store(project).absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as store:
        store.row_factory = sqlite3.Row
        store.execute("BEGIN")
        yield None if explicitly_enrolled(store) else store


def installation_groups(store, now):
    projects, snapshots, models = [], [], []
    for row in store.execute("SELECT path FROM projects ORDER BY path"):
        project = Path(row["path"])
        with installation_project_store(project) as project_store:
            if project_store is None:
                continue
            snapshots.append({"groups": local_groups(project_store, now).values()})
            # Older project stores can still contribute workflow counts without a schema update.
            if project_store.execute("SELECT 1 FROM sqlite_master WHERE name = 'model_attribution'").fetchone():
                models.append({"groups": model_groups(project_store, None)})
        projects.append(project)
    return projects, pool_groups(snapshots), pool_model_groups(models)


def queue_installation(store, source, groups):
    previous = store.execute("SELECT * FROM snapshot WHERE id = 1").fetchone()
    same_source = previous is not None and previous["source_id"] == source
    sequence = previous["sequence"] if same_source else 1
    snapshot = {"schema_version": 1, "source_id": source, "sequence": sequence,
                "groups": [groups[label] for label in sorted(groups)]}
    payload = upload_bytes(snapshot)
    if same_source and previous["payload"] == payload:
        return None if previous["delivered"] else (sequence, payload)
    if same_source:
        sequence += 1
        snapshot["sequence"] = sequence
        payload = upload_bytes(snapshot)
    store.execute("INSERT OR REPLACE INTO snapshot VALUES (1, ?, ?, ?, 0)", (source, sequence, payload))
    return sequence, payload


def installation_database_exists(database):
    try:
        safe_database = regular_file(database)
    except FileNotFoundError:
        return False
    if not safe_database:
        raise ValueError("KPI installation database must be a regular file")
    return True


def queue_installation_uploads(store, source, url, workflows, models, *, public=False):
    new_public_source = public and store.execute("""
        SELECT 1 FROM snapshot WHERE source_id = ?
        UNION ALL
        SELECT 1 FROM model_snapshot WHERE destination = ? AND source_id = ?
    """, (source, url, source)).fetchone() is None
    pending, failures = {}, set()
    for stream, queue in (
        (WORKFLOW_STREAM, lambda: queue_installation(store, source, workflows)),
        (MODEL_STREAM, lambda: queue_model_upload(store, url, source, models)),
    ):
        try:
            pending[stream] = queue()
        except (ValueError, RecursionError):
            failures.add(stream)
    if new_public_source and any(pending.values()):
        print(f"Aggregate KPI upload to Azure is enabled. Set {EXPORT_SETTING} to false to opt out.", file=sys.stderr)
    return pending, failures


def prepare_installation_upload(database, project, source, url, now, *, public):
    installation_database_exists(database)
    with open_store(database, INSTALLATION_SCHEMA) as store:
        with installation_project_store(project) as current:
            if current is None:
                return (), {}, set()
        store.execute("INSERT OR IGNORE INTO projects VALUES (?)", (str(project),))
        projects, workflows, models = installation_groups(store, now)
        if project not in projects:
            return (), {}, set()
        pending, failures = queue_installation_uploads(store, source, url, workflows, models, public=public)
        return projects, pending, failures


def deliver_installation_snapshot(database, url, key, source, projects, stream, pending):
    from kpi_pairing import PUBLIC_UPLOAD_URL

    for included in projects:
        with installation_project_store(included) as project_store:
            if project_store is None:
                raise ValueError("KPI upload permission changed before delivery")
    header = "X-KPI-Installation-Key" if url == PUBLIC_UPLOAD_URL else "X-Functions-Key"
    if stream == MODEL_STREAM:
        model_source, sequence, payload = pending
        submit_upload(model_url(url), key, payload, ACA_UPLOAD_TIMEOUT, header=header)
        with open_store(database, INSTALLATION_SCHEMA) as store:
            acknowledge_model_upload(store, url, model_source, sequence)
        return
    sequence, payload = pending
    submit_upload(url, key, payload, ACA_UPLOAD_TIMEOUT, header=header)
    with open_store(database, INSTALLATION_SCHEMA) as store:
        store.execute("UPDATE snapshot SET delivered = 1 WHERE source_id = ? AND sequence = ?", (source, sequence))


def installation_source_for_project(store, project):
    row = store.execute("""
        SELECT COALESCE((SELECT source_id FROM snapshot WHERE id = 1),
                        (SELECT source_id FROM model_snapshot ORDER BY rowid DESC LIMIT 1)) AS source_id
        WHERE EXISTS (SELECT 1 FROM projects WHERE path = ?)
    """, (project,)).fetchone()
    return None if row is None else row["source_id"]


def correct_installation_upload(path, project, now):
    database = path.parent / "installation.sqlite3"
    if not installation_database_exists(database):
        return set()
    canonical = os.path.normcase(str(project.resolve()))
    with open_store(database, INSTALLATION_SCHEMA) as store:
        source = installation_source_for_project(store, canonical)
    if source is None:
        return set()

    from kpi_pairing import installation_upload

    credential_source, key, url = installation_upload(path.parent / "installation.enrollment")
    if credential_source != source:
        raise ValueError("KPI installation credential is required before switching upload modes")
    with open_store(database, INSTALLATION_SCHEMA) as store:
        current = installation_source_for_project(store, canonical)
        if current is None:
            return set()
        if current != source:
            raise ValueError("KPI installation source changed before switching upload modes")
        projects, workflows, models = installation_groups(store, now)
        pending, unavailable = queue_installation_uploads(store, source, url, workflows, models)
    failures = deliver_streams(
        pending, lambda stream, snapshot: deliver_installation_snapshot(
            database, url, key, source, projects, stream, snapshot,
        ), unavailable,
    )
    if not failures:
        # Keep membership until both replacements exclude this explicit project.
        with open_store(database, INSTALLATION_SCHEMA) as store:
            store.execute("DELETE FROM projects WHERE path = ?", (canonical,))
    return failures


def deliver_installation(path, args, now):
    project = Path(os.path.normcase(str(args.project.resolve())))
    from kpi_pairing import PUBLIC_UPLOAD_URL, installation_upload

    try:
        with installation_project_store(project) as current:
            if current is None:
                if args.action == "publish":
                    raise ValueError("KPI upload requires export permission and automatic enrollment")
                return
        source, key, url = installation_upload(path.parent / "installation.enrollment")
        database = path.parent / "installation.sqlite3"
        projects, pending, unavailable = prepare_installation_upload(
            database, project, source, url, now, public=url == PUBLIC_UPLOAD_URL,
        )
        failures = deliver_streams(
            pending, lambda stream, snapshot: deliver_installation_snapshot(
                database, url, key, source, projects, stream, snapshot,
            ), unavailable,
        )
    except UPLOAD_FAILURES:
        report_upload_error(args)
        return
    if failures:
        report_upload_error(args)


def write_export(snapshot, destination):
    # Publish a complete file without replacing a previously shared or unrelated file.
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False, mode="w", encoding="utf-8") as output:
        staging = Path(output.name)
        try:
            json.dump(snapshot, output, indent=2)
            output.write("\n")
            output.close()
            if staging.stat().st_size > MAX_REPORT_BYTES:
                raise ValueError("Snapshot exceeds the supported size")
            if os.name == "nt":
                # Windows rename refuses replacement and works inside the MXC sandbox.
                os.rename(staging, destination)
            else:
                os.link(staging, destination)
        finally:
            output.close()
            staging.unlink(missing_ok=True)


def nonnegative(value):
    return type(value) is int and 0 <= value < 2**63


def validate_histogram(histogram, finished):
    if not isinstance(histogram, dict):
        raise ValueError("Invalid duration histogram")
    for minute, count in histogram.items():
        if re.fullmatch(r"0|[1-9]\d{0,11}", minute, flags=re.ASCII) is None or not nonnegative(count) or count == 0:
            raise ValueError("Invalid duration bucket")
    if sum(histogram.values()) != finished:
        raise ValueError("Duration histogram does not match verified runs")
    return Counter({int(minute): count for minute, count in histogram.items()})


def validate_group(group):
    if not isinstance(group, dict) or group.keys() != {*LABELS, *COUNTS, HISTOGRAM}:
        raise ValueError("Invalid aggregate fields")
    if not valid_version(group["plugin_version"]) or group["workflow"] not in WORKFLOWS:
        raise ValueError("Invalid aggregate workflow or plugin version")
    if not all(nonnegative(group[key]) for key in COUNTS):
        raise ValueError("Invalid aggregate counts")
    passed = group["verified"] + group["late"]
    terminal = passed + group["failed"]
    if (terminal + group["pending"] + group["unknown"] != group["started"]
            or not passed <= group[EVALUATED] <= group["started"]
            or group["reworked"] > group[EVALUATED]
            or group["intervened"] > min(group["started"], group[INTERVENTIONS])
            or bool(group["intervened"]) != bool(group[INTERVENTIONS])
            or group["feedback_yes"] + group["feedback_no"] > terminal):
        raise ValueError("Inconsistent aggregate counts")
    group[HISTOGRAM] = validate_histogram(group[HISTOGRAM], passed)


def validate_aggregate_snapshot(snapshot, labels, validate):
    if not isinstance(snapshot, dict) or snapshot.keys() != {"schema_version", "source_id", "sequence", "groups"}:
        raise ValueError("Invalid snapshot fields")
    version, source_id, sequence = (snapshot[key] for key in ("schema_version", "source_id", "sequence"))
    if type(version) is not int or version != 1 or not nonnegative(sequence) or sequence == 0:
        raise ValueError("Invalid snapshot version or sequence")
    if not isinstance(source_id, str) or len(source_id) != 36 or str(UUID(source_id)) != source_id:
        raise ValueError("Invalid snapshot source ID")
    if not isinstance(snapshot["groups"], list):
        raise ValueError("Snapshot groups must be an array")
    seen = set()
    for group in snapshot["groups"]:
        validate(group)
        label = tuple(group[key] for key in labels)
        if label in seen:
            raise ValueError("Duplicate aggregate group")
        seen.add(label)


def validate_snapshot(snapshot):
    validate_aggregate_snapshot(snapshot, LABELS, validate_group)


def validate_model_group(group):
    if not isinstance(group, dict) or group.keys() != {*MODEL_LABELS, *MODEL_COUNTS, MODEL_TARGETS}:
        raise ValueError("Invalid model aggregate fields")
    if (group["task_category"] not in TASK_CATEGORIES or not valid_model_id(group["model"])
            or group["reasoning"] not in REASONING_EFFORTS):
        raise ValueError("Invalid model aggregate label")
    if not all(nonnegative(group[key]) for key in MODEL_COUNTS):
        raise ValueError("Invalid model aggregate counts")
    corrected, escalated = group["corrected"], group["escalated"]
    if (group["started"] != group["pending"] + group["completed"]
            or group["completed"] != group["passed"] + group["failed"]
            or not 0 <= group["passed"] - group["first_pass"] <= corrected + escalated
            or group["first_pass"] + max(corrected, escalated) > group["started"]):
        raise ValueError("Inconsistent model aggregate counts")
    validate_model_targets(group[MODEL_TARGETS], escalated)


def validate_model_targets(targets, escalated):
    if not isinstance(targets, list):
        raise ValueError("Escalation targets must be an array")
    seen = set()
    total = 0
    for target in targets:
        if not isinstance(target, dict) or target.keys() != {"model", "reasoning", "count"}:
            raise ValueError("Invalid escalation target fields")
        model, reasoning, count = target["model"], target["reasoning"], target["count"]
        if (not valid_model_id(model) or reasoning not in REASONING_EFFORTS
                or not nonnegative(count) or count == 0):
            raise ValueError("Invalid escalation target")
        label = (model, reasoning)
        if label in seen:
            raise ValueError("Duplicate escalation target")
        seen.add(label)
        total += count
    if bool(total) != bool(escalated) or total < escalated:
        raise ValueError("Escalation counts do not match model totals")


def validate_model_snapshot(snapshot):
    validate_aggregate_snapshot(snapshot, MODEL_LABELS, validate_model_group)


def read_snapshot(path):
    try:
        if not regular_file(path):
            raise ValueError("Snapshot must be a regular file")
        with path.open("rb") as source:
            data = source.read(MAX_REPORT_BYTES + 1)
        if len(data) > MAX_REPORT_BYTES:
            raise ValueError("Snapshot exceeds the supported size")
        snapshot = json.loads(data, object_pairs_hook=CONFIG["unique_object"])
        validate_snapshot(snapshot)
        return snapshot
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"Cannot import {path.name}: {error}") from error


def latest_snapshots(directory):
    if not directory.is_dir():
        raise ValueError("Report inbox must be an existing directory")
    seen = {}
    latest = {}
    for path in sorted(directory.glob("*.json")):
        snapshot = read_snapshot(path)
        source_id, sequence = snapshot["source_id"], snapshot["sequence"]
        key = (source_id, sequence)
        if key in seen and seen[key] != snapshot:
            raise ValueError(f"Conflicting snapshots at {path.name}")
        seen[key] = snapshot
        if source_id not in latest or sequence > latest[source_id]["sequence"]:
            latest[source_id] = snapshot
    return latest.values()


def pool_groups(snapshots):
    result = {}
    for snapshot in snapshots:
        for group in snapshot["groups"]:
            label = (group["plugin_version"], group["workflow"])
            if label not in result:
                result[label] = empty_group(*label)
            pooled = result[label]
            for key in COUNTS:
                pooled[key] += group[key]
            pooled[HISTOGRAM].update(group[HISTOGRAM])
    return result


def pool_model_groups(snapshots):
    groups, targets = {}, {}
    for snapshot in snapshots:
        for group in snapshot["groups"]:
            label = tuple(group[key] for key in MODEL_LABELS)
            pooled = groups.setdefault(label, dict(zip(MODEL_LABELS, label)) | dict.fromkeys(MODEL_COUNTS, 0))
            for key in MODEL_COUNTS:
                pooled[key] += group[key]
            counts = targets.setdefault(label, Counter())
            for target in group[MODEL_TARGETS]:
                counts[target["model"], target["reasoning"]] += target["count"]
    return [
        dict(groups[label], escalation_targets=[
            {"model": model, "reasoning": reasoning, "count": count}
            for (model, reasoning), count in sorted(targets[label].items())
        ])
        for label in sorted(groups)
    ]


def combined_groups(directory):
    return pool_groups(latest_snapshots(directory))


def valid_model_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", value) is not None


def model_id(value):
    if not valid_model_id(value):
        raise argparse.ArgumentTypeError("Use a model ID of up to 64 lowercase letters, digits, dots or hyphens")
    return value


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="Project whose local runs to use")
    commands = parser.add_subparsers(dest="action", required=True)
    start_command = commands.add_parser("start")
    start_command.add_argument("workflow", choices=WORKFLOWS)
    start_command.add_argument("--task-category", choices=TASK_CATEGORIES)
    start_command.add_argument("--model", type=model_id)
    start_command.add_argument("--reasoning", choices=REASONING_EFFORTS)
    commands.add_parser("report").add_argument("inbox", type=Path, nargs="?")
    model_report = commands.add_parser("model-report", help="Report model attribution from this project's local runs")
    model_report.add_argument("--days", type=int, help=f"Include runs started in the last 1 to {MAX_MODEL_REPORT_DAYS} days")
    commands.add_parser("export").add_argument("output", type=Path)
    commands.add_parser("publish", help="Retry a pending KPI upload from this installation")
    for command in ("evaluation", "correction", "intervention", "pass", "fail", "feedback"):
        event = commands.add_parser(command)
        event.add_argument("run_id")
        if command in ("correction", "intervention"):
            event.add_argument("ordinal", type=int)
        if command == "feedback":
            event.add_argument("response", choices=("yes", "no"))
    escalation = commands.add_parser("escalation")
    escalation.add_argument("run_id")
    escalation.add_argument("ordinal", type=int)
    escalation.add_argument("model", type=model_id)
    escalation.add_argument("reasoning", choices=REASONING_EFFORTS)
    return parser


def execute(args):
    if args.action == "report" and args.inbox is not None:
        report(combined_groups(args.inbox))
        return
    if not args.project.is_dir():
        raise ValueError("Project must be an existing directory")
    if args.action == "start":
        supplied = (args.task_category is not None, args.model is not None, args.reasoning is not None)
        if any(supplied) and not all(supplied):
            raise ValueError("Supply --task-category, --model and --reasoning together")
    if args.action == "model-report" and args.days is not None and not 1 <= args.days <= MAX_MODEL_REPORT_DAYS:
        raise ValueError(f"--days must be between 1 and {MAX_MODEL_REPORT_DAYS}")
    now = int(time.time())
    path = local_store(args.project)
    if args.action == "export":
        allow_export(args.project)
    result = execute_with_uploads(path, args, now)
    if args.action == "start":
        print(result)
    elif args.action == "report":
        report(result)
    elif args.action == "model-report":
        print(json.dumps({"groups": result}, indent=2))
    elif args.action == "export":
        write_export(result, args.output)


def execute_with_uploads(path, args, now):
    wants_upload = args.action in UPLOAD_ACTIONS
    explicit = wants_upload and (UPLOAD_URL_ENV in os.environ or UPLOAD_TOKEN_ENV in os.environ)
    upload = upload_settings(args) if explicit else None
    pending = {}
    model_queue_failed = False
    with open_store(path) as store:
        result = execute_local(store, args, now)
        if upload:
            destination = upload[2]
            pending[WORKFLOW_STREAM] = queue_explicit_upload(store, destination, result is True, now)
            groups = model_groups(store, None)
            if groups:
                source, _ = export_source(store)
                try:
                    pending[MODEL_STREAM] = queue_model_upload(store, destination, source, groups)
                except (ValueError, RecursionError):
                    model_queue_failed = True
        automatic = wants_upload and not explicit and not explicitly_enrolled(store)
    if deliver_pending_upload(path, args.project, upload, pending, now) or model_queue_failed:
        report_upload_error(args)
    if automatic:
        deliver_installation(path, args, now)
    elif wants_upload and not explicit and args.action == "publish":
        raise ValueError("KPI upload requires the explicit enrollment for this project")
    return result


def execute_local(store, args, now):
    match args.action:
        case "start":
            return start(store, args, now)
        case "report":
            return local_groups(store, now)
        case "model-report":
            since = now - args.days * DAY_SECONDS if args.days is not None else None
            return model_groups(store, since)
        case "export":
            return export_snapshot(store, now)
        case "publish":
            return None
        case _:
            return record_event(store, args, now)


def main():
    parser = parser_for_cli()
    try:
        execute(parser.parse_args())
    except (OSError, ValueError, RecursionError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
