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
HORIZON = 7 * 24 * 60 * 60
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 256 * 1024
UPLOAD_ACTIONS = ("pass", "fail", "feedback", "publish")
UPLOAD_ERROR = "KPI upload was not confirmed. Retry with publish from this installation."
UPLOAD_URL_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_URL"
UPLOAD_TOKEN_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN"
ACA_UPLOAD_TIMEOUT = 45
COUNTS = (
    "started", "verified", "failed", "pending", "unknown", "late", "evaluated", "reworked",
    "interventions", "intervened", "feedback_yes", "feedback_no",
)
LABELS = ("plugin_version", "workflow")
HISTOGRAM = "duration_minutes"
CORRECTIONS = "corrections"
INTERVENTIONS = "interventions"
EVALUATED = "evaluated"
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
"""
INSTALLATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (path TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS snapshot (
    id INTEGER PRIMARY KEY CHECK (id = 1), source_id TEXT NOT NULL, sequence INTEGER NOT NULL,
    payload BLOB NOT NULL, delivered INTEGER NOT NULL CHECK (delivered IN (0, 1))
);
"""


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


def start(store, workflow, now):
    run_id = str(uuid4())
    store.execute(
        "INSERT INTO runs (id, plugin_version, workflow, started) VALUES (?, ?, ?, ?)",
        (run_id, plugin_version(), workflow, now),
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


def export_snapshot(store, now):
    row = store.execute("SELECT source_id, sequence FROM exports").fetchone()
    if row is None:
        source_id, sequence = str(uuid4()), 1
        store.execute("INSERT INTO exports VALUES (?, ?)", (source_id, sequence))
    else:
        source_id, sequence = row["source_id"], row["sequence"] + 1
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


def deliver_upload(path, project, upload, pending, now):
    url, key, destination = upload
    sequence, payload = pending
    allow_export(project)
    from kpi_pairing import UPLOAD_URL

    target, built_in = urlsplit(url), urlsplit(UPLOAD_URL)
    same_aca = (target.hostname == built_in.hostname and (target.port or 443) == (built_in.port or 443)
                and target.path == built_in.path)
    if same_aca:
        correct_installation_upload(path, project, now)
        allow_export(project)
    submit_upload(url, key, payload, ACA_UPLOAD_TIMEOUT if same_aca else 5)
    with open_store(path) as store:
        store.execute("DELETE FROM pending_upload WHERE destination = ? AND sequence = ?", (destination, sequence))


def deliver_pending_upload(path, args, upload, pending, now):
    if pending is None:
        return
    try:
        deliver_upload(path, args.project, upload, pending, now)
    except (OSError, HTTPException, ValueError, RecursionError, sqlite3.Error):
        report_upload_error(args)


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
        yield None if explicitly_enrolled(store) else store


def installation_groups(store, now):
    projects, snapshots = [], []
    for row in store.execute("SELECT path FROM projects ORDER BY path"):
        project = Path(row["path"])
        with installation_project_store(project) as project_store:
            if project_store is None:
                continue
            snapshots.append({"groups": local_groups(project_store, now).values()})
        projects.append(project)
    return projects, pool_groups(snapshots)


def queue_installation(store, source, groups, *, public=False):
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
    if public and not same_source:
        print(f"Aggregate KPI upload to Azure is enabled. Set {EXPORT_SETTING} to false to opt out.", file=sys.stderr)
    return sequence, payload


def installation_database_exists(database):
    try:
        safe_database = regular_file(database)
    except FileNotFoundError:
        return False
    if not safe_database:
        raise ValueError("KPI installation database must be a regular file")
    return True


def prepare_installation_upload(database, project, source, now, *, public):
    installation_database_exists(database)
    with open_store(database, INSTALLATION_SCHEMA) as store:
        with installation_project_store(project) as current:
            if current is None:
                return (), None
        store.execute("INSERT OR IGNORE INTO projects VALUES (?)", (str(project),))
        projects, groups = installation_groups(store, now)
        pending = queue_installation(store, source, groups, public=public) if project in projects else None
        return projects, pending


def deliver_installation_snapshot(database, url, key, source, projects, pending):
    from kpi_pairing import PUBLIC_UPLOAD_URL

    if pending is None:
        return
    sequence, payload = pending
    for included in projects:
        with installation_project_store(included) as project_store:
            if project_store is None:
                raise ValueError("KPI upload permission changed before delivery")
    header = "X-KPI-Installation-Key" if url == PUBLIC_UPLOAD_URL else "X-Functions-Key"
    submit_upload(url, key, payload, ACA_UPLOAD_TIMEOUT, header=header)
    with open_store(database, INSTALLATION_SCHEMA) as store:
        store.execute("UPDATE snapshot SET delivered = 1 WHERE source_id = ? AND sequence = ?", (source, sequence))


def installation_source_for_project(store, project):
    row = store.execute(
        "SELECT source_id FROM snapshot WHERE id = 1 AND EXISTS (SELECT 1 FROM projects WHERE path = ?)",
        (project,),
    ).fetchone()
    return None if row is None else row["source_id"]


def correct_installation_upload(path, project, now):
    database = path.parent / "installation.sqlite3"
    if not installation_database_exists(database):
        return
    canonical = os.path.normcase(str(project.resolve()))
    with open_store(database, INSTALLATION_SCHEMA) as store:
        source = installation_source_for_project(store, canonical)
    if source is None:
        return

    from kpi_pairing import installation_upload

    credential_source, key, url = installation_upload(path.parent / "installation.enrollment")
    if credential_source != source:
        raise ValueError("KPI installation credential is required before switching upload modes")
    with open_store(database, INSTALLATION_SCHEMA) as store:
        current = installation_source_for_project(store, canonical)
        if current is None:
            return
        if current != source:
            raise ValueError("KPI installation source changed before switching upload modes")
        projects, groups = installation_groups(store, now)
        pending = queue_installation(store, source, groups)
    deliver_installation_snapshot(database, url, key, source, projects, pending)
    # Keep membership until a confirmed replacement excludes this explicit project.
    with open_store(database, INSTALLATION_SCHEMA) as store:
        store.execute("DELETE FROM projects WHERE path = ?", (canonical,))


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
        projects, pending = prepare_installation_upload(database, project, source, now, public=url == PUBLIC_UPLOAD_URL)
        deliver_installation_snapshot(database, url, key, source, projects, pending)
    except (OSError, HTTPException, ValueError, RecursionError, sqlite3.Error):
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


def validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or snapshot.keys() != {"schema_version", "source_id", "sequence", "groups"}:
        raise ValueError("Invalid snapshot fields")
    version, source_id, sequence = (snapshot[key] for key in ("schema_version", "source_id", "sequence"))
    if type(version) is not int or version != 1 or not nonnegative(sequence) or sequence == 0:
        raise ValueError("Invalid snapshot version or sequence")
    if not isinstance(source_id, str) or len(source_id) != 36 or str(UUID(source_id)) != source_id:
        raise ValueError("Invalid snapshot source ID")
    if not isinstance(snapshot["groups"], list):
        raise ValueError("Snapshot groups must be an array")
    labels = set()
    for group in snapshot["groups"]:
        validate_group(group)
        label = (group["plugin_version"], group["workflow"])
        if label in labels:
            raise ValueError("Duplicate aggregate group")
        labels.add(label)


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


def combined_groups(directory):
    return pool_groups(latest_snapshots(directory))


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="Project whose local runs to use")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("start").add_argument("workflow", choices=WORKFLOWS)
    commands.add_parser("report").add_argument("inbox", type=Path, nargs="?")
    commands.add_parser("export").add_argument("output", type=Path)
    commands.add_parser("publish", help="Retry a pending KPI upload from this installation")
    for command in ("evaluation", "correction", "intervention", "pass", "fail", "feedback"):
        event = commands.add_parser(command)
        event.add_argument("run_id")
        if command in ("correction", "intervention"):
            event.add_argument("ordinal", type=int)
        if command == "feedback":
            event.add_argument("response", choices=("yes", "no"))
    return parser


