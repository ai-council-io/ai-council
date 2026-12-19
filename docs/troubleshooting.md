# AI Council — Troubleshooting

A reference for operators and developers. Every entry follows the pattern **Symptom → Cause → Fix**. Error messages, commands, paths and variable names are quoted in their original form (English) and are not translated; the explanatory text is in English.

Entry numbers are stable: messages, alerts and other documents refer to them, so a number is never reused, and a skipped number is not a missing entry.

The single source of truth for the stack's composition and ports is `infrastructure/docker-compose.yml` (the full stack, `name: ai-council`). The files `docker-compose.infra.yml` (infra-only) and `docker-compose.override.yml` (dev hot-reload, merged automatically when you run from the `infrastructure/` directory) are secondary, and in places their version pins and ports differ from the full stack. For user-facing documentation, rely on the full stack's values.

Reference ports of the full stack (host:container):
- UI (entry point) — `80:80` → `http://localhost/` (there is no `/login` route; `App.tsx` shows LoginPage as a gate before the router; test credentials `admin@ai-council.local` / `admin`).
- api-gateway (REST) — `8000:8000`.
- mcp-server (MCP streamable-http) — external **8090**, internal 8080 (`8090:8080`); the user-scope MCP registration (`~/.claude.json`, via `install-hooks.sh`) points at `http://localhost:8090/mcp`.
- The shipped stack has **no** Temporal UI. The `temporalio/ui` image is excluded from the distribution; the service remains only in `docker-compose.override.yml` (dev). Host `:8080` is free in the full stack; mcp-server is still on `8090`. To view workflows without the UI: `docker compose run --rm temporal-init sh -c 'temporal workflow list --address temporal:7233'`.
- grafana — `3002:3000` (host **3002** in the full stack; `:3000` only in the infra-only file).
- agent-gateway — `50100:50100` (public gRPC for VM agents) + `8010:8010` (HTTP health); the internal gRPC `50101` is **not** published.
- caddy-preview — `8081:80` (proxy for preview URLs; the admin API `:2019` is available only inside the cluster).
- neo4j — `7474:7474` (HTTP), `7687:7687` (Bolt); qdrant — `6333`/`6334`; postgres — `5432`; nats — `4222`/`8222`; temporal — `7233`; redis — `6379`; jaeger — `16686` (UI) / `4317` (OTLP); prometheus — `9090`.

All gRPC ports of the application services (`50051`–`50059`) and their HTTP ports (except those listed above) are **internal** and are not published on the host: they are reachable only inside the `ai-council` Docker network. The "Service Ports" section of CLAUDE.md lists HTTP 8001–8008 and gRPC 50051–50058. These are internal addresses, not ports published on the host.

---

## Bring-up & Docker

### 1. A service fails at startup with `ModuleNotFoundError: No module named 'claude_bridge'` (or another workspace package)

**Symptom.** An application service container does not start; the logs show `ModuleNotFoundError` for a workspace package (`services/claude-bridge/src/...`).

**Cause.** The service now imports a uv workspace member, but that member's sources are not vendored into the image and `PYTHONPATH` does not point at them. `uv sync` installs workspace members as path-editable `.dist-info`; imports resolve through `PYTHONPATH`.

**Fix (3 steps, not 1).** Wire the package in exactly the way `shared`/`proto-gen`/`analysis-plugins` are wired in:

```bash
# 1. In the service's pyproject.toml:
#    [project] dependencies += "claude-bridge"
#    [tool.uv.sources] claude-bridge = { workspace = true }
# 2. In the Dockerfile:
#    deps stage:    COPY services/claude-bridge/pyproject.toml ...
#    runtime stage: ENV PYTHONPATH=...:/app/services/claude-bridge/src
#                   COPY services/claude-bridge/src ...
# 3. Update the lock:
uv lock

# Verify:
docker compose -f infrastructure/docker-compose.yml build rag-service
docker compose -f infrastructure/docker-compose.yml up -d rag-service
docker compose -f infrastructure/docker-compose.yml logs --tail=50 rag-service
```

### 2. Any service returns `UNKNOWN: 2 Internal Server Error` on a `oneof` message; the logs show `ValidationError: Group payload has no value; all fields are None`

**Symptom.** A gRPC call returns `UNKNOWN: 2 Internal Server Error`; the logs show `ValidationError: ... all fields are None` inside betterproto `FromString`. The defect is latent: it shows up the first time a message is received over the wire (for example, on the first connection of a VM agent).

**Cause.** `buf.gen.yaml` generates betterproto with `pydantic_dataclasses`, which emits `@model_validator(mode="after") check_oneof`. The validator fires on the empty `cls()` inside `Message.parse()` and aborts decoding of every packet.

**Fix.** Regenerate the proto code (post-processing removes the validator), rebuild and recreate every service that parses a oneof, and update the wheel on the VM:

```bash
bash scripts/gen-proto.sh   # calls scripts/_strip_oneof_validator.py after generation
docker compose -f infrastructure/docker-compose.yml up -d --build \
  agent-gateway rag-service mcp-server graph-service orchestrator analysis-worker forge-service
# on the VM — pull the fresh ai-council-proto wheel:
#   re-run install-council-agent.sh
```

For JSON round-trip call sites, use the `from_dict` classmethod, **not** `RpcRequest().from_json(raw)`.

### 3. A new gRPC RPC is "not routed" in production, although mock tests pass

**Symptom.** The handler is not called in production, and the client has no stub method, yet the mock tests pass.

**Cause.** betterproto converts CamelCase RPC names to snake_case by inserting `_` before every capital letter: `RunPreCommitCheck` → `run_pre_commit_check` (**not** `run_precommit_check`). A handler with the wrong split does not override the abstract base; mocks hide this.

**Fix.** Name the handler/proto field in the correct snake form and check the routing directly:

```python
'/pkg.Service/RpcName' in impl.__mapping__()
hasattr(impl, '<snake>')
hasattr(ServiceStub, '<snake>')
```

### 4. Root-owned `.pyc` / `__pycache__` in bind-mounted sources; `gen-proto.sh` trips over them

**Symptom.** Root-owned `__pycache__` directories appear in the mounted sources; `scripts/gen-proto.sh` fails.

**Cause.** The containers write bytecode into the mounted sources.

