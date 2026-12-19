# AI Council — Complete installation and startup guide

From a clean machine to a working AI chat with project analysis.

Section numbers are stable: other documents, alerts and messages refer to them, so a number is never reused, and a skipped number is not a gap in the guide.

---

## Quick start: from one command to an analysed project

Needs a Linux machine with Docker (Compose v2.24+), `python3`, `uv` (§2.1), Node.js with npm (§1) and the Claude Code
CLI, signed in as the user who installs (`claude auth login`, §2.2) — see §1 for memory and disk. Nothing else from
§2 and §3, and no clone.

1. **Install.** Run `curl -fsSL https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh | sh` (§5.4).
   It installs the recommended release, unpacks the release's install files into `~/ai-council`, writes
   `~/ai-council/infrastructure/.env` with every secret, deploys the stack from prebuilt images, waits until
   every service behind the gateway accepts connections, starts the host processes of step 7, and prints the
   address and the administrator's sign-in.
2. **Sign in** at the printed address with the printed e-mail and password (§6.1). Step 1 prints them as
   `Administrator: <e-mail> / <password>`; the password is `AI_COUNCIL_SEED_ADMIN_PASSWORD` in
   `~/ai-council/infrastructure/.env`, and a later run keeps it.
3. **Add a project from a directory.** Put its code into the projects directory the first run asked for
   (`AI_COUNCIL_PROJECTS_DIR` in `infrastructure/.env`, by default `~/ai-council/projects`), for example
   `git clone https://github.com/pallets/flask ~/ai-council/projects/flask`. Then Dashboard → **Create Project** with
   the repository URL `/projects/flask` (§7.2).
4. **Analyse it:** open the project → **Start Analysis** (§8.1). The status reaches `COMPLETED`; a project of about a
   hundred files takes under a minute.
5. **Connect GitHub.** Register your own GitHub App (§4.4) — AI Council needs no public address, only one your browser
   opens. Enter its App ID and private key in **Settings → Git Forges** (§4.5), then click **Install** and pick your
   repositories on GitHub (§4.6).
6. **Add a project from GitHub:** **New Project → From Forge** → a repository of the installation → **Create**. AI Council
   clones it and analyses it by itself (§7.1).

7. **Use the AI chat, workspace tasks and knowledge review.** They run on three host processes — the chat bridge,
   the agent-job worker and a workspace agent — that start your own Claude Code CLI. Step 1 installs them; run it as
   your own user, not through `sudo`. It builds the processes' Python environment from what this AI Council serves
   under `/agent/` (in `~/ai-council/host-runtime`), installs them as systemd user units (`ai-council-bridge`,
   `ai-council-agent-job-worker`, `ai-council-agent`), registers the workspace agent as this machine, and starts
   them; **System Health** in the user menu shows whether they answer. The workspace agent installs its browser
   tool (Playwright MCP) and chromium with your npm into its state directory on first start. In a clone (§3),
   `scripts/quickstart.sh` runs them from the clone's code. Without `claude`, `uv`, Node.js with npm or a systemd
   user session the first install stops before deploying anything and names what is missing. To install without the
   three features, add `--no-host-workers`;
   later runs remember it, and `--host-workers` turns them on. The workspace agent runs task code as your user, and
   your user can use Docker: whoever may start a workspace task on this AI Council gets the same.

8. **Connect your coding agent.** Open **Profile → API Keys → Create Key** and run the command the page
   shows on the machine where the agent runs (§13.3). It installs the hooks and the MCP server for the
   agents it finds — Claude Code, Codex, Gemini CLI, opencode, Cursor and others (§10.1) — so AI
   Council's rules arrive with the first file the agent reads, and the knowledge of a file arrives when
   it opens it. From a clone, `bash scripts/install-hooks.sh` is the same step (§10.1).

9. **Open workspace task previews from another machine (optional).** When the address given in step 1 is
   not `localhost` (for example `http://council.example.com`), step 1 sets the preview domain to
   `preview.<that host>` — answer `AIC_PREVIEW_DOMAIN` to use another name — and prints the DNS record to
   add: `*.preview.<domain>` (A/AAAA) pointing at this host, with port 8081 reachable. A task's dev-server
   preview then opens at `http://<task>.preview.<domain>:8081/`. When the UI address is `https://`, the
   preview opens in its own tab; to show it inside the HTTPS page, configure preview TLS (acme with a
   DNS-provider token, `infrastructure/.env.example`). With the default `localhost` address previews
   open only in a browser on the same machine (`http://<task>.preview.localhost:8081/`).

To update, run the same command again — the installation keeps `install.sh` in `~/ai-council`, so
`~/ai-council/scripts/install.sh` does it too. It installs the release the installation is set to: `stable` for a
first install, the release you pinned with `--tag`. `--tag <new release>` pins another release, and
`--tag stable` brings a pinned installation back to the recommended one. It keeps `.env`, its secrets and the
data, and rebuilds the host processes of step 7 from the new release. In a clone, `git pull` and
`scripts/quickstart.sh` do the same: later runs take the registry and the release from `infrastructure/.env` and
restart the host processes on the code of the clone. A clone's first run names them —
`scripts/quickstart.sh --registry ghcr.io/ai-council-io/ai-council --tag stable` or `--from-source`.

To run no prebuilt image of AI Council at all, install from source instead of step 1: clone the repository (§3) and
run `scripts/quickstart.sh --from-source` in it (§5.5). Steps 2–7 are the same.

---

## 1. System requirements

| Component | Minimum | Recommended |
|-----------|---------|---------------|
| **Docker** + Docker Compose | v2.24+ | latest |
| **Python** | 3.11+ | 3.12 |
| **Node.js** | 20+ | 20 LTS |
| **CPU** | 4 cores | — |
| **RAM** | 8 GB | 16 GB |
| **Disk** | 30 GB free | 50 GB free |
| **OS** | Linux (Ubuntu 22.04+) | — |

Measured on a clean Ubuntu 24.04 machine with 4 cores and 8 GB (2026-12-03): the stack and the three host processes
(Quick start, step 7) take about 6.6 GB of memory before any project; analysing a project of about a hundred files,
an AI chat turn, a workspace task and a knowledge review together peaked at 7.4 GB, leaving under 0.6 GB. 8 GB is
therefore enough to try AI Council on a small project; for larger projects or several users take 16 GB. On disk the
installation takes about 25 GB — images ~19.6 GB, volumes ~2.4 GB, the host processes' Python environment ~0.9 GB —
and the deploy refuses to start with less than 20 GiB free where Docker keeps its images
(`AI_COUNCIL_DEPLOY_MIN_FREE_GB`). Analysed projects, their clones and the knowledge base grow from there.

The vector service holds two embedding models: `bge-small-en-v1.5` for code and
`multilingual-e5-large` for the knowledge base (it finds an English entry for a Russian question). This takes
~1.6 GB of memory when idle and up to ~3.5 GB while a collection is migrated to another model. The migration runs
automatically after an upgrade if the new version changes a collection's model; its progress is shown in System Health → Vector index.
The service image is ~2.7 GB.

---

## 2. Installing the tools

### 2.1 uv (Python package manager)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc  # or restart the terminal
```

### 2.2 Claude Code CLI

```bash
# Option 1: npm (if Node.js is already installed)
npm install -g @anthropic-ai/claude-code

# Option 2: via curl
curl -fsSL https://claude.ai/install.sh | bash
```

After installing, log in:
```bash
claude auth
# A browser opens → log in with your Anthropic account
```

Verify:
```bash
claude --version
claude -p "say hi" --model haiku  # Quick test
```

---

## 3. Cloning AI Council

```bash
cd ~/projects  # or any directory
git clone https://github.com/ai-council-io/ai-council.git ai_council
cd ai_council
```

### 3.1 Installing the Python dependencies

```bash
# IMPORTANT: --all-packages is required (workspace members)
uv sync --all-packages
```

### 3.2 Generating the proto stubs

```bash
bash scripts/gen-proto.sh
```

---

## 4. Configuring the environment

### 4.1 The `.env` file

```bash
cp infrastructure/.env.example infrastructure/.env
# or create it by hand:
```

**Minimal `infrastructure/.env`:**

```bash
# Directory with the projects to analyze (absolute path)
AI_COUNCIL_PROJECTS_DIR=/home/<user>/projects

# JWT secret (generate: python -c "import secrets; print(secrets.token_urlsafe(32))")
AI_COUNCIL_JWT_SECRET=<generated_token>

# Log level
AI_COUNCIL_LOG_LEVEL=info

# The hooks need the API token (create it in the UI: Profile → API Keys). The MCP server does not
# need one: it forwards the caller's header. For the hooks, put the token in
# ~/.claude/settings.json "env", not here.
# AI_COUNCIL_API_TOKEN=aic_...

# The AI chat model is not set here: each project chooses it in
# Settings → AI chat, from the models named in ~/.claude/settings.json.

# MCP tool profile: minimal / dev / review / ops / all (default: dev)
# AI_COUNCIL_MCP_TOOL_PROFILE=dev

# MCP context: standalone / claude-code / cursor / ide-assistant
# AI_COUNCIL_MCP_CONTEXT=standalone

# Feature flags for the enforcement and reflection tools (enabled by default)
# AI_COUNCIL_ENFORCEMENT_TOOLS_ENABLED=true
# AI_COUNCIL_REFLECTION_TOOLS_ENABLED=true

# MCP tool telemetry collection (set to false for local development without telemetry-service)
# AI_COUNCIL_TELEMETRY_ENABLED=true

# Internal forge and ticket tracker addresses are blocked by default (empty value).
# List only the exact hostnames you intend to trust, separated by commas.
# Applies to forge-service and ticketing-service. Cloud metadata stays blocked.
# AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL=forge.corp.example

