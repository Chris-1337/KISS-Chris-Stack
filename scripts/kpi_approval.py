"""Approve or revoke a KPI installation using the owner's Azure CLI login."""

import argparse
from copy import deepcopy
from hashlib import sha256
from hmac import compare_digest
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from shutil import which
import subprocess
import time
from uuid import UUID, uuid4


SUBSCRIPTION = "719f575d-27b0-437e-a29c-120462b64cf0"
TENANT = "79c6974a-6d5e-4081-aed7-72d51fb0fe08"
GROUP_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/software-fabrik"
APP_NAME = "ca-swf-kpi-marv1n"
APP_ID = f"{GROUP_ID}/providers/Microsoft.App/containerApps/{APP_NAME}"
ENVIRONMENT_ID = f"{GROUP_ID}/providers/Microsoft.App/managedEnvironments/cae-swf-kpi-marv1n"
IDENTITY_ID = f"{GROUP_ID}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-swf-kpi-aca"
APP_HOST = f"{APP_NAME}.ashyocean-bb2caf77.germanywestcentral.azurecontainerapps.io"
METRICS_ACCOUNT = "stswfabrikkpimarv1n"
ARM_HOST = "management.azure.com"
API_VERSION = "2025-07-01"
SOURCE_SETTING = "KPI_SOURCE_REGISTRY"
CLAIM_SETTING = "KPI_CLAIM_REGISTRY"
KEY_VOLUME = "functions-keys"
KEY_MOUNT = {"volumeName": KEY_VOLUME, "mountPath": "/run/secrets/functions-keys"}
KEY_FUNCTIONS = ("submit_snapshot", "submit_model_snapshot")
SNAPSHOT_PREFIXES = ("kpi-v1/", "kpi-model-v1/")
SLOT_COUNT = 32
CLAIM_SECONDS = 3600
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
DIGEST = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"acrswfkpimarv1n\.azurecr\.io/kpi-receiver@sha256:[0-9a-f]{64}")


class ApprovalError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ApprovalError(message)


def source_id(value):
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ApprovalError("Invalid installation ID")


def pairing_request(code):
    parts = code.split(".")
    require(len(parts) == 3 and parts[0] == "kpi1" and DIGEST.fullmatch(parts[2]),
            "Invalid public KPI pairing code")
    return source_id(parts[1]), parts[2]


