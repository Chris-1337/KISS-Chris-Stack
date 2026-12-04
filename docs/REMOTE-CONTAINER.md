# Encapsulated execution environment

Keep KISS-Chris-Stack's policies, tools and authentication in a dedicated Docker environment while using the graphical Codex desktop app. This is an optional deployment of the existing plugin, not a separate agent persona or browser UI.

```mermaid
flowchart LR
    App[Codex desktop app] -->|SSH on localhost| Server[Codex in Docker]
    Server --> Plugin[KISS plugin from this checkout]
    Server --> Home[Dedicated home volume]
    Server --> Work[Project volume at /work]
```

The SSH listener is published only on `127.0.0.1:2222`. Password/root login and SSH agent forwarding are disabled. The sole host bind mount contains the dedicated public SSH key, read-only. The private client key stays on the host. Home, project and server host keys use separate named volumes.

The SSH daemon starts as root to protect its server host keys and switch user identities. Authenticated sessions and agent commands run as the unprivileged `node` user. This intentional daemon privilege is separate from allowing root login, which remains disabled.

`sonar-project.properties` grants an explicit exception to `docker:S6471` only for `containers/remote/Dockerfile` because this image runs that SSH daemon. All other rules and quality-gate thresholds remain active. Revisit the exception if the entrypoint, SSH user switching or host-key ownership changes; the daemon still has root privileges inside the container.

## Prepare the environment

Prerequisites on the host: Docker with Compose, Python 3.10+, OpenSSH (`ssh` and `ssh-keygen`), and a Codex desktop app with SSH connections. Node.js, Python, Git and Codex CLI are installed inside the image. The image uses Debian 13 because the pinned Linux ARM64 RTK binary requires a newer glibc than Debian 12 provides.

On macOS, Colima is also supported as the Docker runtime when the Docker CLI and Compose target its running VM. Use the same preparation command below. The user confirmed a successful test on a Mac with Colima.

Clone the repository into your normal repositories directory, outside the host's skill-discovery directories (such as `~/.codex/skills`). This checkout provides the container deployment; install and enable the KISS plugin inside the remote environment. No host KISS skill is required. Run from the repository root:

```sh
python3 containers/remote/prepare.py
```

On Windows PowerShell, use `python containers/remote/prepare.py` with Docker Desktop running Linux containers.

The helper builds and starts the Compose service, creates a dedicated key pair only when missing, reads the server's public host key directly from the container, and writes these local files:

- `containers/remote/.runtime/id_ed25519`: private client key, not mounted.
- `containers/remote/.runtime/id_ed25519.pub`: public key authorized by the server.
- `containers/remote/.runtime/known_hosts`: pinned container host key.
- `containers/remote/.runtime/ssh_config`: connection fragment with absolute paths.

The entire `.runtime/` directory is ignored by Git. Preparation never copies a host Codex configuration or authentication cache, edits `~/.ssh/config`, or trusts plugin hooks. Repeated preparation preserves an existing private key.

If port 2222 is occupied, set `KISS_SSH_PORT` to an available port before preparation and keep that environment setting for future Compose commands. For example, on macOS/Linux:

```sh
KISS_SSH_PORT=2223 python3 containers/remote/prepare.py
```

In Windows PowerShell, use:

```powershell
$env:KISS_SSH_PORT = '2223'
python containers/remote/prepare.py
```

The generated SSH fragment and pinned key entry use the selected port.

## Exact CLI and managed-daemon pin

The image and Compose build select Codex `0.172.0`. The npm CLI and the managed app-server daemon are separate installations: pinning the npm package alone does not pin a daemon retained in the home volume. At each container start, the entrypoint runs `containers/remote/runtime.py reconcile` as `node` before opening SSH. It disables the supported daemon updater setting `updater.autoUpdateEnabled`, preserves other settings, and uses `codex app-server daemon update --from-cli --yes` to copy and explicitly select the installed CLI package. This reconciles an existing home volume as well as a newly seeded one. It does not replace login, hook trust, project data or SSH identity.

Reconciliation requires both native executables to report `codex-cli 0.172.0` and have equal SHA-256 bytes, with no automatic release channel selected. Malformed or linked settings, a failed update, or a mismatched executable fail startup before SSH. Do not fix these errors by deleting the home volume. Inspect the container logs and the retained settings with the operator; logs or reports must exclude credentials.