**Fix.** The 13 service Dockerfiles set `ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1`. `scripts/gen-proto.sh` has a pre-flight guard for them. If root-owned `__pycache__` directories already exist, remove them before regenerating.

### 5. Neo4j does not start / the query RPC returns 500 / the disk is 100% full (data corruption)

**Symptom.** Neo4j does not come up, the query RPC returns 500, or the disk is full.

**Cause.** A corrupted index, a failed migration, or an exhausted disk.

**Fix (<30 min).** Stop the entry points, take a forensic backup of the broken volume, load your most recent Neo4j dump (one made with `neo4j-admin database dump`) with `neo4j-admin database load`, and replay the delta. The load runs by hand against the real volume, with Neo4j stopped:

```bash
docker compose -f infrastructure/docker-compose.yml stop \
  api-gateway mcp-server rag-service graph-service orchestrator analysis-worker neo4j

# The volume name is fixed by the `name: ai-council` prefix from docker-compose.yml:
docker volume ls | grep neo4j-data
#   ai-council_neo4j-data

# 1. Forensic copy of the broken volume:
docker run --rm -v ai-council_neo4j-data:/source:ro -v /var/backups/ai-council:/dest \
  alpine tar czf "/dest/neo4j-broken-$(date -u +%Y%m%dT%H%M%SZ).tar.gz" -C /source .

# 2. Load the dump (neo4j.dump in /path/to/dumps) with the same image the stack pins:
docker run --rm -v ai-council_neo4j-data:/data -v /path/to/dumps:/dumps \
  neo4j:5.26.30-community-ubi10 \
  neo4j-admin database load neo4j --from-path=/dumps --overwrite-destination=true
```

Replay the delta since the dump through `/api/v1/projects/{id}/import-knowledge`.

---

## VM agent connectivity

Architecture (ADR-025, reverse-connect): a VM runs one daemon, `council-agent`, which dials **out of** the VM to the public `agent-gateway` port (**50100** by default) over a long-lived bidi gRPC stream (`CouncilAgentService.control_channel`). The VM has no inbound ports. Identity = the `vm_id` claim inside the JWT. The agent's config is `/etc/council-agent/config.env` (0640 root:council-agent), env prefix `AI_COUNCIL_AGENT_`.

### 6. After the install one-liner the VM hangs: `multipass list` shows "Starting" forever; `multipass exec`/`shell` fail with "No route to host"/timeout

**Symptom.** The VM does not finish booting; exec/shell access does not work.

**Cause.** Phase 1.5 of the install script wrote an MTU netplan file with a different ethernet ID than cloud-init's (`50-cloud-init.yaml` → `ens3`). The kernel sees two configs for one NIC, systemd-networkd refuses to bring the interface up, and cloud-init hangs.

**Fix.** The script now uses **the same** ethernet ID as cloud-init, and netplan merges the configs. To recover a hung VM:

```bash
# Option A — recreate:
multipass delete --purge <vm> && multipass launch ...
# Option B — mount the qcow2 and remove the MTU file:
#   qemu-nbd ... ; rm /etc/netplan/99-council-agent-mtu.yaml ; restart

# Roll out the fix (the script is served from the UI nginx image):
docker compose -f infrastructure/docker-compose.yml up -d --build ui
```

### 7. Install hangs on `PMTUD black hole detected: link=1500, path=1376 — pinning ens3 to 1376`

**Symptom.** The installation stops at the line about the PMTUD black hole.

**Cause.** `netplan apply` reloads systemd-networkd on the same interface (`ens3`) that carries the SSH session, and can hang while path MTU is renegotiated.

**Fix.** The script now wraps the call in `timeout 20 netplan apply` (the runtime MTU is already set with `ip link set`; the netplan entry is needed only to persist it across reboots). To unstick a hung run:

```bash
ip link show ens3            # make sure the MTU is already 1376
sudo pkill -KILL netplan     # from another shell
# Ctrl+C the install and run it again — Phase 1.5 sees the correct MTU and skips the step
```

### 8. `systemctl status council-agent` shows `activating` forever; journalctl is flooded with `ConnectionRefusedError`

**Symptom.** The daemon never reaches active; the journal shows `ConnectionRefusedError`.

**Cause.** AI Council is unreachable or `agent-gateway` is not running. Reverse-connect needs only outbound TCP 50100; the VM needs no inbound ports.

**Fix.**

```bash
nc -zv <COUNCIL_HOST> 50100                 # check outbound connectivity
# on the VM — check the AI Council address:
grep AI_COUNCIL_AGENT_COUNCIL_HOST /etc/council-agent/config.env
#   format <host>:<port>, default localhost:50100, MUST contain ':'
# on AI Council:
docker compose -f infrastructure/docker-compose.yml ps agent-gateway
```

### 9. `council-agent` exits with code 2 or 3

**Symptom.** The daemon exits immediately with code 2 or 3.

**Cause.** Exit 2 = config validation failed (usually an empty or invalid `AI_COUNCIL_AGENT_JWT_TOKEN`); exit 3 = the JWT was revoked on the AI Council side (stream rejected). Daemon exit codes: 0 clean / 2 config-fail / 3 stream-rejected / 1 unexpected.

**Fix.**

```bash
# exit 2 — find the failing field:
journalctl -u council-agent -n 50 --no-pager
# exit 3 — the token was revoked: Settings → Developer VMs → Revoke, then Enrol VM,
# put the new token into /etc/council-agent/config.env and restart:
sudo systemctl restart council-agent
```

The VM identity is the JWT: single-use and unrecoverable. If the token is lost, revoke and re-enrol.

### 10. The VM shows as `offline` in the UI although the process is running

**Symptom.** `Settings → Developer VMs` shows the status `offline` while the daemon is alive.

**Cause.** The heartbeat does not reach AI Council, or the token was silently revoked (once a token is revoked, agent-gateway closes the stream at the very next heartbeat). UI statuses: `pending | online | offline | revoked`. The heartbeat (~10 s) only moves the status forward to `online`; only the `ExpireStaleDeveloperVMs` watchdog moves it back to `offline`, after ~60 s of silence. A VM appears online within ~15 s (heartbeat + a watchdog tick).

**Fix.**

