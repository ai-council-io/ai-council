"""Env-driven settings for the council-agent daemon (T3.5.a, ADR-025).

Config is loaded at boot from ``AI_COUNCIL_AGENT_*`` environment vars
(typically populated by the install script's ``/etc/council-agent/
config.env`` or systemd ``Environment=`` lines).  The daemon fails
fast on invalid config — notably a missing or malformed JWT — so
systemd surfaces the misconfiguration on start rather than after the
stream has been dialled.
"""
from __future__ import annotations

import socket
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from council_agent import __version__
from council_agent.jwt_sanity import looks_like_jwt, parse_vm_agent_jwt_claims
from council_agent.toolkit_update import read_installed_bundle_id


def _default_vm_name() -> str:
    """Host-derived default for the VM's display name.

    ``socket.getfqdn()`` returns the fully-qualified name when DNS is
    set up, falling back to the bare hostname otherwise.  We further
    fall back to a literal string if both resolve to empty (unlikely
    but possible inside minimal containers).
    """
    name = socket.getfqdn() or socket.gethostname() or "council-agent"
    return name


class Settings(BaseSettings):
    """Runtime settings for the council-agent daemon.

    All fields are env-overridable via the ``AI_COUNCIL_AGENT_`` prefix.
    The daemon is intentionally decoupled from ``ai_council_shared`` —
    it runs on developer VMs where pulling in the full shared library
    would cost disk and install time for features the agent doesn't
    use (OpenTelemetry, Anthropic SDK, pybreaker, ...).
    """

    model_config = SettingsConfigDict(
        env_prefix="AI_COUNCIL_AGENT_",
        case_sensitive=False,
        # Empty strings coming from an env var should NOT silently
        # substitute the default.  Without this, ``AI_COUNCIL_AGENT_
        # JWT_TOKEN=`` (unset shell expansion) would mean "use default"
        # and our "no empty token" validator would never fire.
        env_ignore_empty=False,
    )

    # --- Required secrets ---

    # JWT issued by Council's ``Settings → Developer VMs`` enrolment
    # flow (T3.3.b).  Carries ``type="vm_agent"`` + ``vm_id`` claims
    # that Council's stream receiver gates on.  The agent never
    # validates the signature locally (it lacks the JWT secret); it
    # just forwards the token in the stream metadata.
    jwt_token: SecretStr = Field(..., min_length=1, description="VM agent JWT")

    # --- Transport ---

    # Council's reverse-connect endpoint.  ``<host>:<port>`` — the
    # daemon parses this into a plain tuple for the gRPC channel.
    # Default matches the docker-compose service-name shape used in
    # dev; production installs set an FQDN via the install script.
    council_host: str = "localhost:50100"

    # Council's nginx, which serves ``/agent/`` — the hook package this agent keeps current
    # (``council_agent.hooks_package``). The installers set it, scheme included, which the gRPC
    # address above cannot tell. Empty on a VM enrolled before they did: the package's module then
    # reads it from the hooks config that VM's installer wrote.
    council_origin: str = ""

    # --- Identity ---

    # Human-readable display name rendered in Council's Developer VMs
    # UI.  Cosmetic — the canonical identity is the JWT's ``vm_id``
    # claim, which the stream receiver trusts as source of truth.
    vm_name: str = Field(default_factory=_default_vm_name)

    # Agent build identifier.  Council may refuse connections from
    # stale agents via ``CouncilHelloAck`` with ``accepted=False``.
    # Defaults to the package ``__version__`` so dev environments get
    # a sensible value without extra env plumbing.
    agent_version: str = __version__

    # Content-derived toolkit bundle id (T-VMU) — the EXACT identity
    # Council compares (installed-on-VM vs latest manifest) to drive the
    # "update available" badge.  Read from ``<venv-root>/BUNDLE_ID`` which
    # the installer / root updater writes atomically with the blue/green
    # venv swap, so it always matches the running code.  Overridable via
    # ``AI_COUNCIL_AGENT_BUNDLE_ID`` env (but the venv file is the normal
    # source).  Empty string = a source/editable checkout with no bundle
    # identity → Council shows the VM version as "unknown".
    bundle_id: str = Field(default_factory=read_installed_bundle_id)

    # --- Runtime tuning ---

    log_level: str = "INFO"

    # Heartbeat cadence.  Proto doc says "every ~10s"; 60s silence on
    # the Council side (T3.5.b receiver) flips the VM to offline.
    heartbeat_interval_seconds: float = Field(default=10.0, gt=0.0)

    # Reconnect backoff.  Exponential from initial → max on repeated
    # dial failures.  The daemon never gives up — a temporary Council
    # outage shouldn't require the VM owner to manually restart.
    reconnect_initial_backoff_seconds: float = Field(default=1.0, gt=0.0)
    reconnect_max_backoff_seconds: float = Field(default=60.0, gt=0.0)

    # Per-task clone directory base (T4.3, ADR-025). Each task lives at
    # ``<work_dir>/task-<task_id>``. Default matches the systemd unit's
    # ``StateDirectory=council-agent/dev`` setup. Operators can override
    # for testing or non-systemd installs.
    work_dir: Path = Path("/var/lib/council-agent/dev")

    # T-VMU — toolkit self-update directories, both siblings of work_dir
    # under the agent's one sandbox-writable tree (/var/lib/council-agent,
    # the unit's ReadWritePaths).  ``update_dir`` holds the request file
    # the UpdateToolkit handler drops for the root-owned updater, and the
    # updater's result.json the agent echoes on hello.  ``health_dir``
    # holds the stream-open liveness marker the updater's post-restart
    # health gate reads to confirm the new code actually connected.
    update_dir: Path = Path("/var/lib/council-agent/update")
    health_dir: Path = Path("/var/lib/council-agent/health")

    # Operator-discoverable network address the agent thinks Council
    # reaches this VM at (T10.4.followup-b.2).  Auto-detected by
    # ``install-council-agent.sh`` from the primary outbound IP and
    # pinned in ``/etc/council-agent/config.env``.  Empty string =
    # "don't propagate" (older installs pre-followup-b.2); the agent
    # heartbeat omits the field so agent-gateway skips the forward.
    # Operator can also explicitly set this to override the auto-
    # detection (e.g. for a VM behind a stable reverse-proxy where
    # the outbound IP differs from what Council should dial).
    vm_host: str = ""

    # The MCP config file THIS agent wrote for its vendor CLI (the file claude -p
    # loads via --mcp-config). The agent OWNS this path — it must not depend on
    # Council/orchestrator dictating it. The dispatcher uses this (when the file
    # exists) to override whatever ``mcp_config_path`` the orchestrator sent, so
    # the host-dev path (``~/.local/share/council-agent/mcp.json``) and the VM
    # path agree without an out-of-band ``AI_COUNCIL_WORKSPACE_MCP_CONFIG_PATH``
    # export. Default = the VM standard (install-council-agent.sh writes there);
    # start-council-agent.sh exports the host path. Env: ``AI_COUNCIL_AGENT_MCP_CONFIG_PATH``.
    mcp_config_path: Path = Path("/var/lib/council-agent/mcp.json")

    # The browser tool an install SHIPS (RN-5.4, RN-7.1). host-runtime carries Playwright MCP,
    # the chromium it starts and their launchers, on the Council host and on a VM alike; the
    # unit names the two launchers here, and the agent then owns the ``playwright`` entry of
    # its MCP config (``mcp_config.reconcile_shipped_browser``). Empty without such a unit, as
    # on a developer's own run of the agent.
    # Env: ``AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND`` / ``AI_COUNCIL_AGENT_BROWSER_EXECUTABLE``.
    browser_mcp_command: str = ""
    browser_executable: str = ""

    # Live mentor supervision (workspace dual-session redesign). When true,
    # each worker turn gets an agent-side mentor that watches its stream and
    # blocks convention-violating MUTATIONS at the PreToolUse boundary (with a
    # correction the worker re-plans on). ON by default — set false to disable
    # (the static permission policy stays the gate). Costs one mentor `claude -p`
    # per mutation. Env: ``AI_COUNCIL_AGENT_MENTOR_LIVE``.
    mentor_live: bool = True

    # --- Model B: per-task workspace containers (sysbox) ---
    # ``sysbox`` (DEFAULT) = each task runs inside its own unprivileged sysbox
    # container with an inner dockerd, and the worker is execed inside it
    # (Model B). ``host`` = the worker `claude` runs as a direct child of the
    # agent (legacy; opt-out). Env: ``AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE``.
    # NOTE: the agent degrades to host at startup if the sysbox runtime + image
    # aren't actually present on the VM (see main.py + workspace_container.
    # sysbox_runtime_available), so this default never breaks an unprovisioned VM.
    workspace_container_mode: str = "sysbox"
    # The image the agent runs per task in sysbox mode (built by the install
    # script / on the VM). Env: ``AI_COUNCIL_AGENT_WORKSPACE_IMAGE``.
    workspace_image: str = "ai-council-workspace:latest"
    # Per-task container resource caps (empty / 0 = no cap). Tune on a large VM.
    workspace_container_cpus: str = ""
    workspace_container_memory: str = ""
    workspace_container_pids_limit: int = 0

    # --- Validators ---

    @field_validator("jwt_token", mode="after")
    @classmethod
    def _reject_blank_token(cls, v: SecretStr) -> SecretStr:
        # ``min_length=1`` above guards against empty string at the
        # field level, but pydantic's SecretStr min-length is
        # character-count (not "after trimming whitespace") so an all-
        # space token would technically satisfy it.  Close that hole.
        if not v.get_secret_value().strip():
            raise ValueError("jwt_token must not be blank")
        return v

    @field_validator("jwt_token", mode="after")
    @classmethod
    def _sanity_check_jwt_shape(cls, v: SecretStr) -> SecretStr:
        # Opt-in JWT sanity check — only fires when the token LOOKS like
        # a JWT (3 dot-separated segments).  Opaque non-JWT tokens (dev
        # placeholders, custom stream receivers) pass through untouched
        # — Council-side T3.6.b will reject them at stream open anyway;
        # fail-fast here is an operator-convenience, not a security
        # boundary.  See ``jwt_sanity.py`` module doc for rationale.
        raw = v.get_secret_value()
        if looks_like_jwt(raw):
            # Let the underlying ValueError message surface — it already
            # names the specific claim / shape issue.
            parse_vm_agent_jwt_claims(raw)
        return v

    @model_validator(mode="after")
    def _validate_council_host(self) -> Settings:
        # Enforce ``<host>:<port>`` shape at config time so the
        # transport layer (T3.5.b) can split blindly.  We don't import
        # grpclib here — keep the config module free of heavy deps
        # so unit tests are fast.
        if ":" not in self.council_host:
            raise ValueError(
                "council_host must be '<host>:<port>'; got "
                f"{self.council_host!r} (missing ':')",
            )
        host, _, port_str = self.council_host.rpartition(":")
        if not host:
            raise ValueError(
                f"council_host must have a non-empty host; got {self.council_host!r}",
            )
        try:
            port = int(port_str)
        except ValueError as exc:
            raise ValueError(
                f"council_host port must be an integer; got {port_str!r}",
            ) from exc
        if not 1 <= port <= 65535:
            raise ValueError(
                f"council_host port must be in 1..65535; got {port}",
            )
        return self

    # --- Derived ---

    @property
    def council_address(self) -> tuple[str, int]:
        """Parse ``council_host`` into ``(host, port)`` for gRPC dial."""
        host, _, port_str = self.council_host.rpartition(":")
        return host, int(port_str)