def unique_keys(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Unexpected duplicate Azure or registry field")
    return result


def named(items):
    return unique_keys([(item["name"], item) for item in items or []])


def digest(key):
    return sha256(key.encode("ascii")).hexdigest()


def secret_name(slot):
    return f"kpi-source-{slot:02d}"


def secret_mounts(names, functions=KEY_FUNCTIONS):
    return [{"secretRef": name, "path": f"functions.{function}.{name}"}
            for name in sorted(names) for function in functions]


def registry(env, setting):
    value = json.loads(env.get(setting, {}).get("value", "{}"), object_pairs_hook=unique_keys)
    require(isinstance(value, dict) and len(value) <= SLOT_COUNT, "Invalid KPI registry")
    return value


def update_setting(container, env, setting, data):
    item = {"name": setting, "value": json.dumps(data, separators=(",", ":"), sort_keys=True)}
    if setting in env:
        env[setting].update(item)
    else:
        container["env"].append(item)


def configuration_parts(properties, secret_values):
    configuration = deepcopy(properties["configuration"])
    template = deepcopy(properties["template"])
    container, = template["containers"]
    env = named(container["env"])
    sources, claims = registry(env, SOURCE_SETTING), registry(env, CLAIM_SETTING)
    mounted = named(template.get("volumes")).get(KEY_VOLUME)
    descriptors = named(configuration.get("secrets"))
    slots, expected = set(), {}
    for source, item in sources.items():
        source_id(source)
        require(isinstance(item, dict) and item.keys() == {"slot", "key_sha256"}, "Invalid KPI source")
        slot = item["slot"]
        require(type(slot) is int and 0 <= slot < SLOT_COUNT and slot not in slots, "Invalid KPI slot")
        slots.add(slot)
        name, check = secret_name(slot), item["key_sha256"]
        value = secret_values.get(name)
        require(isinstance(value, str) and TOKEN.fullmatch(value) and isinstance(check, str)
                and DIGEST.fullmatch(check) and compare_digest(digest(value), check),
                "Existing KPI credential missing or inconsistent")
        expected[name] = value
    require(len(set(expected.values())) == len(expected), "Duplicate KPI credentials")
    for source, claim in claims.items():
        require(source in sources and isinstance(claim, dict)
                and claim.keys() == {"proof_sha256", "expires_at"}
                and isinstance(claim["proof_sha256"], str) and DIGEST.fullmatch(claim["proof_sha256"])
                and type(claim["expires_at"]) is int and claim["expires_at"] > 0, "Invalid existing KPI claim")
    require(descriptors.keys() == expected.keys() == secret_values.keys()
            and all(not item.get("keyVaultUrl") and not item.get("identity") for item in descriptors.values()),
            "Unexpected secrets in the KPI receiver")
    mounts = [item for item in container.get("volumeMounts") or [] if item["volumeName"] == KEY_VOLUME]
    if expected:
        expected_mounts = (secret_mounts(expected), secret_mounts(expected, KEY_FUNCTIONS[:1]))
        require(mounted is not None and mounted.get("storageType") == "Secret"
                and mounts == [KEY_MOUNT]
                and any(sorted(mounted.get("secrets") or [], key=lambda item: item["path"])
                        == sorted(candidate, key=lambda item: item["path"]) for candidate in expected_mounts),
                "Unexpected KPI key volume or mounts")
    else:
        require(mounted is None and not mounts, "Unexpected empty KPI key mount")
    return configuration, template, container, env, sources, claims


def write_registries(parts, secret_values):
    configuration, template, container, env, sources, claims = parts
    configuration["secrets"] = [{"name": name, "value": value} for name, value in sorted(secret_values.items())]
    volumes = [item for item in template.get("volumes") or [] if item["name"] != KEY_VOLUME]
    mounts = [item for item in container.get("volumeMounts") or [] if item["volumeName"] != KEY_VOLUME]
    if secret_values:
        volumes.append({"name": KEY_VOLUME, "storageType": "Secret",
                        "secrets": secret_mounts(secret_values)})
        mounts.append(dict(KEY_MOUNT))
    template["volumes"], container["volumeMounts"] = volumes, mounts
    update_setting(container, env, SOURCE_SETTING, sources)
    update_setting(container, env, CLAIM_SETTING, claims)
    return {"configuration": configuration, "template": template}


def approve_configuration(properties, secret_values, occupied_slots, code, now, new_key):
    source, proof_digest = pairing_request(code)
    require(type(now) is int and now > 0, "Invalid approval time")
    require(isinstance(new_key, str) and TOKEN.fullmatch(new_key) and new_key not in secret_values.values(),
            "Invalid or repeated new KPI credential")
    parts = configuration_parts(properties, secret_values)
    sources, claims = parts[-2:]
    require(source not in sources, "Installation already has a KPI approval")
    occupied_slots = set(occupied_slots) | {item["slot"] for item in sources.values()}
    slot = next((candidate for candidate in range(SLOT_COUNT) if candidate not in occupied_slots), None)
    require(slot is not None, "No empty KPI slot without retained data")
    sources[source] = {"slot": slot, "key_sha256": digest(new_key)}
    claims[source] = {"proof_sha256": proof_digest, "expires_at": now + CLAIM_SECONDS}
    return write_registries(parts, {**secret_values, secret_name(slot): new_key})


def revoke_configuration(properties, secret_values, source):
    source_id(source)
    parts = configuration_parts(properties, secret_values)
    sources, claims = parts[-2:]
    require(source in sources, "Installation has no KPI approval")
    slot = sources.pop(source)["slot"]
    claims.pop(source, None)
    return write_registries(parts, {name: key for name, key in secret_values.items() if name != secret_name(slot)})


def az(*arguments, output="json"):
    executable = which("az")
    require(executable, "Azure CLI is required")
    command = [executable]
    if os.name == "nt" and Path(executable).suffix.lower() == ".cmd":
        command = [str(Path(executable).parents[1] / "python.exe"), "-IBm", "azure.cli"]
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("AZURE_STORAGE_")}
    environment.update(AZ_INSTALLER="MSI", AZURE_CORE_COLLECT_TELEMETRY="no")
    result = subprocess.run([*command, *arguments, "--subscription", SUBSCRIPTION, "--only-show-errors",
                             "--output", output], capture_output=True, text=True, timeout=120, env=environment)
    require(result.returncode == 0, "Azure CLI operation failed. Check Entra login and scoped permissions")
    return result.stdout.strip()


