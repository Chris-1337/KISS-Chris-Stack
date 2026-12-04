"""Verify opt-in KPI delivery through the real CLI without external requests."""

from email.message import Message
import io
import json
from pathlib import Path
import runpy
import sys
from urllib.error import URLError
from urllib.request import OpenerDirector

import pytest


CLI = Path(__file__).resolve().parents[1] / "scripts/kpi.py"
UPLOAD_URL = "https://intake.example.invalid/api/v1/snapshots"
MODEL_UPLOAD_URL = "https://intake.example.invalid/api/v1/model-snapshots"
UPLOAD_KEY = "test-only-kpi-upload-credential-1234567890123"
URL_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_URL"
KEY_ENV = "KISS_CHRIS_STACK_KPI_UPLOAD_TOKEN"


class Accepted(io.BytesIO):
    status = 202

    def getcode(self):
        return self.status


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    project = tmp_path / "private-project-name"
    project.mkdir()
    store = tmp_path / "private-machine-path"
    monkeypatch.setenv("KISS_CHRIS_STACK_METRICS_DIR", str(store))
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.syspath_prepend(str(CLI.parent))

    def invoke(*args, expected=0):
        monkeypatch.setattr(sys, "argv", [str(CLI), "--project", str(project), *args])
        result = 0
        try:
            runpy.run_path(str(CLI), run_name="__main__")
        except SystemExit as error:
            result = error.code or 0
        captured = capsys.readouterr()
        assert result == expected, captured.err
        assert UPLOAD_KEY not in captured.out + captured.err
        return captured.out.strip()

    return project, store, invoke


def start_run(invoke):
    run_id = invoke("start", "direct")
    invoke("evaluation", run_id)
    return run_id


def start_attributed_run(invoke):
    run_id = invoke("start", "stack", "--task-category", "feature",
                    "--model", "gpt-6.2-sol", "--reasoning", "high")
    invoke("evaluation", run_id)
    return run_id


@pytest.mark.parametrize(("config", "url", "key"), [
    (None, UPLOAD_URL, None),
    (None, None, UPLOAD_KEY),
    ('{"metrics-export-enabled":false}', UPLOAD_URL, UPLOAD_KEY),
    ('{"metrics-export-enabled":"true"}', UPLOAD_URL, UPLOAD_KEY),
    (None, "http://intake.example.invalid/api/v1/snapshots", UPLOAD_KEY),
    (None, UPLOAD_URL + "?key=misplaced", UPLOAD_KEY),
])
def test_invalid_explicit_settings_or_denied_export_prevent_delivery(cli, monkeypatch, config, url, key):
    project, _, invoke = cli
    if config is not None:
        (project / "kiss-chris-stack.config.json").write_text(config, encoding="utf-8")
    if url is not None:
        monkeypatch.setenv(URL_ENV, url)
    if key is not None:
        monkeypatch.setenv(KEY_ENV, key)
    sent = []

    def observe(_, request, timeout):
        sent.append(request)
        return Accepted(b"")

    monkeypatch.setattr(OpenerDirector, "open", observe)
    invoke("pass", start_run(invoke))

    assert not sent
    assert json.loads(invoke("report"))["groups"][0]["verified"] == 1


def test_terminal_events_send_aggregate_and_reuse_failed_snapshot_on_explicit_retry(cli, monkeypatch):
    project, store, invoke = cli
    monkeypatch.setenv(URL_ENV, UPLOAD_URL)
    monkeypatch.setenv(KEY_ENV, UPLOAD_KEY)
    sent = []

    def observe(_, request, timeout):
        assert 0 < timeout <= 10
        assert request.full_url == UPLOAD_URL
        assert request.get_method() == "POST"
        headers = {name.lower(): value for name, value in request.header_items()}
        assert headers["x-functions-key"] == UPLOAD_KEY
        assert headers["content-type"].split(";", 1)[0] == "application/json"
        sent.append(request.data)
        if len(sent) == 1:
            raise URLError(f"Transport diagnostic includes {UPLOAD_KEY}")
        return Accepted(b"")

    monkeypatch.setattr(OpenerDirector, "open", observe)
    run_id = start_run(invoke)
    assert not sent
    invoke("pass", run_id)

    assert len(sent) == 1
    first = json.loads(sent[0])
    assert set(first) == {"schema_version", "source_id", "sequence", "groups"}
    assert first["schema_version"] == 1
    assert first["groups"][0]["verified"] == 1
    for private in (run_id, project.name, store.name, UPLOAD_KEY):
        assert private.encode() not in sent[0]
    assert len(list(store.glob("*.sqlite3"))) == 1
    assert all(UPLOAD_KEY.encode() not in path.read_bytes() for path in store.iterdir() if path.is_file())
    assert json.loads(invoke("report"))["groups"][0]["verified"] == 1

    invoke("publish")
    assert sent == [sent[0], sent[0]]

    invoke("feedback", run_id, "yes")
    assert len(sent) == 3
    updated = json.loads(sent[2])
    assert updated["source_id"] == first["source_id"]
    assert updated["sequence"] > first["sequence"]
    assert updated["groups"][0]["feedback_yes"] == 1


