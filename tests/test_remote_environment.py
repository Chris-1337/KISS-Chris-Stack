"""Prepare an isolated SSH target without using Docker or host credentials."""

import base64
import importlib.util
import json
import os
import runpy
import shutil
import struct
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

HELPER = Path(__file__).parents[1] / "containers/remote/prepare.py"
REAL_RUN = subprocess.run
REMOTE = HELPER.parent


def public_key():
    algorithm = b"ssh-ed25519"
    blob = (
        struct.pack(">I", len(algorithm))
        + algorithm
        + struct.pack(">I", 32)
        + b"k" * 32
    )
    return "ssh-ed25519 " + base64.b64encode(blob).decode() + " container-host"


@pytest.fixture
def helper():
    assert HELPER.is_file(), "The isolated target needs its bootstrap helper"
    spec = importlib.util.spec_from_file_location(
        "remote_environment_under_test", HELPER
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.delenv("KISS_SSH_PORT", raising=False)
    home = tmp_path / "host-home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh/config").write_text(
        "Host personal\n  HostName example.invalid\n"
    )
    (home / ".ssh/id_ed25519").write_text("host private credential")
    (home / ".git-credentials").write_text("host git credential")
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "remote workspace"
    root.mkdir()
    (root / "compose.yaml").write_text("services: {}\n")
    return root, home


def mock_commands(monkeypatch, root, host_key=None, docker_failure=False):
    calls = []

    def run(argv, **kwargs):
        argv = list(map(str, argv))
        calls.append(argv)
        assert not kwargs.get(
            "shell"
        ), "Paths and commands must use argv, never a shell"
        if argv[0] == "ssh-keygen":
            key = Path(argv[argv.index("-f") + 1])
            assert key.parent == root / ".runtime"
            if "-y" in argv:
                assert (
                    key.is_file()
                ), "Public-key recovery must read the existing private key"
                return subprocess.CompletedProcess(
                    argv, 0, public_key() + "\n", ""
                )
            key.write_text("new dedicated private key")
            key.with_suffix(key.suffix + ".pub").write_text(public_key() + "\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        compose = ["docker", "compose", "-f", str(root / "compose.yaml")]
        if argv == compose + ["up", "-d", "--build"]:
            if docker_failure:
                raise subprocess.CalledProcessError(
                    17, argv, stderr="Docker is unavailable"
                )
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv == compose + [
            "exec",
            "-T",
            "agent",
            "cat",
            "/var/lib/kiss-ssh/ssh_host_ed25519_key.pub",
        ]:
            return subprocess.CompletedProcess(
                argv,
                0,
                (public_key() if host_key is None else host_key) + "\n",
                "",
            )
        pytest.fail(f"Unexpected external command: {argv}")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def snapshot(root):
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_remote_cli_and_image_are_exactly_pinned_to_supported_runtime():
    dockerfile = (REMOTE / "Dockerfile").read_text()
    compose = (REMOTE / "compose.yaml").read_text()
    assert "ARG CODEX_VERSION=0.172.0\n" in dockerfile
    assert "image: kiss-chris-stack:codex-0.172.0\n" in compose
    assert "CODEX_VERSION: 0.172.0\n" in compose
    config = tomllib.loads((REMOTE / "codex-container.toml").read_text())
    assert config["approval_policy"] == "on-request"
    assert config["cli_auth_credentials_store"] == "file"


@pytest.fixture
def runtime_helper():
    path = REMOTE / "runtime.py"
    assert path.is_file(), "Persistent homes need explicit CLI/daemon reconciliation"
    spec = importlib.util.spec_from_file_location("remote_runtime_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_daemon_update_setting_preserves_existing_home(runtime_helper, tmp_path):
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "auth.json").write_bytes(b"protected-auth-sentinel")
    (home / "config.toml").write_bytes(b"# existing normal hook trust\n")
    settings = home / "app-server-daemon/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"other": {"keep": True}, "updater": {
        "autoUpdateEnabled": True, "checkIntervalSeconds": 999}}))
    before = {p: p.read_bytes() for p in (home / "auth.json", home / "config.toml")}

    runtime_helper.disable_auto_update(home)
    first = settings.read_bytes()
    runtime_helper.disable_auto_update(home)

    assert json.loads(first) == {"other": {"keep": True}, "updater": {
        "autoUpdateEnabled": False, "checkIntervalSeconds": 999}}
    assert settings.read_bytes() == first
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("content", ["broken", "[]", "null", '{"updater":false}',
    '{"updater":null}', '{"updater":{},"updater":{}}'])
