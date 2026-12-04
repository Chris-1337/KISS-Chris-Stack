"""Exercise automatic installation delivery through the KPI command entry point."""

import hashlib
import importlib.util
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import runpy
import sys
from threading import Barrier, Lock
from types import ModuleType, SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector
from uuid import UUID

import pytest


CLI = Path(__file__).resolve().parents[1] / "scripts/kpi.py"
ORIGIN = "https://ca-swf-kpi-marv1n.ashyocean-bb2caf77.germanywestcentral.azurecontainerapps.io"
UPLOAD_URL = ORIGIN + "/api/v1/snapshots"
PUBLIC_UPLOAD_URL = ORIGIN + "/api/v1/public/snapshots"
MODEL_UPLOAD_URL = ORIGIN + "/api/v1/model-snapshots"
PUBLIC_MODEL_UPLOAD_URL = ORIGIN + "/api/v1/public/model-snapshots"
LEGACY_URL = "https://legacy.example.invalid/api/v1/snapshots"
URL_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_URL"
TOKEN_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN"
INSTALLATION = "c1f1f88b-9759-4edd-bd11-cb83b763eacb"
APPROVED_KEY = "u" * 43
EXPLICIT_KEY = "e" * 43


class Accepted(io.BytesIO):
    def getcode(self):
        return 202


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    projects = tuple(tmp_path / name for name in ("workspace-alpha", "workspace-beta"))
    for project in projects:
        project.mkdir()
    metrics = tmp_path / "private-metrics"
    monkeypatch.setenv("KISS_CHRIS_STACK_METRICS_DIR", str(metrics))
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    state = SimpleNamespace(calls=[], sent=[], attempted=[], timeouts=[], offline=False,
                            correction_limited=False)
    request_lock = Lock()

    def pair(state_path):
        assert Path(state_path).resolve().is_relative_to(metrics.resolve())
        state.calls.append(state_path)
        return INSTALLATION, APPROVED_KEY

    pairing = ModuleType("kpi_pairing")
    pairing.INTAKE_ORIGIN = ORIGIN
    pairing.CLAIM_URL = ORIGIN + "/api/v1/enrollment/claim"
    pairing.UPLOAD_URL = UPLOAD_URL
    pairing.PUBLIC_UPLOAD_URL = PUBLIC_UPLOAD_URL
    pairing.current_or_claim = pair
    pairing.installation_upload = lambda path: (*pair(path), UPLOAD_URL)
    monkeypatch.setitem(sys.modules, "kpi_pairing", pairing)

    def observe(_, request, timeout):
        assert request.get_method() == "POST"
        headers = {name.lower(): value for name, value in request.header_items()}
        assert headers["content-type"] == "application/json"
        assert 0 < timeout <= 45
        public = "/public/" in request.full_url
        header = "x-kpi-installation-key" if public else "x-functions-key"
        assert ("x-functions-key" if public else "x-kpi-installation-key") not in headers
        if public:
            assert (metrics / "installation.enrollment").is_file(), "The key must survive retry before transmission"
        with request_lock:
            state.attempted.append(request.full_url)
            state.sent.append((request.full_url, headers[header], request.data))
            state.timeouts.append(timeout)
        if state.offline:
            raise URLError(f"Transport exception with fixture token {headers[header]}")
        if state.correction_limited and headers[header] == APPROVED_KEY:
            raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
        return Accepted(b"")

    monkeypatch.setattr(OpenerDirector, "open", observe)
    commands = runpy.run_path(str(CLI))
    parser = commands["parser_for_cli"]()

    def execute(project, *args):
        commands["execute"](parser.parse_args(["--project", str(project), *args]))

    def invoke(project, *args):
        execute(project, *args)
        captured = capsys.readouterr()
        assert APPROVED_KEY not in captured.out + captured.err
        assert EXPLICIT_KEY not in captured.out + captured.err
        return captured

    return projects, metrics, state, invoke, execute


@pytest.fixture
def public_cli(cli, monkeypatch):
    specification = importlib.util.spec_from_file_location("kpi_pairing", CLI.with_name("kpi_pairing.py"))
    pairing = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(pairing)
    monkeypatch.setitem(sys.modules, "kpi_pairing", pairing)
    return (*cli, pairing)


def start_evaluated(invoke, project):
    run_id = invoke(project, "start", "direct").out.strip()
    invoke(project, "evaluation", run_id)
    return run_id


