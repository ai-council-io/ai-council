# council-agent — deployment guide

A VM-side reverse-connect daemon that connects to `agent-gateway` over a long-lived bidi gRPC stream. The architectural rationale is **ADR-025** (VM-per-developer + reverse-connect).

## What it is and why

Each developer VM runs one `council-agent` process. The agent opens the connection to AI Council itself (the `agent-gateway` public port, 50100 by default) and uses this stream to serve the ops that AI Council sends it: `CloneRepo`, `Exec`, `GetDiff`, `StartDevServer` and so on. The VM never opens an inbound port. This is critical for VMs behind NAT and for keeping the attack surface small.

```
Developer VM                         AI Council
+---------------------------+        +------------------------+
| council-agent (systemd)   |───────▶| agent-gateway:50100    |
|  ┗ AI Council's runtime in| bidi   |  ┗ CouncilAgentService |
|    /opt/council-agent     | gRPC   |    (T3.5 proto)        |
|  ┗ config.env with JWT    |        |                        |
|    (in /etc/council-      |        | orchestrator           |
|    agent/config.env)      |        |  ┗ DispatchToAgent ──▶ | (internal:50101)
+---------------------------+        +------------------------+
```

## Prerequisites

1. **VM**: Ubuntu 22.04 or newer with systemd and access to AI Council: the web address (`https://<COUNCIL_HOST>`) and the `agent-gateway` port 50100. When AI Council serves the runtime archive, **no internet access is needed**: everything the agent runs on comes from AI Council. When it serves no archive, the VM builds the runtime from the network (see item 6) and needs internet access.
2. **On the VM**: `curl`, `tar`, `python3` (any version; it reads the manifest), `git`, `sudo`, plus `zstd` when AI Council serves the archive.
3. **Root / sudo**: the script creates a system user and a systemd unit, and lays out the runtime in `/opt`.
4. **JWT**: minted in the UI under `Settings → Developer VMs → Enrol VM`. One JWT per VM. A lost token cannot be recovered: the only option is revoke + re-enrol.
5. **AI Council FQDN**: the public host that `agent-gateway:50100` is reachable at. Referred to below as `COUNCIL_HOST`.
6. **Agent runtime on AI Council**: the `ui` image serves `/agent/manifest.json`, which names one of two sources:
   - `runtime` — `/agent/host-runtime.tar.zst`, the same archive the local agent on the AI Council server uses. The release build of the offline bundle produces it. The VM needs nothing beyond AI Council.
   - `from_network` — a `ui` image built without the archive (an AI Council built from the open source tree) serves the agent's wheels, `agent-requirements.txt` (third-party packages with hashes) and `agent-runtime-recipe.tar.gz`. The VM builds the runtime with the recipe, downloading pinned versions from `github.com`, `nodejs.org`, `claude.ai`, the npm registry, PyPI, the Playwright CDN and the distribution's apt mirrors, and checking each against its pin.

## Automatic installation (recommended)

After `Enrol VM` on **Settings → Developer VMs**, copy the snippet. It looks like this:

```
sudo bash -c '
  installer=$(curl -fsSL https://council.example.com/install-council-agent.sh) &&
  AI_COUNCIL_API_TOKEN="<JWT>" COUNCIL_HOST=council.example.com COUNCIL_SCHEME=https bash -c "$installer"
'
```

Run the snippet on the VM. The script:

1. Checks the prerequisites (curl, tar, python3, systemd, useradd; zstd for the archive) and that AI Council serves the manifest.
2. Creates the system user `council-agent` and the work tree `/var/lib/council-agent/dev/` for task clones. **The work tree is under `/var/lib`, not `/home`, on purpose: ProtectHome=yes in the systemd unit masks `/home` inside the namespace, and `ReadWritePaths` cannot re-expose what ProtectHome has hidden.**
3. Sets up the runtime in `/opt/council-agent/runtimes/bundle-<id>/` from the source the manifest names: downloads `host-runtime.tar.zst`, checks its sha256 and unpacks it; or downloads the wheels, the package list and the recipe, checks each sha256 and builds the runtime from the network (a few minutes, ~1.6 GB). Then it checks that the runtime's Python imports the agent, and atomically switches `/opt/council-agent/current` (`/opt/ai-council` is a link to it, because the archive's venv is built for that path).
5. Writes `/etc/council-agent/config.env` with the token and the AI Council host (mode 0640, root:council-agent).
6. Installs the systemd unit at `/etc/systemd/system/council-agent.service`.
7. Runs `systemctl daemon-reload && systemctl enable --now council-agent`.

Re-running is safe: all steps are idempotent. If the same bundle is already running, it stays in place. A new bundle is unpacked next to the running one and switched to only after the check.

## Manual installation

There is no separate manual path: the installer is the sequence of steps (user, directories, runtime, `config.env`, unit). To review it before running, save it from AI Council (`curl -fsSL https://<COUNCIL_HOST>/install-council-agent.sh -o install-council-agent.sh`) and read it. The unit it writes is inside the script. To view it on the VM, run `systemctl cat council-agent`.

## Verify after installation

```bash
# Is the process running?
systemctl status council-agent

# What is in the log?
journalctl -u council-agent -n 50 --no-pager

# On the AI Council side, the VM must show as online in
# Settings → Developer VMs within <~15 seconds (heartbeat + watchdog tick).
```

## Updating the agent

### Remote update from the UI (recommended, T-VMU)

The main path does **not** require logging in to the VM. In `Settings → Developer VMs`, each VM shows its installed version (bundle id) and an `update available` badge when it is behind the latest version (from the manifest). The **Update** button:

1. api-gateway reads `latest` from `/agent/manifest.json` and calls `orchestrator.UpdateToolkit` (workflow id `toolkit-update-<vm_id>`; a repeated click during an update → 409).
2. The agent (it runs in a sandbox and cannot rewrite its own runtime) atomically drops `request.json` into `/var/lib/council-agent/update/`.
3. The root unit `council-agent-update.path` starts the privileged updater. The updater sets up the new runtime **blue/green** in `runtimes/bundle-<id>/` the way the installer does — the new `host-runtime.tar.zst` or the network build, every downloaded file **checked against its sha256** in the manifest — checks that the new runtime's Python imports the agent, atomically switches the `current` symlink, and restarts the agent.
4. **Health gate**: the updater waits until the new agent opens a stream to AI Council (liveness marker). If it does not, the updater performs an **automatic rollback** to `previous` and restarts the agent. A broken bundle self-heals without SSH (there are two more backstops: `ExecStopPost` and the `ExecStartPre` boot guard).
5. The status (`updating → succeeded / rolled_back / failed / timed_out`) is shown in the UI. The UI polls every 5 s while the update is running.

"Freshness" is determined automatically: `bundle_id = sha256` over everything the VM installs — the archive, or the wheels, package list and recipe — and the `council-agent-*` root scripts, so any rebuild produces a new version without a manual bump. A VM installed before the runtime archive existed (from PyPI wheels) does not update this way, because its updater does not read the new manifest. Its agent reports no capabilities when it connects, so `agent-gateway` refuses the update immediately, without contacting the agent: the UI shows `dispatch_failed`, the tooltip gives the cause and names the section of the instructions to read, and nothing changes on the VM. Run the installer on such a VM once (see "Manual path"). No credentials or URLs from the dropped file are used: the updater trusts only `COUNCIL_BASE_URL` from the root-owned `/etc/council-agent/update.env` and the manifest.

### Manual path (same procedure)

Re-running the automatic installer does the same thing locally (blue/green, sha check, swap, restart). Use it for the first installation or when the UI is unavailable. The command takes the token from the VM itself, because `Enrol VM` would create a second machine.