def test_unsafe_daemon_settings_fail_without_replacement(runtime_helper, tmp_path, content):
    settings = tmp_path / "app-server-daemon/settings.json"
    settings.parent.mkdir()
    settings.write_text(content)
    with pytest.raises((ValueError, RuntimeError)):
        runtime_helper.disable_auto_update(tmp_path)
    assert settings.read_text() == content


def test_new_daemon_settings_disable_automatic_updates(runtime_helper, tmp_path):
    runtime_helper.disable_auto_update(tmp_path)
    assert json.loads((tmp_path / "app-server-daemon/settings.json").read_text()) == {
        "updater": {"autoUpdateEnabled": False}}


@pytest.mark.skipif(os.name == "nt", reason="Container POSIX symlink boundary")
@pytest.mark.parametrize("link_parent", [False, True])
def test_daemon_settings_reject_links(runtime_helper, tmp_path, link_parent):
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "settings.json"
    protected.write_text('{"keep":true}')
    home = tmp_path / "home"
    home.mkdir()
    if link_parent:
        (home / "app-server-daemon").symlink_to(outside, target_is_directory=True)
    else:
        (home / "app-server-daemon").mkdir()
        (home / "app-server-daemon/settings.json").symlink_to(protected)
    with pytest.raises((ValueError, RuntimeError)):
        runtime_helper.disable_auto_update(home)
    assert protected.read_text() == '{"keep":true}'


@pytest.mark.parametrize("cli_version,daemon_version,same_bytes,passes", [
    ("0.172.0", "0.172.0", True, True),
    ("0.166.0", "0.172.0", True, False),
    ("0.172.0", "0.173.0", True, False),
    ("0.172.0", "0.172.0", False, False),
    ("0.172.0-dev", "0.172.0", True, False),
])
def test_exact_runtime_identity_fails_closed(runtime_helper, tmp_path, monkeypatch,
        cli_version, daemon_version, same_bytes, passes):
    cli, daemon = tmp_path / "cli", tmp_path / "daemon"
    cli.write_bytes(b"native codex binary")
    daemon.write_bytes(cli.read_bytes() if same_bytes else b"different same-version binary")
    versions = {str(cli): cli_version, str(daemon): daemon_version}

    def run(argv, **kwargs):
        assert list(map(str, argv))[1:] == ["--version"]
        return subprocess.CompletedProcess(argv, 0, "codex-cli " + versions[str(argv[0])] + "\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    if passes:
        runtime_helper.verify_runtime(cli, daemon)
    else:
        with pytest.raises((ValueError, RuntimeError)):
            runtime_helper.verify_runtime(cli, daemon)


def test_fresh_preparation_creates_dedicated_key_and_pinned_target(
    helper, target, monkeypatch
):
    root, home = target
    original_credentials = snapshot(home)
    calls = mock_commands(monkeypatch, root)

    helper.prepare(root)

    runtime = root / ".runtime"
    assert (runtime / "id_ed25519").read_text() == "new dedicated private key"
    assert (runtime / "id_ed25519.pub").is_file()
    assert (
        runtime / "known_hosts"
    ).read_text() == "[127.0.0.1]:2222 " + " ".join(
        public_key().split()[:2]
    ) + "\n"
    assert (runtime / "ssh_config").is_file()
    if os.name != "nt":
        assert (runtime.stat().st_mode & 0o077) == 0
        assert ((runtime / "id_ed25519").stat().st_mode & 0o077) == 0
    assert snapshot(home) == original_credentials
    assert all(
        b"host private credential" not in data
        and b"host git credential" not in data
        for data in snapshot(root).values()
    )
    assert sum(argv[0] == "ssh-keygen" for argv in calls) == 1
    assert (
        calls.index(
            [
                "docker",
                "compose",
                "-f",
                str(root / "compose.yaml"),
                "up",
                "-d",
                "--build",
            ]
        )
        < len(calls) - 1
    )


@pytest.mark.parametrize(
    "quoted",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                os.name == "nt", reason="Windows filenames cannot contain quotes"
            ),
        ),
    ],
)
def test_ssh_config_is_usable_with_space_and_quote_paths(
    helper, target, monkeypatch, quoted
):
    root, _ = target
    if quoted:
        quoted_root = root.with_name(root.name + ' "quoted"')
        root.rename(quoted_root)
        root = quoted_root
    mock_commands(monkeypatch, root)
    helper.prepare(root)
    ssh = shutil.which("ssh")
    assert ssh, "OpenSSH is required to validate the generated SSH config"

    result = REAL_RUN(
        [ssh, "-G", "-F", str(root / ".runtime/ssh_config"), "kiss-container"],
        check=True,
        capture_output=True,
        text=True,
    )
    settings = dict(line.split(" ", 1) for line in result.stdout.splitlines())

    assert settings["hostname"] == "127.0.0.1"
    assert settings["port"] == "2222"
    assert settings["user"] == "node"
    assert settings["identityagent"] == "none"
    assert settings["identitiesonly"] == "yes"
    assert settings["stricthostkeychecking"] == "true"
    assert settings["identityfile"] == str(root / ".runtime/id_ed25519")
    assert settings["userknownhostsfile"].strip('"') == str(
        root / ".runtime/known_hosts"
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows private-key ACL check")
def test_native_windows_key_has_private_acl(helper, target, monkeypatch):
    root, _ = target
    mock_commands(monkeypatch, root)
    mocked_run = subprocess.run

    def run(argv, **kwargs):
        if argv[0] == "ssh-keygen":
            return REAL_RUN(argv, **kwargs)
        return mocked_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    helper.prepare(root)
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    assert powershell, "PowerShell is required to inspect native Windows ACLs"
    script = """
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $env:KISS_TEST_PRIVATE_KEY
[pscustomobject]@{
    User = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    Owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    Grants = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.AccessControlType -eq 'Allow' } |
        ForEach-Object { $_.IdentityReference.Value })
} | ConvertTo-Json -Compress
"""
    result = REAL_RUN(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "KISS_TEST_PRIVATE_KEY": str(root / ".runtime/id_ed25519")},
        check=True,
        capture_output=True,
        text=True,
    )
    acl = json.loads(result.stdout)
    assert acl["Owner"] == acl["User"]
    assert acl["User"] in acl["Grants"]
    assert set(acl["Grants"]) <= {acl["User"], "S-1-5-18", "S-1-5-32-544"}


