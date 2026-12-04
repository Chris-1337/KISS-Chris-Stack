#!/usr/bin/env python3
"""Keep the npm CLI and the persistent managed daemon on the same exact build."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

PINNED_VERSION = "0.172.0"


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate daemon setting")
        result[key] = value
    return result


def disable_auto_update(codex_home):
    home = Path(codex_home).absolute()
    target = home / "app-server-daemon/settings.json"
    for path in (home, *home.parents, target.parent, target):
        if path.is_symlink():
            raise ValueError("Linked daemon settings are unsafe")
    target.parent.mkdir(parents=True, exist_ok=True)
    settings = json.loads(target.read_text(), object_pairs_hook=unique_object) if target.exists() else {}
    if not isinstance(settings, dict) or not isinstance(settings.get("updater", {}), dict):
        raise ValueError("Daemon settings and updater must be JSON objects")
    if settings.get("updater", {}).get("autoUpdateEnabled") is False:
        return target
    settings.setdefault("updater", {})["autoUpdateEnabled"] = False
    descriptor, temporary = tempfile.mkstemp(prefix=".settings-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(settings, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target


def verify_runtime(cli_binary, daemon_binary, expected=PINNED_VERSION):
    identities = []
    for binary in (Path(cli_binary), Path(daemon_binary)):
        version = subprocess.run([str(binary), "--version"], check=True, capture_output=True,
                                 text=True, timeout=15).stdout.strip()
        if version != "codex-cli " + expected:
            raise ValueError("Codex runtime version differs from the exact pin")
        identities.append({"path": str(binary.resolve()), "version": version,
                           "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()})
    if identities[0]["sha256"] != identities[1]["sha256"]:
        raise ValueError("Same-version Codex runtimes have different executable bytes")
    return {"pin": expected, "cli": identities[0], "daemon": identities[1]}


def cli_native_binary():
    launcher = Path(shutil.which("codex") or "/missing-codex").resolve(strict=True)
    package = launcher.parent.parent
    machine = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    if platform.system() != "Linux" or machine is None:
        raise RuntimeError("Remote runtime reconciliation requires a supported Linux npm package")
    triple = platform.machine() + "-unknown-linux-musl"
    vendors = [package / "node_modules/@openai" / ("codex-linux-" + machine) / "vendor" / triple,
               package / "vendor" / triple]
    candidates = [vendor / relative for vendor in vendors for relative in ("bin/codex", "codex/codex")]
    return next((path for path in candidates if path.is_file()), candidates[0])


def check_runtime(home):
    settings = home / "app-server-daemon/settings.json"
    data = json.loads(settings.read_text(), object_pairs_hook=unique_object)
    if data.get("updater", {}).get("autoUpdateEnabled") is not False:
        raise RuntimeError("Managed daemon auto-update is enabled")
    channel = home / "packages/app-server-daemon/auto-update-version"
    if channel.exists():
        raise RuntimeError("Managed daemon still follows an automatic release channel")
    result = verify_runtime(cli_native_binary(), home / "packages/app-server-daemon/current/codex")
    result["autoUpdateEnabled"] = False
    result["automaticChannel"] = False
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("reconcile", "check"))
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    if args.mode == "reconcile":
        disable_auto_update(home)
        subprocess.run(["codex", "app-server", "daemon", "update", "--from-cli", "--yes"],
                       check=True, timeout=120)
    print(json.dumps(check_runtime(home)))


if __name__ == "__main__":
    main()