def owner_token():
    account = json.loads(az("account", "show", "--query", "{id:id,tenant:tenantId,state:state,type:user.type}"))
    require(account == {"id": SUBSCRIPTION, "tenant": TENANT, "state": "Enabled", "type": "user"},
            "Azure CLI login is outside the authorized owner scope")
    token = az("account", "get-access-token", "--resource", f"https://{ARM_HOST}/",
               "--query", "accessToken", output="tsv")
    require(re.fullmatch(r"[A-Za-z0-9._-]{64,65536}", token), "Azure CLI returned an invalid ARM token")
    return token


def arm(token, method, suffix="", payload=None, etag=None):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if etag:
        headers["If-Match"] = etag
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    connection = HTTPSConnection(ARM_HOST, timeout=40)
    try:
        connection.request(method, f"{APP_ID}{suffix}?api-version={API_VERSION}", body, headers)
        response = connection.getresponse()
        require(response.status in (200, 201, 202, 204), f"Azure ARM returned HTTP {response.status}")
        if method == "PATCH":
            return None, None
        data = response.read(1024 * 1024 + 1)
        require(len(data) <= 1024 * 1024, "Azure returned an overlong control-plane response")
        return json.loads(data, object_pairs_hook=unique_keys), response.getheader("ETag")
    finally:
        connection.close()


def validate_app(app):
    properties = app["properties"]
    configuration, template = properties["configuration"], properties["template"]
    container, = template["containers"]
    ingress, scale, env = configuration["ingress"], template["scale"], named(container["env"])
    identity = app["identity"]
    identity_types = {label.strip() for label in identity["type"].split(",")}
    require(app["id"].lower() == APP_ID.lower() and app["kind"] == "functionapp"
            and app["location"].lower() in ("germanywestcentral", "germany west central")
            and app["tags"].get("purpose") == "kiss-kpi-https-intake"
            and properties["environmentId"].lower() == ENVIRONMENT_ID.lower()
            and properties["workloadProfileName"] == "Consumption"
            and identity_types == {"SystemAssigned", "UserAssigned"}
            and {name.lower() for name in identity["userAssignedIdentities"]} == {IDENTITY_ID.lower()}
            and configuration["activeRevisionsMode"].lower() == "single"
            and ingress["fqdn"] == APP_HOST and ingress["external"] is True
            and ingress["allowInsecure"] is False and ingress["targetPort"] == 8080
            and scale["minReplicas"] == 0 and scale["maxReplicas"] == 1
            and IMAGE.fullmatch(container["image"]) and env["AzureWebJobsSecretStorageType"]["value"] == "containerapps"
            and env["AzureWebJobsStorage__accountName"]["value"] == "stswfkpiruntime"
            and env["AzureWebJobsStorage__credential"]["value"] == "managedidentity" and "AzureWebJobsStorage" not in env
            and env["KPI_STORAGE_ACCOUNT_URL"]["value"] == f"https://{METRICS_ACCOUNT}.blob.core.windows.net/"
            and env["FUNCTIONS_REQUEST_BODY_SIZE_LIMIT"]["value"] == "262144",
            "Live receiver differs from the authorized production app or its security settings")
    require(SOURCE_SETTING in env and CLAIM_SETTING in env,
            "The KPI claim receiver is not deployed")
    return properties