```bash
nc -zv <COUNCIL_HOST> 50100            # outbound TCP 50100
journalctl -u council-agent -n 100 --no-pager   # look for a revoked-mid-session close
# after DR/a DNS change the VM reconnects by itself on the stream retry;
# if the DNS TTL is high:
sudo systemctl restart council-agent
```

---

## OAuth / forge

### 12. `git push`/clone from the VM fails or hangs on a credentials prompt; `claude/codex/gemini: command not found`

**Symptom.** Git operations from the VM hang on a password prompt; the vendor CLI is not found.

**Cause.** (a) Git credentials are not configured on the VM; (b) the vendor CLI is not installed — Path A (bare-metal) was Python-only by design.

**Fix (credentials).** Option A is recommended: a PAT in the `~/.netrc` of the `council-agent` user:

```text
machine github.com
login <your GitHub username>
password <PAT>
```

```bash
chmod 600 ~/.netrc   # as the council-agent user
```

This works for all git operations on GitHub. The workspace "Push" uses the JIT `forge.GetPushCredential` (it does not depend on `.netrc`); the push handler sets `GIT_TERMINAL_PROMPT=0`, `stdin=DEVNULL` and a 30 s timeout, which rules out a hang on a fallback prompt. Fetch/pull/diff require `.netrc`.

**Fix (CLI).** Phase 1.6 of the install script installs the vendor CLI:

```bash
# INSTALL_VENDOR_CLI=claude|codex|gemini|all|none  (default claude)
# then — authorize with subscription OAuth:
sudo -u council-agent --shell=/bin/bash -- claude
```

### 13. The vendor CLI is authorized, but the runtime subprocess cannot read the credentials

**Symptom.** The CLI completed OAuth, but when a task starts, the subprocess does not see the credentials under HOME.

**Cause.** systemd `ProtectHome=yes` hides `/home` from the unit completely, so `/home/council-agent/.claude/credentials` is invisible to the runtime process.

**Fix.** Phase 6 of the install script lowers it to `ProtectHome=read-only` (the login is written outside the sandbox via `sudo -u`; the runtime needs only read access; the unit still cannot write to `/home`).

### 13.1 AI Chat answers everyone with "Failed to authenticate: OAuth session expired and could not be refreshed"

**Symptom.** The answer arrives within a second or two: one error with `Root cause:` and `Next step:` in it. Before ADR-100 the same failure looked like a ~5-minute wait followed by "Claude CLI exited with no output. Check on the server: 1) `claude --version`…". The advice in that text had nothing to do with the cause.

**Cause.** The host bridge runs `claude` as a service user, and that user's Claude login is no longer valid: the refresh token expired or was revoked. When the server refuses the refresh (`invalid_grant`), the CLI clears both tokens in `~/.claude/.credentials.json`. To check without changing the file (it prints only whether the tokens are present):

```bash
sudo -u <user> python3 -c 'import json;o=json.load(open("/home/<user>/.claude/.credentials.json"))["claudeAiOauth"];print(bool(o["accessToken"]),bool(o["refreshToken"]),o["expiresAt"])'
grep -E "direct OAuth refresh rejected|OAuth refresh refused" ~<user>/.local/state/ai-council-bridge/bridge.log | tail -3
```

`False False 0` means the login has been erased.

**Fix.** Log in again as the same user on the bridge host: `sudo -u <user> -H claude auth login`. Do not copy credentials from another account and do not edit the file by hand. The bridge rereads the credentials before every turn, so no restart is needed. Send the message again.

### 15. After DR with a lost `AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`, all forge integrations are broken

**Symptom.** After a restore, no forge integration works; tokens/keys cannot be decrypted.

**Cause.** Forge OAuth refresh tokens and the GitHub App private key are encrypted at rest in Postgres with this Fernet key (`AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`, default `[]`, shared by state-service and forge-service). If the key is lost, the rows survive but cannot be decrypted.

**Fix.** Not a disaster, but laborious: every user goes through OAuth again via `Settings → Forges → Reconnect`; an admin re-uploads the GitHub App private key via `Settings → Git Forges`. Store the key like any secret whose loss cannot be undone: in at least three places.

---

## MCP & hooks

### 16. All heavy MCP tools (`grep_code`, `brief_me_on`, `get_project_overview`, `list_projects`) hang for ~60 s and return an empty `Error executing tool …`, while `list_knowledge` works

**Symptom.** Heavy MCP tools hang for ~60 s and return an empty error; light tools work.

**Cause.** An `async def` route of api-gateway did blocking filesystem I/O inline (`Path.rglob`/`read_text` across a project of ~6k files). FastAPI does **not** offload `async def` handlers: the event loop froze at 100% CPU, and all other requests queued up.

**Fix.** The filesystem walk was moved to parser-service (the `CodeSearch` RPC, offloaded through `asyncio.to_thread`, with hard limits); the gateway route is now a thin proxy. The lint guard `test_thin_gateway_convention.py` fails CI when a synchronous filesystem API appears in a route file. If the gateway hangs, take a stack dump of it:

```bash
py-spy dump --pid <gateway_pid>   # find the blocked MainThread
```

### 17. "Tool Calls" / latency in the UI show 0 for live sessions; phantom sessions with `ended_at IS NULL` hang around forever

**Symptom.** Live session metrics are zero; unclosed sessions never disappear.

**Cause.** (A) On resume after the 30-minute timeout, mcp-server generates `<id>-resumed-<N>` for `agent_session`, but `wrap.py` lost the remapped id, so `mcp_tool_call` kept the old id → the JOIN found nothing. (B) The only session "closer" was in-memory (the timeout scanner + graceful shutdown) and was lost when mcp-server restarted; the SessionEnd hook wrote only metadata, not the actual end of the session.

**Fix.** `wrap.py` passes the remapped id through a `ContextVar` override; the SessionEnd hook now calls `close_sessions_by_root_id` (a prefix match closes every `-resumed-N`); the Temporal schedule `close-stale-sessions` runs `*/15 * * * *` as defense in depth; migration 005 backfilled the old rows.

```bash
docker compose -f infrastructure/docker-compose.yml up -d --build \
  mcp-server telemetry-service orchestrator
```

### 18. mcp-server emits telemetry warnings / cannot reach telemetry-service in local dev

**Symptom.** The mcp-server logs show telemetry warnings; ingest calls fail without telemetry-service.

