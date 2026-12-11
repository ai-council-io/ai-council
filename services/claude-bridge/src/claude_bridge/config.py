"""Bridge configuration via environment variables."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _bridge_state_root() -> Path:
    """The one directory every file the bridge owns lives under.

    Two places it deliberately is NOT, each bought by a defect:

    * **NOT under ``~/.ai-council``** — that directory is frequently created and
      owned by ``root`` via Docker volume mounts (e.g. the ``clones`` bind), so
      the host-side bridge, running as the unprivileged service user, cannot
      write there; SQLite fails with "unable to open database file" and startup
      crashes.
    * **NOT under the shared temp directory** — a fixed name under ``/tmp`` can
      be created FIRST by any other local account, and everything below follows
      what it finds: a ``mkdir(exist_ok=True)``, an appending ``FileHandler``,
      and a sweep that ``unlink``s. That is ``python:S5443``; see
      :func:`_default_attachments_dir` and :func:`_default_log_file`, the two
      paths that still spelled ``/tmp`` by hand.

    The XDG state directory is owned by the bridge user and survives a restart,
    which the shipped unit's ``PrivateTmp=true`` namespace does not.
    """
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "ai-council-bridge"


def _default_wal_path() -> str:
    """Durable default for the persistence outbox — see :func:`_bridge_state_root`.

    Override with ``AI_COUNCIL_BRIDGE_WAL_PATH``.
    """
    return str(_bridge_state_root() / "outbox.db")


def _default_scratch_root() -> str:
    """Default for per-session agent scratch dirs — see :func:`_bridge_state_root`.

    The read-only AI Chat agent gets a writable subdirectory here per session;
    everything else stays read-only. Override with
    ``AI_COUNCIL_BRIDGE_SCRATCH_ROOT``.
    """
    return str(_bridge_state_root() / "scratch")


def _default_mcp_config_root() -> str:
    """Default for per-session per-user MCP configs — see :func:`_bridge_state_root`.

    Each session's rendered ``ai-council`` MCP config (carrying a token minted
    for the dialog user) is written here and passed to ``claude`` via
    ``--mcp-config``. Override with ``AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT``.
    """
    return str(_bridge_state_root() / "mcp")


def _default_attachments_dir() -> str:
    """Default staging dir for chat attachments — see :func:`_bridge_state_root`.

    These are files a person uploaded into a private chat, and the directory is
    also what the periodic sweep deletes from, so the shared temp directory was
    wrong twice over: readable by every other local account, and a symlink
    planted there aims both the write and the ``unlink`` somewhere else.
    Override with ``AI_COUNCIL_BRIDGE_ATTACHMENTS_DIR``.
    """
    return str(_bridge_state_root() / "attachments")


def _default_log_file() -> str:
    """Default path of the bridge's own log — see :func:`_bridge_state_root`.

    ``/tmp/claude-bridge.log`` failed in both directions: another local account
    could pre-create the name and have the bridge append its log through the
    symlink, and the shipped unit runs with ``PrivateTmp=true``, so the file an
    operator was told to read actually lived at
    ``/tmp/systemd-private-*/tmp/claude-bridge.log`` and died with the service.
    Override with ``AI_COUNCIL_BRIDGE_LOG_FILE``.
    """
    return str(_bridge_state_root() / "bridge.log")


def _default_bridge_views_dir() -> str:
    """Bridge-owned host-view base.

    Deliberately NOT under ``~/.ai-council`` — that directory is created
    ROOT-OWNED by the orchestrator container (clones bind mount), so the
    host bridge user cannot mkdir there. XDG data dir is user-owned.
    """
    return str(Path.home() / ".local" / "share" / "ai-council" / "bridge-views")


def _default_clones_host_dir() -> str:
    """Default host path of the /clones bind mount (forge checkouts).

    Mirrors docker-compose's ``${AI_COUNCIL_CLONES_DIR:-${HOME}/.ai-council/clones}``
    so forge AI Chat works out-of-the-box without any ``.env`` setting. Lives
    under the user's home — OUTSIDE the repo and OUTSIDE ``AI_COUNCIL_PROJECTS_DIR``
    (a clones dir inside ``/projects`` would get walked as a project). Override
    with ``AI_COUNCIL_BRIDGE_CLONES_HOST_DIR`` (or, via start-bridge.sh,
    ``AI_COUNCIL_CLONES_DIR``) when the clones live elsewhere.
    """
    return str(Path.home() / ".ai-council" / "clones")


class BridgeSettings(BaseSettings):
    """Configuration for the Claude Code WebSocket bridge."""

    model_config = SettingsConfigDict(env_prefix="AI_COUNCIL_BRIDGE_")

    # Server
    host: str = "0.0.0.0"
    port: int = 9100

    # Claude CLI
    claude_binary: str = "claude"
    # REMOVED: ``claude_model`` (and with it ``AI_COUNCIL_BRIDGE_CLAUDE_MODEL``).
    # A model is no longer a property of the installation's CHAT: each project
    # chooses one in Settings → AI chat, from the models the CLI's own settings name
    # (``chat_models``), and the workspace names one per task. A runner that is
    # handed no model at all falls back to ``DEFAULT_CLAUDE_MODEL`` in
    # ``claude_code_runner`` — a constant, never an environment variable.
    claude_permission_mode: str = "default"
    # REMOVED: ``claude_max_turn_seconds``. It was declared here, mentioned in
    # one comment, and read by nothing — a wall-clock turn budget that looked
    # like a guarantee and enforced nothing. Deleted rather than wired up,
    # because the role it claimed is already held by the idle-watchdog ladder
    # below (``_read_timeout``): a second cap answering the same question is
    # how two answers drift apart.
    # Idle watchdog: if the subprocess produces no stdout line within this
    # window we treat it as hung and terminate.  Default 300 s (5 min) is
    # well above any legitimate long-running tool call (LLM round trips,
    # MCP queries) but short enough that a wedged turn doesn't leave the
    # user staring at a frozen chat indefinitely.  Set to 0 to disable.
    claude_stdout_idle_timeout_seconds: int = 300
    # The same watchdog, but for silence while a TOOL is running. The window
    # above was sized for "LLM round trips, MCP queries" and is far too short for
    # what a workspace worker is asked to do: a container image build, a full
    # test suite, `compose up`. Killing those punishes the agent for obeying the
    # verify-through-containers rule, so an in-flight tool gets this ceiling
    # instead — generous, and still bounded so a wedged tool cannot hang the turn
    # forever. Sits comfortably under the 60-minute turn budget the dispatch
    # already applies. Set to 0 to wait indefinitely while a tool runs.
    claude_tool_idle_timeout_seconds: int = 1800

    # How long a user-initiated Stop waits for PROOF that the turn ended before
    # escalating from the polite interrupt to signalling the process.
    #
    # The interrupt is a control frame on the CLI's stdin, and a CLI executing a
    # tool is not reading its stdin — so this window is not "how slow is the
    # CLI", it is "how long do we let a person watch a Stop that may never land".
    # Short enough that the button feels answered, long enough that a CLI which
    # IS between tools gets to honour the interrupt and keep its session alive.
    cancel_confirm_seconds: float = 3.0

    # OAuth token on-demand refresh (workspace 401-after-idle fix).
    #
    # Claude Code refreshes its OAuth token lazily + racily: the first
    # ``claude -p`` after the token expires (VM idle for hours) fires its
    # inference with the stale access_token in parallel with kicking off the
    # refresh, so Anthropic 401s it. To make 401-after-idle impossible
    # WITHOUT a fragile background "warmer" (which a restart would wipe), the
    # runner refreshes ON DEMAND right before each turn: when the credentials
    # file's ``expiresAt`` is within ``claude_token_refresh_buffer_seconds``
    # of now (or already past), it drives a throwaway ``claude --print`` to
    # trigger the refresh and waits for the new token to land before running
    # the real turn. Checking per-turn at dispatch makes this restart-proof
    # and idle-proof. No-op for API-key mode (no OAuth credentials file /
    # no ``expiresAt``). Disable via
    # ``AI_COUNCIL_BRIDGE_CLAUDE_TOKEN_AUTOREFRESH_ENABLED=false``.
    #
    # The trigger is RACY: a single ``claude --print`` only refreshes the
    # token some of the time (a trivial prompt can be short-circuited to a
    # canned greeting with no API call → no refresh). So the runner RETRIES
    # the probe — up to ``claude_token_refresh_max_attempts``, bounded by the
    # total ``claude_token_refresh_wait_seconds`` budget — until the creds
    # file's ``expiresAt`` actually advances. If it still can't land, it
    # proceeds and council-agent's post-turn 401 retry is the backstop.
    claude_token_autorefresh_enabled: bool = True
    claude_token_refresh_buffer_seconds: int = 120
    # ROBUST path: refresh the OAuth token by calling Anthropic's token
    # endpoint DIRECTLY with the stored refresh_token, instead of spawning
    # a throwaway ``claude --print`` (which is flaky headless — MCP-init
    # hangs, tty quirks, and it can't write the $HOME-root refresh lock
    # under a tight sandbox).  Deterministic + fast (~1s, stdlib only).
    # The ``claude --print`` probe loop below stays as a fallback for the
    # case the endpoint/client_id ever change upstream.  These are the
    # values Claude Code itself uses; overridable via env if they move.
    #
    # NOTE (2026-06-29): Anthropic migrated the OAuth host from
    # ``console.anthropic.com`` to ``platform.claude.com``. The old host now
    # returns ``404 not_found`` for the token endpoint, which silently broke
    # the direct refresh (the CLI probe fallback masked it because the bundled
    # ``claude`` auto-updates its own endpoint). The current ``claude`` binary
    # is the source of truth — extract with:
    #   strings claude.exe | grep -oE 'https://[^ ]+/v1/oauth/token'
    claude_token_direct_refresh_enabled: bool = True
    claude_oauth_token_url: str = "https://platform.claude.com/v1/oauth/token"
    claude_oauth_client_id: str = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
    # Cloudflare fronts the token endpoint and blocks the default
    # ``Python-urllib`` User-Agent with "Error 1010: Access denied".  Any
    # ordinary UA passes; use a claude-cli-style one.
    claude_oauth_user_agent: str = "claude-cli/1.0.0 (external, cli)"
    claude_oauth_http_timeout_seconds: int = 20
    # Total wall-clock budget for the whole refresh loop (all probes + waits).
    claude_token_refresh_wait_seconds: int = 150
    # How many ``claude --print`` probes to spend driving the refresh.
    claude_token_refresh_max_attempts: int = 3
    # Per-probe wall-clock cap for one throwaway ``claude --print``.
    claude_token_refresh_probe_timeout_seconds: int = 60
    # Override the OAuth credentials path; empty → ``$HOME/.claude/.credentials.json``.
    claude_credentials_path: str = ""

    # --- Chat-link re-auth (interactive OAuth login surfaced in the chat) ---
    # When the OAuth token is UNRECOVERABLE headlessly (expired AND no refresh
    # token — e.g. a failed refresh cleared it), only an interactive re-login can
    # restore service. Instead of forcing the operator to SSH into the VM, the
    # runner drives ``claude auth login`` and surfaces its sign-in URL as a
    # ``question_raised`` card (``kind="reauth"``); the user signs in in their own
    # browser and pastes the code back into the chat. On success the failing turn
    # continues with a fresh token (auto-resume).
    claude_reauth_enabled: bool = True
    # Wall-clock budget for the WHOLE sign-in window (all attempts together),
    # not for one paste. A person who pastes the wrong thing gets to correct it
    # inside this budget instead of losing the card on the first mistake.
    claude_reauth_wait_seconds: int = 600
    # How many cards one sign-in window may raise. A rejected paste costs
    # nothing (the login process is still parked on stdin), so the limit is
    # about not nagging forever, not about cost.
    claude_reauth_max_attempts: int = 3
    # Cap on the post-code token exchange ``claude auth login`` performs.
    claude_reauth_exchange_timeout_seconds: int = 60
    # After the login exits, poll the creds file up to this long for the fresh
    # token to land before judging success (avoids the write-vs-read race).
    claude_reauth_verify_seconds: int = 8
    # Cap on reading the sign-in URL line from ``claude auth login`` stdout.
    claude_reauth_url_read_seconds: int = 20

    # Codex CLI (T7.3, ADR-026)
    #
    # codex_sandbox is the *read-only-mode* sandbox; the workspace task
    # path (CodexRunner(dev_mode=True)) always forces "workspace-write"
    # regardless of this setting (mirror of claude_permission_mode →
    # default in T7.2.b). Approval policy is always "never" with --json
    # since codex exec --json cannot surface approvals through the
    # JSONL stream — sandbox is the safety net (T7.3.d).
    codex_binary: str = "codex"
    codex_model: str = "gpt-5"
    codex_sandbox: str = "read-only"

    # Gemini CLI (T7.4, ADR-026)
    #
    # gemini_approval_mode is the *read-only-mode* posture; the workspace
    # task path (GeminiCLIRunner(dev_mode=True)) skips this and adds
    # `--yolo` instead so headless execution doesn't block on confirmation
    # prompts. Same upstream constraint as Codex: gemini-cli's
    # `--output-format json` doesn't surface approval prompts through the
    # output stream, so yolo + future sandbox controls are the safety net.
    gemini_binary: str = "gemini"
    gemini_model: str = "gemini-2.5-pro"
    gemini_approval_mode: str = "default"

    # MCP config
    #
    # Whether AI Chat gets the Council MCP tools. True (default): before every turn
    # the bridge renders a PER-DIALOG-USER config (``user_mcp_config``) whose
    # ``ai-council`` server carries a token minted for the connected user and dials
    # ``mcp_server_url``, and spawns claude with ``--strict-mcp-config``, so the
    # host's shared ``aic_`` admin key — which would attribute every chat to the
    # admin and let the gateway's RBAC expose ALL projects — is never used.
    # False: the chat runs without Council tools (the eval control arm, or a
    # deliberately council-less deployment).
    council_mcp: bool = True
    # The ai-council MCP endpoint the chat's ``claude`` dials. The bridge runs on
    # the Council host, next to the stack (as ``api_gateway_url`` presumes), and
    # compose publishes mcp-server on host port 8090 on every install shape, so the
    # default reaches it without leaving the host. Set it only when the bridge runs
    # on another host than mcp-server.
    #
    # Never taken from the host's ``~/.claude.json``: that registration belongs to
    # the interactive developer client and names the address THAT client can reach,
    # usually the public one through the reverse proxy. Reading it routed every
    # chat MCP call out of the host and back; on 2026-10-01 the round trip
    # degraded to a 5 s TLS handshake and AI Chat lost its tools (ADR-090,
    # amendment 2026-10-01).
    mcp_server_url: str = "http://localhost:8090/mcp"
    # TTL for the per-dialog-user MCP token. Re-minted fresh before EVERY chat
    # turn, so it never expires BETWEEN turns. The binding constraint is a single
    # turn: the token is minted once at turn start and must stay valid for every
    # MCP call the model makes DURING that turn — and an agent working
    # autonomously (a long research/analysis turn with many MCP round-trips) can
    # run far longer than any nominal per-turn expectation. Sized at 120
    # minutes so such a long turn never hits a mid-turn 401 on its MCP tools,
    # while still bounding the token's exposure window.
    mcp_token_ttl_seconds: int = 7200
    # Where per-session rendered MCP config files live (see _default_mcp_config_root).
    mcp_config_root: str = Field(default_factory=_default_mcp_config_root)

    # AI Council API gateway (for project resolution)
    api_gateway_url: str = "http://localhost:8000"

    # Path mapping: Docker volume mount → host path
    # In Docker: /projects/X → on host: {projects_host_dir}/X
    # Auto-loaded from AI_COUNCIL_PROJECTS_DIR via start-bridge.sh
    projects_docker_prefix: str = "/projects"
    projects_host_dir: str = ""

    # Host path of the /clones bind mount where the orchestrator writes forge
    # checkouts (/clones/<project_id>). The bridge resolves a forge project to
    # {clones_host_dir}/<project_id> to read its code. Defaults to the same
    # location docker-compose binds (<repo-root>/clones-data) so forge AI Chat
    # works without config; start-bridge.sh overrides it from AI_COUNCIL_CLONES_DIR.
    clones_host_dir: str = Field(default_factory=_default_clones_host_dir)

    # ADR-046 (M4.1): bridge-owned base directory for per-project HOST VIEWS
    # of multi-repo projects (host-valid symlinks; the shared clones root is
    # container-owned and its local-repo symlinks are container-targeted).
    bridge_views_dir: str = Field(default_factory=_default_bridge_views_dir)

    # --- Agent scratch directory (read-only AI Chat downloads) ---
    # The read-only AI Chat is otherwise write-denied, but sometimes the
    # analyst should produce an artifact (article / analysis / report) for the
    # user. Each session gets an ISOLATED writable scratch directory under
    # ``scratch_root/<user_id>/<session_id>/``; the permission decider allows
    # Write/Edit ONLY inside it (path-contained), and after each turn the
    # harvester uploads new files as downloadable artifacts. Disable the whole
    # feature with ``AI_COUNCIL_BRIDGE_SCRATCH_ENABLED=false`` (the chat then
    # stays strictly read-only, as before).
    scratch_enabled: bool = True
    scratch_root: str = Field(default_factory=_default_scratch_root)
    # Per-file decoded-size ceiling (anti-DoS; matches the gateway cap).
    scratch_max_file_bytes: int = 25 * 1024 * 1024
    # Max NEW files harvested+uploaded per turn (sanity backstop).
    scratch_max_files_per_turn: int = 20

    # --- Chat attachments staged on disk ---
    # Files a person uploads in the chat are decoded to
    # ``attachments_dir/<uuid4>.<ext>`` and the path is handed to the CLI; the
    # periodic sweep in ``SessionManager.cleanup_stale_attachments`` deletes
    # them once they age past the session idle timeout. ONE setting on purpose:
    # the writer and the sweep used to carry separate copies of the same
    # literal, which is how a sweep ends up emptying a directory nobody writes
    # to while the real one grows without bound.
    attachments_dir: str = Field(default_factory=_default_attachments_dir)

    # Where the bridge writes its own log, in addition to stdout/journald.
    log_file: str = Field(default_factory=_default_log_file)

    # --- Operator chat profile (ADR-050) ---
    # Internal hosts a chat in the ``operator`` profile may send MUTATING
    # requests to. Everything on loopback / RFC1918 / link-local is refused by
    # default so a prompt-injected model cannot drive the Council's own services
    # from the bridge's network position (claude_bridge.egress_policy). List the
    # exceptions here as ``host`` (any port) or ``host:port`` — e.g. a corporate
    # Jira reached through an SSH tunnel on ``localhost:8080``.
    # Env: ``AI_COUNCIL_BRIDGE_OPERATOR_ALLOWED_INTERNAL_HOSTS='["localhost:8080"]'``
    operator_allowed_internal_hosts: list[str] = Field(default_factory=list)

    # Security
    jwt_secret: str = ""
    # TTL for the session token the bridge mints (from ``jwt_secret``, for the
    # identity validated at WS-connect) to authenticate its own server-side
    # conversation-persistence calls to api-gateway. Decouples persistence from
    # the browser's expiring access token — re-minted per write, so any value
    # comfortably above one round-trip is safe. See ``BridgeServer._mint_persistence_token``.
    persistence_token_ttl_seconds: int = 300

    # Durable persistence outbox (SQLite WAL). Conversation rows are fsync'd here
    # before delivery so a transient gateway failure / bridge restart never loses
    # a turn (the OutboxWriter retries until the api-gateway confirms). IN DOCKER
    # this MUST live on a persistent volume, else crash recovery is moot — a
    # restart on fresh storage starts with an empty queue.
    wal_path: str = Field(default_factory=_default_wal_path)

    # A row that keeps getting a definitive server error (gateway 500) from a
    # REACHABLE gateway is poison — content PostgreSQL can never store (e.g. a
    # tool result that inlined binary with a U+0000 byte). Retrying it forever
    # would wedge the strict-FIFO outbox and freeze persistence for EVERY
    # conversation behind it. After this many failed attempts the writer
    # quarantines the row to a local dead-letter table and advances; the data is
    # preserved (never lost) and the quarantine is logged loudly. Sized so a
    # genuine transient state-service blip (recovers in a few retries) is never
    # quarantined. Override via AI_COUNCIL_BRIDGE_OUTBOX_QUARANTINE_AFTER.
    outbox_quarantine_after: int = 25

    # Fail-closed readiness self-check: at boot the bridge mints a token and calls
    # api-gateway /auth/whoami. A 401 (jwt_secret mismatch) is a config error that
    # would silently break ALL persistence → the bridge refuses to start. An
    # unreachable gateway is transient → it proceeds (the outbox buffers). Attempts
    # bound the transient retry; backoff is the inter-attempt wait (0 in tests).
    readiness_probe_attempts: int = 3
    readiness_probe_backoff_seconds: float = 2.0

    # Limits
    #
    # Default targets local single-user dev: one operator with multiple
    # browsers, IDEs, and tabs. Limits are sized as sanity backstops, not
    # throttles — hitting them should mean "something is wrong", never
    # "normal usage". Prod deployments should tune these downwards per
    # SLA budget via env vars.
    #
    # max_connections_per_ip is a pure DDoS safeguard. It counts every WS
    # accept from the same source IP (including unauthenticated/churning
    # reconnects), so the ceiling must be well above peak organic use.
    #
    # max_sessions_per_user is the real business limit per authenticated
    # user; exceeding it evicts the oldest session of that user (LRU).
    # Multiple tabs of the same project under the same user are
    # explicitly ALLOWED — each tab gets its own session, all subject
    # to the per-user LRU.  (Previous revisions deduplicated by
    # (user, project), but that broke intentional multi-tab work; see
    # session_manager.register() for the full rationale.)
    #
    # max_concurrent_sessions is a server-wide backstop applied AFTER
    # per-user eviction — a hard ceiling against runaway admission.
    max_concurrent_sessions: int = 100
    max_connections_per_ip: int = 100
    max_sessions_per_user: int = 20
    # Chars, not bytes. Large pastes (logs, stack traces, code) are normal
    # chat input; truly big payloads should go through attachments instead.
    # Mirrored client-side in ui/.../ChatInput.tsx MAX_MESSAGE_LENGTH.
    max_message_length: int = 100_000
    session_idle_timeout_minutes: int = 30
    auth_timeout_seconds: float = 2.0

    # Reverse-proxy trust: when peer matches one of these CIDRs, the leftmost
    # entry of X-Forwarded-For is treated as the real client IP (used for
    # per-IP connection limiting). Defaults cover loopback + RFC1918, which
    # is correct when bridge sits behind an nginx/Docker proxy on the host.
    trusted_proxy_networks: str = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
