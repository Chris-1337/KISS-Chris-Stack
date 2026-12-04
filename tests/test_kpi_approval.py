import hashlib
import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SOURCE_ID = "6a33ce87-f702-432b-8189-7c604b58fe31"
OLD_SOURCE_ID = "0006bfdb-dfa0-45a9-a4f5-c69f2558ca88"
PROOF_DIGEST = "abc0" * 16
PAIRING_CODE = f"kpi1.{SOURCE_ID}.{PROOF_DIGEST}"
NEW_KEY = "A" * 43
OLD_KEY = "Q" * 43
NOW = 1_798_428_800


def approval_module(monkeypatch):
    assert (SCRIPTS / "kpi_approval.py").is_file(), "central KPI approval operator is missing"
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("kpi_approval")


def key_digest(key):
    return hashlib.sha256(key.encode("ascii")).hexdigest()


@pytest.fixture
def deployment():
    registration = {OLD_SOURCE_ID: {"slot": 1, "key_sha256": key_digest(OLD_KEY)}}
    claims = {OLD_SOURCE_ID: {"proof_sha256": "0" * 64, "expires_at": NOW + 60}}
    return {
        "configuration": {
            "ingress": {"external": True, "allowInsecure": False, "targetPort": 8080},
            "secrets": [{"name": "kpi-source-01"}],
        },
        "template": {
            "scale": {"minReplicas": 0, "maxReplicas": 1},
            "containers": [{
                "name": "ca-swf-kpi-marv1n",
                "image": "registry.invalid/kpi-receiver@sha256:" + "a" * 64,
                "env": [
                    {"name": "AzureWebJobsSecretStorageType", "value": "containerapps"},
                    {"name": "KPI_SOURCE_REGISTRY", "value": json.dumps(registration)},
                    {"name": "KPI_CLAIM_REGISTRY", "value": json.dumps(claims)},
                    {"name": "FUNCTIONS_REQUEST_BODY_SIZE_LIMIT", "value": "262144"},
                ],
                "volumeMounts": [{"volumeName": "functions-keys", "mountPath": "/run/secrets/functions-keys"}],
            }],
            "volumes": [{
                "name": "functions-keys", "storageType": "Secret", "secrets": [{
                    "secretRef": "kpi-source-01", "path": "functions.submit_snapshot.kpi-source-01",
                }],
            }],
        },
    }


def test_pairing_code_decodes_canonical_source_and_digest(monkeypatch):
    assert approval_module(monkeypatch).pairing_request(PAIRING_CODE) == (SOURCE_ID, PROOF_DIGEST)


@pytest.mark.parametrize("code", [
    "kpi2." + SOURCE_ID + "." + PROOF_DIGEST,
    "kpi1." + SOURCE_ID.upper() + "." + PROOF_DIGEST,
    "kpi1." + SOURCE_ID + "." + PROOF_DIGEST.upper(),
    "kpi1." + SOURCE_ID + "." + PROOF_DIGEST[:-1],
    PAIRING_CODE + "\n",
], ids=["unsupported-version", "noncanonical-source", "uppercase-digest", "truncated-digest", "trailing-newline"])
def test_malformed_pairing_code_is_rejected(monkeypatch, code):
    with pytest.raises(ValueError):
        approval_module(monkeypatch).pairing_request(code)