After startup, verify the same contract without changing it:

```sh
docker compose -f containers/remote/compose.yaml exec --user node agent python3 /usr/local/lib/kiss-remote-runtime.py check
```

The JSON result identifies the exact pin, resolved CLI/daemon paths, hashes and updater state. The Compose health check validates SSH configuration; it does not substitute for this runtime identity check or a real CodeGraph/goal observation.

Upgrades are explicit operator work. Update the Dockerfile default, Compose image/build version and `runtime.py` pin together, retain the previous image identity, rebuild, and rerun identity and affected native proof before using the candidate. Do not run an unqualified daemon update to follow latest stable. Startup reconciliation may restart the managed daemon, so stop active jobs before recreating the container. Plugin updates remain a separate local-marketplace operation. Review changed plugin contents through the normal hook UI even when hook definitions are unchanged.

For a local reversal, retain the previous image and use it with the same named volumes only after checking runtime/data compatibility and stopping owned jobs. Its reconciliation must select that image's matching daemon; verify hashes, login status, project bytes and normal hook/MCP behavior afterward. A retained image is not a backup of the home/work volumes or proof that session data supports downgrading. Preserve those volumes and any required operator-owned backup; do not copy authentication into an image or checkout. No production restore or cross-version session guarantee follows from this local procedure.

## Sign in inside the container

Before starting a remote chat, sign in with device authentication. This profile does not forward the remote OAuth callback on port 1455: a browser redirect to `127.0.0.1:1455` on the host cannot reach the container's callback listener. Device authentication is the supported path for this headless environment:

```sh
docker compose -f containers/remote/compose.yaml exec --user node agent codex login --device-auth
```

Open the official verification URL printed by Codex, enter its one-time code and confirm the login in your browser. Keep the command running until it reports success. Then reconnect the desktop host if its account view is stale. Device authentication must be permitted by the account/workspace.

Do not paste callback URLs or tokens into chats, and do not copy your host `auth.json` into the image or repository. Credentials created by this login stay in the container's home volume. See [headless authentication](https://learn.chatgpt.com/docs/auth#login-on-headless-devices).

## Connect the desktop app

1. Review `containers/remote/.runtime/ssh_config` and copy its `Host kiss-container` block into your user SSH config, normally `~/.ssh/config`. Preserve existing entries; if that alias already exists, reconcile it rather than appending a second conflicting entry. The fragment uses this checkout's key and pinned host-key file.
2. Optionally verify SSH without changing your config:

   ```sh
   ssh -F containers/remote/.runtime/ssh_config kiss-container 'codex --version'
   ```

3. In the desktop app, open **Settings > Connections**, add/enable `kiss-container`, then choose the remote project folder `/work`.
4. Start a chat in that remote project. Enable the plugin and review/trust its hooks through the normal supported UI. Run `/setup` and explicitly provide `/work` when asked for the existing project path; selecting the desktop project alone does not supply that onboarding consent.

`/work` is at the root of the container's Linux filesystem. It is not a folder in your Mac Finder or Windows Explorer. Choosing the SSH connection and choosing its project folder are separate steps; enabling the connection alone does not start a project chat. The desktop renders the chat while commands and file operations run inside the container.