def snapshots(state):
    assert state.sent, "No snapshots were delivered through the CLI"
    assert {(url, key) for url, key, _ in state.sent} == {(UPLOAD_URL, APPROVED_KEY)}
    return [json.loads(payload) for _, _, payload in state.sent]


def test_approved_installation_pools_projects_and_keeps_local_exports(cli, tmp_path):
    (first, second), metrics, state, invoke, _ = cli
    first_run = start_evaluated(invoke, first)
    invoke(first, "pass", first_run)
    second_run = start_evaluated(invoke, second)
    invoke(second, "fail", second_run)
    invoke(first, "feedback", first_run, "yes")

    sent = snapshots(state)
    assert len(sent) == 3
    assert {snapshot["source_id"] for snapshot in sent} == {INSTALLATION}
    sequences = [snapshot["sequence"] for snapshot in sent]
    assert sequences == sorted(set(sequences))
    assert (sent[0]["groups"][0]["verified"], sent[0]["groups"][0]["failed"]) == (1, 0)
    assert (sent[1]["groups"][0]["verified"], sent[1]["groups"][0]["failed"]) == (1, 1)
    assert sent[2]["groups"][0]["feedback_yes"] == 1
    for _, _, payload in state.sent:
        for value in (first.name, second.name, first_run, second_run, APPROVED_KEY):
            assert value.encode() not in payload

    first_export = tmp_path / "first.json"
    second_export = tmp_path / "second.json"
    invoke(first, "export", str(first_export))
    invoke(second, "export", str(second_export))
    exports = [json.loads(path.read_bytes()) for path in (first_export, second_export)]
    assert len({INSTALLATION, *(snapshot["source_id"] for snapshot in exports)}) == 3
    first_group = json.loads(invoke(first, "report").out)["groups"][0]
    second_group = json.loads(invoke(second, "report").out)["groups"][0]
    assert (first_group["verified"], first_group["failed"]) == (1, 0)
    assert (second_group["verified"], second_group["failed"]) == (0, 1)
    assert all(APPROVED_KEY.encode() not in path.read_bytes() for path in metrics.rglob("*.sqlite3"))


def test_first_completion_uploads_without_pairing_and_keeps_one_protected_identity(public_cli):
    (project, second), metrics, state, invoke, _, _ = public_cli
    run_id = start_evaluated(invoke, project)
    assert not state.sent and not (metrics / "installation.enrollment").exists()

    completion = invoke(project, "pass", run_id)
    assert state.sent, "The first terminal event did not upload automatically"
    (url, key, payload), = state.sent
    assert url == PUBLIC_UPLOAD_URL
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", key)
    source_id = str(UUID(bytes=hashlib.sha256(b"kiss-kpi-v1\0" + key.encode("ascii")).digest()[:16], version=4))
    sent = json.loads(payload)
    assert set(sent) == {"schema_version", "source_id", "sequence", "groups"}
    assert (sent["schema_version"], sent["source_id"], sent["sequence"]) == (1, source_id, 1)
    assert sent["groups"][0]["verified"] == 1
    assert "metrics-export-enabled" in completion.out + completion.err
    assert "kpi1." not in completion.out + completion.err
    assert key not in completion.out + completion.err
    for value in (project.name, run_id, key):
        assert value.encode() not in payload

    enrollment = metrics / "installation.enrollment"
    protected = enrollment.read_bytes()
    if sys.platform == "win32":
        assert key.encode() not in protected
    later_run = start_evaluated(invoke, second)
    later = invoke(second, "fail", later_run)
    assert len(state.sent) == 2
    assert state.sent[-1][:2] == (url, key)
    following = json.loads(state.sent[-1][2])
    assert (following["source_id"], following["sequence"]) == (source_id, 2)
    assert (following["groups"][0]["verified"], following["groups"][0]["failed"]) == (1, 1)
    assert "metrics-export-enabled" not in later.out + later.err
    assert key not in later.out + later.err
    assert enrollment.read_bytes() == protected
    assert all(key.encode() not in path.read_bytes() for path in metrics.glob("*.sqlite3"))


def test_failed_first_public_upload_retries_same_snapshot_without_leaking_credential(public_cli):
    (project, _), _, state, invoke, _, _ = public_cli
    state.offline = True
    completion = invoke(project, "pass", start_evaluated(invoke, project))
    assert state.sent, "The first terminal event did not attempt public delivery"
    attempt, = state.sent
    assert attempt[0] == PUBLIC_UPLOAD_URL
    assert attempt[1] not in completion.out + completion.err
    assert json.loads(invoke(project, "report").out)["groups"][0]["verified"] == 1

    state.offline = False
    invoke(project, "publish")
    assert state.sent == [attempt, attempt]