@pytest.mark.parametrize("public_key_exists", [True, False])
def test_repeated_preparation_preserves_existing_private_key(
    helper, target, monkeypatch, public_key_exists
):
    root, _ = target
    runtime = root / ".runtime"
    runtime.mkdir(mode=0o700)
    private_key = runtime / "id_ed25519"
    private_key.write_bytes(b"existing dedicated private key\n")
    private_key.chmod(0o600)
    if public_key_exists:
        private_key.with_suffix(".pub").write_text(public_key() + "\n")
    calls = mock_commands(monkeypatch, root)

    helper.prepare(root)
    first = snapshot(runtime)
    helper.prepare(root)

    assert private_key.read_bytes() == b"existing dedicated private key\n"
    assert private_key.with_suffix(".pub").is_file()
    assert snapshot(runtime) == first
    assert all("-y" in argv for argv in calls if argv[0] == "ssh-keygen")


@pytest.mark.parametrize(
    "host_key",
    [
        "not a public key",
        "ssh-ed25519 !!!",
        "ssh-rsa AAAA",
        public_key() + "\nssh-ed25519 AAAA",
    ],
)
def test_malformed_host_key_cannot_publish_ssh_target(
    helper, target, monkeypatch, host_key
):
    root, _ = target
    mock_commands(monkeypatch, root, host_key=host_key)

    with pytest.raises((ValueError, RuntimeError)):
        helper.prepare(root)

    assert not (root / ".runtime/known_hosts").exists()
    assert not (root / ".runtime/ssh_config").exists()


def test_docker_start_failure_propagates_without_publishing_ssh_target(
    helper, target, monkeypatch
):
    root, _ = target
    calls = mock_commands(monkeypatch, root, docker_failure=True)

    with pytest.raises(subprocess.CalledProcessError) as error:
        helper.prepare(root)

    assert error.value.returncode == 17
    assert not any("exec" in argv for argv in calls)
    assert not (root / ".runtime/known_hosts").exists()
    assert not (root / ".runtime/ssh_config").exists()