def execute(args):
    if args.action == "report" and args.inbox is not None:
        report(combined_groups(args.inbox))
        return
    if not args.project.is_dir():
        raise ValueError("Project must be an existing directory")
    now = int(time.time())
    path = local_store(args.project)
    if args.action == "export":
        allow_export(args.project)
    wants_upload = args.action in UPLOAD_ACTIONS
    explicit = wants_upload and (UPLOAD_URL_ENV in os.environ or UPLOAD_TOKEN_ENV in os.environ)
    upload = upload_settings(args) if explicit else None
    with open_store(path) as store:
        result = execute_local(store, args, now)
        pending = queue_explicit_upload(store, upload[2], result is True, now) if upload else None
        automatic = wants_upload and not explicit and not explicitly_enrolled(store)
    deliver_pending_upload(path, args, upload, pending, now)
    if automatic:
        deliver_installation(path, args, now)
    elif wants_upload and not explicit and args.action == "publish":
        raise ValueError("KPI upload requires the explicit enrollment for this project")
    if args.action == "start":
        print(result)
    elif args.action == "report":
        report(result)
    elif args.action == "export":
        write_export(result, args.output)


def execute_local(store, args, now):
    match args.action:
        case "start":
            return start(store, args.workflow, now)
        case "report":
            return local_groups(store, now)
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