def test_http_redirect_is_not_followed_or_given_the_upload_credential(cli, monkeypatch):
    _, _, invoke = cli
    monkeypatch.setenv(URL_ENV, UPLOAD_URL)
    monkeypatch.setenv(KEY_ENV, UPLOAD_KEY)
    destinations = []

    def redirect(opener, request, timeout):
        destinations.append(request.full_url)
        if request.full_url != UPLOAD_URL:
            return Accepted(b"")
        request.timeout = timeout
        headers = Message()
        headers["Location"] = "https://elsewhere.example.invalid/api/v1/snapshots"
        return opener.error("http", request, io.BytesIO(b""), 302, "Found", headers)

    monkeypatch.setattr(OpenerDirector, "open", redirect)
    invoke("fail", start_run(invoke))

    assert destinations == [UPLOAD_URL]
    assert json.loads(invoke("report"))["groups"][0]["failed"] == 1


def test_attributed_model_details_stay_local_during_finish_and_publish(cli, monkeypatch):
    project, _, invoke = cli
    monkeypatch.setenv(URL_ENV, UPLOAD_URL)
    monkeypatch.setenv(KEY_ENV, UPLOAD_KEY)
    sent = []

    def observe(_, request, timeout):
        sent.append((request.full_url, request.data, request.headers))
        return Accepted(b"")

    monkeypatch.setattr(OpenerDirector, "open", observe)
    run_id = start_attributed_run(invoke)
    invoke("pass", run_id)
    invoke("publish")
    invoke("feedback", run_id, "yes")
    assert {url for url, _, _ in sent} == {UPLOAD_URL, MODEL_UPLOAD_URL}
    assert sum(url == UPLOAD_URL for url, _, _ in sent) == 2
    assert sum(url == MODEL_UPLOAD_URL for url, _, _ in sent) == 1
    payloads = [json.loads(data) for _, data, _ in sent]
    workflow = [json.loads(data) for url, data, _ in sent if url == UPLOAD_URL]
    models = [json.loads(data) for url, data, _ in sent if url == MODEL_UPLOAD_URL]
    assert all(set(payload) == {"schema_version", "source_id", "sequence", "groups"}
               for payload in workflow + models)
    assert all(set(row) == {"workflow", "plugin_version", "started", "verified", "failed", "pending",
                            "unknown", "late", "evaluated", "reworked", "interventions", "intervened",
                            "feedback_yes", "feedback_no", "duration_minutes"}
               for payload in workflow for row in payload["groups"])
    model_group = models[-1]["groups"][0]
    assert set(model_group) == {"task_category", "model", "reasoning", "started", "pending", "completed",
                                "passed", "failed", "first_pass", "corrected", "escalated", "escalation_targets"}
    assert (model_group["task_category"], model_group["model"], model_group["reasoning"]) == (
        "feature", "gpt-6.2-sol", "high")
    assert (model_group["started"], model_group["completed"], model_group["passed"],
            model_group["first_pass"]) == (1, 1, 1, 1)
    assert models[-1]["source_id"] == workflow[-1]["source_id"]
    assert models[0]["sequence"] == 1
    assert all(private.encode() not in b" ".join(data for _, data, _ in sent)
               for private in (run_id, project.name, str(project), "prompt", "description"))
    local = json.loads(invoke("model-report"))
    assert local["groups"][0]["task_category"] == "feature"
    assert local["groups"][0]["model"] == "gpt-6.2-sol"
    assert local["groups"][0]["reasoning"] == "high"


def test_model_retry_is_independent_and_reuses_pending_model_bytes(cli, monkeypatch):
    _, _, invoke = cli
    monkeypatch.setenv(URL_ENV, UPLOAD_URL)
    monkeypatch.setenv(KEY_ENV, UPLOAD_KEY)
    sent = []

    def observe(_, request, timeout):
        sent.append((request.full_url, request.data))
        if request.full_url == MODEL_UPLOAD_URL and sum(url == MODEL_UPLOAD_URL for url, _ in sent) == 1:
            raise URLError("model stream unavailable")
        return Accepted(b"")

    monkeypatch.setattr(OpenerDirector, "open", observe)
    run_id = start_attributed_run(invoke)
    invoke("pass", run_id)
    workflow = [payload for url, payload in sent if url == UPLOAD_URL]
    model = [payload for url, payload in sent if url == MODEL_UPLOAD_URL]
    assert len(workflow) == 1 and len(model) == 1
    invoke("publish")
    assert [payload for url, payload in sent if url == UPLOAD_URL] == workflow
    assert [payload for url, payload in sent if url == MODEL_UPLOAD_URL] == [model[0], model[0]]