# --- Database passwords (see §4.2 below) ---
# For production, generate: python3 -c "import secrets; print(secrets.token_urlsafe(24))"
# For local development you can leave them commented out — the compose defaults are used.
# POSTGRES_PASSWORD=<superuser for ai_council, used by state-service>
# TELEMETRY_USER_PASSWORD=<owner of the telemetry DB, used by telemetry-service>
# TELEMETRY_READER_PASSWORD=<read-only SELECT, used by Grafana>
```

> **Setup order**: first start Docker, log in to the UI, create an API token
> (section 6.3) and put it in `~/.claude/settings.json` `"env"` (for the hooks). Then
> register the MCP server with `scripts/install-hooks.sh` (user scope
> `~/.claude.json`, see §10/§13). You do not need to put a token for the MCP server in `.env`.

> **`AI_COUNCIL_PROJECTS_DIR`** is the folder that holds the projects to analyze.
> Docker mounts it as `/projects:ro`. For example, if a project is in
> `/home/user/projects/my-app`, Docker sees it as `/projects/my-app`.

### 4.2 Database passwords and their rotation

The Postgres container holds three roles, each with its own password:

| Role | Purpose | Variable | Default (for local dev) |
|---|---|---|---|
| `council` | Superuser, owner of the `ai_council` DB; used by state-service | `POSTGRES_PASSWORD` | `password` |
| `telemetry_user` | Owner of the `telemetry` DB; used by telemetry-service | `TELEMETRY_USER_PASSWORD` | `telemetry_pw` |
| `telemetry_reader` | Read-only SELECT on `telemetry`; used by Grafana | `TELEMETRY_READER_PASSWORD` | `telemetry_reader_pw` |

**How it works under the hood**. On every `docker compose up` the `postgres-bootstrap` init container starts (image `postgres:17-alpine`, script `infrastructure/postgres/bootstrap.sh`). It runs after `postgres` becomes healthy and before the services that use the databases start (`state-service`, `telemetry-service` and `grafana` wait for it via `service_completed_successfully`). The bootstrap script does the following:

1. `CREATE ROLE … IF NOT EXISTS` — for the first deployment and for upgrades of existing installations.
2. `ALTER ROLE telemetry_user WITH PASSWORD '${TELEMETRY_USER_PASSWORD}'` — **unconditionally**, on every start. The same for `telemetry_reader`.
3. `CREATE DATABASE telemetry IF NOT EXISTS` + grants for both roles.

This covers three cases at once: the first deployment (the roles do not exist), an upgrade from an earlier version (the `telemetry` DB has not been created), and a password rotation (the value in `.env` has changed). No manual migrations are required.

**Rotating the telemetry_user / telemetry_reader password**:

```bash
# 1. Update the value in infrastructure/.env:
nano infrastructure/.env
# TELEMETRY_USER_PASSWORD=new_password

# 2. Re-run bootstrap to apply the new value in postgres:
docker compose -f infrastructure/docker-compose.yml up -d --force-recreate postgres-bootstrap

# 3. Recreate the service that uses the database so it picks up the new environment variable:
docker compose -f infrastructure/docker-compose.yml up -d --force-recreate telemetry-service
```

**Rotating `POSTGRES_PASSWORD` (superuser)**. Bootstrap does not manage it: bootstrap itself connects as the superuser and cannot change the password it is connected with. The procedure is manual:

```bash
# 1. Connect with the current password and change the superuser's password:
docker compose -f infrastructure/docker-compose.yml exec postgres \
  psql -U council -d postgres -c "ALTER USER council WITH PASSWORD 'new_password';"

# 2. Update the value in .env and restart the dependent services:
nano infrastructure/.env  # POSTGRES_PASSWORD=new_password
docker compose -f infrastructure/docker-compose.yml up -d --force-recreate \
  postgres-bootstrap state-service
```

**Diagnostics**. If `telemetry-service` is in a crash loop with `InvalidPasswordError`, bootstrap did not run or did not see the correct variables:

```bash
docker compose -f infrastructure/docker-compose.yml logs postgres-bootstrap
# Expect "[bootstrap] Done — …" at the end.
```

### 4.3 Forge provider encryption key (T1.11, ADR-024)

`state-service` encrypts `system_config` (the GitHub App credentials), and `forge-service` encrypts `user_oauth_token` (per-user tokens). Both services use the same set of Fernet keys through the `AI_COUNCIL_TOKEN_ENCRYPTION_KEYS` variable.

**Without this variable**:
- `forge-service` refuses to start with `RuntimeError: AI_COUNCIL_TOKEN_ENCRYPTION_KEYS must be set`. This is by design: encryption is impossible without keys.
- `state-service` starts, but the `system_config Get/Set` RPCs return `FAILED_PRECONDITION` (the UI cannot save creds on Settings → Git Forges, because they are encrypted with this key).

**Generating and setting the key**:

```bash
# 1. Generate a Fernet key
KEY=$(uv run python -c "from forge_service.crypto import generate_token_encryption_key; print(generate_token_encryption_key().decode())")

# 2. Append it to .env (format: JSON list; the first key is primary, the rest are legacy keys for rotation)
echo "AI_COUNCIL_TOKEN_ENCRYPTION_KEYS=[\"$KEY\"]" >> infrastructure/.env

# 3. Restart both services so both read the same variable
docker compose -f infrastructure/docker-compose.yml up -d --force-recreate state-service forge-service
```

**Rotating the key**. Add the new key at the start of the list, and keep the old one to decrypt tokens that are already stored:

```bash
# .env: AI_COUNCIL_TOKEN_ENCRYPTION_KEYS=["<new>","<old>"]
docker compose -f infrastructure/docker-compose.yml up -d --force-recreate state-service forge-service
```

Once every `user_oauth_token` row has been rewritten with the new key (this happens naturally on each token's next refresh), you can remove the old key from the list.

**Backing up the key is critical**. Without it, the encrypted rows in `system_config` and `user_oauth_token` cannot be decrypted: losing the key means losing all credentials. Put a copy in a password manager or secret store before `forge-service` writes its first tokens.

### 4.4 Registering the GitHub App

You must create the GitHub App **on GitHub's side**. This is a one-time operation performed by the AI Council operator. After registration you get an App ID and a private key, which you enter into AI Council through the admin UI in the next step.

> ⚠️ AI Council derives the Redirect URI from **one** source, `AI_COUNCIL_UI_BASE_URL` (api-gateway, `forge_redirect_uri()` in `routes/forge_redirect.py`): `<AI_COUNCIL_UI_BASE_URL>/api/v1/auth/forge/{provider}/callback`. With the default compose setup this is `http://localhost/api/v1/auth/forge/github/callback` (the UI and api-gateway sit behind one reverse proxy). The value must match **byte for byte**: http vs https, a trailing slash and the port all count. Do not type it by hand. The **Settings → Git Forges** page prints the exact URL in the `redirect` field (the `redirect_uri` value from `GET /auth/forge/{provider}/credentials`), both in the registration form and in the card of an already saved application. If AI Council does not run on `http://localhost`, set `AI_COUNCIL_UI_BASE_URL` in `infrastructure/.env` **before** registering.

> ⚠️ **If you change `AI_COUNCIL_UI_BASE_URL`, re-register the Redirect URI.** A token already issued survives the origin change and keeps working, so the breakage does not show up at once. It shows up on the next Connect/Reconnect, sometimes months later, as a provider error page: "The redirect URI included is not valid". A historical example: before the redirect moved to a single `ui_base_url`, this guide told you to register `http://localhost:8000/...` (the direct api-gateway address). AI Council now uses port 80 (nginx), and every application registered under the old instructions is rejected because of a single `:8000`. Compare against the `redirect` field on Settings → Git Forges, and look up the application on the forge side **by Application ID, not by name**.

#### GitHub — GitHub App (not an OAuth App!)

GitHub UI → **Settings → Developer settings → GitHub Apps → New GitHub App**:

| Field | Value |
|---|---|
| **GitHub App name** | `AI Council <your-suffix>` (must be unique on github.com) |
| **Homepage URL** | The AI Council URL (for example `http://localhost`) |
| **Callback URL** | `http://localhost/api/v1/auth/forge/github/callback` (or exactly what Settings → Git Forges shows) |
| **Setup URL** (Post installation section) | the same address, ☑ **Redirect on update**. Without it, GitHub leaves the user on GitHub after installation and AI Council is never notified of the installation |
| **Request user authorization (OAuth) during installation** | ☐ unchecked |
| **Webhook → Active** | ☐ unchecked (AI Council does not use webhooks) |
| **Repository permissions → Contents** | Read & write |
| **Repository permissions → Pull requests** | Read & write |
| **Repository permissions → Metadata** | Read-only |
| **Organization permissions → Members** | Read-only |
| **Where can this GitHub App be installed?** | "Only on this account" (for a personal test) |

**Create GitHub App** → on the application page (General):
- Copy the **App ID** (the number at the top of the page).
- At the bottom, in the **Private keys** section, click **Generate a private key**. A `.pem` file downloads. Save its entire content (including `-----BEGIN/END PRIVATE KEY-----`).
- Measured 2026-09-28: an App without a Setup URL got installed on GitHub (the installation is in `GET /app/installations`),
  but AI Council received no `/callback`, so the installation did not exist in AI Council. Once the Setup URL is entered,
  clicking **Install** in AI Council again opens GitHub's settings for the App that is already installed; **Save** returns
  to AI Council with `setup_action=update` and `state`, and the installation is recorded.
- AI Council does not need the **Client ID** and **client secret**. There is no place to enter the slug either: AI Council asks
  GitHub for it (`GET /app` with the App ID and key) and builds the installation link from the App page URL
  that GitHub returns, so the link is correct for GitHub Enterprise Server too.

### 4.5 Configuring forge providers through the UI

Once the key is set, forge settings are **not** set through env vars. They are edited
at runtime on **Settings → Git Forges**. The separate `/admin/forge-providers` page no longer exists.

**GitHub is configured per deployment**: the `APP · ADMIN ONLY` block, fields **app id** and **private key (pem)**,
filled in by the admin.

1. Go to the UI → user menu → **Git Forges** → the GitHub section → enter the **app id** and the **private key (pem)** from §4.4.
2. Save → the values are encrypted with the Fernet key and written to `system_config`.
3. The provider status and the **Install** button update right after saving: the page re-reads
   the status, and forge-service reads the current App keys for everything a user is waiting on (status, installation,
   Test connection). The `SystemConfigReader` cache (60 s) serves only background operations, and it picks up
   the new value on the first such read.
4. The **Installations on GitHub** block under the App fields shows where GitHub considers the App installed
   and marks each installation: `recorded` or `not recorded in AI Council` (ADR-172). AI Council records an
   installation only when GitHub returns the person through the Setup URL. To record an unrecorded
   installation (for example, one made before the Setup URL was entered), the person who
   manages the App on that account must click **Install** in the GitHub section, select the account on GitHub and
   click **Save** there.