**Cause.** `AI_COUNCIL_TELEMETRY_ENABLED` defaults to `true`; without a running telemetry-service the gRPC ingest fails.

**Fix.** Disable telemetry for local dev:

```bash
# AI_COUNCIL_TELEMETRY_ENABLED=false
#   → the dispatcher is not built, gRPC ingest is skipped,
#     in-process Prometheus emission stays, the tools work unchanged
docker exec mcp-server printenv AI_COUNCIL_TELEMETRY_ENABLED   # verify
```

Every feature flag is an env var that takes effect after a restart; there is no dynamic runtime configuration (`AI_COUNCIL_ENFORCEMENT_TOOLS_ENABLED` / `AI_COUNCIL_REFLECTION_TOOLS_ENABLED` follow the same restart-required pattern).

### 19. The AF_UNIX permission gate fails with `EADDRINUSE` at startup or hangs on stop

**Symptom.** The permission gate does not start (`EADDRINUSE`) or hangs when the server stops.

**Cause.** A stale Unix socket file left by a previous non-graceful exit, or a hung permission callback that blocks the server teardown.

**Fix.** `PermissionGate` unlinks the stale socket before `bind()`; `stop()` cancels all in-flight handler tasks **before** `server.close()`/`wait_closed()`. The gate fails closed: a callback that raises, or an answer outside `{allow,deny}`, → "deny"; a malformed request → the connection closes without an answer (the hook reads nothing → the CLI treats it as deny).

---

## Analysis pipeline

> Hooks start analysis automatically — do not start it by hand. The entries below describe pipeline failures and their systemic fixes.

### 20. After the first successful analysis, every later full analysis silently does nothing (all layers "skipped/completed")

**Symptom.** A repeated full analysis marks all layers as skipped/completed and does not change the graph.

**Cause.** `_resolve_layers_to_run()` treated `static_layers=None` as a resume and filtered out every layer that already had `LayerMetadata` nodes in Neo4j — and those nodes survive across runs.

**Fix.** `layers=None` now means "run **all** layers" (a full reanalysis); filtering by completed layers applies only when a layer list is passed explicitly (resume).

### 21. Incremental analysis misses changes from git merge, cherry-pick, IDE save, manual edits

**Symptom.** Some changes never reach the incremental reanalysis.

**Cause.** `finish_analysis.sh` read only the project's list of changed files (since ADR-123 — `<state root>/_projects/changed-{id}`, the path comes from `hook_project_changed_file`; before that `/tmp/.ai-council-changed-{id}`). Only the Claude Write/Edit hook fills that list, so anything that bypassed those hooks was invisible.

**Fix.** The script now merges the session-tracked files with detection through `git diff` (staged + unstaged). Backward compatibility: `changed_files=None` → full analysis.

### 21.1 The Stop hook writes "sent the L4-L10 batch", but there is no analysis

**Symptom.** The hook log has the line `finish-analysis … sent the L4-L10 batch (N files)`, but the project's job list shows no new analysis.

**Cause.** The hook can only know that the request was sent. The stack decides whether to run it, and most often it **ignores** the batch: hook batches run only if `AI_COUNCIL_AUTO_REANALYSIS_ENABLED` is on in api-gateway, and it is off by default (temporarily, since 2026-06-20, `knowledge/decision/376292662d694e408073d4879baaf7af`). The gateway returns `202` in both cases. Before ADR-123 the answer was not recorded anywhere, and the hook wrote "triggered".

**Fix.** The stack's response is logged next to the hook log, in `~/.claude/hooks/ai-council-finish-analysis-hook.log` (when the log was moved with `AI_COUNCIL_HOOK_LOG_FILE` or `AI_COUNCIL_HOOKS_ROOT`, `~/.claude/hooks/ai-council-bin/council-hooks place side-log finish-analysis` prints the path), one line per request:

```
2026-09-22T12:59:38+0300 project=<id> curl=0 {"job_id":"",…,"status":"ignored","message":"auto-reanalysis disabled"} HTTP 202
```

| What the line contains | What it means |
|---|---|
| `"job_id":"<id>"`, `"status":"pending"` | the stack started the batch; its outcome is in `GET /api/v1/analysis/<id>` |
| `"message":"auto-reanalysis disabled"` | the stack's switch is off — to get batches, set `AI_COUNCIL_AUTO_REANALYSIS_ENABLED=true` in api-gateway |
| `"message":"no changed files"` | the hook sent an empty list — a hook defect; this must not happen |
| `curl=` is not zero or `HTTP` is not 2xx | the stack is unreachable or refused the request; the refusal text is on the same line |

If there is no line at all, the hook exited before sending: check the hook log for the step at which it exited. The line
`hook-triggered analysis is switched off` means the client-side switch is off:
`AI_COUNCIL_REANALYZE_ENABLED=false` in the process environment or `"reanalyze_enabled": false` in the hooks'
`config.json`. It turns off both the per-file analysis on write (the `council-hooks … reanalyze` hook) and the batch on Stop,
for cases where the agent's edits must not change the project graph. Unlike the stack's
`AI_COUNCIL_AUTO_REANALYSIS_ENABLED`, it applies to one process or one machine, not to
all clients at once.

**Structural refresh on write.** The stack's switch controls edit notifications too:
with `AI_COUNCIL_AUTO_REANALYSIS_ENABLED` off, `POST /api/v1/projects/<id>/reanalyze-file`
returns `202 {"status":"ignored","message":"auto-reanalysis disabled"}`. With the switch on, the
notification queues a structural refresh (L1–L3 and L6) over the server's project tree. The response
includes a `job_id` whose outcome is available at `GET /api/v1/analysis/<job_id>`. Repeat notifications
from the same requester can be covered by an equivalent job that is still waiting in the queue.

### 22. Subprocess output capture deadlocks / a process leaks on commands with output >~64 KiB (lint/test/build)

**Symptom.** On "chatty" commands (lint/test/build) the process hangs forever.

**Cause.** The naive `raw = await proc.stdout.read(MAX+1); await proc.wait()` stops reading after MAX+1 bytes; the child blocks on `write()` into a full pipe, the parent blocks on `wait()` → the process hangs forever.