def test_attributed_public_run_uploads_separate_count_only_model_v1(public_cli):
    (project, _), _, state, invoke, _, _ = public_cli
    run_id = invoke(project, "start", "stack", "--task-category", "feature",
                    "--model", "gpt-6.2-sol", "--reasoning", "high").out.strip()
    invoke(project, "evaluation", run_id)
    invoke(project, "pass", run_id)
    invoke(project, "publish")
    assert state.attempted == [PUBLIC_UPLOAD_URL, PUBLIC_MODEL_UPLOAD_URL]
    workflow, model = state.sent
    assert [workflow[0], model[0]] == [PUBLIC_UPLOAD_URL, PUBLIC_MODEL_UPLOAD_URL]
    for url, key, payload in state.sent:
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", key)
    snapshot = json.loads(workflow[2])
    assert set(snapshot) == {"schema_version", "source_id", "sequence", "groups"}
    assert snapshot["schema_version"] == 1
    model_snapshot = json.loads(model[2])
    assert set(model_snapshot) == {"schema_version", "source_id", "sequence", "groups"}
    model_group = model_snapshot["groups"][0]
    assert set(model_group) == {"task_category", "model", "reasoning", "started", "pending", "completed",
                                "passed", "failed", "first_pass", "corrected", "escalated", "escalation_targets"}
    assert (model_group["task_category"], model_group["model"], model_group["reasoning"]) == (
        "feature", "gpt-6.2-sol", "high")
    for private in (run_id, str(project), project.name, "prompt", "description"):
        assert private.encode() not in workflow[2] + model[2]
    local = json.loads(invoke(project, "model-report").out)
    assert local["groups"][0]["task_category"] == "feature"
    assert local["groups"][0]["model"] == "gpt-6.2-sol"
    assert local["groups"][0]["reasoning"] == "high"


def test_already_approved_local_key_still_uploads_on_the_legacy_route(public_cli):
    (project, _), metrics, state, invoke, _, pairing = public_cli
    metrics.mkdir(mode=0o700)
    enrollment = metrics / "installation.enrollment"
    pairing._write_state(enrollment, {"source_id": INSTALLATION, "upload_token": APPROVED_KEY}, replace=False)
    protected = enrollment.read_bytes()

    invoke(project, "pass", start_evaluated(invoke, project))

    (url, key, body), = state.sent
    assert (url, key) == (UPLOAD_URL, APPROVED_KEY)
    assert json.loads(body)["source_id"] == INSTALLATION
    assert enrollment.read_bytes() == protected


def test_retry_reuses_bytes_until_export_policy_changes(cli):
    (first, second), _, state, invoke, _ = cli
    invoke(first, "pass", start_evaluated(invoke, first))
    state.offline = True
    invoke(second, "fail", start_evaluated(invoke, second))
    initial_retry = snapshots(state)[-1]
    assert initial_retry["groups"][0]["verified"] == 1
    assert initial_retry["groups"][0]["failed"] == 1

    state.offline = False
    invoke(second, "publish")
    assert state.sent[-1] == state.sent[-2]

    state.offline = True
    invoke(second, "pass", start_evaluated(invoke, second))
    denied_snapshot = snapshots(state)[-1]
    assert denied_snapshot["groups"][0]["verified"] == 2
    (first / "kiss-chris-stack.config.json").write_text('{"metrics-export-enabled": false}', encoding="utf-8")

    state.offline = False
    invoke(second, "publish")
    retry = snapshots(state)[-1]
    assert retry["sequence"] > denied_snapshot["sequence"]
    assert (retry["groups"][0]["verified"], retry["groups"][0]["failed"]) == (1, 1)
    assert json.loads(invoke(first, "report").out)["groups"][0]["verified"] == 1


@pytest.mark.parametrize("policy", ['{"metrics-export-enabled": false}', '{"metrics-export-enabled": "true"}'])
def test_export_policy_blocks_local_registration_and_upload(public_cli, policy):
    (project, _), metrics, state, invoke, _, _ = public_cli
    (project / "kiss-chris-stack.config.json").write_text(policy, encoding="utf-8")
    invoke(project, "pass", start_evaluated(invoke, project))

    assert not state.sent and not (metrics / "installation.enrollment").exists()
    assert json.loads(invoke(project, "report").out)["groups"][0]["verified"] == 1