def test_explicit_port_is_pinned_in_generated_ssh_target(
    helper, target, monkeypatch
):
    root, _ = target
    monkeypatch.setenv("KISS_SSH_PORT", "2223")
    mock_commands(monkeypatch, root)

    helper.prepare(root)

    assert (
        (root / ".runtime/known_hosts")
        .read_text()
        .startswith("[127.0.0.1]:2223 ")
    )
    ssh = shutil.which("ssh")
    assert ssh, "OpenSSH is required to validate the generated SSH config"
    result = REAL_RUN(
        [ssh, "-G", "-F", str(root / ".runtime/ssh_config"), "kiss-container"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "port 2223\n" in result.stdout


@pytest.mark.parametrize("port", ["", "0", "65536", "abc", "22.5"])
def test_invalid_port_fails_before_side_effects(
    helper, target, monkeypatch, port
):
    root, _ = target
    monkeypatch.setenv("KISS_SSH_PORT", port)
    calls = mock_commands(monkeypatch, root)

    with pytest.raises(ValueError):
        helper.prepare(root)

    assert calls == []
    assert not (root / ".runtime").exists()


def test_cli_defaults_to_script_directory(
    helper, target, tmp_path, monkeypatch
):
    root, _ = target
    script = root / "prepare.py"
    shutil.copyfile(HELPER, script)
    mock_commands(monkeypatch, root)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [str(script)])

    runpy.run_path(str(script), run_name="__main__")

    assert (root / ".runtime/ssh_config").is_file()
    assert not (tmp_path / ".runtime").exists()


@pytest.mark.parametrize(
    "name", ["unsafe$path", "unsafe\npath", "unsafe\rpath"]
)
def test_unsafe_ssh_paths_fail_before_creating_credentials(
    helper, tmp_path, monkeypatch, name
):
    root = tmp_path / name
    calls = mock_commands(monkeypatch, root)

    with pytest.raises(ValueError, match="SSH config paths"):
        helper.prepare(root)

    assert calls == []
    assert not root.exists()


@pytest.mark.parametrize("blob", [b"short", b"x" * 51])
def test_encoded_but_invalid_host_key_cannot_be_pinned(
    helper, target, monkeypatch, blob
):
    root, _ = target
    mock_commands(
        monkeypatch,
        root,
        host_key="ssh-ed25519 " + base64.b64encode(blob).decode(),
    )

    with pytest.raises(ValueError, match="invalid Ed25519"):
        helper.prepare(root)

    assert not (root / ".runtime/known_hosts").exists()
    assert not (root / ".runtime/ssh_config").exists()


def test_host_key_startup_race_recovers_without_replacing_identity(
    helper, target, monkeypatch
):
    root, _ = target
    mock_commands(monkeypatch, root)
    original_run = subprocess.run
    attempts, sleeps = [], []

    def run(argv, **kwargs):
        if "exec" in argv:
            attempts.append(argv)
            if len(attempts) == 1:
                raise subprocess.TimeoutExpired(argv, timeout=5)
        return original_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    helper.prepare(root)

    assert len(attempts) == 2
    assert sleeps == [1]
    assert (
        root / ".runtime/id_ed25519"
    ).read_text() == "new dedicated private key"
    assert (root / ".runtime/ssh_config").is_file()


@pytest.mark.parametrize("timeout", [False, True])
def test_unavailable_host_key_has_a_bounded_failure(
    helper, target, monkeypatch, timeout
):
    root, _ = target
    mock_commands(monkeypatch, root)
    original_run = subprocess.run
    attempts, sleeps = [], []

    def run(argv, **kwargs):
        if "exec" in argv:
            attempts.append(argv)
            if timeout:
                raise subprocess.TimeoutExpired(argv, timeout=5)
            raise subprocess.CalledProcessError(1, argv)
        return original_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    with pytest.raises(RuntimeError, match="unavailable after 10 attempts"):
        helper.prepare(root)

    assert len(attempts) == 10
    assert len(sleeps) == 9
    assert not (root / ".runtime/known_hosts").exists()
    assert not (root / ".runtime/ssh_config").exists()
