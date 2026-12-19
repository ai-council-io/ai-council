# Developer VM — install guide

Result: a `council-agent` reverse-connect daemon on your VM, with a vendor CLI (`claude` / `codex` / `gemini`) ready for workspace tasks. ADR-025 covers the architecture.

## Prerequisites

AI Council itself is set up per [`setup-guide.md`](./setup-guide.md). Then:

1. A Linux VM (Ubuntu 22.04 or newer) that can reach your AI Council instance: the web origin (`https://<COUNCIL_HOST>`) and the agent-gateway port (`<COUNCIL_HOST>:50100`). Reverse-connect needs no inbound ports. Whether the VM also needs the internet depends on where its agent runtime comes from (see [Where the agent runtime comes from](#where-the-agent-runtime-comes-from)):
   - **AI Council serves the runtime archive** (`/agent/host-runtime.tar.zst`; the offline bundle's AI Council does): **no internet access is needed** — everything the agent uses comes from AI Council.
   - **AI Council serves no archive** (an AI Council built from the open source tree): the VM builds the runtime itself and **needs internet access** — `github.com`, `nodejs.org`, `claude.ai`, the npm registry, PyPI, the Playwright CDN and the distribution's apt mirrors.
2. On the VM: `curl`, `tar`, `python3` (any version — it reads the manifest), `git`, `sudo` and systemd, plus `zstd` when AI Council serves the archive. Ubuntu Server ships with all of them. A network build installs the few other programs its recipe needs (for example `xz-utils`) with `apt-get` before it starts.
3. A **JWT token**. Mint it once in the UI: `Settings → Developer VMs → Enrol VM`. The token is shown **only once**; save it. One JWT = one VM (the VM's identity is the token's `vm_id` claim). A lost token cannot be recovered: revoke the VM and re-enrol to mint a new one.
4. Access to a model for the vendor CLI: a Claude subscription login, or a model gateway (`ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN`), or an API key (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY`).

## Install (systemd)

This path is documented in detail in [`council-agent-deploy.md`](./council-agent-deploy.md). In short: copy the command from `Settings → Developer VMs → Enrol VM` and run it as root. Running it again performs an idempotent upgrade.

What the script does:

- **Sets up the agent runtime** — a standalone Python, the agent, `claude`, `codex`, `gemini`, Node, the Playwright browser tool with its chromium, `jq` and `uv` — under `/opt/council-agent/runtimes/`, and points `/opt/ai-council` at it. Where it comes from depends on what AI Council serves; see below.
- Creates the `council-agent` system user, renders `/etc/council-agent/config.env`, writes the AI Council MCP config, registers the systemd unit and starts it.
- **Fixes the MTU / PMTUD black hole.** multipass/KVM NAT bridges advertise an MTU of 1500 but carry smaller packets, which makes TLS handshakes and `git clone` hang and causes 60 s reconnect loops. The script probes the path MTU and pins it on the interface (at runtime and persistently via netplan). To opt out, set `SKIP_MTU_FIX=1`.

If the script stops with `cannot reach …/agent/manifest.json`, `COUNCIL_HOST` is not the host that served the script.

### Where the agent runtime comes from

`/agent/manifest.json` names one of two sources, and the install script and the toolkit update follow it:

- **The runtime archive** (`runtime` in the manifest): AI Council serves `/agent/host-runtime.tar.zst`, the same archive the local agent on the AI Council host runs from. The script checks it against the manifest's sha256 and unpacks it. Nothing is fetched from the internet.
- **A build from the network** (`from_network` in the manifest): an AI Council built without the archive serves the agent's own wheels, the list of its third-party Python packages with their hashes (`agent-requirements.txt`) and the runtime recipe (`agent-runtime-recipe.tar.gz`). The script checks each against the manifest's sha256, then the recipe downloads Python, `uv`, `claude`, `jq`, Node, the npm tools and chromium at pinned versions, checking every download against its pin; `uv` installs the packages with `--require-hashes`; chromium's system libraries come from the distribution through `apt-get`. Expect a few minutes and about 1.6 GB under `/opt/council-agent/runtimes/`.

Either way the script then checks that the runtime's own Python imports the agent before it switches to it. A failed network build names the step and the address or pin that failed, and leaves the running agent untouched.

Settings (env vars read by the install command): `AGENT_GRPC_PORT` (default `50100`), `COUNCIL_SCHEME` (default `https`; set `http` for a local no-TLS AI Council), `COUNCIL_MCP_URL` (default `<scheme>://<COUNCIL_HOST>/mcp`), `SKIP_MTU_FIX`, `WORKSPACE_CONTAINER_MODE`.

### Where tasks run

- `host` (default): every task runs as a child process of the agent on the VM, like the local agent on the AI Council host. Needs nothing beyond AI Council.
- `sysbox` (opt-in, `WORKSPACE_CONTAINER_MODE=sysbox`): every task runs in its own unprivileged sysbox container. Setting it up **requires internet access**: docker-ce from `download.docker.com`, sysbox from `github.com`, the workspace image's bases from Docker Hub.

### Vendor CLI login

The CLIs ship in the runtime (`/opt/ai-council/bin`), which comes first on the agent's `PATH`. Log in once, as the agent's user:

```bash
sudo -u council-agent -H /opt/ai-council/bin/claude    # then /login
```

To use a model gateway or an API key instead, put the variables into the `env` block of the agent user's `~/.claude/settings.json` (`/home/council-agent/.claude/settings.json`, owned by that user, mode 600) and run `systemctl restart council-agent`. The file is copied into each task's home directory, so it works in both task modes. Lines in `config.env` reach only the processes on the VM: with them, the worker of a `sysbox` task ends its turn with `Not logged in`.

A gateway usually does not recognize aliases such as `opus` and `sonnet`, which the stack passes with `--model`, so the block maps each of them to a model:

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "https://llm.example.com",
    "ANTHROPIC_AUTH_TOKEN": "<token>",
    "ANTHROPIC_MODEL": "<model>",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "<model>",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "<model>",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "<model>",
    "CLAUDE_CODE_SUBAGENT_MODEL": "<model>"
  }
}
```

### Toolkit updates

`Settings → Developer VMs → Update` sets up the newer runtime next to the current one from the source the manifest names — it downloads and unpacks the archive, or builds the runtime from the network, as the install script does — verifies it, checks that its Python can import the agent, switches `/opt/council-agent/current` atomically and restarts the agent. If the new agent does not connect to AI Council within 90 s, the previous runtime is restored.

A VM installed before the runtime archive existed (from PyPI wheels, no `/opt/ai-council`) cannot update this way: its updater cannot read the new manifest. Its agent reports no capabilities when it connects, so `agent-gateway` refuses the update without contacting the agent. The page shows `dispatch failed` immediately, its tooltip names the guide section to follow, and nothing changes on the VM. Run the installer on that VM once, with the token it already has, so that no second machine is registered:

```bash
sudo bash -c '
  installer=$(curl -fsSL "https://<host>/install-council-agent.sh") &&
  AI_COUNCIL_API_TOKEN="$(sed -n "s/^AI_COUNCIL_AGENT_JWT_TOKEN=//p" /etc/council-agent/config.env)" \
    COUNCIL_HOST="<host>" COUNCIL_SCHEME=https bash -c "$installer"
'
```

A reinstall keeps the settings added to `config.env`, `~/.claude/settings.json`, the vendor CLI logins and the VM's task mode. On a `sysbox` VM it needs internet access again. If it cannot get it, it stops before touching the running agent; adding `WORKSPACE_CONTAINER_MODE=host` to the command moves the VM off Model B (the `sysbox` mode).

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `AI_COUNCIL_AGENT_JWT_TOKEN` | yes | Authentication token from `Settings → Developer VMs → Enrol VM`. One token per VM; if lost, revoke the VM and re-enrol. |
| `AI_COUNCIL_AGENT_COUNCIL_HOST` | yes | `<host>:<port>` of `agent-gateway` (default `localhost:50100`; must contain a `:`). |
| `AI_COUNCIL_AGENT_COUNCIL_ORIGIN` | no | AI Council's web address, scheme included (set by the install script). The agent keeps its convention hooks up to date from `<origin>/agent/`. If empty, the agent reads the address from the hooks' `config.json`, then falls back to `http://<COUNCIL_HOST>`. |
| `AI_COUNCIL_AGENT_VM_NAME` | no | Display name in the UI. Defaults to `socket.getfqdn()`. |
| `AI_COUNCIL_AGENT_VM_HOST` | no | Network address AI Council dials for dev-server preview (Caddy reverse-proxy). The install script detects it from the primary outbound IP (`ip route get 1.1.1.1`); a value set by the operator takes precedence; empty = not reported to AI Council. |
| `AI_COUNCIL_AGENT_LOG_LEVEL` | no | `INFO` (default), `DEBUG` for verbose. |
| `AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS` | no | Seconds between heartbeats (default `10.0`). AI Council marks the VM offline after 60 s without a heartbeat, so raising this value risks false offline states. |
| `AI_COUNCIL_AGENT_RECONNECT_*BACKOFF_SECONDS` | no | Reconnect backoff settings (initial `1.0` / max `60.0`); see `infrastructure/scripts/council-agent.env.example`. |

Vendor CLIs read their own env vars (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY`): claude from the `env` block of `~/.claude/settings.json`, as above; codex and gemini run only as processes on the VM and read them from `/etc/council-agent/config.env`. The agent does not pass them through.

## Verify after install

- `systemctl status council-agent` and `journalctl -u council-agent -n 50 --no-pager` — look for the stream connection message.
- `Settings → Developer VMs` shows the VM as **online** within about 15 s (heartbeat + watchdog tick).
- Reachability check: `nc -zv <COUNCIL_HOST> 50100` (reverse-connect needs only outbound TCP to that port).
- Convention hooks: the agent downloads them from AI Council at startup and then compares them with what AI Council serves every five minutes, so an update from the UI delivers them too. The install script reports whether they arrived; `~<agent user>/.claude/hooks/.ai-council-hooks-package` holds the digest of what is unpacked, to compare with `<origin>/agent/ai-council-hooks.tar.gz.sha256`.

## Troubleshooting

- **Agent shows offline in the UI**: check that `AI_COUNCIL_AGENT_COUNCIL_HOST` is reachable (`nc -zv $host 50100`). Reverse-connect requires outbound access to that host:port, no inbound. Also confirm that the token was not revoked: with a revoked JWT, agent-gateway closes the stream on the next heartbeat.
- **The install script warns that the agent has not received the convention hooks**: until it does, tasks run without the project's rules, and the agent keeps retrying. The reason is in `journalctl -u council-agent | grep 'hook package'`; usually `AI_COUNCIL_AGENT_COUNCIL_ORIGIN` does not point to an AI Council web address the VM can reach.
- **Daemon exits with code 2**: config validation failed — usually a blank or malformed `AI_COUNCIL_AGENT_JWT_TOKEN`, or a `COUNCIL_HOST` without a `:` port. `journalctl -u council-agent` names the failing field.
- **JWT rejected (exit code 3)**: the token was revoked, or the VM identity does not match. Re-enrol from `Settings → Developer VMs` and replace the token in `/etc/council-agent/config.env`.
- **Workspace task starts but the CLI fails**: the vendor CLI is not logged in, or the vendor API key is missing or rate-limited. Log in to the CLI once on the VM (`sudo -u council-agent -H /opt/ai-council/bin/claude`); check `journalctl -u council-agent`.
- **Installation stops at the runtime step** (`could not be downloaded … or failed its sha256 check`, exit 30; `could not be unpacked or built`, exit 40): check free space under `/opt` (the runtime is ~570 MB packed, ~1.5 GB unpacked; a network build takes ~1.6 GB) and, with the archive, that `zstd` is installed. For a network build, the line above the error names the recipe step and the address or pin that failed: check that the VM reaches that address, or whether a proxy rewrites the download.