def test_approval_adds_one_slot_and_preserves_live_deployment(monkeypatch, deployment, capsys):
    before = deepcopy(deployment)
    old_secrets = {"kpi-source-01": OLD_KEY}
    result = approval_module(monkeypatch).approve_configuration(
        deployment, old_secrets, {0, 2}, PAIRING_CODE, NOW, NEW_KEY
    )

    assert deployment == before
    assert old_secrets == {"kpi-source-01": OLD_KEY}
    assert result.keys() == {"configuration", "template"}
    configuration, template = result["configuration"], result["template"]
    assert configuration["ingress"] == before["configuration"]["ingress"]
    assert template["scale"] == before["template"]["scale"]
    assert {item["name"]: item["value"] for item in configuration["secrets"]} == {
        "kpi-source-01": OLD_KEY, "kpi-source-03": NEW_KEY,
    }
    container, = template["containers"]
    old_container, = before["template"]["containers"]
    assert container["image"] == old_container["image"]
    assert container["volumeMounts"] == old_container["volumeMounts"]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["AzureWebJobsSecretStorageType"] == "containerapps"
    assert env["FUNCTIONS_REQUEST_BODY_SIZE_LIMIT"] == "262144"
    assert json.loads(env["KPI_SOURCE_REGISTRY"]) == {
        OLD_SOURCE_ID: {"slot": 1, "key_sha256": key_digest(OLD_KEY)},
        SOURCE_ID: {"slot": 3, "key_sha256": key_digest(NEW_KEY)},
    }
    claims = json.loads(env["KPI_CLAIM_REGISTRY"])
    assert claims[OLD_SOURCE_ID] == {"proof_sha256": "0" * 64, "expires_at": NOW + 60}
    assert claims[SOURCE_ID].keys() == {"proof_sha256", "expires_at"}
    assert claims[SOURCE_ID]["proof_sha256"] == PROOF_DIGEST
    assert NOW < claims[SOURCE_ID]["expires_at"] <= NOW + 86_400
    volume, = template["volumes"]
    assert volume["name"] == "functions-keys"
    assert volume["storageType"] == "Secret"
    assert {(item["secretRef"], item["path"]) for item in volume["secrets"]} == {
        ("kpi-source-01", "functions.submit_snapshot.kpi-source-01"),
        ("kpi-source-01", "functions.submit_model_snapshot.kpi-source-01"),
        ("kpi-source-03", "functions.submit_snapshot.kpi-source-03"),
        ("kpi-source-03", "functions.submit_model_snapshot.kpi-source-03"),
    }
    output = capsys.readouterr()
    assert NEW_KEY not in output.out + output.err
    assert OLD_KEY not in output.out + output.err


def test_approval_and_revocation_mount_the_same_key_for_both_snapshot_functions(monkeypatch, deployment):
    approval = approval_module(monkeypatch)
    deployment["template"]["containers"][0]["env"].append(
        {"name": "UNRELATED_SETTING", "value": "preserve-me"})
    approved = approval.approve_configuration(
        deployment, {"kpi-source-01": OLD_KEY}, {0, 2}, PAIRING_CODE, NOW, NEW_KEY
    )
    configuration, template = approved["configuration"], approved["template"]
    container, = template["containers"]
    volume, = template["volumes"]
    assert {(item["secretRef"], item["path"]) for item in volume["secrets"]} == {
        ("kpi-source-01", "functions.submit_snapshot.kpi-source-01"),
        ("kpi-source-01", "functions.submit_model_snapshot.kpi-source-01"),
        ("kpi-source-03", "functions.submit_snapshot.kpi-source-03"),
        ("kpi-source-03", "functions.submit_model_snapshot.kpi-source-03"),
    }
    assert {item["name"]: item["value"] for item in configuration["secrets"]} == {
        "kpi-source-01": OLD_KEY, "kpi-source-03": NEW_KEY,
    }
    assert sum(item["value"] == NEW_KEY for item in configuration["secrets"]) == 1
    assert {item["name"]: item["value"] for item in container["env"]}["UNRELATED_SETTING"] == "preserve-me"

    revoked = approval.revoke_configuration(approved, {"kpi-source-01": OLD_KEY, "kpi-source-03": NEW_KEY},
                                            SOURCE_ID)
    volume, = revoked["template"]["volumes"]
    assert {item["secretRef"] for item in volume["secrets"]} == {"kpi-source-01"}
    assert {item["path"] for item in volume["secrets"]} == {
        "functions.submit_snapshot.kpi-source-01",
        "functions.submit_model_snapshot.kpi-source-01",
    }
    assert {item["name"]: item["value"] for item in revoked["configuration"]["secrets"]} == {
        "kpi-source-01": OLD_KEY,
    }
    container, = revoked["template"]["containers"]
    assert {item["name"]: item["value"] for item in container["env"]}["UNRELATED_SETTING"] == "preserve-me"


def test_model_only_historical_slots_remain_occupied_for_approval(monkeypatch):
    approval = approval_module(monkeypatch)
    queried = []

    def list_blobs(*arguments, output="json"):
        prefix = arguments[arguments.index("--prefix") + 1]
        queried.append(prefix)
        return json.dumps([f"{prefix}07/latest.json"] if prefix == "kpi-model-v1/"
                          else [f"{prefix}03/latest.json"])

    monkeypatch.setattr(approval, "az", list_blobs)
    assert approval.occupied_slots() == {3, 7}
    assert set(queried) == {"kpi-v1/", "kpi-model-v1/"}


