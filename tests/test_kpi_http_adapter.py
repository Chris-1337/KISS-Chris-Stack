"""Check the deployed route and conditional Blob operations without Azure access."""

import json
import runpy
import sys
from hashlib import sha256
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest


ADAPTER = Path(__file__).parents[1] / "cloud/kpi-intake/function_app.py"
ACCOUNT_URL = "https://metricsaccount.blob.core.windows.net"
INSTALLATION = "d94d3b20-2179-46ae-9237-14c678fe5770"
OTHER_INSTALLATION = "0c5730ba-72fe-47ac-862a-3ced7c43bc8b"
PROOF = "A" * 43
UPLOAD_TOKEN = "B" * 42 + "A"
CLAIM_BODY = json.dumps({"source_id": INSTALLATION}).encode()


class AzureError(Exception):
    pass


class HttpResponseError(AzureError):
    def __init__(self, status):
        self.status_code = status


class ResourceNotFoundError(HttpResponseError):
    pass


@pytest.fixture
def adapter(monkeypatch):
    app = Mock()
    app.route.side_effect = lambda **_: (lambda endpoint: endpoint)
    app.function_name.side_effect = lambda **_: (lambda endpoint: endpoint)
    auth = object()
    anonymous = object()
    not_modified = object()
    functions = SimpleNamespace(FunctionApp=Mock(return_value=app),
                                AuthLevel=SimpleNamespace(FUNCTION=auth, ANONYMOUS=anonymous),
                                HttpRequest=object,
                                HttpResponse=lambda body=None, **kwargs: SimpleNamespace(body=body, **kwargs))
    errors = SimpleNamespace(AzureError=AzureError, HttpResponseError=HttpResponseError,
                             ResourceNotFoundError=ResourceNotFoundError)
    core = SimpleNamespace(MatchConditions=SimpleNamespace(IfNotModified=not_modified), exceptions=errors)
    identity = SimpleNamespace(ManagedIdentityCredential=Mock())
    blob_sdk = SimpleNamespace(BlobServiceClient=Mock(), ContentSettings=SimpleNamespace)
    storage = SimpleNamespace(blob=blob_sdk)
    for name, module in {
        "azure": SimpleNamespace(functions=functions, core=core, identity=identity, storage=storage),
        "azure.functions": functions, "azure.core": core, "azure.core.exceptions": errors,
        "azure.identity": identity, "azure.storage": storage, "azure.storage.blob": blob_sdk,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.syspath_prepend(str(ADAPTER.parent))
    endpoints = runpy.run_path(str(ADAPTER))
    endpoint = endpoints["submit_snapshot"]
    state = endpoint.__globals__
    return SimpleNamespace(endpoint=endpoint, state=state, app=app, auth=auth,
                           anonymous=anonymous, functions=functions, blob=blob_sdk.BlobServiceClient,
                           credential=identity.ManagedIdentityCredential, not_modified=not_modified)


def request(headers=None, params=None, body=b"{}"):
    return SimpleNamespace(headers={"Content-Type": "application/json", **(headers or {})},
                           params=params or {}, get_body=Mock(return_value=body))


def test_binding_requires_a_function_key_and_only_decorates_post(adapter, monkeypatch):
    adapter.functions.FunctionApp.assert_called_once_with(http_auth_level=adapter.auth)
    assert adapter.app.function_name.call_count == 5
    adapter.app.function_name.assert_has_calls([
        call(name="submit_snapshot"), call(name="claim_enrollment"), call(name="submit_public_snapshot"),
        call(name="submit_model_snapshot"), call(name="submit_public_model_snapshot"),
    ], any_order=True)
    assert adapter.app.route.call_count == 5
    adapter.app.route.assert_has_calls([
        call(route="v1/snapshots", methods=["POST"], auth_level=adapter.auth),
        call(route="v1/enrollment/claim", methods=["POST"], auth_level=adapter.anonymous),
        call(route="v1/public/snapshots", methods=["POST"], auth_level=adapter.anonymous),
        call(route="v1/model-snapshots", methods=["POST"], auth_level=adapter.auth),
        call(route="v1/public/model-snapshots", methods=["POST"], auth_level=adapter.anonymous),
    ], any_order=True)
    receiver = Mock()
    receiver.submit.return_value = (429, 37)
    monkeypatch.setitem(adapter.state, "intake", Mock(return_value=receiver))
    reply = adapter.endpoint(request({"X-Functions-Key": "fixture-key", "Content-Type": "Application/JSON; charset=utf-8"}))
    receiver.submit.assert_called_once_with("fixture-key", b"{}")
    assert reply.status_code == 429 and reply.headers == {"Cache-Control": "no-store", "Retry-After": "37"}
    adapter.state["intake"].side_effect = OSError("fixture private error")
    reply = adapter.endpoint(request())
    assert reply.status_code == 503 and reply.headers == {"Cache-Control": "no-store"}


@pytest.mark.parametrize(("name", "factory", "token_header"), [
    ("submit_model_snapshot", "intake", "X-Functions-Key"),
    ("submit_public_model_snapshot", "public_intake", "X-KPI-Installation-Key"),
])
def test_model_routes_delegate_to_model_receiver_with_existing_identity(adapter, monkeypatch, name, factory,
                                                                         token_header):
    if name == "submit_public_model_snapshot":
        monkeypatch.setenv("KPI_PUBLIC_INGEST_ENABLED", "true")
    endpoint = adapter.state[name]
    receiver = Mock()
    receiver.submit_model.return_value = (202, None)
    monkeypatch.setitem(adapter.state, factory, Mock(return_value=receiver))
    payload = b'{"model":"aggregate"}'
    response = endpoint(request({token_header: "fixture-key"}, body=payload))
    receiver.submit_model.assert_called_once_with("fixture-key", payload)
    assert response.status_code == 202


def test_public_model_route_stays_closed_without_explicit_gate(adapter, monkeypatch):
    monkeypatch.delenv("KPI_PUBLIC_INGEST_ENABLED", raising=False)
    intake = Mock()
    monkeypatch.setitem(adapter.state, "public_intake", intake)
    response = adapter.state["submit_public_model_snapshot"](
        request({"X-KPI-Installation-Key": "fixture-key"}, body=b"{}"))
    assert response.status_code == 503
    intake.assert_not_called()


@pytest.mark.parametrize(("headers", "params", "status"), [
    ({}, {"code": "fixture-key"}, 400),
    ({"Content-Type": "text/plain"}, {}, 415),
    ({"Content-Encoding": "gzip"}, {}, 415),
    ({"Content-Length": "bad"}, {}, 400),
    ({"Content-Length": "-1"}, {}, 400),
    ({"Content-Length": str(256 * 1024 + 1)}, {}, 413),
])
def test_rejects_bad_transport_before_reading_body_or_touching_storage(adapter, monkeypatch, headers, params, status):
    intake = Mock()
    monkeypatch.setitem(adapter.state, "intake", intake)
    req = request(headers, params)
    assert adapter.endpoint(req).status_code == status
    intake.assert_not_called()
    req.get_body.assert_not_called()


def test_arbitrary_endpoints_are_rejected_and_intake_uses_only_managed_identity(adapter, monkeypatch):
    store_type = adapter.state["BlobStore"]
    with pytest.raises(ValueError):
        store_type("https://example.invalid")
    adapter.credential.assert_not_called()
    monkeypatch.setenv("KPI_STORAGE_ACCOUNT_URL", ACCOUNT_URL)
    monkeypatch.setenv("KPI_SOURCE_REGISTRY", "{}")
    intake = adapter.state["intake"]
    store = intake().store
    assert intake().store is store
    adapter.blob.assert_called_once_with(account_url=ACCOUNT_URL, credential=adapter.credential.return_value,
                                         retry_total=0, connection_timeout=5, read_timeout=8)
    adapter.blob.return_value.get_container_client.assert_called_once_with("kpi-snapshots")
    blob = store.container.get_blob_client.return_value
    download = blob.download_blob.return_value
    download.readall.return_value = b"payload"
    download.properties.etag = "etag"
    assert store.get("bounded-path") == (b"payload", "etag")
    blob.download_blob.assert_called_once_with(offset=0, length=adapter.state["MAX_STORED"] + 1, timeout=8)
    blob.download_blob.side_effect = ResourceNotFoundError(404)
    assert store.get("bounded-path") is None
    blob.download_blob.side_effect = AzureError()
    with pytest.raises(OSError):
        store.get("bounded-path")

    assert store.put("bounded-path", b"payload", None)
    assert blob.upload_blob.call_args.kwargs["overwrite"] is False
    assert "etag" not in blob.upload_blob.call_args.kwargs
    assert store.put("bounded-path", b"payload", "etag")
    upload = blob.upload_blob.call_args.kwargs
    assert upload["overwrite"] is True and upload["etag"] == "etag"
    assert upload["match_condition"] is adapter.not_modified
    assert upload["content_settings"].content_type == "application/json"
    for status in (409, 412):
        blob.upload_blob.side_effect = HttpResponseError(status)
        assert not store.put("bounded-path", b"payload", "etag")
    for error in (HttpResponseError(500), AzureError()):
        blob.upload_blob.side_effect = error
        with pytest.raises(OSError):
            store.put("bounded-path", b"payload", "etag")


@pytest.fixture
def claim(adapter, monkeypatch, tmp_path):
    monkeypatch.setitem(adapter.state, "CLAIM_KEY_DIRECTORY", tmp_path)
    intake = Mock(side_effect=AssertionError("Claim reached KPI storage"))
    monkeypatch.setitem(adapter.state, "intake", intake)

    def digest(value):
        return sha256(value.encode("ascii")).hexdigest()

    monkeypatch.setenv("KPI_SOURCE_REGISTRY", json.dumps({
        INSTALLATION: {"slot": 7, "key_sha256": digest(UPLOAD_TOKEN)},
        OTHER_INSTALLATION: {"slot": 8, "key_sha256": digest("C" * 42 + "A")},
    }))
    claims = {INSTALLATION: {"proof_sha256": digest(PROOF), "expires_at": int(time()) + 3600}}
    monkeypatch.setenv("KPI_CLAIM_REGISTRY", json.dumps(claims))
    key_path = tmp_path / "functions.submit_snapshot.kpi-source-07"
    key_path.write_text(UPLOAD_TOKEN, encoding="ascii")

    def endpoint(req):
        claim_enrollment = adapter.state.get("claim_enrollment")
        assert callable(claim_enrollment), "Missing installation claim endpoint"
        return claim_enrollment(req)

    yield SimpleNamespace(endpoint=endpoint, claims=claims, key_path=key_path)

    intake.assert_not_called()
    adapter.blob.assert_not_called()
    adapter.credential.assert_not_called()


def claim_request(body=CLAIM_BODY, headers=None, params=None):
    return request({"X-KPI-Pairing-Proof": PROOF, **(headers or {})}, params, body)


def test_approved_claim_returns_only_its_scoped_key_and_replays_within_window(claim):
    for _ in range(2):
        response = claim.endpoint(claim_request())
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        media_type = getattr(response, "mimetype", None) or response.headers.get("Content-Type", "")
        assert media_type.partition(";")[0] == "application/json"
        assert json.loads(response.body) == {"upload_token": UPLOAD_TOKEN}


@pytest.mark.parametrize("reason", ["missing approval", "expired approval", "other source", "wrong proof", "no proof"])
def test_unapproved_device_claim_always_gets_the_same_denial(claim, monkeypatch, reason):
    req = claim_request()
    if reason == "missing approval":
        monkeypatch.setenv("KPI_CLAIM_REGISTRY", "{}")
    elif reason == "expired approval":
        claim.claims[INSTALLATION]["expires_at"] = int(time()) - 1
        monkeypatch.setenv("KPI_CLAIM_REGISTRY", json.dumps(claim.claims))
    elif reason == "other source":
        req = claim_request(body=json.dumps({"source_id": OTHER_INSTALLATION}).encode())
    elif reason == "wrong proof":
        req = claim_request(headers={"X-KPI-Pairing-Proof": "D" * 42 + "A"})
    else:
        req = request(body=CLAIM_BODY)
    response = claim.endpoint(req)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"
    assert not getattr(response, "body", None)


@pytest.mark.parametrize("unavailable", ["absent mount", "mismatched mount", "revoked source"])
def test_approved_claim_never_returns_a_key_without_the_exact_active_mount(claim, monkeypatch, unavailable):
    if unavailable == "absent mount":
        claim.key_path.unlink()
    elif unavailable == "mismatched mount":
        claim.key_path.write_text("C" * 42 + "A", encoding="ascii")
    else:
        monkeypatch.setenv("KPI_SOURCE_REGISTRY", "{}")
    response = claim.endpoint(claim_request())
    assert response.status_code in {401, 503}
    assert response.headers["Cache-Control"] == "no-store"
    assert not getattr(response, "body", None)


@pytest.mark.parametrize(("body", "headers", "status"), [
    (b"{", {}, 400),
    (json.dumps({"source_id": INSTALLATION.upper()}).encode(), {}, 400),
    (json.dumps({"source_id": INSTALLATION, "path": "../host"}).encode(), {}, 400),
    (CLAIM_BODY[:-1] + f', "source_id": "{INSTALLATION}"'.encode() + b"}", {}, 400),
    (CLAIM_BODY, {"Content-Type": "text/plain"}, 415),
    (CLAIM_BODY, {"Content-Encoding": "gzip"}, 415),
    (CLAIM_BODY, {"Content-Length": "1025"}, 413),
    (CLAIM_BODY.ljust(1025), {}, 413),
])
def test_claim_rejects_malformed_or_oversized_requests(claim, body, headers, status):
    req = claim_request(body=body, headers=headers)
    response = claim.endpoint(req)
    assert response.status_code == status
    assert not getattr(response, "body", None)
    if headers:
        req.get_body.assert_not_called()


@pytest.fixture
def public_endpoint(adapter):
    endpoint = adapter.state.get("submit_public_snapshot")
    assert callable(endpoint), "Missing public snapshot endpoint"
    return endpoint


@pytest.mark.parametrize("setting", [None, "false", "invalid"])
def test_public_admission_switch_fails_closed_before_storage(adapter, public_endpoint, monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv("KPI_PUBLIC_INGEST_ENABLED", raising=False)
    else:
        monkeypatch.setenv("KPI_PUBLIC_INGEST_ENABLED", setting)
    intake = Mock(side_effect=AssertionError("Disabled endpoint reached the receiver"))
    monkeypatch.setitem(adapter.state, "public_intake", intake)
    req = request({"X-KPI-Installation-Key": PROOF})
    assert public_endpoint(req).status_code == 503
    req.get_body.assert_not_called()
    intake.assert_not_called()
    adapter.blob.assert_not_called()


def test_public_upload_uses_installation_key_and_rejects_oversize_at_transport_boundary(
        adapter, public_endpoint, monkeypatch):
    monkeypatch.setenv("KPI_PUBLIC_INGEST_ENABLED", "true")
    intake = Mock()
    intake.return_value.submit.return_value = (429, 37)
    monkeypatch.setitem(adapter.state, "public_intake", intake)
    cap = 256 * 1024
    headers = {"X-KPI-Installation-Key": PROOF, "X-Functions-Key": UPLOAD_TOKEN}
    oversized = request({**headers, "Content-Length": str(cap + 1)})
    assert public_endpoint(oversized).status_code == 413
    oversized.get_body.assert_not_called()
    intake.assert_not_called()

    payload = b"{}".ljust(cap)
    reply = public_endpoint(request({**headers, "Content-Length": str(cap)}, body=payload))
    assert reply.status_code == 429
    assert reply.headers == {"Cache-Control": "no-store", "Retry-After": "37"}
    assert not reply.body
    intake.return_value.submit.assert_called_once_with(PROOF, payload)