`Settings → Git Forges` (the user page) shows the banner "No forge provider is configured yet" until the admin fills in at least one card, and disables the Connect button for a specific provider if its creds are missing. This way the user does not get a raw `412 Precondition Failed` mid-redirect.

> Available in AI Council Enterprise: GitLab and Bitbucket. [Learn more](https://aicouncil.io/pricing).

### 4.6 Connecting your own GitHub account (as a regular user)

Once the admin has completed §4.5, any AI Council user can connect their account:

1. UI → **Settings → Git Forges**.
2. The **Install GitHub App** button becomes active.
3. Click → GitHub → select the account or organization and the repositories → **Install**.
4. GitHub returns you to the UI through the Setup URL → the list of installations.

> The redirects between AI Council and GitHub go through the user's browser. **GitHub does not open connections to AI Council** (AI Council uses no webhooks), so AI Council does not need a public IP, only a URL that your browser can reach. A local installation on `localhost` is fully functional for a single user.

After Connect, **New Project → From Forge** is available: the modal shows a forge dropdown → search through your repos (the repositories of your installations) → **Create**. To select a repository that is not in the list, use a link: paste the address of its page into the search field (ADR-172). This is how you add, for example, a public GitHub repository where you cannot install the App. Such a project is read-only, and the modal says so before you create it: AI Council analyzes it, but push, pull requests and comments are not available there. AI Council clones the repo into the shared Docker volume `ai-council_clones` (mount `/clones/<project_id>`) and starts hot analysis. Subsequent re-analysis (T1.8 push-poll, T1.6 hot-analysis trigger) runs `git fetch --depth=50 origin <branch> && git checkout` in the same tree: idempotent, no re-cloning. After ~1–5 minutes the project appears on the dashboard.

---

For private-network destinations, see
[diagnosing and restoring forge access](troubleshooting.md#private-forge-access).

## 5. Starting the infrastructure

### 5.1 All services with one command

```bash
docker compose -f infrastructure/docker-compose.yml up -d
```

This starts **~28 containers** (including analysis-worker ×2 and two one-shot init containers, `postgres-bootstrap` / `temporal-init`, which run and exit):
- **Databases**: Neo4j, PostgreSQL, Qdrant, Redis
- **Orchestration**: Temporal + Temporal UI, NATS, NATS exporter
- **Observability**: Jaeger, Prometheus, Grafana
- **Services**: api-gateway, parser, graph, vector, state, orchestrator, rag, analysis-worker (×2), mcp-server, telemetry-service, forge-service, task-workspace-service, agent-gateway
- **Workspace/preview**: caddy-preview (reverse proxy for dev-server preview URLs, port 8081)
- **UI**: React SPA + Nginx

### 5.2 Health check

```bash
# Are all containers running?
docker compose -f infrastructure/docker-compose.yml ps

# Is the API Gateway ready?
curl -s http://localhost:8000/health/ready | jq
```

### 5.3 Available interfaces

| Interface | URL | Description |
|-----------|-----|----------|
| **UI** | http://localhost | Main interface |
| **API** | http://localhost:8000/docs | Swagger documentation |
| **Preview proxy** | http://localhost:8081 | Workspace dev-server preview URLs (caddy-preview) |
| **Neo4j** | http://localhost:7474 | Graph DB (neo4j/password) |
| **Temporal** | http://localhost:8080 | Workflows (namespace: ai-council) |
| **Grafana** | http://localhost:3002 | Metrics (admin/admin) |
| **Jaeger** | http://localhost:16686 | Tracing |
| **Prometheus** | http://localhost:9090 | Raw metrics |

### 5.4 On prebuilt images: `install.sh`

Installs AI Council from the images of one release without a clone or any image build, and updates it when run
again. Needs Docker with Compose v2.24+, `python3`, `uv`, Node.js with npm (§1) and the Claude Code CLI (§2.1,
§2.2); nothing else from §2 and §3. No argument is needed: without one it installs the recommended release.

```bash
curl -fsSL https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh | sh
```

Or download `install.sh`, read it, and run `sh install.sh`.

- `install.sh` installs the recommended release — the moving `stable` tag of `ghcr.io/ai-council-io/ai-council` —
  unless `--tag` names one. It pulls the release's installer image
  (`ghcr.io/ai-council-io/ai-council/installer:stable`), unpacks the release's install files from it into
  `~/ai-council` (another directory: `--dir DIR`), and runs `~/ai-council/scripts/quickstart.sh` there with
  the remaining options.
- `--tag release-YYYY-MM-DD-HHMM` pins that release; `--registry REGISTRY` names a registry other than
  `ghcr.io/ai-council-io/ai-council`.
- In a clone of AI Council, `scripts/quickstart.sh --registry ghcr.io/ai-council-io/ai-council --tag stable`
  installs the same way from the clone's files. Every option below works with both commands.
- The first run asks for the administrator's e-mail, the projects directory (§4.1) and the address
  browsers open AI Council on, and writes them to `infrastructure/.env` with every secret. When that
  address is not `localhost`, it also asks for the preview domain (default `preview.<host>`) and prints
  the wildcard DNS record to add (Quick start, step 9). For an unattended run, set `AIC_ADMIN_EMAIL`,
  `AIC_PROJECTS_DIR`, `AIC_UI_BASE_URL` and, when the address is not `localhost`, `AIC_PREVIEW_DOMAIN`.
- The administrator's password is generated and printed at the end, with the address.
- The stack runs with the overlay `infrastructure/docker-compose.images.yml`: every AI Council image is
  pulled from `AI_COUNCIL_IMAGE_REGISTRY`, none is built. The script lists the overlay in
  `infrastructure/stack-compose-files`, so `scripts/deploy-stack.sh` deploys with it too.
- The host processes behind chat, workspace tasks and the knowledge review are installed and started as systemd user
  units of the user who runs the command (Quick start, step 7). Without them: add `--no-host-workers`; the choice is
  kept in `.env` as `AI_COUNCIL_HOST_WORKERS`, and `--host-workers` takes it back.
- HTTPS: add `--tls-cert <fullchain.pem> --tls-key <key.pem>`. The sign-in cookie is then marked `Secure`; port 80
  stays open, sends a browser that opens `http://` to `https://`, and keeps answering `curl`, the hooks, MCP and
  `/agent/` over HTTP.
- Images already loaded on the host (`docker load`): add `--no-pull`.
- Update: run it again — `~/ai-council/scripts/install.sh`, or the same `curl … | sh` line. It installs the
  release the installation is set to (the registry and the release are read from `.env`), asks nothing and keeps
  `.env`, its secrets and the data. `--tag <new release>` pins another release; `--tag stable` brings a pinned
  installation back to the recommended one. In a clone: `git pull`, then `scripts/quickstart.sh` again.

### 5.5 From source: `quickstart.sh --from-source`

Builds every AI Council image on this machine from a clone of the repository and installs from them; no AI Council
image comes from a registry. Images of other vendors (PostgreSQL, Neo4j, Qdrant, Temporal, …) are still pulled.
Needs a clone (§3), Docker with Compose v2.24+ and `python3`.

```bash
git clone https://github.com/ai-council-io/ai-council.git ai-council && cd ai-council
scripts/quickstart.sh --from-source
```

- The first run asks the same questions as §5.4 and writes them to `infrastructure/.env` with every secret.
- The images overlay is not used: `scripts/deploy-stack.sh --build` pulls the other vendors' images and builds the
  rest from the clone before the stack starts. The first build takes a while and needs the free disk of §1.
- `--from-source` takes no `--registry`, `--tag` or `--no-pull`. HTTPS and the host processes work as in §5.4; the
  host processes run from the clone's code.
- Update: `git pull`, then `scripts/quickstart.sh --from-source` again. It asks nothing, keeps `.env`, its secrets and
  the data, and rebuilds the images that changed.

---

## 6. Authentication and user management

### 6.1 First login

1. Open http://localhost
2. Log in as the **default administrator**: `admin@ai-council.local` / `admin`
3. **Change the password immediately**: avatar (top right corner) → Profile & API Keys → Change Password

> **Important**: self-registration is disabled. Only an administrator can create users.

### 6.2 Creating users

Avatar → **Manage Users** (admins only) → **Create User**.

Enter: email, name, password (min. 8 characters), role (admin / user).

> Available in AI Council Enterprise: Several companies. [Learn more](https://aicouncil.io/pricing).

> Available in AI Council Enterprise: Custom roles. [Learn more](https://aicouncil.io/pricing).

### 6.3 API tokens (for MCP and the hooks)

API tokens are long-lived keys of the form `aic_...` for programmatic access to the API.
They are needed for:
- **Claude Code hooks**, so that conventions and context are delivered automatically
- **The MCP client**: the token is registered in the user-scope config `~/.claude.json` (through `claude mcp add --scope user`, which `install-hooks.sh` runs). The MCP server **forwards** this header to the API Gateway, so every MCP call runs under your key (per-user). The MCP server has no server-side token.

**Creating a token:**

1. Avatar → **Profile & API Keys** → API Keys → **Create Key**
2. Copy the key: **it is shown only once**

> The MCP server (Docker) does **not need** `AI_COUNCIL_API_TOKEN` in `infrastructure/.env`: it holds no token of its own and passes the caller's header through. The token is set when the MCP server is registered in the user-scope `~/.claude.json` (`install-hooks.sh` does this, §10/§13); the hooks take it from `~/.claude/settings.json` `"env"` (below).

**Configuring the Claude Code hooks:**

Add to the `"env"` section of `~/.claude/settings.json`:
```json
{
  "env": {
    "AI_COUNCIL_API_TOKEN": "aic_your_token_here"
  }
}
```

Restart Claude Code to apply it.

### 6.4 Two types of authentication

| Type | Format | Where it is used | Lifetime |
|-----|--------|-----------------|-------------|
| **JWT** | `eyJ...` | Browser UI (login with email/password) | 10 min (auto-refresh) |
| **API Token** | `aic_...` | Hooks, MCP client (forwarded by the server), scripts | No expiry (until revoked) |

The API Gateway accepts both types in the `Authorization: Bearer <token>` header.

---

## 7. Creating a project for analysis

Two kinds of source are supported:

- **From Forge** (recommended): the project is bound to a GitHub repo. AI Council clones it into the shared Docker volume `/clones/<project_id>` and runs incremental re-analysis on push to main through fetch+checkout. Requires completing §4.4–4.6.
- **Local path** (legacy, for ad-hoc analysis without a forge): the project points to a path inside the Docker mount. Use it when you work with a project that is not on a forge, or for a quick smoke test.

> **Workspace / Developer VMs**: for agent tasks on a remote VM (running a Claude/Codex/Gemini agent, dev-server preview through caddy-preview) there is a separate flow, `Settings → Developer VMs → Enrol VM`. Installing the agent on a VM is described in `docs/vm-install-guide.md`. By default each task is isolated in its own **sysbox container** (Model B). For what the installer sets up and how to troubleshoot it, see **§15**.

### 7.1 From Forge (through the UI)

1. Settings → Git Forges → make sure the required provider is connected (see §4.6).
2. Dashboard → **New Project → From Forge**.
3. In the modal: select the forge → find the repo in the dropdown or paste a link to its page → the default branch is detected automatically.
4. **Create** → AI Council monitors the OAuth token, clones the repo into `/clones/<project_id>` (Docker volume `ai-council_clones`, see ADR-024 §P2 + T2.5) and starts hot analysis. The Analysis Progress page shows a **Clone** step before L1 while `git clone --depth=50` runs.
5. On every subsequent push to the default branch (T1.8 push-poll), AI Council runs `git fetch --depth=50 origin <branch>` + `git checkout`, and the tree is updated in place: no re-cloning is needed.

> The size of the `/clones` volume is not limited: the operator is responsible for disk space. `docker volume inspect ai-council_clones` shows its path on the host. Deleting a single folder (`docker run --rm -v ai-council_clones:/d alpine rm -rf /d/<project_id>`) is safe: the next analysis clones the repository again.

### 7.2 Local path (through the UI)

1. Put the project in the directory mounted into AI Council through `AI_COUNCIL_PROJECTS_DIR` (see §4.1). By default this is the parent of your checkout, `..`.
2. Dashboard → **Create Project**.
3. Enter:
   - **Name**: the project name
   - **Repository URL**: the path *inside Docker* (`/projects/my-app`, not the host path)
   - **Languages**: Python, TypeScript, etc.
4. **Create**.

> Local-path projects are marked `provider='local'` (see ADR-024 §P2). They are fully read-only: push/MR to a forge is impossible. You cannot convert them into a forge-based project later; you must create a new one.

### 7.3 Ticket sources (GitHub issues)

Tracker tickets are pulled into the project, and the distillation agent turns each one into a knowledge base entry
bound to the code (ADR-056, ADR-173, ADR-214).

1. **Credentials are per user:** Settings → **Ticket Sources**.
   - GitHub: a fine-grained **personal access token** (GitHub → Settings → Developer settings →
     Personal access tokens → Fine-grained tokens → Generate new token). The token starts with
     `github_pat_` (a classic token starts with `ghp_`). It needs read access to the repository's issues; for a
     public repository, "Public repositories (read-only)" is enough. A GitHub App client secret is
     not a token, and GitHub rejects it.
2. **Binding:** project → **Tickets → Manage sources → Bind source**.
   - Paste a link to the GitHub repository.
   - **Check** shows which tracker project will be bound and how many tickets each import horizon
     would bring in: 1, 3, 6, 12 months or the whole history. "—" means the tracker could not count them.
   - Select a horizon → **Bind**. You can change the horizon later on the binding row: moving it earlier imports the rest of
     the history; moving it later does not delete anything already imported.
3. **One project, one ticket number space:** one GitHub repository. AI Council rejects a second binding
   with a different number space and explains why.
4. **Synchronization** runs every 15 minutes. Per pass: up to 200 changed tickets, up to 100
   re-read and up to 25 handed to distillation; a large import takes several passes. The binding
   row shows progress: synced, distilled, waiting, to read again.
   A pass waits for the distillation of its batch. If a pass takes longer than 15 minutes, the next one starts
   right after it, so during a large import the passes run back to back.
5. **Distillation runs on the host worker** `agent-job-worker` (`docs/agent-job-worker-deploy.md`). Without
   it, tickets are synchronized and visible, but stay `waiting`.

> GitHub gives a token 5,000 REST requests and 5,000 GraphQL points per hour. One issue costs 2–3 REST
> requests and 1 GraphQL point, so a pass stays well within the limit. If several bindings use
> the same token, they share the limit: when it runs out, the binding row shows when the limit
> resets, and the next pass resumes.

> Available in AI Council Enterprise: Jira and Redmine. [Learn more](https://aicouncil.io/pricing).

---

## 8. Running an analysis

### 8.1 Through the UI

1. Open the project → the **Dashboard** tab.
2. Click **Start Analysis**.
3. Watch the progress of the L1-L10 pipeline in real time.

For projects created **From Forge**, hot analysis starts automatically on creation and on every push to main (polled every 5 min). For these projects you need **Start Analysis** only for a manual re-run.

> Available in AI Council Enterprise: Programs. [Learn more](https://aicouncil.io/pricing).

### 8.2 What the analysis does

| Level | Name | What it does | Time |
|---------|----------|-----------|-------|
| L1 | Project structure | Parses the file system, detects language-specific modules/packages | ~1s |
| L2 | Dependency graph | Analyzes import/use/require, builds the dependency graph | ~5s |
| L3 | Code metrics | Parses the AST of classes and functions, computes complexity metrics | ~3s |
| L4 | Architectural patterns | Detects the high-level architecture (layers, groups) | ~3s |
| L5 | Design patterns | Detects GoF and other patterns in the code | ~5s |
| L6 | Conventions and style | Naming conventions, docstrings, typing, code style | ~5s |
| L7 | DDD analysis | Bounded contexts, aggregates, domain events, context maps | ~3s |
| L8 | Anti-patterns and smells | Detects architectural and code smells | ~5s |
| L9 | Quality & Fitness Functions | ISO 25010 metrics + fitness function checks | ~5s |
| L10 | Diagram Generation | Mermaid / PlantUML / D2 diagrams, C4, DSM | ~2s |

**Total time**: 30s–2min depending on the project size.

> Available in AI Council Enterprise: SonarQube and Document sources. [Learn more](https://aicouncil.io/pricing).

---

## 9. Starting the Claude Code Bridge (AI Chat)

The bridge is a WebSocket service that connects the UI chat with the locally installed Claude Code CLI. It runs **on the host** (not in Docker).

### 9.1 Starting

```bash
# In a separate terminal:
bash scripts/start-bridge.sh
```

The script automatically:
- Loads the variables from `infrastructure/.env`
- Maps the JWT secret
- Maps the projects path (`AI_COUNCIL_PROJECTS_DIR`)

Output:
```
Starting Claude Code bridge...
  Port: 9100
  Model: sonnet
  JWT secret: configured (44 chars)
  Projects dir: /home/user/projects
  MCP endpoint: bridge default, printed as mcp_endpoint below
...
Starting Claude bridge   host=0.0.0.0 port=9100 mcp_endpoint=http://localhost:8090/mcp ...
```

> **For AI Chat, the bridge gets the AI Council MCP address from its own setting** `AI_COUNCIL_BRIDGE_MCP_SERVER_URL`
> (default `http://localhost:8090/mcp`: the mcp-server on the same host, at the port that
> compose publishes). Before each turn the bridge writes an MCP config with the token of the user who owns
> the conversation and runs `claude` with `--strict-mcp-config`. The `ai-council` registration in the host's
> `~/.claude.json` is **not needed and not read** for the chat: it belongs to the interactive
> Claude Code and usually points to the public address. Set `AI_COUNCIL_BRIDGE_MCP_SERVER_URL`
> only if the bridge runs on a different host than the mcp-server. To turn off the AI Council MCP in
> the chat, set `AI_COUNCIL_BRIDGE_COUNCIL_MCP=false`.

### 9.2 Configuring the model

**Each project chooses its model separately**: Settings → **AI chat**. The
options are the models named in the Claude Code configuration (the `env` block in
the service user's `~/.claude/settings.json`: `ANTHROPIC_MODEL` and
`ANTHROPIC_DEFAULT_*_MODEL`). A project that has chosen nothing uses the first
model in the list. A change takes effect with the next message; no bridge restart
is needed.

A selected model that the installation no longer offers (the settings file
has changed) is not silently replaced: the chat returns an error that names the setting. Select
another one in the same section.

### 9.3 Using AI Chat

1. Open the project in the UI → **AI Chat** (in the sidebar)
2. Ask a question (for example: "Explain the project architecture")
3. Claude Code:
   - Uses the AI Council **MCP tools** (the number depends on the profile: minimal / dev / review / ops / all — for example explore_entity, get_dependency_graph, etc.)
   - **Reads the project files** through Read/Grep/Glob
   - **Receives context** through hooks (conventions, knowledge, code smells)
   - Answers with real-time **streaming**
4. Tool calls are shown in a collapsed block; expand it for details
5. Mermaid diagrams render automatically (click for fullscreen)

---

## 10. Installing the Claude Code hooks (optional)

The hooks automatically deliver conventions and context when you work with Claude Code in the terminal, and they also collect telemetry about file operations and sessions.

### 10.1 Installation

One script installs all hook packages and slash commands, registers the hooks in `~/.claude/settings.json`, and registers the `ai-council` MCP server in the user-scope `~/.claude.json` (`claude mcp add --scope user`), so it is available in all projects:

```bash
bash scripts/install-hooks.sh
```

The script is idempotent: you can run it again after updates.

If `CLAUDE_CONFIG_DIR` is set, the script writes the hooks, the skill and the MCP server into that directory, which is where Claude Code reads them from.

**Codex CLI.** If the machine has Codex (the `codex` command or the `~/.codex` directory), the same run installs AI Council into it too. The directory is `$CODEX_HOME` if it is set, otherwise `~/.codex`:
- `config.toml`: the `[mcp_servers.ai-council]` table that starts the hooks program's MCP bridge (`council-hooks mcp-bridge`), with the MCP address and the key in the table's `env`. Codex passes a server only `HOME`, `PATH`, `TERM` and `LC_CTYPE` from your environment, so the key must be in the table: run the installer with `AI_COUNCIL_API_TOKEN` set the first time (a later run without it keeps the key already there). The bridge tells AI Council which Codex session and which working tree each call comes from, so knowledge Codex stores lands on the branch it works on. The file gets owner-only permissions;
- `hooks.json`: AI Council's hooks, the hooks program run as `council-hooks --agent codex <hook>`;
- `skills/ai-council`: a link to the AI Council skill;
- `AGENTS.md`: the AI Council block between the lines `<!-- ai-council:begin … -->` and `<!-- ai-council:end -->`.

The rest of these files is left unchanged.

Codex runs a new or changed hook only after you trust it once: run `codex` and enter `/hooks`. Until then Codex skips the hook without a warning. An administrator can install the hook for all users as a managed hook through `requirements.toml`; the policy then marks it as trusted.

Codex runs AI Council's reading tools without asking, because the server marks them read-only. It asks the user before the tools that write to the knowledge base and before a code review (`review_supplied_diff`, `review_local_changes`), which sends code to the project's reviewer model and is billed to the project. The installer does not change this.

**Qwen Code, Gemini CLI, Antigravity and Grok Build** ask before every call of an MCP tool and refuse the call in a headless run (`-p`). The installer trusts the AI Council server in them, so its tools run without asking, headless runs included:
- Qwen Code and Gemini CLI: `trust: true` in the `ai-council` server entry;
- Antigravity: `mcp(ai-council/*)` in `permissions.allow` of `~/.gemini/antigravity-cli/settings.json`;
- Grok Build: a `[[permission.rules]]` entry (`action = "allow"`, `tool = "mcp"`, `pattern = "ai-council__*"`) in `~/.grok/config.toml`.

Uninstalling removes the trust together with the server.

In **Qwen Code, Gemini CLI and Grok Build** the `ai-council` server is the hook program's MCP bridge (`council-hooks mcp-bridge`), with the MCP address and the key in the entry's `env`. These agents start the bridge in their working folder, so it tells AI Council which working tree each call comes from, and knowledge they store lands on the branch they work on. Run without `AI_COUNCIL_API_TOKEN`, the installer writes `${AI_COUNCIL_API_TOKEN}` into that `env`, and the agent passes the key from its own environment. An earlier install's remote entry is replaced by the bridge and keeps its key.

**opencode, Kilo Code, Crush, pi, oh-my-pi and Goose** get the same bridge, written the way each agent writes a local server: opencode and Kilo Code take the whole command line as one `command` list and the variables as `environment`; Goose gets a `stdio` extension with `cmd`, `args` and `envs`; Crush, pi and oh-my-pi get `command`, `args` and `env`. Without a key, opencode and Kilo Code get `{env:AI_COUNCIL_API_TOKEN}` and Crush, pi and oh-my-pi `${AI_COUNCIL_API_TOKEN}`; Goose does not expand variables in an extension's `envs`, so without a key it gets no server and the installer says so. **Hermes** keeps a remote server (`url` and `headers`): it starts MCP servers in one gateway process shared by all its sessions, in the home folder, so a bridge could not tell which working tree a call comes from; the installer prints this next to the Hermes line.

**Junie, CodeBuddy, Factory Droid, Kimi Code, OpenClaw and Antigravity** get the bridge too, each in its own MCP file: CodeBuddy and Droid as a `stdio` server (`"type": "stdio"`, `command`, `args`, `env`), the others with `command`, `args` and `env`. Without a key, Junie, CodeBuddy, Droid and OpenClaw get `${AI_COUNCIL_API_TOKEN}`, which they expand; Kimi Code and Antigravity expand nothing there, so their entry carries no key, and the bridge reads `AI_COUNCIL_API_TOKEN` from the agent's environment, which these two pass on to it. OpenClaw passes its servers only `HOME`, `PATH`, `TERM` and `LC_CTYPE` from your environment, so there the key travels through the expanded variable. **Junie** starts an MCP server in the project's folder only when it trusts the project (you confirmed the trust, or the run has `--trust-project`); in a project it does not trust it starts the server in a temporary folder, and the bridge names no working tree.

**Cursor, Amp and Devin** get the bridge as well, with `command`, `args` and `env`: Cursor in `~/.cursor/mcp.json`, Amp under `amp.mcpServers` in `~/.config/amp/settings.json`, Devin in `~/.config/devin/mcp_config.json`. Each starts the bridge in the folder its own process runs in. Without a key, Cursor and Devin get `${env:AI_COUNCIL_API_TOKEN}` and Amp `${AI_COUNCIL_API_TOKEN}`, which they expand; Cursor passes its servers nothing else from your environment, so there the key travels only through that variable. **Devin under an editor** (Zed, JetBrains) starts the bridge in the folder the editor starts `devin acp` in: when that is not the project's folder, the bridge names no working tree.

**DeepSeek Harness.** If the machine has DeepSeek Harness (the `dsh` command or the `~/.dsh` directory, `$DSH_HOME` when it is set), the same run installs AI Council into it:
- `ai-council-hooks/ai-council/`: the AI Council plugin (`index.js` and `registration.json`). It hands the agent's events to the hook program; no package is installed and no network is needed;
- `cordis.patch.yml`: an `insert` entry with the `ai-council-hooks` row, whose `name` is the plugin's `file://` address;
- `cordis.patch.yml`: an `insert` entry with the `ai-council` row of `@deepseek-ai/dsh-mcp-client`. The row runs the hook program's MCP bridge and holds the MCP address and the key, so the file gets owner-only permissions. This home patch applies to every profile, the desktop app included; the servers you add in Settings are left unchanged;
- `skills/ai-council`: a link to the AI Council skill;
- `AGENTS.md`: the AI Council block.

The desktop app reads the patch when it starts: quit DeepSeek Harness and open it again. Without a key the installer does not write the server, because the app does not pass your environment to its servers. The hooks give the model the update notice and the documentation reminder with each prompt, and keep session telemetry and re-analysis; the project rules with a prompt, file knowledge, the knowledge-base gate and the end-of-turn checklist are not available in DeepSeek Harness yet — the installer lists them under the agent.

**GitHub Copilot in VS Code.** If the machine has VS Code (the `code` command or its user folder: `~/.config/Code/User` on Linux, `~/Library/Application Support/Code/User` on macOS, `%APPDATA%\Code\User` on Windows), the same run adds the `ai-council` server to `mcp.json` in that folder. The server is the hook program's MCP bridge, with the MCP address and the key in its `env`. Copilot Chat starts it in agent mode, and VS Code asks you once to trust the new server. VS Code starts the server in your home folder, not in the project, so the bridge asks VS Code for the folders of the open workspace and tells AI Council their working tree, as the bridge of a terminal agent tells the tree it was started in. A workspace whose folders are in two different git trees names no tree.

**Uninstalling.** The command removes only what AI Council installed:
- the hook registrations;
- the `AI_COUNCIL_URL`, `AI_COUNCIL_MCP_URL` and `AI_COUNCIL_API_TOKEN` keys in `env`, and the `env` block itself when they were all it held;
- the `ai-council` MCP server;
- the links to the skill and commands;
- in Codex: the `ai-council` table, the hook, the skill link and the block in `AGENTS.md`;
- the AI Council tree in `~/.claude/hooks`: the program, the hook package, the files the hooks archive put beside them, and the self-update's log and status files.

Other hooks, servers and skills are kept. Copies of hooks that you edited (`.ai-council-hooks-edited-*`) are kept too, and so is any other file of yours in `~/.claude/hooks`.

A settings file left with nothing in it once AI Council's entry is out (an empty `{}`, no comment of yours) is deleted, and so is each directory in an agent's folders that the removal left empty, up to the agent's own folder. Your home folder, the folders directly in it that are not an agent's, and `~/.config` are never deleted. An empty file or folder of yours that AI Council wrote into goes with AI Council's entry: the uninstall cannot tell it from one AI Council made.

An installation that has not updated itself since AI Council began recording what its hooks archive unpacks cannot name those files. The command then prints a `[warn]` line naming the directory where they may be left; delete them by hand.

```bash
sh scripts/install-hooks.sh --uninstall
# for the one-command installation (§13.3):
sh -c "$(curl -fsSL https://<COUNCIL_HOST>/install-hooks.sh || echo exit 22)" _ --uninstall
```

On Windows, run the program the installation put in place (PowerShell):

```powershell
& "$env:USERPROFILE\.claude\hooks\ai-council-bin\council-hooks.exe" install --uninstall
```

Claude Code sessions that are already running keep using what they loaded until they are restarted.

### 10.2 Configuring hook authentication

The hooks need an API token to call the API. Add it to `~/.claude/settings.json`:

```json
{
  "env": {
    "AI_COUNCIL_API_TOKEN": "aic_your_token_here"
  }
}
```

Create the token in the UI: avatar → Profile & API Keys → Create Key (see section 6.3).

Restart Claude Code to apply it.

### 10.3 What the telemetry hook collects

The telemetry hook is installed automatically together with the conventions hook and sends:
- `file_read` / `file_edit`: the file path (relative, without content)
- `session_start` / `session_end`: the git HEAD SHA
- `user_prompt_length`: **only the size in bytes**, never the prompt content

**What is not sent:** file contents, prompt text, query strings, secrets.

**Verify:** after installation, read any file in Claude Code, then check in the UI (MCP Live) or through the API:
```bash
curl -s http://localhost:8000/api/v1/telemetry/sessions \
  -H "Authorization: Bearer $TOKEN" | jq
```

**Disabling:** set `AI_COUNCIL_TELEMETRY_ENABLED=false` in `infrastructure/.env` for mcp-server, or remove the telemetry hook section from `~/.claude/settings.json`.

---

## 11. Stopping

```bash
# Stop the bridge (Ctrl+C in the bridge terminal)

# Stop the Docker services (data is kept in volumes)
docker compose -f infrastructure/docker-compose.yml down

# Stop and delete the data (WARNING: deletes all volumes)
docker compose -f infrastructure/docker-compose.yml down -v
```

> Available in AI Council Enterprise: Backups. [Learn more](https://aicouncil.io/pricing).

---

## 12. Quick cheat sheet

```bash
# === FIRST START ===
uv sync --all-packages                                          # Python deps
bash scripts/gen-proto.sh                                       # Proto stubs
nano infrastructure/.env                                        # Configure .env
docker compose -f infrastructure/docker-compose.yml up -d       # All services
# Open http://localhost → log in as admin@ai-council.local/admin → change the password
# Profile → API Keys → Create Key → copy the token
# Put the token in ~/.claude/settings.json "env" (for the hooks).
# Register MCP: bash scripts/install-hooks.sh (user-scope ~/.claude.json).
# The MCP server has no server-side token — it forwards the caller's header.
bash scripts/start-bridge.sh                                    # AI Chat bridge

# === DAILY START ===
docker compose -f infrastructure/docker-compose.yml up -d       # Services
bash scripts/start-bridge.sh                                    # Bridge
# Open http://localhost

# === VERIFY ===
docker compose -f infrastructure/docker-compose.yml ps          # Status
curl -s http://localhost:8000/health/ready                      # API
curl -s http://localhost:8090/health/ready                      # MCP

# === DEVELOPMENT ===
uv run pytest tests/unit/ -v                                    # Tests
uv run ruff check .                                             # Lint
cd ui && npx pnpm dev                                           # UI dev server
```

---

## 13. Connecting a local Claude Code to a remote AI Council

Scenario: AI Council is deployed on a server and reachable over HTTPS (for example, `https://council.example.com/`), and Claude Code is installed locally. The bridge stays on the server (it serves the AI Chat UI with the server-side Claude Code). The local Claude Code needs only the hooks and the MCP server, pointed at the remote api-gateway and mcp-server.

### 13.1 Prerequisites

- AI Council is deployed on a server behind a reverse proxy with TLS, on a public HTTPS domain (`https://council.example.com/` in the examples below). The proxy must forward:
  - `/api/*` → `api-gateway:8000`
  - `/mcp`   → `mcp-server:8080` (published by docker on host port `8090`)
- The full stack is already running on the server, a project has been created and an analysis (L1–L10) has run.
- The project repository exists **both on the server and locally**, with the same file structure and the same folder name. The hooks send relative paths, and api-gateway resolves them against the graph. For the entities to be found, the server-side analysis must be up to date with the local version of the files.
- The name of the local project folder matches the project name in AI Council (or `basename(repository_url)` on the server): the hooks resolve the project-id through `basename($PWD)`.
- The local machine can reach the server over HTTPS (no SSH tunnels are needed).

### 13.2 Creating an API token on the server

1. Log in to the UI at `https://council.example.com/` (as a regular user, not an admin).
2. Profile → API Keys → Create Key, and copy the token (format `aic_*`). It is shown once: if you lose it, create a new one.
3. The same token is used both for the REST API (hooks) and for the MCP server.

> TLS is mandatory. An `aic_*` API token gives full access to the REST API and MCP; over HTTP it leaks in plain text.

### 13.3 Installing the hooks with one command (recommended)

After you create the key (§13.2), the UI shows two ready-made commands on the **Profile → API Keys** page: one for Linux and macOS, one for Windows. Copy the one for your system and run it on the local/remote machine.

Linux and macOS (any POSIX `sh`: bash, dash, busybox ash):

```bash
AI_COUNCIL_API_TOKEN=aic_your_token AI_COUNCIL_URL=https://council.example.com \
  sh -c "$(curl -fsSL https://council.example.com/install-hooks.sh || echo exit 22)"
```

Windows (Windows PowerShell 5.1 or PowerShell 7; the execution policy does not block a script piped into `iex`):

```powershell
$env:AI_COUNCIL_API_TOKEN='aic_your_token'; $env:AI_COUNCIL_URL='https://council.example.com'; irm https://council.example.com/install-hooks.ps1 | iex
```

From `cmd`, run the same line through PowerShell: `powershell -NoProfile -ExecutionPolicy Bypass -Command "<the line above>"`.

The command:
- downloads the hooks archive and runs this machine's build of the hook program (`council-hooks install`), which does everything below. On Linux and macOS the command itself needs `sh`, `curl` and `tar`; on Windows, PowerShell and the `tar.exe` that ships with Windows 10 1803 and later. Neither bash nor Python is needed anywhere;
- **checks the token immediately (fail-fast)**: if api-gateway returns 401/403, the installation stops with a clear error instead of leaving a config that later fails silently with `🔑 Not authenticated`;
- unpacks the hook package (`ai-council-conventions`) into `~/.claude/hooks/` (`%USERPROFILE%\.claude\hooks` on Windows); you do not need to clone the repository;
- registers all hooks in `~/.claude/settings.json`;
- writes an `"env"` block with `AI_COUNCIL_URL` and `AI_COUNCIL_API_TOKEN` into the same file, so the hooks authenticate with your key right away;
- registers the `ai-council` MCP server in the user-scope `~/.claude.json` (through `claude mcp add --scope user`), pointing to the remote `/mcp` and with the token **baked in**. It is available in all projects; a separate `.mcp.json` in each folder is not needed.

The hooks use the name of the current folder to resolve the project (see §13.1), so run the command **from the root of the project folder**. The MCP server, however, is registered globally (user scope) and does not depend on the current folder. The command is idempotent: running it again with a new key updates the token (both in `settings.json` and in the user-scope MCP) and does not duplicate the hooks. Restart Claude Code to apply the changes.

> The token is visible in the shell history. This is acceptable: you can revoke the key or replace it with a new one at any time (Profile → API Keys → Regenerate). If you prefer, run the command with a leading space (`HISTCONTROL=ignorespace`) or delete the entry with `history -d`.

> About MCP: the MCP server **forwards** the incoming `Authorization` header (from the user-scope `~/.claude.json`) to api-gateway, so the MCP tools run under your key: correct per-user/per-company isolation (the same as the hooks). The MCP server has no server-side token. If the header did not arrive or is invalid, the tool fails with an explicit "token missing or invalid" instead of silently running under someone else's identity.

> Claude Code on another model provider, such as DeepSeek: the hooks and the MCP server are run by Claude Code itself, whatever model answers, so the same installation works unchanged. Point Claude Code at the provider's Anthropic-compatible endpoint the way the provider documents it — for DeepSeek, `ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic`, your DeepSeek key in `ANTHROPIC_AUTH_TOKEN` and a DeepSeek model in `ANTHROPIC_MODEL`. Nothing in the AI Council installation refers to the model.

### 13.4 Manual installation from a checkout (fallback)

If you prefer a checkout (for example, to develop the hooks themselves):

```bash
git clone <repo-url> ~/projects/ai_council
cd ~/projects/ai_council
sh scripts/install-hooks.sh
```

These are the only two roads to an install — this loader, or the command §13.3 hands out — and both
go through the same step afterwards (`council-hooks install`). Run that step by hand, without the
loader, and it refuses: it installs the build of the hook program the loader prepared, and a copy of
its own would report the numbers of whatever program is already on the disk as this machine's. It
says so and names both roads above.

Either road prints which one it took, in one word, and what follows from it for updates: `(link)`
means the hooks are linked to this checkout and do not update themselves, `(download)` means they
update at the next agent session. The line below it names the build of the hook program — its date,
and the checkout it was built from. Profile → **My computers** shows the same line for each computer,
and says when that build is older than the checkout it is linked to, which is the case to run the
installer again in.

In this mode the script creates symlinks `~/.claude/hooks/ai-council-{conventions,telemetry}` to the repository files and registers the hooks, but does **not** write the token. Add it to `~/.claude/settings.json` yourself (Claude Code passes the `"env"` block to every hook's subprocess):

```json
{
  "env": {
    "AI_COUNCIL_URL": "https://council.example.com",
    "AI_COUNCIL_API_TOKEN": "aic_your_token_from_the_server"
  }
}
```

`AI_COUNCIL_URL` takes precedence over `api_url` from the hook package's `config.json`, so you do not need to edit the hook files themselves: the whole difference between a local and a remote installation comes down to these two variables.

### 13.5 MCP server configuration (user scope)

`install-hooks.sh` (§13.3) registers the `ai-council` MCP server **globally, at the user level**, in `~/.claude.json`. It is available in **all** projects at once; a separate `.mcp.json` at the root of each folder is no longer needed. The equivalent manual command:

```bash
claude mcp add --scope user --transport http ai-council \
  https://council.example.com/mcp \
  -H "Authorization: Bearer aic_your_token"
```

It writes this entry to `~/.claude.json`:

```json
{
  "mcpServers": {
    "ai-council": {
      "type": "http",
      "url": "https://council.example.com/mcp",
      "headers": { "Authorization": "Bearer aic_..." }
    }
  }
}
```

The token is **baked** into the header at registration (not a `${...}` placeholder), so MCP does not depend on environment variable substitution. A failed substitution is what causes the familiar "🔑 Not authenticated" error even when the key looks valid.

Verify: `claude mcp list` must show `ai-council ... ✔ Connected`. Restart Claude Code after installing or changing the key (the user scope is picked up at startup).

> If an **old** `.mcp.json` (project scope) is left at the project root, it **overrides** the global registration in that folder. Delete it so that the user scope is used. `install-hooks.sh` warns about such a conflict.

### 13.6 Verification

```bash
# 1. The public domain responds and api-gateway is behind it:
curl -s -o /dev/null -w "%{http_code}\n" https://council.example.com/
#    → 200
curl -s -o /dev/null -w "%{http_code}\n" https://council.example.com/api/v1/health/ready
#    → 401 (api-gateway is reachable but asks for a token — this is expected)

# 2. The token is valid and the project list is returned:
curl -s https://council.example.com/api/v1/projects \
  -H "Authorization: Bearer $AI_COUNCIL_API_TOKEN" | jq '.[].name'
#    → prints the list of project names on the server

# 3. The MCP endpoint responds (a GET without a body returns 406 — this is normal
#    for streamable-http and means the server is up):
curl -s -o /dev/null -w "%{http_code}\n" https://council.example.com/mcp
#    → 406

# 4. In Claude Code (in the project folder):
#    - conventions are delivered on the first file Read (the council-hooks context hook)
#    - the MCP server's tool list shows the AI Council tools:
#    /mcp ai-council list
```

If the hooks deliver nothing, check the log `~/.claude/hooks/ai-council-hooks.log` (created automatically; only its owner can read it, since it records the prompts and files the hooks saw). Each user of a machine has a log of their own. `~/.claude/hooks/ai-council-bin/council-hooks place log` prints where the log is when `AI_COUNCIL_HOOK_LOG_FILE` or `AI_COUNCIL_HOOKS_ROOT` moves it.

Each install reports the computer to AI Council, and so does every agent session start: the person sees it in **Profile → My computers**, the platform administrator in **System Health → Machines** — whether anything needs fixing, and how many of AI Council's functions work in each agent. A computer that has not reported for 72 hours is shown as not heard from; set `AI_COUNCIL_HOOK_MACHINE_SILENT_AFTER_HOURS` for state-service to change that.

### 13.7 Project resolution: local folder ↔ server project

The hooks resolve the project-id through `basename($PWD)` and compare it with the project name (or `basename(repository_url)`) on the server. If the local folder and the server project have the same name, everything works without extra configuration.

If the names do not match (say, the local folder is named `<local-folder-name>` and the project on the server is registered under another name), add an explicit mapping to `scripts/hooks/ai-council-conventions/config.json`:

```json
{
  "api_url": "https://council.example.com",
  "projects": {
    "<local-folder-name>": "<server-project-uuid>"
  }
}
```

`<local-folder-name>` is the `basename($PWD)` of your local copy. You can get `<server-project-uuid>` from the `GET /api/v1/projects` response or from the project URL in the UI.

### 13.8 KB-first gate — mandatory reading of the knowledge base

The "Knowledge base first" convention requires the agent to consult the knowledge base **before** the first code read. Text reminders (`council-hooks project-conventions` on UserPromptSubmit) are advisory: the agent reads them and still reaches for `grep`. That is why the convention is also enforced mechanically.

**How it works.** Two hooks work as a pair:

| Hook | Event | What it does |
|---|---|---|
| `council-hooks kb-gate` (the hooks program) | `PreToolUse` on `Read│Grep│Glob│Edit│Write│MultiEdit│NotebookEdit│Bash│Task│Agent` | Until the agent has asked the knowledge base, in the current context window, about the area the code belongs to, it returns `permissionDecision: deny`: the tool call is **not executed**, and the reason goes to the model. The area is `services/<name>`, `packages/<name>`, or otherwise the first folder of the path |
| `council-hooks kb-marker` | `PostToolUse` on `mcp__ai-council__(list_knowledge│get_knowledge│brief_me_on│list_conventions│ask_question)` | Sets the "knowledge base read" marker: the gate opens for the area that was asked about, until the next context compaction |

This is the same principle as the `completion-check` Stop hook: the harness enforces the decision, not the model's good will.

**Bash is gated too, but by a single criterion: whether the command reads content from the project.** The command is split into segments at `&&`, `||`, `;`, `|` and **newline** (Claude Code constantly sends multi-line Bash, and a splitter that ignores `\n` is bypassed by accident, with no ill intent). Wrappers are stripped from each segment (`sudo`, `timeout 30`, `env`, `xargs`, `do`, `then`), and then:

| Deny | Allow |
|---|---|
| `grep -rn foo services/`, `rg import`, `find . -name '*.py'` | `git status`, `git log`, `git diff`, `docker ps`, `ls`, `mkdir` |
| `sed -n 1,80p x.py`, `cat services/x.py`, `awk '{…}' x.py` | `uv run pytest -q │ tail -20`, `docker logs │ grep ERROR`, `ps aux │ grep council`: a reader **after a pipe, without a file**, filters another command's output and does not read the project |
| `git grep`, `git blame`, `git log -p`, `git show <ref>:<path>` | `tail ~/.claude/hooks/ai-council-hooks.log`, `cat /etc/os-release`, `find /tmp -delete`: the path is **outside** the project |
| hidden behind `xargs`, behind `timeout`, behind a newline | |

A "go read the knowledge base" answer to `docker logs | tail` is noise that teaches the agent to treat the gate as a nuisance. This is why the criterion is "does it read the project" and not "does it look like a reader".

This is **a fence, not a sandbox**: an agent that deliberately sets out to bypass the gate (`python3 -c "print(open(...).read())"`) will bypass it. The goal is to close the paths of least resistance, where the convention is broken by default.

**The gate cannot lock a session.** The MCP registration check proves that the server is *configured*, but not that its tools *respond* (the container is down, `permissions.deny`, a spawn with `--strict-mcp-config` without ai-council). So there is a hard safety valve: after `kb_gate_max_denials` (default 3) consecutive denials without a call to the knowledge base, the gate gives up, writes a prominent message to the hook log (`~/.claude/hooks/ai-council-hooks.log`) and lets the work through. A gate that can lock an agent in its own repository with no way out is worse than a gate that can be pushed through.

**The gate opens on either of two independent signals**: the session marker or the session transcript itself (`transcript_path`). If the `PostToolUse` marker was not set for some reason, the transcript still opens the gate, so the session cannot get stuck.

**Fail-open on every failure path**: the folder does not resolve to an AI Council project, the `ai-council` MCP server is not registered (a tool that does not exist cannot be required), the gate is disabled in the config. In these cases the hook silently lets the call through.

**What the gate checks.** Only accesses to the project's code (ADR-179). These are not stopped:
- paths outside the project (`CLAUDE_PROJECT_DIR`);
- paths excluded from analysis: `exclude_patterns` in the hooks' `config.json` or the variable
  `AI_COUNCIL_EXCLUDE` (default `node_modules`, `.git/`, `__pycache__`, `*.pyc`, `*.lock`,
  `*.min.*`, `*.map`). The knowledge base has no information about such files: the hooks bring no context for them and do not
  send them for analysis.

A shell command passes only if all its operands are excluded; a command without a path (`grep -rn foo`)
counts as an access to the whole project.

**The gate does not stop a subagent without knowledge base tools (ADR-179)**: such an agent has no way
to meet its requirement. The agent's tools are taken from its definition: the `tools` and `disallowedTools` fields in
the project's or user's `.claude/agents`, where the agent is looked up by `name` in the frontmatter. If the definition does not
set them, the tools are taken from what was available to the agent in the session. A skipped agent gets one line:
the knowledge base was not read, and it should tell the caller so. If the tools cannot be determined, the gate
denies the call. This does not apply to the main agent. To make the gate apply to your own agent, give it at least one knowledge base tool in
`tools`, for example `mcp__ai-council__brief_me_on`.

**Disabling** (if the project has no knowledge base or the KB tools are unavailable):

```json
// <project>/.claude/settings.json
{ "env": { "AI_COUNCIL_KB_GATE_ENABLED": "false" } }
```

or `"kb_gate_enabled": false` in `scripts/hooks/ai-council-conventions/config.json` (the value survives hook auto-updates).

Both switches are permanent and apply to all sessions. **For the current session only**, a user can lift the gate
with the `/council-without-kb` command (ADR-177), for example when mcp-server is unavailable and the work
needs to continue. The gate reads this command from the conversation transcript: an agent cannot create such an entry,
and the command itself is declared `disable-model-invocation`, so it is not offered to the model.
It applies only in this conversation (and to its subagents): other windows, a new session after `/clear`
and a new launch do not see it. It is lifted automatically as soon as a call to the knowledge base succeeds again.

**Parallel agents.** Each session and each subagent has its own gate state
(`/tmp/.ai-council-state-<uid>/`): session A does not open the gate of session B, and a parent does not open it for its
subagent. After an agent's context (main agent or subagent) is compacted, the rulebook is delivered again, and whatever
had not been delivered before the compaction is delivered after it.

### 13.9 Pitfalls

- **Repo out of sync**. If the local code has moved ahead of what was analyzed on the server, the hooks send paths/entity names that are not in the graph, and the file context hook / `brief_me_on` return an empty context. Before any substantial work, run a re-analysis on the server through the UI or `POST /api/v1/analysis`.
- **The `council-hooks … reanalyze` hook reports edits to the server**. It sends a file path after `Write` or `Edit`. When `AI_COUNCIL_AUTO_REANALYSIS_ENABLED=true`, the server queues a structural refresh using its own project tree. Changes on another machine need to reach that tree before the analysis can see them. The default is `false`; see Troubleshooting § 21.1.
- **The context hook family**. The file context hook and the telemetry hook in the hooks program (`council-hooks context`, `council-hooks agent-telemetry`), the project rules on each prompt (`council-hooks project-conventions`), the change-recording reminder (`council-hooks doc-reminder`) and the MCP tools work against a remote without caveats: all of them are either query-only against the graph/Qdrant or local (git-based).
- **TLS is mandatory**. You must not set `AI_COUNCIL_URL` to `http://` for anything other than `localhost`: the token would travel in plain text.
- **The bridge stays on the server**. In this scenario the local Claude Code works only in the terminal. The AI Chat UI still talks to the server bridge with the server-side Claude Code. These are two independent CLI installations, and the local hooks take no part in the server bridge flow.

---

## 15. Per-task sysbox containers on a Developer VM (Model B)

This is about **Workspace tasks** (ADR-025): the agent (a vendor CLI: `claude`/`codex`/`gemini`) runs the task on a separate Developer VM. In **Model B**, each task runs in **its own unprivileged sysbox container** with its own internal `dockerd`. This way, a `docker compose up` that the agent runs out of habit in one task does not collide with another task (ports/names), and you need neither privileged containers nor weaker systemd hardening for the agent. This is an established industry pattern (Coder and Gitpod use it).

> The base installation of the agent on a VM is described in **`docs/vm-install-guide.md`** (Path A — bare-metal systemd). Sysbox is a layer **on top of** Path A: the same `install-council-agent.sh` provisions it, and it is **enabled by default**.

### 15.1 What the installer does with `WORKSPACE_CONTAINER_MODE=sysbox` (default)

`install-council-agent.sh`, run in sysbox mode, provisions the host (every step is idempotent and safe to re-run):

1. **System Docker pinned to 26.1.x + containerd 1.7.x** (`apt-mark hold`). This is critical: Docker 29 / containerd 2.x are **incompatible** with sysbox (`OCI runtime create failed: namespace {"time" ""} does not exist`, upstream `nestybox/sysbox#1011`). This is a separate system `docker.service`, not the agent's hardened unit.
2. **sysbox-ce** (default `0.7.0`): registers the `sysbox-runc` runtime and runs `systemctl enable --now sysbox` (the `.deb` itself does not always leave `sysbox-fs`/`sysbox-mgr` running, and without them container creation fails with `failed to get sysbox-fs mountpoint`).
3. **Aligning the dockerd MTU** with the interface MTU in `daemon.json`. NAT bridges (multipass/KVM) advertise an MTU of 1500 but carry less (~1370) → any downloads **inside** the container (git clone, pip/npm, image build) stall. This is not "no internet": it is a PMTUD black hole.
4. **Downloading `ai-council-workspace-build.tar.gz`** from AI Council (`/agent/`) and **building the workspace image** (full log in `/var/log/council-agent/workspace-build.log`, the tail is printed on error).
5. **A hard readiness gate**: starts a one-shot sysbox container and **verifies** that the image actually starts (not `docker run image true`: an image with systemd as PID1 does not exit and would hang the installation).

Ubuntu 24.04 `kernel.apparmor_restrict_unprivileged_userns=1` stays **enabled**: sysbox coexists with it, and no host sysctl workaround is needed.

### 15.2 Knobs

| Variable | Values | Meaning |
|---|---|---|
| `WORKSPACE_CONTAINER_MODE` | `sysbox` (default) / `host` | `host` is the legacy mode: the worker runs directly on the VM, without per-task isolation |
| `SYSBOX_VERSION` | string | sysbox-ce version (default `0.7.0`) |

In addition, the agent runs a **self-check** at startup and **falls back to host mode** if the sysbox runtime or the workspace image is unavailable (the task still runs, but without per-task isolation). So you cannot "accidentally break" the VM. If you expect sysbox but get host, check `journalctl -u council-agent`.

### 15.3 Requirements and details

- **OS/kernel**: Ubuntu 22.04 / 24.04 (verified on 24.04, kernel 6.8). Run the installation as root.
- **Network**: outbound access to download the pinned docker, the sysbox `.deb` and the workspace tarball from AI Council. If the installation fails with a **404 on `ai-council-workspace-build.tar.gz`**, the `ui` image was built without this artifact. Rebuild it (`docker compose -f infrastructure/docker-compose.yml build ui`, then `up -d ui`): the tarball is baked into its `agent-files` stage and served at `/agent/`.
- **`IS_SANDBOX=1`** (set automatically; for background only): inside the workspace image PID1 is systemd, and `claude` runs as **root**. As root, `claude` refuses to run with `--dangerously-skip-permissions`. The runner injects `docker exec -e IS_SANDBOX=1`, which lifts the CLI's root guard (the sysbox container itself is already an unprivileged sandbox, so the real isolation is not weakened). Without it, a container turn silently produced 0 events.

### 15.4 Verification

```bash
# The runtime is registered:
docker info 2>/dev/null | grep -q sysbox-runc && echo "sysbox-runc OK"

# The daemons are running:
systemctl is-active sysbox

# Docker is pinned to a compatible version:
docker version --format '{{.Server.Version}}'   # expect 26.1.x
```

The real test is to create a workspace task from the UI and make sure its `docker compose up` comes up without port collisions with another task (each has its own IP inside its own sysbox container; there are no `:80` listeners on the host).

---

## 16. Troubleshooting

| Problem | Cause | Fix |
|----------|---------|---------|
| `uv sync` does not install packages | `--all-packages` was omitted | `uv sync --all-packages` |
| Services do not start | No `.env` file | Create `infrastructure/.env` from the template above |
| Port in use | Another service | `docker compose down` or change the port |
| AI Chat: "bridge unavailable" | The bridge is not running | `bash scripts/start-bridge.sh` |
| AI Chat: 401 errors | The JWT secret does not match | The bridge reads `.env` automatically; restart it |
| AI Chat: "path does not exist" | The project path is wrong | Check `AI_COUNCIL_PROJECTS_DIR` in `.env` |
| The analysis hangs | Temporal is not ready | Wait until Temporal is healthy: `docker compose ps` |
| No data in the graph | The analysis has not run | Create a project → Start Analysis |
| MCP tools: 401 Unauthorized | The API token is not configured | Create a token in Profile → API Keys, add it to `.env` as `AI_COUNCIL_API_TOKEN`, restart mcp-server |
| MCP tools unavailable | The MCP server is not running | Check the `mcp-server` container: `docker compose logs mcp-server` |
| Hooks: 401 errors | The token is not in env | Add `AI_COUNCIL_API_TOKEN` to `~/.claude/settings.json` → `"env"` |
| `telemetry-service` crash loop with `InvalidPasswordError` | The password in the DB diverged from `.env` | `docker compose logs postgres-bootstrap` must show `[bootstrap] Done`. See §4.2 "Rotation" |
| `forge-service` crash loop: `RuntimeError: AI_COUNCIL_TOKEN_ENCRYPTION_KEYS must be set` | The Fernet key was not generated | See §4.3: generate the key and append it to `.env` |
| `state-service` crash loop: `ModuleNotFoundError: No module named 'cryptography'` | The image was built before `cryptography` was added to `services/state-service/pyproject.toml` (T1.11.a fix) | Pull the current main + `docker compose build state-service` |
| `forge-service` crash loop: `ModuleNotFoundError: No module named 'betterproto'` | The image was built before `ai-council-proto` was added to the forge-service deps (T1.11.d fix) | Pull the current main + `docker compose build forge-service` |
| Settings → Git Forges: Install is disabled with "Provider not configured" | The admin has not filled in the GitHub App block | Go to Settings → Git Forges as admin → fill in the App ID and the private key. See §4.5 |
| Settings → Git Forges: the Connect buttons are grayed out / `400 invalid redirect_uri` after clicking | The Redirect URI in the provider App does not match what AI Council derives from `AI_COUNCIL_UI_BASE_URL` | Compare byte for byte with the `redirect_uri` field that the Settings → Git Forges page itself prints; see §4.4 |
| GitHub → "The redirect URI included is not valid" | Most often: the App's Callback URL is registered as `https://<host>/...`, but AI Council sends `http://<host>/...` (or the other way round). The scheme comes from `AI_COUNCIL_UI_BASE_URL` | In the GitHub App, set the Callback URL and the Setup URL to exactly what Settings → Git Forges prints. See the §4.4 callout. |
| Forge analysis hangs on the **Clone** step for > 2 minutes | A slow network to the forge + a large repo | Expected for the first clone (depth=50). Check the logs: `docker compose -f infrastructure/docker-compose.yml logs orchestrator -f --tail 50`. `clone_or_pull_repo: cloning ...` means the clone is in progress |
| Forge analysis: `Clone failed for forge project ... — see prior activity errors` | Auth failure / a private repo without Connect / a network blip | Check Settings → Git Forges (provider status) and the orchestrator logs for the specific stderr `git clone failed (exit=...)` |
| `claude auth` does not work | No internet / proxy | Check the network; configure a proxy if needed |
| VM install: `404` on `ai-council-workspace-build.tar.gz` | The `ui` image was built without the workspace tarball | Rebuild the `ui` image (the tarball is served at `/agent/`). See §15.3 |
| Workspace task: `OCI runtime create failed: namespace {"time" ""} does not exist` | Docker 29 / containerd 2.x are incompatible with sysbox | Pin docker to 26.1.x + containerd 1.7.x (the installer does this itself). See §15.1 |
| sysbox container create: `failed to get sysbox-fs mountpoint` | The `sysbox-fs`/`sysbox-mgr` daemons are not running | `sudo systemctl enable --now sysbox`. See §15.1 |
| The workspace build/downloads inside the container hang (not "no internet") | The dockerd MTU is not aligned with the interface (PMTUD blackhole) | Re-run `install-council-agent.sh` (it aligns the MTU in `daemon.json`). See §15.1 |
| The task runs, but without per-task isolation (sysbox expected, host mode used) | The agent fell back to host mode: the runtime/image is unavailable | `journalctl -u council-agent`: look for the self-check; check §15.4 |

## Hook auto-update (download mode)

Remote hook installations (through `curl .../install-hooks.sh`) update automatically:

- the installer records the installed version (the tarball's sha256) in
  `~/.claude/hooks/.ai-council-hooks-state.json`;
- the ui image serves the current digest at
  `/agent/ai-council-hooks.tar.gz.sha256` (baked in at build time);
- the hooks program's `council-hooks self-update` hook, at every session start of any
  agent with AI Council hooks (Claude Code, Codex, Qwen Code, Gemini CLI, Grok Build,
  Antigravity, pi, oh-my-pi; opencode and Hermes have no session-start event for it),
  compares the digests and, if they differ, reruns the same
  bootstrap installer in the background with the saved base URL and API key. It retries a failed installation of the same version
  no more than once every 10 minutes; it installs a new version immediately. To disable it, set
  `"self_update_enabled": false` in `~/.claude/hooks/ai-council-conventions/config.json`.
  Log: `~/.claude/hooks/self-update.log`; the result of the last run:
  `~/.claude/hooks/.self-update-status`.

Each update, like each rerun of the installer, compares the agents it finds with the ones the last
installation recorded:
- an agent that appeared gets AI Council;
- an agent that left has AI Council's entries outside its own folder taken out;
- an agent AI Council no longer supports (Roo Code, Aider) has AI Council taken out of it; your
  own files there are left in place.

Each change is printed and shown once at the next prompt. `--uninstall` also takes AI Council out
of the agents it no longer supports.

Link mode (a local checkout) is not auto-updated: the source of truth is the repository, and
updating means `git pull` + rerunning `bash scripts/install-hooks.sh` (this is also
needed when an update adds **new** registrations to settings.json).

Trust boundaries: the digest and the installer come from the same AI Council host and under
the same API token as all hook data. The mechanism protects against version
mismatch and broken downloads, not against a compromised server.

---

## Moving to AI Council Enterprise

AI Council Enterprise is installed from its own bundle on the machine that runs this installation,
and it takes this installation over instead of starting a new one. Your data stays: the Enterprise
stack comes up on the same Docker volumes, so users, projects, analysis history and knowledge are
all there, and the administrator signs in with the same password.

1. Leave this installation running.
2. On the same machine, run the bundle's installer with your license key, as the bundle's guide
   describes. It finds this installation through Docker, takes its `infrastructure/.env` (database
   passwords, the administrator, the projects directory), switches off the host processes that
   `scripts/quickstart.sh` started, and installs its own as system services.
3. Run the installer's verification, then sign in as before.

If this installation's containers were removed (`docker compose down`), the installer cannot find
it: set `AIC_OPEN_INSTALL_DIR` to the clone's `infrastructure` directory before running it.

After the move, do not run `scripts/quickstart.sh` in this clone again: it would start the
Community images in place of the Enterprise ones.
