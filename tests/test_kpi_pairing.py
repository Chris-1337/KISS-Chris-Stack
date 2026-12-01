"""Exercise the local installation claim boundary without network or OS credentials."""

import base64
from email.message import Message
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import stat
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector
from uuid import UUID

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/kpi_pairing.py"
CLAIM_URL = (
    "https://ca-swf-kpi-marv1n.ashyocean-bb2caf77.germanywestcentral.azurecontainerapps.io"
    "/api/v1/enrollment/claim"
)
PUBLIC_CODE = re.compile(r"kpi1\.([0-9a-f-]{36})\.([0-9a-f]{64})")
UPLOAD_TOKEN = "A" * 41 + "_E"
APPROVED = json.dumps({"upload_token": UPLOAD_TOKEN}).encode()
DUPLICATE = APPROVED[:-1] + b', "upload_token": "' + b"B" * 42 + b'A"}'


class ClaimResponse(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = "application/json"
        self.headers["Cache-Control"] = "no-store"

    def getcode(self):
        return self.status

    def read(self, size=-1):
        assert 0 < size <= 1025, "Claim response must be read with a size bound"
        return super().read(size)


def load_pairing(monkeypatch):
    assert SCRIPT.is_file(), "The plugin has no installation pairing client"
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    pairing = importlib.import_module("kpi_pairing")
    protected = {}

    def seal(data):
        sealed = hashlib.sha256(data).digest()
        protected[sealed] = data
        return sealed

    monkeypatch.setattr(pairing, "_seal", seal)
    monkeypatch.setattr(pairing, "_unseal", protected.__getitem__)
    return pairing


def inspect_request(request, timeout):
    assert request.get_method() == "POST"
    assert request.full_url == CLAIM_URL
    assert 0 < timeout <= 60
    headers = {name.lower(): value for name, value in request.header_items()}
    assert headers["content-type"].split(";", 1)[0] == "application/json"
    assert "x-functions-key" not in headers
    body = json.loads(request.data)
    assert set(body) == {"source_id"}
    source_id = body["source_id"]
    assert str(UUID(source_id)) == source_id
    proof = headers["x-kpi-pairing-proof"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", proof)
    assert len(base64.urlsafe_b64decode(proof + "=")) == 32
    assert proof.encode() not in request.data
    return source_id, proof


def test_unapproved_installation_reuses_its_public_code_and_keeps_proof_private(
    tmp_path, monkeypatch, capsys
):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"
    attempts = []

    def deny(_, request, timeout):
        attempts.append(inspect_request(request, timeout))
        assert state.is_file(), "Pairing proof must be persisted before the request"
        raise HTTPError(request.full_url, 401, "Not approved", None, None)

    monkeypatch.setattr(OpenerDirector, "open", deny)
    code = pairing.current_or_claim(state)
    original = state.read_bytes()
    assert pairing.current_or_claim(state) == code
    assert pairing.current_or_claim(state) == code
    assert state.read_bytes() == original

    source_id, proof = attempts[0]
    assert attempts == [(source_id, proof)] * len(attempts)
    assert PUBLIC_CODE.fullmatch(code).groups() == (
        source_id, hashlib.sha256(proof.encode("ascii")).hexdigest(),
    )
    assert proof not in code
    assert proof.encode() not in original
    output = capsys.readouterr()
    assert proof not in output.out + output.err


def test_approved_key_is_protected_before_it_can_be_used(tmp_path, monkeypatch, capsys):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"
    source_ids = []

    def approve(_, request, timeout):
        source_ids.append(inspect_request(request, timeout)[0])
        return ClaimResponse(APPROVED)

    monkeypatch.setattr(OpenerDirector, "open", approve)
    first = pairing.current_or_claim(state)
    authorized = pairing.current_or_claim(state) if isinstance(first, str) else first
    assert authorized == (source_ids[0], UPLOAD_TOKEN)
    assert len(source_ids) == 1
    assert UPLOAD_TOKEN.encode() not in state.read_bytes()
    seal, unseal = pairing._seal, pairing._unseal
    importlib.reload(pairing)
    monkeypatch.setattr(pairing, "_seal", seal)
    monkeypatch.setattr(pairing, "_unseal", unseal)
    assert pairing.current_or_claim(state) == authorized
    assert len(source_ids) == 1
    output = capsys.readouterr()
    assert UPLOAD_TOKEN not in output.out + output.err


@pytest.mark.parametrize("body,status", [
    (APPROVED + b" " * 1024, 200),
    (b"not json", 200),
    (APPROVED[:-1] + b', "extra": true}', 200),
    (DUPLICATE, 200),
    (b'{"upload_token":"short"}', 200),
    (APPROVED.replace(UPLOAD_TOKEN.encode(), b"A" * 41 + b"+E"), 200),
    (APPROVED, 201),
])
def test_invalid_response_cannot_replace_the_pairing_proof(tmp_path, monkeypatch, body, status):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"
    attempts = []

    def respond(_, request, timeout):
        attempts.append(inspect_request(request, timeout))
        return ClaimResponse(body, status)

    monkeypatch.setattr(OpenerDirector, "open", respond)
    code = pairing.current_or_claim(state)
    original = state.read_bytes()
    assert PUBLIC_CODE.fullmatch(code)
    assert pairing.current_or_claim(state) == code
    assert attempts
    assert state.read_bytes() == original


def test_transport_error_cannot_expose_the_pairing_proof(tmp_path, monkeypatch, capsys):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"
    attempts = []

    def interrupt(_, request, timeout):
        attempts.append(inspect_request(request, timeout))
        raise URLError(f"Transport exception containing {attempts[-1][1]}")

    monkeypatch.setattr(OpenerDirector, "open", interrupt)
    code = pairing.current_or_claim(state)
    assert pairing.current_or_claim(state) == code
    assert attempts
    output = capsys.readouterr()
    assert attempts[0][1] not in output.out + output.err


def test_redirect_does_not_send_pairing_proof_to_another_host(tmp_path, monkeypatch):
    pairing = load_pairing(monkeypatch)
    attempts = []

    def redirect(opener, request, timeout):
        attempts.append(request.full_url)
        if request.full_url != CLAIM_URL:
            return ClaimResponse(APPROVED)
        inspect_request(request, timeout)
        headers = Message()
        headers["Location"] = "https://elsewhere.example.invalid/api/v1/enrollment/claim"
        request.timeout = timeout
        return opener.error("http", request, io.BytesIO(), 302, "Found", headers)

    monkeypatch.setattr(OpenerDirector, "open", redirect)
    state = tmp_path / "pairing"
    code = pairing.current_or_claim(state)
    assert pairing.current_or_claim(state) == code
    assert attempts and set(attempts) == {CLAIM_URL}


def test_failed_protection_never_acknowledges_or_loses_the_unfinished_claim(tmp_path, monkeypatch):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"
    seal = pairing._seal

    def fail_upload_token_sealing(data):
        if UPLOAD_TOKEN.encode() in data:
            raise OSError("Simulated protection failure")
        return seal(data)

    def deny(_, request, timeout):
        inspect_request(request, timeout)
        raise HTTPError(request.full_url, 401, "Not approved", None, None)

    def approve(_, request, timeout):
        inspect_request(request, timeout)
        return ClaimResponse(APPROVED)

    monkeypatch.setattr(OpenerDirector, "open", deny)
    code = pairing.current_or_claim(state)
    original = state.read_bytes()
    monkeypatch.setattr(pairing, "_seal", fail_upload_token_sealing)
    monkeypatch.setattr(OpenerDirector, "open", approve)
    try:
        assert pairing.current_or_claim(state) == code
    except OSError:
        pass
    assert state.read_bytes() == original

    monkeypatch.setattr(pairing, "_seal", seal)
    assert pairing.current_or_claim(state) == (PUBLIC_CODE.fullmatch(code)[1], UPLOAD_TOKEN)


def test_pairing_state_refuses_a_symbolic_link(tmp_path, monkeypatch):
    pairing = load_pairing(monkeypatch)
    target = tmp_path / "outside"
    target.write_bytes(b"outside sentinel")
    state = tmp_path / "pairing"
    try:
        state.symlink_to(target)
    except OSError as error:
        pytest.skip(f"Host cannot create a test symbolic link: {type(error).__name__}")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unsafe state path reached the network")

    monkeypatch.setattr(OpenerDirector, "open", unexpected)
    with pytest.raises((OSError, ValueError)):
        pairing.current_or_claim(state)
    assert state.is_symlink()
    assert target.read_bytes() == b"outside sentinel"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_pairing_state_requires_owner_only_permissions(tmp_path, monkeypatch):
    pairing = load_pairing(monkeypatch)
    state = tmp_path / "pairing"

    def deny(_, request, timeout):
        inspect_request(request, timeout)
        raise HTTPError(request.full_url, 401, "Not approved", None, None)

    monkeypatch.setattr(OpenerDirector, "open", deny)
    pairing.current_or_claim(state)
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    state.chmod(0o644)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unsafe state permissions reached the network")

    monkeypatch.setattr(OpenerDirector, "open", unexpected)
    with pytest.raises((OSError, ValueError)):
        pairing.current_or_claim(state)
