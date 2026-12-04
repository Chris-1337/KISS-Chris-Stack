"""Keep local credentials for automatic and owner-approved KPI uploads."""

import ctypes
from ctypes import wintypes
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import stat
import tempfile
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4


INTAKE_ORIGIN = "https://ca-swf-kpi-marv1n.ashyocean-bb2caf77.germanywestcentral.azurecontainerapps.io"
CLAIM_URL = INTAKE_ORIGIN + "/api/v1/enrollment/claim"
UPLOAD_URL = INTAKE_ORIGIN + "/api/v1/snapshots"
PUBLIC_UPLOAD_URL = INTAKE_ORIGIN + "/api/v1/public/snapshots"
INSTALLATION_KEY = "installation_key"
CLAIM_TIMEOUT = 45
MAX_REPLY = 1024
MAX_STATE = 4096
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data, operation):
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    target = DataBlob()
    crypt = getattr(ctypes.WinDLL("crypt32"), operation)
    crypt.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
    crypt.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    try:
        # CRYPTPROTECT_UI_FORBIDDEN keeps this suitable for unattended, current-user use.
        if not crypt(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise OSError("Windows could not protect or open the KPI credential")
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.memset(source.data, 0, len(buffer))
        if target.data:
            ctypes.memset(target.data, 0, target.size)
            free(target.data)


def _seal(data):
    return _dpapi(data, "CryptProtectData") if os.name == "nt" else data


def _unseal(data):
    return _dpapi(data, "CryptUnprotectData") if os.name == "nt" else data


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate KPI claim field")
    return result


def _valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def _public_source(key):
    digest = hashlib.sha256(b"kiss-kpi-v1\0" + key.encode("ascii")).digest()
    return str(UUID(bytes=digest[:16], version=4))


def _is_reparse_point(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _require_state_parent(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
        raise OSError("KPI credential directory is unsafe")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise OSError("KPI credential directory is writable by other users")


def _require_state_file(info):
    if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
        raise OSError("KPI credential must be a regular file")
    if os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise OSError("KPI credential requires owner-only file permissions")


def _read_state(path):
    _require_state_file(path.lstat())
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        _require_state_file(os.fstat(stream.fileno()))
        raw = stream.read(MAX_STATE + 1)
    if len(raw) > MAX_STATE:
        raise ValueError("KPI credential state exceeds its size limit")
    try:
        state = json.loads(_unseal(raw), object_pairs_hook=_unique_object)
        if not isinstance(state, dict) or set(state) not in (
            {"source_id", "proof"}, {"source_id", "upload_token"}, {"source_id", INSTALLATION_KEY},
        ):
            raise ValueError
        source_id = state["source_id"]
        if not isinstance(source_id, str) or str(UUID(source_id)) != source_id:
            raise ValueError
        field, = state.keys() - {"source_id"}
        if not _valid_token(state[field]):
            raise ValueError
        if field == INSTALLATION_KEY and source_id != _public_source(state[field]):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("Invalid KPI credential state") from None
    return state


def _write_state(path, state, *, replace):
    sealed = _seal(json.dumps(state, separators=(",", ":")).encode("ascii"))
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        staging = Path(output.name)
        try:
            output.write(sealed)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            if replace:
                os.replace(staging, path)
            elif os.name == "nt":
                os.rename(staging, path)
            else:
                os.link(staging, path)
        finally:
            output.close()
            staging.unlink(missing_ok=True)


class NoClaimRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _claim(source_id, proof):
    request = Request(
        CLAIM_URL, method="POST",
        data=json.dumps({"source_id": source_id}, separators=(",", ":")).encode("ascii"),
        headers={"Content-Type": "application/json", "X-KPI-Pairing-Proof": proof, "Cache-Control": "no-store"},
    )
    try:
        with build_opener(NoClaimRedirect()).open(request, timeout=CLAIM_TIMEOUT) as response:
            cache = response.headers.get("Cache-Control", "").lower().split(",")
            if (response.getcode() != 200 or response.headers.get_content_type() != "application/json"
                    or not any(directive.strip() == "no-store" for directive in cache)):
                return None
            data = response.read(MAX_REPLY + 1)
        if len(data) > MAX_REPLY:
            return None
        receipt = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
        if isinstance(receipt, dict) and set(receipt) == {"upload_token"} and _valid_token(receipt["upload_token"]):
            return receipt["upload_token"]
    except (OSError, HTTPException, ValueError, RecursionError):
        return None
    return None


def _public_code(source_id, proof):
    return f"kpi1.{source_id}.{hashlib.sha256(proof.encode('ascii')).hexdigest()}"


def installation_upload(path):
    """Return the installation's source, key and HTTPS upload URL."""
    _require_state_parent(path)
    try:
        state = _read_state(path)
    except FileNotFoundError:
        key = token_urlsafe(32)
        state = {"source_id": _public_source(key), INSTALLATION_KEY: key}
        try:
            _write_state(path, state, replace=False)
        except FileExistsError:
            state = _read_state(path)

    if "upload_token" in state:
        return state["source_id"], state["upload_token"], UPLOAD_URL
    key = state.get(INSTALLATION_KEY, state.get("proof"))
    return _public_source(key), key, PUBLIC_UPLOAD_URL


def current_or_claim(path):
    """Return a public pairing request or the installation ID and its stored upload key."""
    _require_state_parent(path)
    try:
        state = _read_state(path)
    except FileNotFoundError:
        state = {"source_id": str(uuid4()), "proof": token_urlsafe(32)}
        try:
            _write_state(path, state, replace=False)
        except FileExistsError:
            state = _read_state(path)
        else:
            return _public_code(state["source_id"], state["proof"])

    source_id = state["source_id"]
    if "upload_token" in state:
        return source_id, state["upload_token"]
    if INSTALLATION_KEY in state:
        raise ValueError("This installation uses automatic KPI enrollment")
    proof = state["proof"]
    token = _claim(source_id, proof)
    if token is None:
        return _public_code(source_id, proof)
    _write_state(path, {"source_id": source_id, "upload_token": token}, replace=True)
    return source_id, token