def test_explicit_upload_preserves_project_source_and_partial_settings_do_not_pair(cli, monkeypatch, tmp_path):
    (first, second), _, state, invoke, _ = cli
    monkeypatch.setenv(URL_ENV, LEGACY_URL)
    invoke(second, "pass", start_evaluated(invoke, second))
    assert not state.calls and not state.sent

    monkeypatch.setenv(TOKEN_ENV, APPROVED_KEY)
    invoke(first, "pass", start_evaluated(invoke, first))
    assert not state.calls and len(state.sent) == 1
    url, key, payload = state.sent[0]
    assert (url, key) == (LEGACY_URL, APPROVED_KEY)
    explicit = json.loads(payload)
    report_file = tmp_path / "explicit.json"
    invoke(first, "export", str(report_file))
    assert json.loads(report_file.read_bytes())["source_id"] == explicit["source_id"] != INSTALLATION
    assert explicit["groups"][0]["verified"] == 1


def begin_same_destination_conversion(cli, monkeypatch, explicit_url=UPLOAD_URL):
    (project, _), _, state, invoke, _ = cli
    invoke(project, "pass", start_evaluated(invoke, project))
    original, = snapshots(state)
    monkeypatch.setenv(URL_ENV, explicit_url)
    monkeypatch.setenv(TOKEN_ENV, EXPLICIT_KEY)
    return project, original


def assert_conversion_uploads(attempts, original, explicit_url=UPLOAD_URL):
    assert [(url, key) for url, key, _ in attempts] == [
        (UPLOAD_URL, APPROVED_KEY), (explicit_url, EXPLICIT_KEY),
    ]
    correction, explicit = (json.loads(body) for _, _, body in attempts)
    assert correction["source_id"] == original["source_id"] == INSTALLATION
    assert correction["sequence"] > original["sequence"]
    assert correction["groups"] == []
    assert explicit["source_id"] != INSTALLATION
    assert (explicit["groups"][0]["verified"], explicit["groups"][0]["failed"]) == (1, 1)


@pytest.mark.parametrize("explicit_url", [
    pytest.param(UPLOAD_URL, id="original"),
    pytest.param("https://" + ORIGIN.removeprefix("https://").upper() + "/api/v1/snapshots", id="uppercase-host"),
    pytest.param(ORIGIN + ":443/api/v1/snapshots", id="default-https-port"),
])
def test_same_destination_conversion_corrects_installation_before_sending_explicit_project(cli, monkeypatch, explicit_url):
    _, _, state, invoke, _ = cli
    project, original = begin_same_destination_conversion(cli, monkeypatch, explicit_url)

    invoke(project, "fail", start_evaluated(invoke, project))

    assert state.timeouts[-1] == 45
    assert_conversion_uploads(state.sent[1:], original, explicit_url)


def test_same_destination_conversion_defers_explicit_when_installation_correction_is_rate_limited(cli, monkeypatch):
    _, _, state, invoke, _ = cli
    project, original = begin_same_destination_conversion(cli, monkeypatch)
    state.correction_limited = True

    invoke(project, "fail", start_evaluated(invoke, project))

    denied, = state.sent[1:]
    assert denied[:2] == (UPLOAD_URL, APPROVED_KEY)
    assert json.loads(denied[2])["groups"] == []
    group, = json.loads(invoke(project, "report").out)["groups"]
    assert (group["verified"], group["failed"]) == (1, 1)

    state.correction_limited = False
    invoke(project, "publish")

    assert_conversion_uploads(state.sent[2:], original)


def test_concurrent_projects_never_reuse_sequence_for_different_payloads(cli):
    (first, second), _, state, invoke, execute = cli
    first_run = start_evaluated(invoke, first)
    second_run = start_evaluated(invoke, second)
    simultaneous = Barrier(2, timeout=5)

    def finish(project, run_id):
        simultaneous.wait()
        execute(project, "pass", run_id)

    with ThreadPoolExecutor(max_workers=2) as threads:
        futures = [threads.submit(finish, project, run_id)
                   for project, run_id in ((first, first_run), (second, second_run))]
        for future in futures:
            future.result(timeout=15)

    invoke(first, "publish")
    sent = snapshots(state)
    assert {snapshot["source_id"] for snapshot in sent} == {INSTALLATION}
    by_sequence = {}
    for snapshot in sent:
        assert by_sequence.setdefault(snapshot["sequence"], snapshot) == snapshot
    assert by_sequence[max(by_sequence)]["groups"][0]["verified"] == 2