See the official [desktop SSH connection guide](https://learn.chatgpt.com/docs/remote-connections).

## Verify the desktop setup

After signing in and approving the plugin hooks, run `/setup` for `/work`. If setup reports `reload-required`, reconnect this SSH host in Settings > Connections, reopen the chat, and ask it to finish setup for `/work` using a real CodeGraph MCP call. Successful setup creates `/work/kiss-chris-stack.config.json` only after the checks pass.

In the remote chat, ask the agent to report `whoami` and `pwd`, create/read/delete a temporary file under `/work`, and call the actual CodeGraph MCP status tool for `/work`. Expect user `node`, project `/work`, successful file operations and a successful MCP tool call. CLI registration alone does not complete this check. Stop and prepare the environment again to check that your project and sign-in persist.

## Review the frozen plugin contents

In Codex `0.172.0`, trusted hook declarations do not establish approval of changed plugin contents. Native execution recomputes a bundle-content hash and compares it with the approved content identity; a definition can still appear trusted while execution reports `plugin contents changed; hook approval required`. See the tagged [execution trust implementation](https://raw.githubusercontent.com/openai/codex/rust-v0.172.0/codex-rs/hooks/src/engine/plugin_trust.rs). Python bytecode/cache exclusions are explicit in the tagged [bundle fingerprint implementation](https://raw.githubusercontent.com/openai/codex/rust-v0.172.0/codex-rs/hooks/src/engine/plugin_fingerprint.rs); clearing caches does not approve changed source.

Stage and freeze the exact final candidate, verify staged/installed bytes and record its bundle-content identity, then review and approve that content through Codex's normal `/hooks` UI in the remote profile. Preserve login and existing approvals. Do not delete/reseed trust metadata, edit trusted hashes, exclude changed source or use bypass flags. Reinstalling the same approved bytes can reuse approval; changing bundle contents requires another normal review. Any later source/documentation edit included in the bundle invalidates that frozen-candidate boundary and requires restaging and renewed content review before unattended launch. Declaration approval and preserved login alone do not supply this consent.

## Repeat a prepared-worker job

After sign-in, content approval of the current frozen plugin and genuine project setup, use the [native headless proof protocol](HOST-TESTS.md#prepared-remote-worker-native-goal-completion) to run an isolated parser task until the remote root completes its own native goal; repeat in a new fixture when checking repeatability. The runner checks both CLI and daemon identities, scopes automatic responses to the fixture's read-only CodeGraph confirmation and stops on unknown approval requests. This prepared-worker protocol does not automate first login, hook enrollment or setup consent. The receipts for the runs actually executed, independent assertions and current owning-repository gates determine the observed result; a completed model message alone does not.

## Permissions and persistence

Docker is the execution boundary. The container config explicitly uses `sandbox_mode = "danger-full-access"` and `approval_policy = "on-request"`: Codex can access everything available to the non-root `node` user inside this environment, including its own login files. Hook trust is still required. Restricted Codex modes need a working nested Linux sandbox; the unprivileged Compose profile does not grant the namespace permissions that bubblewrap requires. See [Codex in containers](https://learn.chatgpt.com/docs/agent-approvals-security).

The container has no privileged mode, host home mount, Docker socket or forwarded SSH agent. Keep those boundaries when adapting the configuration. This profile permits outbound network access; it is not a network allowlist. Additional host mounts explicitly expose their contents and any granted write access to the agent.

The image installs the plugin from this checkout through its local marketplace. New home volumes are seeded with that installation and container-only settings. Existing home volumes are deliberately preserved: rebuilding the image alone does not guarantee that an existing cached plugin installation is refreshed. Use normal local-marketplace plugin management, recheck hook discovery and review the exact frozen package contents through the normal hook UI when updating; do not delete a home volume just to refresh the plugin.

`/setup` installs/checks the pinned RTK and CodeGraph tools inside this environment. CLI registration alone does not prove session MCP visibility; the actual remote chat must successfully call CodeGraph. The base profile does not provide a Docker engine/socket inside the container, so optional container-based SonarQube provisioning is unavailable there without a separately designed setup.

Stop the environment while preserving its data:

```sh
docker compose -f containers/remote/compose.yaml stop
```

Restart using the same preparation command. Do not use `down -v` or volume pruning as a routine restart: the volumes contain projects, authentication and host identity.

Validation covers ARM64 containers and Linux/AMD64 containers emulated on Apple Silicon. On an x86-64 Docker engine, use the same preparation command; no platform override is required.

The contribution's verification evidence and remaining limitations are recorded in [the container trace](../agent-traces/remote-container/2026-10-30-encapsulated-environment.md). Device sign-in and graphical hook approval were completed by a human tester on macOS, followed by verified setup completion and a real CodeGraph MCP call in the remote desktop chat. [Windows-host validation](../agent-traces/remote-container/2026-11-03-windows-validation.md) separately verifies native OpenSSH, Linux/AMD64 Docker builds, the isolation boundary and restart persistence. The graphical Windows onboarding and hook-approval flow remains unverified; the GUI actions were not automated.