@pytest.mark.parametrize(("occupied_slots", "code", "old_secrets", "new_key"), [
    (set(range(32)) - {1}, PAIRING_CODE, {"kpi-source-01": OLD_KEY}, NEW_KEY),
    (set(), f"kpi1.{OLD_SOURCE_ID}.{'0' * 64}", {"kpi-source-01": OLD_KEY}, NEW_KEY),
    (set(), f"kpi1.{OLD_SOURCE_ID}.{PROOF_DIGEST}", {"kpi-source-01": OLD_KEY}, NEW_KEY),
    (set(), PAIRING_CODE, {}, NEW_KEY),
    (set(), PAIRING_CODE, {"kpi-source-01": "E" * 43}, NEW_KEY),
    (set(), PAIRING_CODE, {"kpi-source-01": OLD_KEY}, OLD_KEY),
    (set(), PAIRING_CODE, {"kpi-source-01": OLD_KEY}, "short"),
], ids=["no-free-slot", "already-approved", "changed-proof", "missing-old-key", "wrong-old-key", "reused-key", "invalid-key"])
def test_approval_rejects_unsafe_updates(monkeypatch, deployment, occupied_slots, code, old_secrets, new_key):
    before = deepcopy(deployment)
    with pytest.raises(ValueError) as rejected:
        approval_module(monkeypatch).approve_configuration(deployment, old_secrets, occupied_slots, code, NOW, new_key)

    assert deployment == before
    assert NEW_KEY not in str(rejected.value)
    assert OLD_KEY not in str(rejected.value)


@pytest.mark.parametrize(("location", "valid"), [
    ("germanywestcentral", True),
    ("Germany West Central", True),
    ("Germany North", False),
], ids=["region-slug", "arm-display-name", "different-region"])
def test_validate_app_accepts_only_the_authorized_region(monkeypatch, deployment, location, valid):
    approval = approval_module(monkeypatch)
    deployment.update(environmentId=approval.ENVIRONMENT_ID, workloadProfileName="Consumption")
    configuration = deployment["configuration"]
    configuration["activeRevisionsMode"] = "Single"
    configuration["ingress"]["fqdn"] = approval.APP_HOST
    container, = deployment["template"]["containers"]
    container["image"] = "acrswfkpimarv1n.azurecr.io/kpi-receiver@sha256:" + "a" * 64
    container["env"].extend([
        {"name": "AzureWebJobsStorage__accountName", "value": "stswfkpiruntime"},
        {"name": "AzureWebJobsStorage__credential", "value": "managedidentity"},
        {"name": "KPI_STORAGE_ACCOUNT_URL", "value": f"https://{approval.METRICS_ACCOUNT}.blob.core.windows.net/"},
    ])
    app = {
        "id": approval.APP_ID,
        "kind": "functionapp",
        "location": location,
        "tags": {"purpose": "kiss-kpi-https-intake"},
        "identity": {"type": "SystemAssigned, UserAssigned", "userAssignedIdentities": {approval.IDENTITY_ID: {}}},
        "properties": deployment,
    }

    if valid:
        assert approval.validate_app(app) is deployment
    else:
        with pytest.raises(ValueError, match="authorized production app"):
            approval.validate_app(app)


@pytest.mark.parametrize("port", [80, 8081])
def test_validate_app_rejects_unexpected_target_port(monkeypatch, deployment, port):
    approval = approval_module(monkeypatch)
    deployment.update(environmentId=approval.ENVIRONMENT_ID, workloadProfileName="Consumption")
    configuration = deployment["configuration"]
    configuration.update(activeRevisionsMode="Single")
    configuration["ingress"].update(fqdn=approval.APP_HOST, targetPort=port)
    container, = deployment["template"]["containers"]
    container["image"] = "acrswfkpimarv1n.azurecr.io/kpi-receiver@sha256:" + "a" * 64
    container["env"].extend([
        {"name": "AzureWebJobsStorage__accountName", "value": "stswfkpiruntime"},
        {"name": "AzureWebJobsStorage__credential", "value": "managedidentity"},
        {"name": "KPI_STORAGE_ACCOUNT_URL", "value": f"https://{approval.METRICS_ACCOUNT}.blob.core.windows.net/"},
    ])
    app = {
        "id": approval.APP_ID,
        "kind": "functionapp",
        "location": "germanywestcentral",
        "tags": {"purpose": "kiss-kpi-https-intake"},
        "identity": {"type": "SystemAssigned, UserAssigned", "userAssignedIdentities": {approval.IDENTITY_ID: {}}},
        "properties": deployment,
    }

    with pytest.raises(ValueError, match="authorized production app"):
        approval.validate_app(app)