```bash
sudo bash -c '
  installer=$(curl -fsSL "https://<host>/install-council-agent.sh") &&
  AI_COUNCIL_API_TOKEN="$(sed -n "s/^AI_COUNCIL_AGENT_JWT_TOKEN=//p" /etc/council-agent/config.env)" \
    COUNCIL_HOST="<host>" COUNCIL_SCHEME=https bash -c "$installer"
'
```

It is idempotent. It does **not** remove the running runtime: it unpacks the new one next to it and switches the symlink only after a successful check. A failed download or unpack leaves the working agent untouched. Settings added to `config.env`, the CLI login and the task mode are preserved. To switch the VM out of `sysbox` mode, add `WORKSPACE_CONTAINER_MODE=host` to the command.

## Revoke / re-enrol

If the token has leaked or the VM is no longer in use:

1. In the UI: `Settings → Developer VMs → Revoke`. AI Council sets `developer_vm.enrollment_status = revoked` and sets `revoked_at` on all active `vm_agent_token` rows.
2. On the next heartbeat, `agent-gateway` closes the stream (T3.6.b revoked-mid-session path).
3. On the VM: `sudo systemctl disable --now council-agent` (optional: you can leave the process retrying forever; it only adds noise to the log).
4. To re-enrol: `Enrol VM` → copy the new snippet → run it on the same VM (the runtime stays if it has not changed; the token in config.env is replaced, added settings are preserved).

## Removal

```bash
sudo systemctl disable --now council-agent
sudo rm -f /etc/systemd/system/council-agent.service
sudo rm -rf /etc/council-agent /opt/council-agent /var/lib/council-agent
# /var/lib/council-agent/dev is removed together with its parent — that is where the task clones live.
sudo userdel -r council-agent  # -r removes /home/council-agent (home, not the work tree)
sudo systemctl daemon-reload
```

## Troubleshooting

| Symptom | Diagnosis | Fix |
|---|---|---|
| `systemctl status` → `activating` forever | `journalctl -u council-agent -n 100` | AI Council is most likely unreachable. Check `AI_COUNCIL_AGENT_COUNCIL_HOST` and the firewall: `nc -zv <host> 50100` |
| Exit code 2 at startup | config validation failed | `journalctl -u council-agent` — the agent logs which field failed. Usually an empty or invalid `AI_COUNCIL_AGENT_JWT_TOKEN` |
| Exit code 3 | JWT revoked by AI Council | Revoke + re-enrol in the UI, replace the token in config.env |
| VM stays `offline` in the UI | Heartbeat does not arrive | Check outbound TCP 50100 from the VM to AI Council. Check that the token is **not** revoked (if it is, agent-gateway closes the stream immediately, and the logs show this) |
| `journalctl` is flooded with `ConnectionRefusedError` | `agent-gateway` is not running | Check the AI Council side: `docker compose ps agent-gateway` |

## Security

- `config.env` has mode 0640 root:council-agent. A regular VM user cannot see the token.
- The venv is owned by `council-agent:council-agent`, but the system paths (`/etc/systemd/system`, `/etc/council-agent`) belong to root.
- Systemd hardening: `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp`, a set of `Protect*`/`Restrict*` directives. Only `/var/lib/council-agent` is writable (including the `dev/` work tree). The work tree is under `/var/lib`, not `/home`, on purpose, because ProtectHome fully masks `/home` inside the namespace.
- The agent dials out (outbound TCP 50100 → AI Council) and needs no inbound connections. The VM firewall can safely block all inbound traffic.

## Related documents

- ADR-025 (knowledge base entry) — why reverse-connect.
- `services/council-agent/src/council_agent/config.py` — the full list of `Settings` fields.
- `services/agent-gateway/src/agent_gateway/servicer.py` — AI Council-side handshake + heartbeat handling.
- `services/agent-gateway/src/agent_gateway/watchdog.py` — the logic that flips a VM to offline when the silence window expires.