**Fix.** Drain stdout to EOF in a loop, keep output up to the cap and **discard** the rest while still reading (`council_agent/handlers/run_precommit_check.py::_read_capped`). Add a wall-clock bound: spawn with `start_new_session=True`, wrap in `asyncio.wait_for`, on timeout `os.killpg(SIGTERM)` then SIGKILL, return exit 124. Do **not** copy the read-then-wait pattern from `commit.py::_git` for commands with unbounded output.

### 23. A Temporal workflow fails while serializing an activity payload

**Symptom.** The workflow cannot serialize an activity payload.

**Cause.** Temporal's payload converter cannot serialize `dict[str, object]`.

**Fix.** Use `dict[str, Any]`. (Related: the async alembic `env.py` closes the event loop after `command.upgrade` and leaks cross-loop asyncpg futures — build a fresh engine for every `asyncio.run` in test helpers.)

---

## Dev-server preview

Preview runs on the AI Council side through `caddy-preview` (`8081:80`). Defaults: `AI_COUNCIL_PREVIEW_DOMAIN=preview.localhost`, `AI_COUNCIL_PREVIEW_SCHEME=http`, `AI_COUNCIL_CADDY_ADMIN_URL=http://caddy-preview:2019` (in-cluster, not published), dev-server port range `AI_COUNCIL_DEV_SERVER_PORT_RANGE_START=30000` .. `..._END=30999`.

### 24. The operator clicks Start, then Stop → the row reopens in an inconsistent state, or an orphaned Caddy route + agent subprocess remain

**Symptom.** After a quick Start→Stop the dev-server record is out of sync; an orphaned route stays in Caddy and a subprocess stays on the agent.

**Cause.** Start and Stop originally used different Temporal workflow ids and could run concurrently: Stop deletes the row while a late Start activity flips it to `running`. A naive shared id maps the cross-operation collision to `ALREADY_EXISTS`, which the gateway treats as an idempotent retry → it returns Start's id to the Stop call (a silent correctness bug).

**Fix (layered).** L1 — a DB state machine with `ALLOWED_TRANSITIONS` + conditional `expected_from_statuses`/`expected_statuses` on update/unregister; L2 — a shared workflow id `dev-server-<task_id>` with `ALLOW_DUPLICATE`; L3 — the orchestrator's pre-flight decision matrix → a cross-operation collision = `FAILED_PRECONDITION`; L4 — the gateway maps it to HTTP 409; L5 — the UI hides Stop during `starting` (`CAN_STOP = {running, crashed}`) and shows `toast.info` on 409 instead of an error.

### 25. The preview URL `*.preview.<domain>` returns 401, or works in production but not in local dev

**Symptom.** The preview URL returns 401; or preview works in production but not locally.

**Cause.** Caddy `forward_auth` validates the httpOnly cookie `ai_council_access` at `/api/v1/auth/preview-check`; the cookie is `SameSite=lax` and is scoped to the operator's `preview_cookie_domain`. Local dev (`localhost`/`preview.localhost`) cannot share the cookie — browsers reject TLD-like cookies on `.localhost`.

**Fix.** In production, set `preview_cookie_domain=.council.example`; in local dev, leave it empty and use a different flow (manual token injection or a Caddy bypass). In the Caddy route, `forward_auth` **must** come **before** `reverse_proxy`, otherwise authorization is bypassed. The MVP gate is "any authenticated user", **not** per-task-owner (multi-tenant support is tracked as T10.3.followup-a).

---

## Tests & local dev

### 26. Tests fail with `ModuleNotFoundError` on a workspace member right after `uv sync`

**Symptom.** After installing dependencies, the tests cannot find the workspace packages (`ModuleNotFoundError`).

**Cause.** `scripts/setup-dev.sh` runs a plain `uv sync`, which is **not enough** for a workspace: plain `uv sync` leaves the workspace members uninstalled. The script is out of date on this point.

**Fix.** The canonical command:

```bash
uv sync --all-packages   # --all-packages is REQUIRED, otherwise workspace members are not installed
```

### 27. `ask_question` / the "Evidence" button does not write an answer — this is not a bug

**Symptom.** You expected a synthesized answer, but got excerpts from the graph and the vector index with FQNs and scores.

**Cause.** This is by design (**ADR-072**). AI Council does not synthesize answers and holds no LLM key;
the API-key substrate (`AI_COUNCIL_LLM_PROVIDER` / `AI_COUNCIL_LLM_API_KEY`) was removed together with
its variables. Model work in the product runs only through the agent substrates: the host worker
`agent-job-worker` (document ingest, ticket distillation, knowledge review, branch naming) and
the vendor CLI on the task VM (workspace chat, commit message).

**What to do.** Read the output for what it is: the leading line names the routing path
and "showing N of M", followed by excerpts, each with an FQN. Follow the FQNs further:
`explore_entity`, `brief_me_on`, `get_knowledge`. If you get "Nothing in the knowledge base
matched", that is a fact about the project's index: rephrase or broaden the query, run `grep_code` on
the literal, or use `search_code(semantic=true)`.

**If old `AI_COUNCIL_LLM_*` variables remain in your `.env`**, they no longer affect anything, and
this is the only place where an unused provider key can be stored. Delete them.

### 28. `AI_COUNCIL_JWT_SECRET` is not set — api-gateway does not start / tokens are not validated

**Symptom.** api-gateway fails at startup or rejects VM agent tokens.

**Cause.** In api-gateway, `AI_COUNCIL_JWT_SECRET` has **no** default (`${AI_COUNCIL_JWT_SECRET}`). agent-gateway, meanwhile, defaults it to `change-me-in-production`. It is **one** secret shared by both services; if the two differ, agent JWT validation breaks.

**Fix.** Set the same secret for both services through `.env` and bring the stack up:

```bash
# AI_COUNCIL_JWT_SECRET=<one shared secret for api-gateway and agent-gateway>
docker compose -f infrastructure/docker-compose.yml up -d
```

### 29. A service never becomes healthy / "cannot see" a neighboring service — mismatched `AI_COUNCIL_*` host:port

**Symptom.** A container does not become healthy, or the logs show connection errors to a neighboring service.

