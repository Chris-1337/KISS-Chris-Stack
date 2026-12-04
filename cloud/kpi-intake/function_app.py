"""Submit approved and public KPI snapshots over HTTPS."""

from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
from time import time
from uuid import UUID

import azure.functions as func
from azure.core import MatchConditions
from azure.core.exceptions import AzureError, HttpResponseError, ResourceNotFoundError
from azure.identity import ManagedIdentityCredential
from azure.storage.blob import BlobServiceClient, ContentSettings

from receiver import MAX_BODY, MAX_STORED, SOURCE_SLOTS, PublicReceiver, Receiver, enrollment, load_json


app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)
JSON_MEDIA_TYPE = "application/json"
MAX_CLAIM_BODY = 1024
MAX_APPROVAL_AGE = 24 * 60 * 60
CLAIM_KEY_DIRECTORY = Path("/run/secrets/functions-keys")
CLAIM_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")


class BlobStore:
    def __init__(self, account_url):
        if not re.fullmatch(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/?", account_url):
            raise ValueError("Invalid KPI Blob Storage endpoint")
        client = BlobServiceClient(
            account_url=account_url,
            credential=ManagedIdentityCredential(),
            retry_total=0,
            connection_timeout=5,
            read_timeout=8,
        )
        self.container = client.get_container_client("kpi-snapshots")

    def get(self, path):
        try:
            blob = self.container.get_blob_client(path)
            download = blob.download_blob(offset=0, length=MAX_STORED + 1, timeout=8)
            return download.readall(), download.properties.etag
        except ResourceNotFoundError:
            return None
        except AzureError as exc:
            raise OSError("KPI storage read failed") from exc

    def put(self, path, data, etag):
        conditions = {} if etag is None else {
            "etag": etag, "match_condition": MatchConditions.IfNotModified,
        }
        try:
            self.container.get_blob_client(path).upload_blob(
                data,
                overwrite=etag is not None,
                content_settings=ContentSettings(content_type=JSON_MEDIA_TYPE),
                timeout=8,
                **conditions,
            )
        except HttpResponseError as exc:
            if exc.status_code in (409, 412):
                return False
            raise OSError("KPI storage write failed") from exc
        except AzureError as exc:
            raise OSError("KPI storage write failed") from exc
        return True


@lru_cache(maxsize=1)
def intake():
    registry = load_json(os.environ.get("KPI_SOURCE_REGISTRY", "{}").encode("utf-8"))
    return Receiver(BlobStore(os.environ.get("KPI_STORAGE_ACCOUNT_URL", "")), registry,
                    lambda: datetime.now(timezone.utc))


@lru_cache(maxsize=1)
def public_intake():
    return PublicReceiver(BlobStore(os.environ.get("KPI_STORAGE_ACCOUNT_URL", "")), lambda: datetime.now(timezone.utc))


def response(status, retry_after=None):
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return func.HttpResponse(status_code=status, headers=headers)


def transport_error(req, max_body):
    if req.params:
        return 400
    media_type = req.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if media_type != JSON_MEDIA_TYPE or req.headers.get("Content-Encoding", "identity").lower() != "identity":
        return 415
    try:
        length = int(req.headers.get("Content-Length", "0"))
    except ValueError:
        return 400
    if length > max_body:
        return 413
    if length < 0:
        return 400
    return None


def snapshot_response(req, load_intake, key_header, *, model=False):
    error = transport_error(req, MAX_BODY)
    if error is not None:
        return response(error)
    try:
        receiver = load_intake()
        submit = receiver.submit_model if model else receiver.submit
        return response(*submit(req.headers.get(key_header), req.get_body()))
    except (AzureError, OSError, RecursionError, ValueError):
        return response(503)


@app.function_name(name="submit_snapshot")
@app.route(route="v1/snapshots", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
def submit_snapshot(req: func.HttpRequest) -> func.HttpResponse:
    return snapshot_response(req, intake, "X-Functions-Key")


@app.function_name(name="submit_model_snapshot")
@app.route(route="v1/model-snapshots", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
def submit_model_snapshot(req: func.HttpRequest) -> func.HttpResponse:
    return snapshot_response(req, intake, "X-Functions-Key", model=True)


def approved_key(source, proof):
    if not isinstance(proof, str) or not CLAIM_SECRET.fullmatch(proof):
        return None
    claims = load_json(os.environ.get("KPI_CLAIM_REGISTRY", "{}").encode("utf-8"))
    if not isinstance(claims, dict) or len(claims) > SOURCE_SLOTS:
        raise ValueError("Invalid KPI claim registry")
    approval = claims.get(source)
    if not isinstance(approval, dict) or approval.keys() != {"proof_sha256", "expires_at"}:
        return None
    expiry, digest = approval["expires_at"], approval["proof_sha256"]
    now = int(time())
    if (type(expiry) is not int or not now < expiry <= now + MAX_APPROVAL_AGE
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not compare_digest(digest, sha256(proof.encode("ascii")).hexdigest())):
        return None

    registry = load_json(os.environ.get("KPI_SOURCE_REGISTRY", "{}").encode("utf-8"))
    entry = next(((slot, digest) for enrolled, slot, digest in enrollment(registry) if enrolled == source), None)
    if entry is None:
        return None
    slot, key_digest = entry
    with (CLAIM_KEY_DIRECTORY / f"functions.submit_snapshot.kpi-source-{slot:02d}").open("rb") as mounted:
        key = mounted.read(44)
    token = key.decode("ascii")
    if not CLAIM_SECRET.fullmatch(token) or not compare_digest(key_digest, sha256(key).hexdigest()):
        return None
    return token


@app.function_name(name="claim_enrollment")
@app.route(route="v1/enrollment/claim", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def claim_enrollment(req: func.HttpRequest) -> func.HttpResponse:
    error = transport_error(req, MAX_CLAIM_BODY)
    if error is not None:
        return response(error)
    raw = req.get_body()
    if len(raw) > MAX_CLAIM_BODY:
        return response(413)
    try:
        body = load_json(raw)
        if not isinstance(body, dict) or body.keys() != {"source_id"}:
            return response(400)
        source = body["source_id"]
        if not isinstance(source, str) or str(UUID(source)) != source:
            return response(400)
    except (ValueError, RecursionError):
        return response(400)
    try:
        token = approved_key(source, req.headers.get("X-KPI-Pairing-Proof"))
    except (OSError, ValueError, RecursionError):
        return response(503)
    if token is None:
        return response(401)
    return func.HttpResponse(json.dumps({"upload_token": token}), status_code=200,
                             mimetype=JSON_MEDIA_TYPE, headers={"Cache-Control": "no-store"})


@app.function_name(name="submit_public_snapshot")
@app.route(route="v1/public/snapshots", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def submit_public_snapshot(req: func.HttpRequest) -> func.HttpResponse:
    return public_snapshot_response(req)


@app.function_name(name="submit_public_model_snapshot")
@app.route(route="v1/public/model-snapshots", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def submit_public_model_snapshot(req: func.HttpRequest) -> func.HttpResponse:
    return public_snapshot_response(req, model=True)


def public_snapshot_response(req, *, model=False):
    if os.environ.get("KPI_PUBLIC_INGEST_ENABLED") != "true":
        return response(503)
    return snapshot_response(req, public_intake, "X-KPI-Installation-Key", model=model)
