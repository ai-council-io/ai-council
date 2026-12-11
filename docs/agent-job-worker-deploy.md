# Deploying agent-job-worker (ADR-055)

`agent-job-worker` is a host-side Temporal worker that runs **headless
`claude -p`** for internal LLM jobs. They include ticket distillation, review groups and the
second pass, knowledge review, and the
branch name suggestion in the new task dialog. The worker prints the exact list at
startup (`Registered N host activities: [...]`); rely on that list, not on this paragraph.
The orchestrator calls the activities by name on the `ai-council-agent-jobs` queue.

It lives on the host (not in compose) because it needs a local `claude` binary with
a live vendor OAuth login, the same as `claude-bridge`.

## Why dispatch by name to a dedicated queue

A workflow in orchestrator-service calls `execute_activity("run_ticket_distill",
…, task_queue="ai-council-agent-jobs")`. The activity is dispatched **by name** (the
orchestrator does not import this package, and this package does not import the orchestrator's workflows) to
the **dedicated** `ai-council-agent-jobs` queue, which only this worker polls.

The queue is dedicated, **not** the shared `ai-council-orchestrator` queue: this worker
registers only host job activities. On the shared queue it would pick up and
fail tasks for other activities that it does not register (for example, `poll_repository_commits`
from `project-main-poll`, which runs every minute). analysis-worker does the same
with its `ai-council-analysis` queue.

## Prerequisites

1. The main stack is deployed (`docker compose … up`), and Temporal is reachable.
2. `claude` is installed on the host and logged in with vendor OAuth as the worker's
   user (`~/.claude`), as for claude-bridge.

The worker holds **no** AI Council secrets, and you do **not** need to provide an
mcp.json. The token is minted inside the stack (see below).

## MCP access model (who writes knowledge, and under whose identity)

A job that writes knowledge runs **on behalf of the person whose work it is**: ticket distillation runs as
the owner of the ticket binding (`binding.owner_id`). Entries in the knowledge base are attributed to this owner.

The MCP server forwards the incoming `Authorization` header verbatim to api-gateway and **requires**
it (KB entry "MCP per-user auth: forward caller token"). A config without a token does not work.
Copying the shared `aic_` admin key is not allowed: it breaks RBAC (KB entry "AI Chat MCP
scoped per dialog user (not shared admin key)"). Therefore:

1. **The orchestrator (inside the stack)** mints a fresh `type=session` token for the owner
   (`mint_ticket_distill_token` → `mint_session_token(owner_id, jwt_secret, role,
   company_id, ttl)`); it resolves `role` and `company_id` through state-service. The orchestrator already has the deployment's shared
   `AI_COUNCIL_JWT_SECRET`, so **no new variables are introduced**.
2. The token travels to the `run_ticket_distill` host activity as an argument. **The host worker
   never sees the secret.**
3. The worker renders `--mcp-config` with `Authorization: Bearer <token>` into a temporary
   `0600` file (deleted after the run) and starts `claude -p --mcp-config
   <file> --strict-mcp-config`. The MCP server URL is a fixed host-local address
   (`http://localhost:8090/mcp`), and it is not a variable either.

An empty token (the owner is not resolved, or the secret is not set on the orchestrator) ⇒ the job
fails closed (every ticket of the batch fails), and the agent does not start.

## Installation and startup

Common to all options:
- A host with a local `claude`, logged in with the vendor OAuth (`~/.claude` under the
  user the worker will run as). This is the same host where claude-bridge lives.
- The repository is cloned, and `uv sync --all-packages` has been run (it creates `.venv`).
- You do **not** need to configure any secrets (the orchestrator mints the token inside the stack). The config
  contains only the non-secret fields from `agent-job-worker.env.example` (see the table below);
  all of them have working defaults.

Start the worker with any of the three options. There is one entry point: the console script
`agent-job-worker` (= `agent_job_worker.main:run`).

### Option 1 — systemd (root), production

Starts at boot and restarts automatically on failure. Runs alongside the bridge.

```bash
# a dedicated user for the worker
useradd -r -m -d /home/agent-job-worker agent-job-worker
# log in to claude as this user once (interactively), so that ~/.claude is created

cd /opt/ai-council && uv sync --all-packages        # repository venv

install -Dm0640 infrastructure/scripts/agent-job-worker.env.example \
    /etc/agent-job-worker/env                        # edit if needed
cp infrastructure/scripts/agent-job-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now agent-job-worker
```

### Option 2 — systemctl --user (without root)

Use this when the worker runs under a regular user (who already has their own `~/.claude`) without
access to `/etc`. The unit goes into `~/.config/systemd/user/`.

```bash
cd ~/ai-council && uv sync --all-packages
mkdir -p ~/.config/systemd/user
# take the unit as a base and remove the User=/Group= lines (the process already runs as this user);
# point WorkingDirectory/ExecStart/EnvironmentFile at your own paths (~/…):
cp infrastructure/scripts/agent-job-worker.service ~/.config/systemd/user/
$EDITOR ~/.config/systemd/user/agent-job-worker.service
cp infrastructure/scripts/agent-job-worker.env.example ~/.config/agent-job-worker.env
systemctl --user daemon-reload
systemctl --user enable --now agent-job-worker
# to keep the user service running after logout:
loginctl enable-linger "$USER"
```

### Option 3 — manually (dev)

The easiest way is the script. It reads `infrastructure/.env`, sets the Temporal address
and the path to `claude`, and brings the venv up to date (`uv sync --inexact`):

```bash
bash scripts/start-agent-job-worker.sh
# to stop — Ctrl+C in the same terminal
```

Or run it by hand, the way the bridge runs on a dev host (`uv run python -m claude_bridge.main`). The minimal
non-secret env (everything else uses defaults):

```bash
cd ~/ai-council
AI_COUNCIL_TEMPORAL_HOST=${AI_COUNCIL_SCAN_VM_BIND:-127.0.0.1}:7233 \
AI_COUNCIL_CLAUDE_BINARY=$(command -v claude) \
uv run python -m agent_job_worker
# in the background: add `nohup … &` or run it in a second terminal / tmux
```

## Configuration (`/etc/agent-job-worker/env`)

| Variable | Purpose | Default |
|---|---|---|
| `AI_COUNCIL_TEMPORAL_HOST` | Temporal address, where compose publishes it: `${AI_COUNCIL_SCAN_VM_BIND:-127.0.0.1}:7233`. If `AI_COUNCIL_SCAN_VM_BIND` is set in `infrastructure/.env`, the loopback address no longer responds; use the bind address. `scripts/start-agent-job-worker.sh` sets it automatically | `127.0.0.1:7233` |
| `AI_COUNCIL_TASK_QUEUE` | dedicated queue for host jobs | `ai-council-agent-jobs` |
| `AI_COUNCIL_CLAUDE_BINARY` | path to `claude` | `claude` |
| `AI_COUNCIL_CLAUDE_MODEL` | model for the host jobs | `claude-sonnet-5` |
| `AI_COUNCIL_INGEST_TIMEOUT_SECONDS` | time limit for one run | `900` |

There are no AI Council secrets or URLs here: the orchestrator mints the token inside the stack.

## Schedule

It works **out of the box**: the orchestrator creates the `ticket-source-poll` schedule
(every 15 min) at startup, and you do not need to enable anything. While `agent-job-worker`
is not running, tickets are synchronized and visible but stay `waiting`, and distillation resumes on the first
pass after the worker is up. How to see this is described in "How to tell that the worker is not running" below.

Knowledge review (ADR-195) also goes through this worker: the `knowledge-review-dispatch` schedule
(every 10 min) sends it `run_knowledge_review`. If the worker is not running or is built from a
release older than the stack (it has no `run_knowledge_review` activity), review requests do not
use up attempts: they wait 15 minutes and are picked up again. The reason is recorded on the request itself:
"…the host agent-job-worker is not running; start it on the Council host…" or "…it runs a release older than
this orchestrator; restart it from this release…".

## Verify

```bash
systemctl status agent-job-worker            # active (running)
journalctl -u agent-job-worker -f            # "Worker ready; waiting for tasks"
# a run without waiting for the interval (optional — the schedule ticks anyway):
docker exec ai-council-temporal-1 \
  temporal --address <ip>:7233 --namespace ai-council \
  schedule trigger --schedule-id ticket-source-poll
```

After the trigger, the project's bound tickets are synchronized, and the ones handed to distillation become
entries in the project's KB; the binding row on Tickets → Manage sources shows the progress.

### Pitfall: a schedule trigger tests the process, not the code

The worker is a long-running process on the host; an edit in the working tree does not reach it.
A dispatched job runs **the code the process started with**, so
a schedule trigger after an edit does not prove what you wanted: a green run may
mean that the old code ran. Check when the process started instead of guessing from the time:

```bash
ps -o pid,lstart,cmd -C python3 | grep agent_job_worker   # when it STARTED
stat -c %y services/agent-job-worker/src/agent_job_worker/agent_runner.py
```

If the code is newer than the process, restart the worker (`systemctl restart
agent-job-worker`; if it was started by hand, whoever owns that terminal restarts it), or
run one job **bypassing the queue**, with a direct call to the activity:

```python
# the token is minted INSIDE the stack and reaches the host ready-made — the worker never sees the secret
# docker exec ai-council-orchestrator-1 python - <<'PY' > /tmp/tok 2>/dev/null
#   from orchestrator_service.activities.ticket_source_poll import mint_ticket_distill_token
#   ... print(await mint_ticket_distill_token(owner_id, project_id))
from agent_job_worker.activities.ticket_distill import run_ticket_distill
from ai_council_shared.agent_job_contract import TicketDistillInput

await run_ticket_distill(TicketDistillInput(
    project_id=..., source_id=..., provider="github",
    mcp_token=open("/tmp/tok").read().strip(),
    tickets=[{"external_id": "10784", "subject": "..."}],
))
```

Only the caller (Temporal) is replaced; `claude`, the MCP server, the prompt and the journal
entry are real. Keep the token file at `0600` and delete it after the run.

## How to tell that the worker is not running

The worker itself does not report this: it lives outside the stack, and Prometheus does not scrape it. While
it is down, jobs for it do not accumulate. Each one waits on the queue for one minute
(`OUT_OF_BAND_PICKUP_BUDGET`) and is dropped with a reason. What happens to the work:

- a ticket stays `pending`, and a document does not move its watermark. The next schedule tick
  tries again, but while the worker is down, no attempt succeeds;
- review records "nothing was reviewed" for the group;
- the new task dialog returns an error instead of a branch name.

A missing worker shows up in three places:

- **System Health, section 01**: the `JobNotPickedUp` alert shows the queue, the activity, the workflow and
  how many jobs were lost in the last 24 hours. It stays active for 24 hours after the last lost job,
  so it does not clear immediately after the worker starts. When the worker is back, the number in
  the alert text stops growing.
- **The work's own record**: the ticket source status, the review coverage, the
  dialog response: "no agent-job-worker took … — the host agent-job-worker is not running; start it
  on the Council host".
- **Smoke test** (`bash scripts/run-tests.sh e2e`), section 15d, is red. It cannot be skipped. Verified
  live on 2026-09-16 with the worker stopped: the `host-jobs[a-worker-took-it]` marker turns red, and
  the server returns 503 with the text "no agent-job-worker took run_suggest_branch_name within 60 s —
  the host agent-job-worker is not running; start it on the Council host
  (docs/agent-job-worker-deploy.md)". In the first red run this text did **not** reach the user:
  the servicer returned its own timeout error, because its wait and the queue pickup budget
  were both sixty seconds and expired at the same time. This was fixed with a verdict collection window.

A single read-only query shows which workers are polling the queue right now. From inside the container,
127.0.0.1 refuses the connection (`connection refused`), so use the container's IP:

```bash
TIP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' ai-council-temporal-1 | awk '{print $1}')
docker exec ai-council-temporal-1 temporal task-queue describe \
  --address "$TIP:7233" --namespace ai-council --task-queue ai-council-agent-jobs
```

For a running worker, `Pollers` has an `activity` row, and the `Identity` column shows
`<pid>@<host>` of its process (verified 2026-09-16).

## Upgrading to a new release

The two categories of services are upgraded differently.

**Host services (this worker + claude-bridge)** run from the repository's venv on the host:

```bash
cd /opt/ai-council
sudo -u agent-job-worker git pull                       # new code
# one uv sync for the whole workspace, so that the other service's deps are not removed (the bridge
# needs --extra service); --inexact does not remove extra packages:
sudo -u agent-job-worker uv sync --all-packages --extra service --inexact
sudo systemctl restart claude-bridge agent-job-worker   # pick up the new code
```

(Starting via `start-*.sh` also runs `uv sync … --inexact`, but when upgrading,
sync explicitly: the worker's unit runs the console script directly, without an automatic sync.)

**The compose stack (api-gateway, orchestrator, state-service, ui, …)** runs
in containers:

```bash
cd /opt/ai-council && git pull
# Release from the registry: one script does pull → Qdrant store migration → up.
# The script remembers the set of modes (--modes <a,b> or --modes none) in
# infrastructure/deploy.conf; on first run it reads the set from the running stack, and after that you pass the option
# only to change the set.
bash scripts/deploy-stack.sh

# Build from source (dev/test stack): build what changed, then the same script.
docker compose -f infrastructure/docker-compose.yml build <changed-services>
bash scripts/deploy-stack.sh --no-pull
```

You do **not** need to apply DB migrations by hand: `state-service` runs
`alembic upgrade head` itself at startup (`state_service/main.py:_run_migrations`). If
`proto/` changed, run `bash scripts/gen-proto.sh` first, then build.

### Why not a plain `docker compose up -d`

Qdrant has no equivalent of Alembic, and it guarantees store format compatibility
across **one minor version** only. A release that jumped more than one minor version used to turn
an upgrade into an outage: the server panicked while loading collections and went into a crash loop,
taking vector-service and all analysis down with it (production, 2026-08-16).

Now the stack migrates the store itself: `qdrant-preflight` takes a dump from the **old**
server, the new qdrant starts on an empty "generation" of the directory
(`/qdrant/storage/<gen>`), and `qdrant-restore` loads the dump and verifies **every
point** by SHA-256. The old generation is never deleted: it is the rollback
point.

`deploy-stack.sh` exists because of ordering: the dump can be taken only while the
old server is alive, and `docker compose up` kills it **before** the
dependencies start (a container whose image changed is removed in the create phase). The script
starts `qdrant-preflight` as a separate command while the previous stack is still running.

A plain `docker compose up -d` is still safe, just not automatic: the gate
refuses, qdrant is not recreated, the old container keeps serving
requests, and the log explains what to do. Do **not** try to work around the panic
by editing `shard_key_mapping.json`: qdrant then starts, shows all
collections as `green`, and serves a store that has lost 99% of its points.

A release with an incompatible store format bumps
`AI_COUNCIL_QDRANT_STORE_GEN`. The bump cannot be forgotten: if the versions differ by more than one
minor version within the same generation, preflight refuses and names the variable.

## Security

Each job sets **its own** `allowed_tools`. Ticket distillation allows `Read`, `WebFetch` and the
knowledge tools it needs: `get_ticket`, `list_knowledge`, `get_knowledge`, `brief_me_on`, `search_code`,
`grep_code`, `find_tickets_for`, `store_knowledge`, `batch_store_knowledge`, `update_knowledge`, `report_impediment`.
There is **no** `Bash`/`Write`/`Edit` and **no** `delete_knowledge`. A new job **must** keep its
allowlist just as narrow and free of destructive tools.

**The permission mode is what makes this list a restriction, not the list itself.** Until 2026-09-09 this section
said "therefore `bypassPermissions` is safe", and that was wrong the whole time: under
`--permission-mode bypassPermissions` tool calls are not checked against anything. Measured with
one probe in both modes (an MCP server with two tools, one on the list, the other
not):

```
--permission-mode default            declared: executed   undeclared: permission_denied
--permission-mode bypassPermissions  declared: executed   undeclared: EXECUTED
```

The declared tool ran in both modes. That is the control: without it, "denied"
would prove nothing. While the old wording was trusted, over 67 ticket-distill
runs the agents made 120 `Bash` calls, 20 `Edit`, 11 `Write`, 4 subagent spawns,
3 cross-session messages and one `delete_knowledge`, none of them
in any allowlist. One run left a file in someone else's repository on the
operator's disk.

Now `build_agent_argv` does not pass `--permission-mode` at all: the default mode in
headless runs denies everything undeclared (nobody is there to approve it), and
`--disallowedTools` removes the destructive set entirely, including for subagents.
**If a job needs one more tool, add it to that job's `allowed_tools`; never touch
the mode.** Gate:
`tests/unit/test_agent_job_worker/test_the_allowlist_only_binds_under_a_checking_permission_mode.py`.

## Extension: adding a second internal job

The worker is **multi-consumer** (ADR-055). A second job (for example, ticket distillation,
ADR-056) is added **without editing shared files**, with a new module only:

1. Create `services/agent-job-worker/src/agent_job_worker/activities/<job>.py`:

   ```python
   from temporalio import activity
   from agent_job_worker import agent_runner
   from agent_job_worker.registry import register_host_activity

   @register_host_activity
   @activity.defn(name="run_<job>")
   async def run_<job>(...):
       # If the job writes knowledge, have its ORCHESTRATOR workflow mint the
       # owner-scoped token in-stack (like mint_ticket_distill_token) and pass it in;
       # this host activity just render_user_mcp_config(token) → temp 0600 file →
       # delete after. Never hold a secret on the host or reuse an admin key.
       outcome = await agent_runner.run_agent(
           claude_binary=..., model=..., mcp_config_path=<rendered from token>,
           allowed_tools="Read,mcp__ai-council__store_knowledge",  # keep it narrow
           cwd=..., prompt=<your prompt>, timeout_seconds=...,
       )
       if not outcome.ok:
           return [...]  # all failed
       items = agent_runner.find_summary(outcome.stdout, key="<your key>") or []
       return [...]  # map to your own result
   ```

   **The allowlist does not cover everything if the job spawns subagents.** Measured on
   claude 2.1.266 with one argv:

   ```
   subagent calls a built-in tool that is NOT in allowed_tools   -> EXECUTED
   subagent calls an MCP tool     that is NOT in allowed_tools   -> permission_denied
   subagent calls a tool from --disallowedTools                  -> the tool does not exist at all
   ```

   That is, for MCP tools the list also restricts the subagent (the destructive knowledge tools
   stay blocked), while for built-in tools the only lever is `DENIED_TOOLS` in
   `agent_runner`. A job that does not need subagents does not declare them and
   is not affected. Details, and how to re-measure when the CLI changes:
   `knowledge/decision/18f9a1cd7c4b4247b4a50a09f7519808`.

2. The host-runner summary contract: the agent ends its turn with one JSON object
   `{"<key>": [ {...}, ... ]}`; `find_summary` returns this array.

3. The orchestrator workflow calls the activity **by name**
   (`execute_activity("run_<job>", ...)`), like `TicketSourcePollSweepWorkflow`.

`main.build_worker` discovers the module in `activities/` automatically through
`registry.collect_host_activities()`: **you do not touch `main.py`, `Worker(...)` or
another job's activity list**. Jobs do not cause merge conflicts with each other.

## Contract version: when the host worker must be updated

The `ai-council-agent-jobs` queue has a single contract version for the whole queue:
`AGENT_JOB_CONTRACT_VERSION` in `packages/shared/src/ai_council_shared/agent_job_contract.py`.
It is not per activity: the worker process registers all of them at once, so the version is a property of the **build**.

Each activity reads the incoming number (`agent_job_worker/contract.py::require_contract`) and
refuses if the stack sent a higher number than it supports. The refusal is **not retried**, and its message
names the fix: update the host worker as described in this document. Retries do not make an old
installation newer, and a refusal repeated on every retry would bury this message in the logs.

Why the check is needed at all, even though the arguments already travel as one object: Temporal's JSON converter
**silently ignores unknown fields**. A worker one release behind does not fail on the call: it drops the new
field without any error and does the **wrong** thing. This is worse than a refusal, and the version number is the only thing that
turns silent wrong behavior into a refusal.

| version | what changed | what the operator must do |
|--------|----------------|----------------------|
| 1      | arguments are passed as a single object instead of a positional list (AF-205) | — |
| 2      | the judge and branch-naming jobs also receive an object, so **every** activity on the queue carries the version (AF-254) | **update the host worker** together with this release: a v1 worker cannot parse either of these payloads |
| 3      | the reviewer is no longer blind: `ReviewGroupInput` carries `material_segments` and `mcp_token`. These are the **segments** of the material root (not an absolute path: `/clones` is a bind mount, and the stack and the host address the same bytes by different paths, so each side joins the segments onto its own root) and a token for MCP (Step 5.M). The same release brings a new activity, `run_second_pass`, the model half of B6 | **update the host worker; this is mandatory, not recommended.** A v2 worker rejects a v3 payload entirely (`require_contract`), which means the **whole** queue is blocked, not one job. The refusal was chosen **deliberately**: without the bump, a v2 worker would decode the new payload normally, silently drop both new fields, review only the hunks and report an ordinary success. That is a blind review, byte-for-byte indistinguishable from a review that saw the code. A loud refusal is cheaper than a silent one |
| 4      | hunks are no longer sent: on the path where AI Council measures, `ReviewUnitInput.hunks` arrives **empty**, `ReviewGroupInput` carries `base_sha`/`head_sha`, `ReviewUnitInput` carries `previous_path` (the other end of a rename), and the worker reads the `diff_hunks` range itself in the checkout it already runs in (Step 5.M.2.d) | **update the host worker.** A v3 worker parses the payload normally, ignores both SHAs, has nothing to render, and sends the model a prompt whose Diff section reads "(the listed files carry no hunks)", under an instruction that demands a fragment copied **verbatim** from this diff. The expected answer is an empty array of findings, which is saved as a **clean review** of material nobody was shown. The same trade-off as in v3: a loud refusal is cheaper than a silent one |
| 5      | the reviewer runs in the real tree and uses the model its verdicts are signed with (ADR-130): `ReviewGroupInput` carries `checkout_segments`, the segments of the tree of the commit under review that the orchestrator laid out (`<clones>/review-checkouts/<project>/<repository>/<run>`), and `model`, the model review-service signs the verdicts with. Before this, the reviewer's cwd was the root of the review clone, which contains only `.git` (measured 2026-09-22: 5 roots out of 5), and `claude --model` received the worker's own `claude_model` instead of the signed model | **update the host worker.** A v4 worker parses the payload normally, drops both fields, runs in an empty directory with its own model, and then reports an ordinary success under someone else's signature. The new worker refuses a group without a tree or without a model and names the cause, so roll out the stack first (orchestrator, review-service), then the worker |
| 6      | the reviewer declares what it did with each file (ADR-142): the response carries an `examined` array, with `reviewed` or `could_not_review` and a reason. A file without a verdict costs one correction, and review-service records `could_not_review` as a failed unit with the reviewer's reason. Measured on the day this was built: a reviewer that had nothing to judge answered `{"findings": []}` without a single word and was accepted as a clean review | **update the host worker.** A v5 worker parses the payload normally, does not let the model say "could not", and returns an empty array of findings, which is stored as a clean review of something nobody judged. Refusing the whole queue loudly is cheaper |
| 7      | every finding has a title written by the reviewer (ADR-160): the response schema requires `title` (`REVIEW_DEMANDED_FIELDS`, `minLength: 1`), and the instruction explains that it is a short name for the problem. review-service signs verdicts with the **new** prompt text (`reviewer_for`), so the fingerprint of all units changes: the next review of each line goes through the model again | **update the host worker.** A v6 worker builds the **old** prompt and the **old** schema from its own import, and the result is stored under the signature of the new prompt: a review under one text, recorded as a review under another, and findings without titles. Refusing the whole queue loudly is cheaper |
| 8      | the review is written in the project's language (ADR-165): `ReviewGroupInput` carries `language`, and `review_instruction` embeds it into **the same** text that review-service signs into the fingerprint. For English the text does not change. For other languages one sentence is added: the title, judgment, topic, advice, rationale and "could not" reason are written in the selected language, while the quote, path, `severity` and `verdict` stay as they were | **update the host worker.** A v7 worker parses the payload normally, drops the language and reviews in English under the signature of an instruction in another language: the finding is stored as an answer nobody gave. The new worker refuses a group that has no proposed language and names the cause, so roll out the stack (review-service) first, then the worker |
| 9      | the review response names **who** answered (ADR-166): `run_review_group` returns the envelope `{"reply": <the answer verbatim>, "answered_by": [...]}` (`wrap_review_answer`), where `answered_by` lists the models that the CLI endpoint named in `message.model` of the `assistant` events. On an installation with its own gateway (`ANTHROPIC_BASE_URL`), the gateway may answer with a different model under the requested id. review-service stores this next to the signature, and the review screen shows "Answered by …, not …" | **update the host worker.** A v8 worker returns a bare answer, and review-service refuses every group and names the cause (`unwrap_review_answer`). Roll out the stack (review-service) first, then the worker |
| 10     | rules travel **by name** (ADR-169): `ReviewGroupInput.rule_refs` names the body file of each rule in the `review-rules` area of the shared volume (`staging.staged_rule_name` from `fqn@content_hash`). The orchestrator lays the bodies out there before dispatch (`stage_review_rules`), and they no longer go into the Temporal message. On September 25, in production, the start of one review weighed 12.9 MB, mostly rule bodies, and the gRPC frontend refused it at 4 MiB. The worker reads the bodies by name **before** calling the model (an unreadable name fails the group, and the refusal reports the name and the location), the response envelope carries `rules_read`, and a response larger than `REVIEW_REPLY_CAP_BYTES` (96 KiB, as Temporal carries it) is refused by size | **update the host worker together with this release.** A v9 worker rejects v10 groups entirely (`require_contract`), which means the whole queue stops. Without the bump it would silently drop `rule_refs` and review against **no rules at all**, reporting an ordinary success. The worker must see the same `~/.ai-council/clones` volume as the stack: the `review-rules` area sits next to `review-material` |
| 11     | the knowledge reviewer gets a task, not an entry (KC-2.19, ADR-195): each `KnowledgeReviewItem` names the form (`task`) and the evidence. For a code task this is the diff of the changed symbols (`evidence_ref`); for a pair, the text of the second entry (`other_body_ref`). The response is one verdict per task in the new schema | **update the host worker.** A v10 worker would parse a task without the form and the evidence and ask the retired open question "is everything in the entry correct". The new reader rejects its answers, and each request would use up an attempt and a paid model run. That is why it refuses (`require_contract`), and the orchestrator treats the refusal as a sign of an outdated worker: requests wait, and attempts are not used up. There is one version for the whole queue: the other jobs wait the same way until the worker is updated |
| 12     | the old base (KC-3.1, ADR-195): a knowledge reviewer's code task may arrive **without** a diff. An entry nobody has checked is compared with the code as it is (the `old_base` reason). The reviewer's instruction describes both kinds of code task, and the reason comes with a description in words | **update the host worker.** A v11 worker would ask such a task under an instruction that promises a diff of changes, with the reason as a bare code, and its answers would be stored as a review under a text it did not show. It refuses (`require_contract`), and requests wait without using up attempts. The new instruction text changes the prompt fingerprint: a reviewer measurement on the previous text does not count for the new one, and the reconciliation orders a new one within the project's daily budget |
| 13     | two tiers of one knowledge review (KR-8, ADR-195): `run_knowledge_review` first puts all tasks to a **short** call (one model with no tools and no MCP, over material the worker gathered itself: the entry, the diff, the symbol bodies). It then gives the agent in the checkout only the code tasks on which the short call answered `escalate` or gave no accepted verdict; a pair is always settled by the short call. Each verdict carries `tier` (`short` / `agent`), and the tier is visible in the journal of the Knowledge review page. The activity's time limit is the sum of the tiers (`KNOWLEDGE_REVIEW_RUN_SECONDS` = `KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS` + `KNOWLEDGE_REVIEW_BUDGET_SECONDS`) | **update the host worker; rollout order: first the stack, then the worker.** A v12 worker would parse the job normally and answer every task with the agent, at the cost this version eliminates. Its verdicts would arrive without a tier, so an agent run could not be told apart from a short call. It refuses (`require_contract`), and requests wait without using up attempts. The reverse order is dangerous: an old orchestrator gives the activity the time limit of one agent tier, a v13 worker spends both, and Temporal cancels a run that has moved on to the second tier. The record then shows "cancelled" instead of naming the model that ran out of time. The text of the short call is part of the prompt fingerprint: a reviewer measurement on the previous fingerprint does not count for the new one |
| 14     | a review finding names the project rule it broke: the body of each rule in `review-rules` starts with its name ("…"), and the reviewer's response schema carries a `rule` field, which holds the rule name copied from this header, or is empty. review-service checks it against the rules of this particular call and shows on the finding only a rule that the call was given | **update the host worker.** A v13 worker would parse the job normally and call the reviewer with a schema without `rule`. Every finding would arrive without a rule, and the run would look like a run that could have named one. It refuses (`require_contract`). The instruction text is part of the review unit's fingerprint: the first run after the update checks the units again |
| 15     | a knowledge-review task names the status of a program's entry, read from its `status-*` tag: the entry's line in the prompt says it, and the answer reader refuses "no longer holds" on an entry whose status is a plan (open, in progress, deferred, withdrawn) and asks again | **update the host worker.** A v14 worker would parse the job normally, drop the status, and accept "no longer holds" on a plan — the plan would be marked outdated. It refuses (`require_contract`). The instruction text did not change: the prompt's fingerprint and the calibration stay as they were |

The rule for raising the number: raise it when a worker built for the previous version can no longer **do
its work correctly**, that is, when a new field appears that it must honor, or the meaning of an existing one
changes. Adding a field whose default matches the previous behavior does not require a bump.