**Cause.** The env values must match the config fields exactly (`host:port` format). Inter-service addresses are internal DNS names of the Docker network, **not** `localhost` and **not** ports published on the host. The depends_on conditions do apply: most app services wait for `nats: service_healthy`; `state-service`/`telemetry-service`/`task-workspace-service`/`grafana` wait for `postgres-bootstrap: service_completed_successfully`; `orchestrator`/`analysis-worker` wait for `temporal-init: service_completed_successfully`; `mcp-server` and `ui` wait for `api-gateway: service_started`.

**Fix.** Check the addresses against the compose reference defaults:

```bash
# AI_COUNCIL_NEO4J_URI=bolt://neo4j:7687   AI_COUNCIL_NEO4J_USER=neo4j
# AI_COUNCIL_NATS_URL=nats://nats:4222
# AI_COUNCIL_OTEL_ENDPOINT=http://jaeger:4317
# Redis: rag-service redis://redis:6379/0, api-gateway /1, task-workspace-service /2
# inter-service: graph-service:50052, vector-service:50053, state-service:50054,
#                telemetry-service:50058, task-workspace-service:50059
docker compose -f infrastructure/docker-compose.yml ps
docker exec <service> printenv | grep AI_COUNCIL_
```

In the full stack, NATS JetStream is configured by a file (`command: -c /etc/nats/nats.conf`). Do **not** duplicate the JetStream options (`--jetstream`/`--store_dir`) in `command` for the full stack (that is the infra-only file's pattern).

### 30. Hooks / MCP are not active — conventions and context are not delivered

**Symptom.** The convention/context hooks do not fire; the `mcp__ai-council__*` MCP tools are not available in Claude Code.

**Cause.** The hooks and the MCP registration are installed **separately** from compose, by their own script, and are not tied to one project (MCP is now registered globally, in user scope).

**Fix.**

```bash
bash scripts/install-hooks.sh
#   symlinks the convention+telemetry hooks into ~/.claude/hooks/,
#   registers the hooks in ~/.claude/settings.json,
#   registers the ai-council MCP server in user-scope ~/.claude.json
#   (claude mcp add --scope user) at ${AI_COUNCIL_MCP_URL:-http://localhost:8090/mcp}
#   — available in all projects; no separate .mcp.json is needed in each project.
```

Verify: `claude mcp list` must show `ai-council ... ✔ Connected`. If it does not, restart Claude Code (the user-scope registration is read when the process starts).

> For a remote installation (`AI_COUNCIL_URL=…` + `AI_COUNCIL_API_TOKEN=…`) the script checks the token first (fail-fast): on 401/403 it stops with a clear error instead of leaving a config that silently returns `🔑 Not authenticated` later.

### 30.1 The hook prints "AI Council UNAVAILABLE" on every prompt

**Symptom.** An "AI Council UNAVAILABLE" block appears at the start of every answer.

**Cause.** The hook that delivers context (the project rules on a prompt — `council-hooks project-conventions` — or a file's context — `council-hooks context` — before a Read, an edit or a shell command) could not fetch it. This is **not** always a service failure: the hook tells the causes apart by the HTTP code (`council-hooks/src/delivery.rs`, `read_failure_notice`):
- **404** — the project-id in the cache `<state root>/_projects/resolved-<name>@<directory path>` is stale (the project was recreated under a new id). The hook silently invalidates the cache and **heals itself** on the next prompt. The default root is `/tmp/.ai-council-state-<uid>`. The hook asks mcp-server (`GET <AI_COUNCIL_MCP_URL>/hooks/project`) which project a directory belongs to, by the directory name and the `origin` remote; the hook log has the line `project resolved by <rule>` or `project resolution: mcp-server answered HTTP <code>`.
- **401/403** — the token in `~/.claude/settings.json` `"env"` is missing, expired or has no access. The hook prints a separate notice (not an "outage").
- **transport / 5xx** — a real failure; the "UNAVAILABLE" banner is printed.

**Fix.** Look at the hook log — `~/.claude/hooks/ai-council-hooks.log`; `~/.claude/hooks/ai-council-bin/council-hooks place log` prints where it is when `AI_COUNCIL_HOOK_LOG_FILE` or `AI_COUNCIL_HOOKS_ROOT` moves it (the tail of the log shows `curl 404` / `curl 401` / `transport FAIL`). For 401/403, check `AI_COUNCIL_API_TOKEN`. For 404, the next prompt is usually enough; to force it, run `rm -f /tmp/.ai-council-state-$(id -u)/_projects/resolved-*`.

### 31. The agent says "BLOCKED by the AI Council KB-first gate" and cannot read anything

**Symptom.** Every `Read`/`Grep`/`grep` through Bash is refused with a message about the KB-first gate.

**Cause.** This is the expected behavior of the KB gate `council-hooks kb-gate` (see `setup-guide.md` §13.8): the session has not consulted the knowledge base yet. The gate opens by itself after the first call to `list_knowledge` / `brief_me_on` / `get_knowledge` / `list_conventions` — which is exactly what the "Knowledge base first" convention requires.

**When it really is a problem.** The KB tools `mcp__ai-council__*` are not available in the client: mcp-server is down, the tools are hidden through `permissions.deny`, the client was started with `--strict-mcp-config` without ai-council, or a custom `.ai-council/mcp_tool_profiles.yml` lacks the `ReadOnly` marker. In this case the gate **gives up by itself after 3 refusals** (`kb_gate_max_denials`), and the log has the line `GIVING UP after N denials`. To diagnose, run `/mcp ai-council list` and read the tail of `~/.claude/hooks/ai-council-hooks.log` (the `kb-gate` lines).

**Fix.** In the normal case, query the knowledge base. If the knowledge base is temporarily unavailable and the work in this session must continue, a person types `/council-without-kb`: the gate is lifted only for the current conversation (and its subagents) and comes back by itself after the first successful call to the knowledge base (ADR-177). The agent cannot run this command — it can only ask for it. If the project does not need the knowledge base at all, set `{"env": {"AI_COUNCIL_KB_GATE_ENABLED": "false"}}` in `<project>/.claude/settings.json`, or `"kb_gate_enabled": false` in the hook package's `config.json` (this survives auto-updates).

**A separate case: macOS and hooks older than 2026-09-02.** If an agent on a Mac reports that the gate refuses **everything** — including commands that have nothing to do with the project (`command -v pandoc`) — and that calls to the knowledge base change nothing, the cause is not the gate's logic. It is `hook_log.sh`, which before 2026-09-02 took the time with the GNU extension `date +%s%3N`. BSD `date` does not support it, prints garbage and **exits successfully**, so the `|| date +%s` fallback never fired, and the arithmetic that followed aborted the whole enclosing `if … fi` together with the `exit 0` inside it. All the "skip" branches could no longer exit and fell through to the `deny` at the bottom of the file.

You can recognize it in the log at a glance: timestamps like `15:17:18.3N` instead of milliseconds, and `— allow`, `GIVING UP` and `DENY` in a row within one run.

```
tail -40 ~/.claude/hooks/ai-council-hooks.log
```

The fix is to update the hook package (run `install-hooks.sh` again, or wait for `council-hooks self-update` to run at session start). Temporarily, until the update, use the switch from the paragraph above; there is no need to remove the gate from `settings.json` by hand. The same defect silently disabled all mtime-based debounces on a Mac (reanalysis, curation): they used the GNU-only `stat -c %Y`; they work again after the update. The gate `tests/unit/test_hooks/test_hooks_run_on_bsd_userland.py` runs the hooks against BSD stubs of `date`/`stat`, so a regression of this kind is caught on a Linux build.

### 31.1 An agent lists one AI Council tool, `council_unreachable`, instead of AI Council's tools

**Symptom.** In an agent connected through the MCP bridge (`council-hooks mcp-bridge`), the `ai-council` server has a single tool, `council_unreachable`, whose description says "AI Council is not reachable at <address> right now (<cause>)"; a call of any AI Council tool returns the same sentence. The agent itself works.

**Cause.** The bridge did not get an answer from mcp-server: the connection was refused, the address does not resolve, the gateway answered 502/503/504, or nothing answered within 5 seconds (a stand that is still starting). So that the agent is never held waiting, the bridge answers for AI Council itself and asks the server again every 5 seconds. A server that answers with its own refusal (401, 403, 400) is not this case: the agent gets that error as it is. On macOS with AI Council on the local network, when macOS refused `council-hooks` the network, the description names the switch instead: System Settings → Privacy & Security → Local Network → council-hooks.

**Fix.** Bring the server back or fix the address (`AI_COUNCIL_MCP_URL` in the agent's MCP entry). Nothing has to be done in the agent: once AI Council answers, the bridge tells the agent that its tools changed, and AI Council's tools appear in the same session. Calling `council_unreachable` checks at once. The bridge's stderr — what the agent's MCP panel (`/mcp` in Claude Code) shows — has one line when AI Council stops answering and one when it answers again.

### 31.2 Every prompt says "AI Council is not answering on this machine"

**Symptom.** The agent's context on each prompt (and before a file is read) starts with "⚠️ AI Council UNAVAILABLE — …: AI Council is not answering on this machine (<cause>). The hooks do not wait for it". The agent works, without the project's rules and knowledge.

**Cause.** A hook or the MCP bridge on this machine found the AI Council service away — not reached, no answer in time, or HTTP 502/503/504 — and the machine remembers that for 30 seconds, per service address (`<state root>/_projects/council-away-*`), so that the next hooks do not make the agent wait again. A bridge that is running asks again every 5 seconds; without one, the first hook after the 30 seconds asks again.

**Fix.** Bring the server back or fix the address (`AI_COUNCIL_URL`, `AI_COUNCIL_MCP_URL`). Nothing has to be done on the machine: the first answer from AI Council forgets the memory, and the next prompt gets the rules again. The hook log (`council-hooks place log`) names the cause on the lines of the hook that found AI Council away.

---

The full installation of the AI Council side is in `docs/setup-guide.md`; installing the agent on a VM is in `docs/vm-install-guide.md`.

---

## Data stores and image versions

### 34. `postgres` does not start: `database files are incompatible with server`

**Symptom.** After a deployment, the `postgres` (or `temporal-db`) container does not come up; the logs show:

```
FATAL:  database files are incompatible with server
DETAIL: The data directory was initialized by PostgreSQL version 17,
        which is not compatible with this version 15.19.
```

**What it means.** A Postgres data directory belongs to the major version that created it.
The refusal is explicit and **non-destructive**: the data is intact; the server only refuses to open it.

**How this happens.** The stack can migrate the databases by itself (ADR-086), but only if the deployment
brings up `postgres-preflight` **before** the main `up`, while the old server is still alive and its data is still
readable. `scripts/deploy-stack.sh` (which `scripts/quickstart.sh` runs) does this. A bare
`docker compose up -d` does not: in that case the gate refuses and the old container keeps
running, so you can see this message only if the container has already been recreated by hand.

**What to do.** Roll out the previous release (with the old pin), make sure the old server
has come up and is serving, and repeat the deployment through `scripts/deploy-stack.sh`.

### 35. Rollback after a Qdrant or Postgres version change

The previous generation is **never deleted**. It is the rollback point, and it costs no extra
disk space.

A rollback takes **two** steps together; neither works on its own:

1. roll out the previous release (it pins the old image version);
2. set the generation variable in `.env` back to the value that release ran with:
   `AI_COUNCIL_QDRANT_STORE_GEN` and/or `AI_COUNCIL_PG_STORE_GEN`. **An empty string** means
   the layout at the root of the volume — that is how every installation made before this mechanism existed is laid out.

The new generation also stays on disk. Deleting it (and the old one, after a successful
transition) is a separate, deliberate operator action; no script does it.

### 36. The Temporal UI at `:8080` does not open

This is expected. `temporalio/ui` is **excluded from the distribution** and lives only in
`infrastructure/docker-compose.override.yml`, which is not part of the bundle. The customer does not have this
container, and host port `:8080` is free in the full stack.

To view workflows without the UI, use the CLI from `temporal-admin-tools`, which is part of the distribution:

```
docker compose run --rm temporal-init sh -c 'temporal workflow list --address temporal:7233'
```

A developer does not need to do anything: a local `docker compose up` picks up the override
automatically.

## Tickets and private-network addresses

<a id="private-forge-access"></a>

### 40. Restoring access to a private forge or ticket tracker

In **Settings → Git Forges**, read the reason shown on the connection or after
**Test connection**. A platform administrator can review saved web and API hosts
across companies in **System health → Data → Forge destinations → Check forge hosts**.

| Reason | Action |
| --- | --- |
| Internal address | Check the saved URL. If the reported hostname belongs to a trusted corporate service, allow that exact hostname. If the provider uses distinct web and API hosts, review each separately. |
| Cloud metadata | Correct the saved URL. Cloud metadata is always blocked, including when listed explicitly. |
| Temporary DNS failure or no usable answer | Check the hostname and DNS as seen by `forge-service`, then repeat the check. Treat an incomplete report as unresolved. |
| Authorization is no longer valid | Reconnect the account in **Settings → Git Forges**. For a token-based connection, connect with a valid token. An allowed address only confirms the DNS and address policy checks. |

Ticket trackers can report the same internal-address restriction in **Settings → Ticket
Sources → Test connection** or in the ticket binding dialog. The allowlist is empty by
default and shared by `forge-service` and `ticketing-service`. In the stack's `.env`,
add the exact trusted hostname shown in the report. Preserve other approved
entries and separate them with commas. A fictional example:

```bash
AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL=forge.corp.example
```

Recreate the services so they receive the changed environment. For a source
installation that uses only the base Compose file, run from the repository root:

```bash
docker compose -f infrastructure/docker-compose.yml up -d forge-service ticketing-service
```

Use the full set of overlays for your installation.
Click **Check again** in **Forge destinations** and confirm the hostname is
allowed. Then use **Test connection** or reconnect in **Settings → Git Forges**
and verify access to a repository. The destination check covers DNS and address
policy. The connection check exercises the actual provider.

To revoke the exception, remove the hostname from the list, or set the value
to empty to revoke all exceptions. Apply the same Compose command and recheck.

## Host worker (agent-job-worker)

### 41. A host worker job waits or fails with the cause "the Claude account the agent-job-worker runs under is at its limit"

**Symptom.** A host worker job has the cause "the Claude account the agent-job-worker runs under is at
its limit (You've hit your session limit · resets …); the job did not run…". It is visible in System Health →
"07 Knowledge review" on pending requests, and also on code review, ticket distillation, document ingest
and the branch name suggestion.

**Cause.** The host worker runs `claude -p` under one Claude account shared by all its
jobs. If the subscription's limit is exhausted (per session or per week), the CLI does not run the task. Interactive
Claude Code sessions under the same account spend the same limit. Knowledge review does not spend an attempt
on this: the request waits until the reset time the CLI named, plus one minute (the cause names this time
after "limit lifts at"), but at least 15 minutes and at most 7 days. Until then, the dispatcher does not
start a single knowledge review run in any project. In System
Health → "07", every project with pending requests shows the waiting-for-worker state with the cause and the line "no review run starts before <time>".
The first answer from the model lifts this hold early. If the CLI did not name a time, only the requests that
hit the limit wait, 15 minutes each. Other jobs record the cause in their work record and are retried on the
next pass. In the worker log, the limit is one line, "the account is at its limit", with no traceback.

**Fix.** Wait for the named time: the queue resumes by itself. If you cannot wait, run the worker
as a user whose `claude` is logged in with a different Claude account (the "Installation and
startup" section in `docs/agent-job-worker-deploy.md`). Requests already set to wait until the reset still
wait for the named time. There is no need to stop the worker because of the limit. If you do stop it,
use Ctrl+C or `systemctl stop`, not `kill -9`: stopping the worker does not spend a request's attempt; killing it
does.

## Host disk

### 42. A deployment was refused: "not enough free disk to pull this release", the branch sweep writes "not enough free disk to export branch …", `ClonesFilesystemLow` / `ClonesFilesystemCritical` are firing

**Symptom.** One of the following:

- `deploy-stack.sh` (or `quickstart.sh`, which runs it) stopped before pulling the images: "not enough free disk to pull this release … nothing was deployed". The message states how much space is free and what the threshold is.
- The branch sweep pass row (Admin → Branch Sweeps, the project's branches page) shows "overlay <branch>: not enough free disk to export branch …", and that branch's overlay was not recomputed.
- System Health shows `ClonesFilesystemLow` (less than 10 GiB or less than 12% free) or `ClonesFilesystemCritical` (less than 4 GiB).

**Cause.** On a single-node installation, the clones, the Docker images and all the databases are on one disk. When it fills up, the databases stop: Neo4j goes into "critical error, needs to be restarted", and the graph returns 503. The deployment and the overlay export refuse to run before that point to prevent this.

**Fix.**

1. Find out what is using the space: `docker system df` and `du -sh /var/lib/docker /var/lib/containerd <clones directory>`. The volume sizes in `docker system df -v` are inflated for Qdrant's sparse files, so measure a volume with `du` from inside the container.
2. Free up space. It is safe to remove images of releases older than the previous one: `docker rmi <image>`, without `-f`. Deployments of this version do this automatically after a successful start, keeping the current and the previous release. Do not touch the data volumes: no `docker volume prune`.
3. Run the deployment again or wait for the next sweep pass.

The deployment threshold is an environment variable of the command, not a `.env` line: `AI_COUNCIL_DEPLOY_MIN_FREE_GB=30 bash scripts/deploy-stack.sh …` (default 20 GiB). The headroom that the overlay export leaves on the disk is set in `.env`: `AI_COUNCIL_BRANCH_OVERLAY_MIN_FREE_GIB` (default 10).

### 43. `DatastoreUnreachable` is firing

**Symptom.** System Health shows `DatastoreUnreachable` with the `datastore` label (`neo4j`, `postgres` or `qdrant`). The owning service is alive: `ServiceDown` is not firing.

**Cause.** Every 30 seconds the owner queries its data store with the same check as `/health/ready`, and has received no answer for three minutes. Everything that reads or writes this data store through the service fails during this time.

**Fix.**

1. The cause is in the owner's log, in the line `datastore probe: <datastore> does not answer: …`: `docker logs ai-council-graph-service-1 2>&1 | grep 'datastore probe'` (for `postgres` — state-service, for `qdrant` — vector-service).
2. The data store's own log: `docker logs ai-council-neo4j-1 --tail 100`.
3. If the Neo4j log shows "No space left on device" or "critical error, needs to be restarted", free the disk first (§42), then run `docker restart ai-council-neo4j-1`. Without free space the restart fails again.

`DatastoreNotWatched` means something else: the probe has stopped, and `DatastoreUnreachable` reads an old answer. Restarting the owning service starts the probe again.