def ready_revision(properties):
    revision = properties.get("latestReadyRevisionName")
    require(isinstance(revision, str) and re.fullmatch(re.escape(APP_NAME) + r"--[a-z0-9-]+", revision)
            and properties.get("latestRevisionName") == revision and properties["provisioningState"] == "Succeeded",
            "The latest receiver revision is not ready")
    return revision


def read_secrets(token):
    document, _ = arm(token, "POST", "/listSecrets")
    return {name: descriptor["value"] for name, descriptor in named(document["value"]).items()}


def occupied_slots():
    slots = set()
    for prefix in SNAPSHOT_PREFIXES:
        names = json.loads(az("storage", "blob", "list", "--account-name", METRICS_ACCOUNT, "--container-name",
                              "kpi-snapshots", "--prefix", prefix, "--num-results", "*", "--auth-mode", "login",
                              "--query", "[].name"))
        require(isinstance(names, list) and all(isinstance(name, str) for name in names),
                "Azure returned an invalid KPI storage inventory")
        matches = (re.match(r"(\d{2})(?:/|$)", name[len(prefix):], re.ASCII)
                   for name in names if name.startswith(prefix))
        slots.update(int(match[1]) for match in matches if match is not None)
    return slots


def expected_settings(properties):
    result = deepcopy({key: properties[key] for key in ("configuration", "template")})
    configuration, template = result["configuration"], result["template"]
    configuration["secrets"] = sorted(named(configuration.get("secrets")))
    configuration["ingress"].pop("traffic", None)
    container, = template["containers"]
    container["env"] = named(container["env"])
    container["volumeMounts"] = container.get("volumeMounts") or []
    template["volumes"] = template.get("volumes") or []
    return result


def change_approval(action, argument):
    source = pairing_request(argument)[0] if action == "approve" else source_id(argument)
    token = owner_token()
    app, etag = arm(token, "GET")
    properties = validate_app(app)
    ready_revision(properties)
    secrets = read_secrets(token)
    if action == "approve":
        update = approve_configuration(properties, secrets, occupied_slots(), argument, int(time.time()),
                                       token_urlsafe(32))
    else:
        update = revoke_configuration(properties, secrets, source)
    current, current_etag = arm(token, "GET")
    require(current == app and current_etag == etag, "Receiver changed during approval preflight. Retry after review")
    # ACA does not document atomic compare-and-swap when ARM supplies no ETag.
    suffix = "kpi" + uuid4().hex[:12]
    update["template"]["revisionSuffix"] = suffix
    revision = f"{APP_NAME}--{suffix}"
    arm(token, "PATCH", payload={"properties": update}, etag=current_etag)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        result, _ = arm(token, "GET")
        after = validate_app(result)
        require(after["provisioningState"] not in ("Failed", "Canceled"), "Azure did not activate the KPI revision")
        if after.get("latestReadyRevisionName") == revision and after["provisioningState"] == "Succeeded":
            require(ready_revision(after) == revision and result["identity"] == app["identity"]
                    and expected_settings(after) == expected_settings(update),
                    "Ready receiver differs from the requested change. Inspect Azure before retrying")
            live_secrets = read_secrets(token)
            require(live_secrets == {item["name"]: item["value"] for item in update["configuration"]["secrets"]},
                    "Receiver secret readback differs from the requested change")
            return {"action": action, "installation": source, "revision": revision}
        time.sleep(5)
    raise ApprovalError("Azure did not confirm the requested revision. Inspect Azure before retrying")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("approve", "revoke"))
    parser.add_argument("installation", help="Public pairing code to approve or installation UUID to revoke")
    args = parser.parse_args(argv)
    try:
        result = change_approval(args.action, args.installation)
    except ApprovalError as error:
        parser.exit(1, f"{error}\n")
    except (HTTPException, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, RecursionError):
        parser.exit(1, "KPI approval could not be verified. Inspect Azure before retrying.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
